# ---------- 부여 함수(ops/access/grant.py) ----------
# 플랫폼 access-apply 환경 job(화면 승인 뒤에만 OIDC 자격)이 요청 번호·별칭·시간·확인 코드만 넘겨 부른다.
# IP는 함수가 SSM SecureString에서 직접 읽는다. 공개 러너에 IP가 들어오지 않는다.

data "archive_file" "grant" {
  type             = "zip"
  output_path      = "${path.root}/.terraform/access-build/access-grant.zip"
  output_file_mode = "0644"

  source {
    content  = file("${local.code_dir}/grant.py")
    filename = "grant.py"
  }
  source {
    content  = file("${local.code_dir}/access_rules.py")
    filename = "access_rules.py"
  }
}

# 로그 그룹은 상시 root(terraform/github-oidc)에 있다(6-2c 결정 A). 없으면 plan이 여기서 멈춘다(그 root를 먼저 apply).
data "aws_cloudwatch_log_group" "grant" {
  name = var.grant_log_group_name
}

resource "aws_iam_role" "grant" {
  name        = "${var.name_prefix}-access-grant"
  description = "ops access grant function: one tagged /32 tcp 22 rule on the bastion SG plus its revoke schedule"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "grant" {
  name = "grant-bastion-access"
  role = aws_iam_role.grant.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid      = "WriteOwnLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${data.aws_cloudwatch_log_group.grant.arn}:*"
      },
      {
        # SecureString은 AWS 관리 키(aws/ssm)로 암호화한다. 그 키는 이 계정에서 SSM 경유 사용을 허용하므로
        # 읽기 범위는 ssm:GetParameter의 경로로 정해진다.
        Sid      = "ReadRegisteredIp"
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "${local.param_arn}/ops/access/ip/*"
      },
      {
        # 요청 번호 1회 표지. 덮어쓰기 요청은 IAM에서도 거절한다(ssm:Overwrite 조건 키).
        Sid       = "ClaimRequestOnce"
        Effect    = "Allow"
        Action    = "ssm:PutParameter"
        Resource  = "${local.param_arn}/ops/access/used/*"
        Condition = { StringEquals = { "ssm:Overwrite" = "false" } }
      },
      {
        # 요청 번호별 공개키(6-2c). bastion 타이머가 이 값으로 계정을 만든다. 덮어쓰기 금지.
        Sid       = "HandOverKeyOnce"
        Effect    = "Allow"
        Action    = "ssm:PutParameter"
        Resource  = "${local.param_arn}/ops/access/key/*"
        Condition = { StringEquals = { "ssm:Overwrite" = "false" } }
      },
      {
        Sid      = "AddRuleToBastionSgOnly"
        Effect   = "Allow"
        Action   = "ec2:AuthorizeSecurityGroupIngress"
        Resource = local.sg_arn
      },
      {
        # TagSpecifications가 있는 요청에서만 security-group-rule 자원 권한이 평가된다(EC2 서비스 권한 참조).
        # 태그 키는 다섯 개뿐이고 ops:managed=access여야 한다.
        Sid      = "NewRuleMustCarryAccessTags"
        Effect   = "Allow"
        Action   = ["ec2:AuthorizeSecurityGroupIngress", "ec2:CreateTags"]
        Resource = local.sg_rules_arn
        Condition = {
          StringEquals                = { "aws:RequestTag/ops:managed" = "access" }
          "ForAllValues:StringEquals" = { "aws:TagKeys" = local.access_tag_keys }
          Null                        = { "aws:TagKeys" = "false" }
        }
      },
      {
        # 예약을 못 만들었거나 조회가 어긋났을 때 되돌리기.
        Sid      = "UndoRuleInBastionSg"
        Effect   = "Allow"
        Action   = "ec2:RevokeSecurityGroupIngress"
        Resource = local.sg_arn
      },
      {
        # DescribeSecurityGroupRules는 자원 단위 권한이 없다(자원 칸 비어 있음).
        Sid      = "DescribeRules"
        Effect   = "Allow"
        Action   = "ec2:DescribeSecurityGroupRules"
        Resource = "*"
      },
      {
        # 지우기 권한은 주지 않는다. 실패 뒤에도 예약은 남겨 뒷받침으로 쓴다(6-2a 검토 반영).
        Sid      = "CreateRevokeScheduleInGroup"
        Effect   = "Allow"
        Action   = "scheduler:CreateSchedule"
        Resource = "arn:aws:scheduler:${var.aws_region}:${var.account_id}:schedule/${aws_scheduler_schedule_group.access.name}/ops-access-*"
      },
      {
        Sid       = "PassScheduleRoleToSchedulerOnly"
        Effect    = "Allow"
        Action    = "iam:PassRole"
        Resource  = aws_iam_role.schedule.arn
        Condition = { StringEquals = { "iam:PassedToService" = "scheduler.amazonaws.com" } }
      },
      {
        # 6-2e: DB 계정 만들기(동기)와 되돌리기(비동기). sweep 함수는 부르지 못한다.
        Sid      = "CallDbCreateAndRevoke"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = [local.db_function_arns["create"], local.db_function_arns["revoke"]]
      },
    ], local.guard_statements)
  })
}

