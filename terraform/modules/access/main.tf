# 접근 부여·회수 자리(ops-agent 6단계-2b, 결정 3·11 수정, ㉯ A).
# - bastion SG: ingress 인자를 두지 않는다. 요청 규칙은 부여 함수만 만들고(태그·/32·tcp 22·만료), terraform은 건드리지 않는다.
# - 부여 함수(Lambda): 규칙 + 회수 1회 예약을 함께 만든다. 규칙 추가 권한은 이 함수 역할에만 있다.
# - 회수 경로 셋: 1회 예약(주), bastion 1분 타이머, ops-exec ops-sweep(6-2c). 서로 기대지 않는다.
# - bastion: 기본 꺼짐. 켜면 설정 파일을 먼저 쓰고 타이머를 켠다.
# IAM은 규칙의 포트·CIDR을 묶지 못한다(EC2 서비스 권한 참조, 12-18 확인). 그래서 내용 검사는 함수와 타이머가 한다.

locals {
  code_dir = "${path.module}/../../../ops/access"

  sg_arn       = "arn:aws:ec2:${var.aws_region}:${var.account_id}:security-group/${aws_security_group.bastion.id}"
  sg_rules_arn = "arn:aws:ec2:${var.aws_region}:${var.account_id}:security-group-rule/*"
  param_arn    = "arn:aws:ssm:${var.aws_region}:${var.account_id}:parameter"

  function_name = "${var.name_prefix}-access-grant"
  # access_rules.py의 TAG_* 다섯 개. 부여 함수는 이 태그만 붙일 수 있다.
  access_tag_keys = ["ops:created", "ops:expires", "ops:managed", "ops:rid", "ops:run"]

  # 세 역할(부여 함수·예약·bastion) 공통 거부: 만든 뒤 규칙 내용·설명·태그를 바꾸지 못한다.
  # 생성 때 붙는 태그(ec2:CreateAction=AuthorizeSecurityGroupIngress)만 예외다.
  # 이 거부는 이 역할들에만 걸린다. 계정 전체(관리자 등)는 SCP가 없어 막지 못하고, 타이머·ops-sweep이 내용으로 걸러낸다.
  guard_statements = [
    {
      Sid    = "NoRuleEditsAfterCreate"
      Effect = "Deny"
      Action = [
        "ec2:ModifySecurityGroupRules",
        "ec2:UpdateSecurityGroupRuleDescriptionsIngress",
        "ec2:UpdateSecurityGroupRuleDescriptionsEgress",
        "ec2:DeleteTags",
      ]
      Resource = "*"
    },
    {
      Sid       = "NoTagsOutsideRuleCreate"
      Effect    = "Deny"
      Action    = "ec2:CreateTags"
      Resource  = "*"
      Condition = { StringNotEquals = { "ec2:CreateAction" = "AuthorizeSecurityGroupIngress" } }
    },
  ]
}

# ---------- bastion SG ----------
# ingress 인자가 없으면 terraform은 ingress를 관리하지 않는다(provider: Optional+Computed).
# 요청 규칙이 있어도 plan 변경 0인지는 3.5 리허설에서 확인한다(사이트 65 #s6p-t2rev).
# egress도 인라인으로 두지 않고 아래 개별 규칙으로만 둔다(인라인과 개별 규칙을 섞지 않는다).
resource "aws_security_group" "bastion" {
  name_prefix = "${var.name_prefix}-access-bastion-"
  description = "ops access bastion. Ingress rules are added only by the grant function"
  vpc_id      = var.vpc_id

  tags = { Name = "${var.name_prefix}-access-bastion-sg" }

  # RDS SG의 고정 규칙이 이 SG를 참조한다. 바꿔야 할 때(설명·VPC) 새 SG를 먼저 만들고 참조를 옮긴 뒤 옛 SG를 지운다.
  lifecycle {
    create_before_destroy = true
  }
}

