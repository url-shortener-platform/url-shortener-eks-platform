# ---------- ops-exec 역할 두 개(ops-agent 6단계-2c) ----------
# ops-exec는 비공개 Free 저장소라 환경 승인이 없다. 그래서 승인 없이 해도 되는 일만 준다.
# - access(ops-access.yml): IP·공개키 등록(승인 전 자동, 확인 코드에 버전·해시·지문이 들어가 승인 뒤 바뀌면 부여 거절),
#   부여 결과 확인(규칙 조회), 접속 정보 읽기(endpoint.tf, 비밀 아님, 6-2c-3: 등록 전 bastion 켜짐 확인·접속 안내).
# - sweep(ops-sweep.yml): 승인 기록 대조로 근거 없는 규칙 회수(fail-closed), 회수 실패 큐 비우기, 오래된 표지·키 정리.
#   6-2e: DB 점검 함수(op_ 역할·이상 소속 목록, 고아 세션 종료)와 DB 회수 함수 부르기, DB 회수 실패 큐 비우기.
#   DB 생성 함수는 부르지 못한다(승인 없이 계정을 만들 수 없게).
# 둘 다 규칙 추가·예약 만들기·등록 값(SSM) 읽기는 못 한다. 단, 규칙 조회(DescribeSecurityGroupRules, 자원 단위 권한 없음)로
# 부여 규칙의 CIDR(요청자 IP)은 보인다. 그래서 ops-exec 코드는 규칙 id·태그만 쓰고 CIDR을 기록·출력하지 않는다.
# 이 두 workflow에는 workflow_call을 두지 않는다: 다른 workflow가 같은 job_workflow_ref로 이 역할을 얻지 못하게.
# 핵심 인프라를 끄면 역할도 없어진다(그동안 ops-exec는 AWS를 건너뛴다).
locals {
  ops_exec_workflows = {
    access = var.ops_exec_access_workflow
    sweep  = var.ops_exec_sweep_workflow
  }
}

resource "aws_iam_role" "ops_exec" {
  for_each             = local.ops_exec_workflows
  name                 = "${var.name_prefix}-ops-exec-access-${each.key}"
  description          = "ops-exec ${each.value} on main only (no environment): ops access ${each.key}"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = var.oidc_provider_arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:sub"              = "repo:${var.ops_exec_repo_path}:ref:refs/heads/main"
          "token.actions.githubusercontent.com:aud"              = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:repository_id"    = var.ops_exec_repo_id
          "token.actions.githubusercontent.com:ref"              = "refs/heads/main"
          "token.actions.githubusercontent.com:job_workflow_ref" = "${var.ops_exec_repository}/${each.value}@refs/heads/main"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "ops_exec_access" {
  name = "register-and-verify"
  role = aws_iam_role.ops_exec["access"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        # 별칭별 등록 값(IP·salt·공개키, SecureString). 다시 등록하면 버전이 올라 승인 전 확인 코드와 달라진다.
        Sid      = "RegisterIpAndKey"
        Effect   = "Allow"
        Action   = "ssm:PutParameter"
        Resource = "${local.param_arn}/ops/access/ip/*"
      },
      {
        Sid      = "DescribeRules"
        Effect   = "Allow"
        Action   = "ec2:DescribeSecurityGroupRules"
        Resource = "*"
      },
      {
        # 등록 전에 bastion이 켜져 있는지 보고(없으면 거절), 부여 확인 때 bastion 이름·DB 주소를 결과 표지에 싣는다(6-2c-3).
        # 이 파라미터 하나만(IP 등록 값은 못 읽음).
        Sid      = "ReadEndpoint"
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "${local.param_arn}${local.endpoint_param_name}"
      },
      {
        # bastion이 부팅 때 쓴 공개 호스트 키(6-2e-2, 결정 3A). 접속 안내에 known_hosts 줄·지문으로 싣는다(6-2e-3). 이 파라미터 하나만.
        Sid      = "ReadBastionHostKey"
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "${local.param_arn}${local.hostkey_param_name}"
      },
    ], local.guard_statements)
  })
}

resource "aws_iam_role_policy" "ops_exec_sweep" {
  name = "reconcile-and-clean"
  role = aws_iam_role.ops_exec["sweep"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid      = "DescribeRules"
        Effect   = "Allow"
        Action   = "ec2:DescribeSecurityGroupRules"
        Resource = "*"
      },
      {
        # 승인 기록에 없거나 만료가 다른 규칙을 지운다(결정 3 수정의 세 번째 경로).
        Sid      = "RevokeRuleInBastionSg"
        Effect   = "Allow"
        Action   = "ec2:RevokeSecurityGroupIngress"
        Resource = local.sg_arn
      },
      {
        Sid      = "DrainRevokeDlq"
        Effect   = "Allow"
        Action   = ["sqs:GetQueueUrl", "sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = aws_sqs_queue.revoke_dlq.arn
      },
      {
        # 경로 바로 아래만 읽는다(ssm:Recursive=false). IP 등록 경로(/ops/access/ip)는 없다.
        Sid    = "ListMarkersAndKeys"
        Effect = "Allow"
        Action = "ssm:GetParametersByPath"
        Resource = [
          "${local.param_arn}/ops/access/used",
          "${local.param_arn}/ops/access/key",
        ]
        Condition = { StringEquals = { "ssm:Recursive" = "false" } }
      },
      {
        Sid    = "DeleteOldMarkersAndKeys"
        Effect = "Allow"
        Action = "ssm:DeleteParameter"
        Resource = [
          "${local.param_arn}/ops/access/used/*",
          "${local.param_arn}/ops/access/key/*",
        ]
      },
      {
        Sid      = "DbSweepAndRevoke"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = [local.db_function_arns["sweep"], local.db_function_arns["revoke"]]
      },
      {
        Sid      = "DrainDbDlq"
        Effect   = "Allow"
        Action   = ["sqs:GetQueueUrl", "sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = aws_sqs_queue.db_dlq.arn
      },
    ], local.guard_statements)
  })
}