resource "aws_lambda_function" "grant" {
  function_name    = local.function_name
  description      = "ops access grant: tagged /32 tcp 22 rule on the bastion SG plus a one-time revoke schedule"
  role             = aws_iam_role.grant.arn
  handler          = "grant.handler"
  runtime          = "python3.13"
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 180 # grant.py의 남은 시간 하한(60·45·DB 60초)과 맞춘 값. 줄이면 함수 쪽 상수와 access-apply의 읽기 시간도 같이 본다.
  filename         = data.archive_file.grant.output_path
  source_code_hash = data.archive_file.grant.output_base64sha256

  logging_config {
    log_format = "Text"
    log_group  = data.aws_cloudwatch_log_group.grant.name
  }

  environment {
    variables = {
      ACCESS_SG_ID             = aws_security_group.bastion.id
      ACCESS_SCHEDULE_GROUP    = aws_scheduler_schedule_group.access.name
      ACCESS_SCHEDULE_ROLE_ARN = aws_iam_role.schedule.arn
      ACCESS_SCHEDULE_DLQ_ARN  = aws_sqs_queue.revoke_dlq.arn

      ACCESS_DB_CREATE_FUNCTION_ARN = local.db_function_arns["create"]
      ACCESS_DB_REVOKE_FUNCTION_ARN = local.db_function_arns["revoke"]
      ACCESS_DB_DLQ_ARN             = aws_sqs_queue.db_dlq.arn
    }
  }

  depends_on = [aws_iam_role_policy.grant]
}

# ---------- access-apply 호출 역할 ----------
# access-apply 환경(필수 승인자·main만)에 묶인 job이 main의 access-apply.yml에서 돌 때만 맡는다. DNS 역할과 같은 방식.
# 할 수 있는 것은 부여 함수 호출 하나다.
resource "aws_iam_role" "apply" {
  name                 = "${var.name_prefix}-gha-access-apply"
  description          = "ops access-apply.yml after screen approval: invoke the grant function only"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = var.oidc_provider_arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:sub"              = "repo:${var.github_repo_path}:environment:${var.apply_environment}"
          "token.actions.githubusercontent.com:environment"      = var.apply_environment
          "token.actions.githubusercontent.com:aud"              = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:repository_id"    = var.github_repo_id
          "token.actions.githubusercontent.com:ref"              = "refs/heads/main"
          "token.actions.githubusercontent.com:job_workflow_ref" = "${var.github_repository}/${var.apply_workflow}@refs/heads/main"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "apply" {
  name = "invoke-grant-function"
  role = aws_iam_role.apply.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "InvokeGrantFunctionOnly"
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = aws_lambda_function.grant.arn
    }]
  })
}