# 타이머의 EC2 API 호출(공인 끝점). DNS·NTP·메타데이터는 SG가 거르지 않는다.
resource "aws_vpc_security_group_egress_rule" "bastion_https" {
  security_group_id = aws_security_group.bastion.id
  description       = "AWS API over HTTPS"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

# 요청자 터널의 목적지. RDS SG 쪽 입구는 핵심 root rds.tf의 고정 규칙이다.
resource "aws_vpc_security_group_egress_rule" "bastion_rds" {
  security_group_id            = aws_security_group.bastion.id
  description                  = "PostgreSQL to RDS only"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = var.rds_security_group_id
}

# ---------- 회수 1회 예약 ----------
# 그룹을 지우면 그 안의 예약도 지워진다(Scheduler 문서). 핵심 인프라를 끄면 남은 예약도 같이 사라진다.
resource "aws_scheduler_schedule_group" "access" {
  name = var.schedule_group_name
}

# 예약이 재시도까지 실패하면 여기로 온다. 새 메시지가 들어올 때마다 알람(쌓인 수가 아니라 들어온 수로 본다:
# 읽는 쪽이 없을 때 알람이 ALARM에 머물러 뒤의 진짜 실패를 가리지 않게).
# 규칙이 이미 지워진 뒤(부여 되돌리기, 타이머가 먼저 지움)의 예약도 NotFound로 실패해 여기 온다. 무해하며,
# ops-sweep(6-2c)이 큐를 비우며 NotFound와 진짜 실패를 가른다.
resource "aws_sqs_queue" "revoke_dlq" {
  name                      = "${var.name_prefix}-access-revoke-dlq"
  message_retention_seconds = 1209600 # 14일(최대)
  sqs_managed_sse_enabled   = true
}

resource "aws_cloudwatch_metric_alarm" "revoke_failed" {
  alarm_name        = "${var.name_prefix}-access-revoke-failed"
  alarm_description = "ops access: a revoke schedule failed and went to the DLQ. NotFound means the rule was already gone (harmless). ops-sweep drains and classifies the queue"
  namespace         = "AWS/SQS"
  metric_name       = "NumberOfMessagesSent"
  dimensions        = { QueueName = aws_sqs_queue.revoke_dlq.name }
  statistic         = "Sum"
  # 1분 지표를 15분 창으로 본다: 오래 쉬던 큐의 첫 지표가 늦게 와도 놓치지 않게(3.5 리허설에서 확인).
  period              = 60
  evaluation_periods  = 15
  datapoints_to_alarm = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = var.alarm_actions
}

# 예약 실행 역할: 이 그룹의 예약만 맡을 수 있고(혼동된 대리인 방지), bastion SG 규칙 삭제와 실패 큐 보내기,
# DB 회수 함수 부르기(6-2e)만 한다.
resource "aws_iam_role" "schedule" {
  name        = "${var.name_prefix}-access-revoke-schedule"
  description = "ops access: one-time schedules revoke a bastion SG rule at expiry"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.account_id }
        ArnEquals    = { "aws:SourceArn" = aws_scheduler_schedule_group.access.arn }
      }
    }]
  })
}

resource "aws_iam_role_policy" "schedule" {
  name = "revoke-bastion-rule"
  role = aws_iam_role.schedule.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid      = "RevokeRuleInBastionSg"
        Effect   = "Allow"
        Action   = "ec2:RevokeSecurityGroupIngress"
        Resource = local.sg_arn
      },
      {
        Sid      = "SendFailedRevokeToDlq"
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = aws_sqs_queue.revoke_dlq.arn
      },
      {
        # 6-2e: DB 회수 예약(ops-access-db-<rid>)이 DB 회수 함수를 부른다. 다른 DB 함수는 못 부른다.
        Sid      = "InvokeDbRevoke"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = local.db_function_arns["revoke"]
      },
      {
        Sid      = "SendFailedDbRevokeToDbDlq"
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = aws_sqs_queue.db_dlq.arn
      },
    ], local.guard_statements)
  })
}
