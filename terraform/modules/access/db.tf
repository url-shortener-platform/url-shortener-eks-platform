# ---------- DB 전용 함수(ops/access/db_access.py, ops-agent 6단계-2e, 12-19 확정안 ㉠㉡㉣) ----------
# VPC 안(사설 서브넷)에서 관리 계정 ops_access_admin으로 RDS 기본·복제본에 IAM 로그인해 요청 계정(op_<8자리>)을 만들고 닫는다.
# - 관리 계정의 rds-db:connect는 이 역할에만 있다. 관리 계정은 자기가 만든 op_ 역할을 자기에게 건넬 수 있어서(R1 ③l)
#   "자격이 VPC 안 함수에만 있다"가 실제 경계이고, 탐지는 sweep 함수 + ops-sweep 대조가 맡는다.
# - 함수 셋은 코드가 같고 handler만 다르다. IAM은 입력값을 묶지 못하므로 부르는 쪽을 함수별로 묶는다:
#   create = 부여 함수만, revoke = 부여 함수(되돌리기)·1회 예약(만료)·ops-sweep, sweep = ops-sweep만.
# - 함수는 AWS 끝점이 필요 없다(토큰 서명은 로컬 계산, 로그는 Lambda 서비스가 보냄). 그래서 SG 출구는 RDS 5432뿐이다.
#   RDS SG 쪽 입구는 핵심 root rds.tf의 고정 규칙이다.
# - revoke는 비동기로 불린다(예약·되돌리기). 끝까지 확인되지 않으면 예외로 끝나 재시도 2회 뒤 실패 큐로 가고 알람이 울린다.
#   예약이 함수를 부르지 못한 경우(권한 등)도 같은 큐로 온다. ops-sweep(6-2e-3)이 큐를 비우며 가른다.
locals {
  db_functions = {
    create = { handler = "db_access.create_handler", timeout = 30, description = "ops access: create one op_<rid> read-only DB role (called by the grant function)" }
    revoke = { handler = "db_access.revoke_handler", timeout = 120, description = "ops access: close one op_<rid> DB role on primary and replica (expiry, undo, sweep)" }
    sweep  = { handler = "db_access.sweep_handler", timeout = 60, description = "ops access: list op_ roles and unexpected memberships, end orphan sessions (ops-sweep)" }
  }
  # ARN을 이름으로 만든다: 정책·환경 변수가 함수 생성 순서에 기대지 않고, 시험에서 함수별로 구별된다.
  db_function_names = { for k, _ in local.db_functions : k => "${var.name_prefix}-access-db-${k}" }
  db_function_arns  = { for k, n in local.db_function_names : k => "arn:aws:lambda:${var.aws_region}:${var.account_id}:function:${n}" }
  # RDS 지역 CA 묶음의 sha256(12-19 내려받아 확인한 값). 다른 파일이 들어오면 plan이 멈춘다(검토 12).
  rds_ca_sha256 = "913fb5b814f17af79d4c1622584a8d0ceddf5b0d76fe353d0c7d1186cdd6b229"
  db_admin_arns = [
    for side in ["primary", "replica"] :
    "arn:aws:rds-db:${var.aws_region}:${var.account_id}:dbuser:${var.db_resource_ids[side]}/${var.db_admin_user}"
  ]
}

data "archive_file" "db" {
  type             = "zip"
  output_path      = "${path.root}/.terraform/access-build/access-db.zip"
  output_file_mode = "0644"

  source {
    content  = file("${local.code_dir}/db_access.py")
    filename = "db_access.py"
  }
  source {
    content  = file("${local.code_dir}/pgwire.py")
    filename = "pgwire.py"
  }
  source {
    content  = file("${local.code_dir}/access_rules.py")
    filename = "access_rules.py"
  }
  # RDS 지역 CA 묶음(공개 인증서 3개, 12-19 내려받음, sha256 913fb5b8…b229). verify-full의 유일한 신뢰 근거다.
  source {
    content  = file("${local.code_dir}/rds-ca-ap-northeast-2.pem")
    filename = "rds-ca-ap-northeast-2.pem"
  }
}

# 로그 그룹은 상시 root(terraform/github-oidc)에 있다. 없으면 plan이 여기서 멈춘다(그 root를 먼저 apply).
data "aws_cloudwatch_log_group" "db" {
  name = var.db_log_group_name
}

resource "aws_security_group" "db_fn" {
  name_prefix = "${var.name_prefix}-access-db-fn-"
  description = "ops access DB functions. Egress PostgreSQL to RDS only"
  vpc_id      = var.vpc_id

  tags = { Name = "${var.name_prefix}-access-db-fn-sg" }

  # RDS SG의 고정 규칙이 이 SG를 참조한다(bastion SG와 같은 이유).
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_egress_rule" "db_fn_rds" {
  security_group_id            = aws_security_group.db_fn.id
  description                  = "PostgreSQL to RDS only"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = var.rds_security_group_id
}

resource "aws_iam_role" "db" {
  name        = "${var.name_prefix}-access-db"
  description = "ops access DB functions: IAM login as the DB admin role only, inside the VPC"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "db" {
  name = "db-admin-login"
  role = aws_iam_role.db.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "WriteOwnLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${data.aws_cloudwatch_log_group.db.arn}:*"
      },
      {
        # 관리 계정 하나로만, 기본·복제본에만. 요청 계정(op_*)으로는 로그인하지 못한다.
        Sid      = "ConnectAsDbAdminOnly"
        Effect   = "Allow"
        Action   = "rds-db:connect"
        Resource = local.db_admin_arns
      },
      {
        # VPC 연결(Lambda 서비스가 이 역할로 ENI를 만든다). AWS 관리 정책 AWSLambdaVPCAccessExecutionRole의 ec2 부분과 같다.
        Sid    = "LambdaVpcNetworkInterfaces"
        Effect = "Allow"
        Action = [
          "ec2:CreateNetworkInterface",
          "ec2:DescribeNetworkInterfaces",
          "ec2:DescribeSubnets",
          "ec2:DeleteNetworkInterface",
          "ec2:AssignPrivateIpAddresses",
          "ec2:UnassignPrivateIpAddresses",
        ]
        Resource = "*"
      },
      {
        # 비동기 호출(revoke)이 재시도까지 실패하면 Lambda가 이 역할로 실패 큐에 보낸다(실패 대상).
        Sid      = "SendFailedDbRevokeToDlq"
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = aws_sqs_queue.db_dlq.arn
      },
    ]
  })
}

resource "aws_lambda_function" "db" {
  for_each = local.db_functions

  function_name    = local.db_function_names[each.key]
  description      = each.value.description
  role             = aws_iam_role.db.arn
  handler          = each.value.handler
  runtime          = "python3.13"
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = each.value.timeout # db_access.py의 대기 시간(복제본 10·20초, 문장 20초, 읽기 30초)과 맞춘 값
  filename         = data.archive_file.db.output_path
  source_code_hash = data.archive_file.db.output_base64sha256

  vpc_config {
    subnet_ids         = var.db_subnet_ids
    security_group_ids = [aws_security_group.db_fn.id]
  }

  logging_config {
    log_format = "Text"
    log_group  = data.aws_cloudwatch_log_group.db.name
  }

  environment {
    variables = {
      ACCESS_DB_PRIMARY_HOST = var.db_hosts.primary
      ACCESS_DB_REPLICA_HOST = var.db_hosts.replica
      ACCESS_DB_NAME         = var.db_name
      ACCESS_DB_ADMIN_USER   = var.db_admin_user
    }
  }

  lifecycle {
    precondition {
      condition     = filesha256("${local.code_dir}/rds-ca-ap-northeast-2.pem") == local.rds_ca_sha256
      error_message = "ops/access/rds-ca-ap-northeast-2.pem이 12-19에 확인한 RDS CA 묶음이 아니다(sha256 다름)."
    }
  }

  depends_on = [aws_iam_role_policy.db]
}

# revoke의 비동기 호출: 재시도 2회, 1시간 안. 그래도 실패하면 실패 큐로.
resource "aws_lambda_function_event_invoke_config" "db_revoke" {
  function_name                = aws_lambda_function.db["revoke"].function_name
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 3600

  destination_config {
    on_failure {
      destination = aws_sqs_queue.db_dlq.arn
    }
  }
}

# create·sweep은 동기로만 부른다. 혹시 비동기로 불려도 다시 돌지 않게 한다(create를 다시 돌면 "이미 있음"으로 실패할 뿐이지만).
resource "aws_lambda_function_event_invoke_config" "db_sync_only" {
  for_each = toset(["create", "sweep"])

  function_name          = aws_lambda_function.db[each.key].function_name
  maximum_retry_attempts = 0
}

# DB 회수 실패 큐: 함수 실패 대상 + DB 회수 예약의 실패 큐. 새 메시지가 들어올 때마다 알람(revoke_failed와 같은 방식).
resource "aws_sqs_queue" "db_dlq" {
  name                      = "${var.name_prefix}-access-db-dlq"
  message_retention_seconds = 1209600 # 14일(최대)
  sqs_managed_sse_enabled   = true
}

resource "aws_cloudwatch_metric_alarm" "db_revoke_failed" {
  alarm_name          = "${var.name_prefix}-access-db-revoke-failed"
  alarm_description   = "ops access: closing a DB role (op_<rid>) failed after retries, or its schedule could not invoke the function. ops-sweep drains and classifies the queue"
  namespace           = "AWS/SQS"
  metric_name         = "NumberOfMessagesSent"
  dimensions          = { QueueName = aws_sqs_queue.db_dlq.name }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 15
  datapoints_to_alarm = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = var.alarm_actions
}
