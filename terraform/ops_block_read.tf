# IP 차단(ops-agent 7단계 T3)의 제외 대조 역할. 막으려는 IP가 등록된 사용자 IP나 우리 NAT의 IP인지 ops-exec가 보게 한다.
# - 읽기 둘뿐이다: SSM /ops/access/ip 바로 아래(SecureString 풀기 포함)와 NAT 게이트웨이 목록. 쓰기 0.
# - 클러스터에는 들어가지 못한다(접근 항목 없음, eks: 권한 없음). 차단 경로를 만드는 것은 조치 역할 ops-exec-eks-act다.
#   그래서 사용자 IP를 읽는 job과 클러스터를 바꾸는 job이 서로의 권한을 갖지 않는다.
# - 신뢰는 다른 prod 역할과 같은 꼴이고 파일만 다르다(ops-run-prod-block.yml@main).
# - 권한 경계가 같은 목록 밖을 모두 거부하고, *_exclusive가 정책을 이대로 고정한다(eks_access.tf와 같음).
# - ec2:DescribeNatGateways는 자원 단위 권한이 없어 Resource가 "*"다(AWS 서비스 권한 표).
locals {
  ops_block_read_name     = "ops-exec-block-read"
  ops_block_read_workflow = ".github/workflows/ops-run-prod-block.yml"
  ops_block_ip_param_arn  = "arn:aws:ssm:${var.aws_region}:${var.expected_account_id}:parameter/ops/access/ip"
  ops_block_read_actions  = ["ec2:DescribeNatGateways", "kms:Decrypt", "ssm:GetParametersByPath"]

  ops_block_read_allow = [
    {
      Sid       = "ReadRegisteredUserIps"
      Effect    = "Allow"
      Action    = "ssm:GetParametersByPath"
      Resource  = [local.ops_block_ip_param_arn, "${local.ops_block_ip_param_arn}/*"]
      Condition = { StringEquals = { "ssm:Recursive" = "false" } }
    },
    {
      Sid      = "DecryptOnlyThoseThroughSsm"
      Effect   = "Allow"
      Action   = "kms:Decrypt"
      Resource = "arn:aws:kms:${var.aws_region}:${var.expected_account_id}:key/*"
      Condition = {
        StringEquals = { "kms:ViaService" = "ssm.${var.aws_region}.amazonaws.com" }
        StringLike   = { "kms:EncryptionContext:PARAMETER_ARN" = "${local.ops_block_ip_param_arn}/*" }
      }
    },
    {
      Sid       = "ListNatGateways"
      Effect    = "Allow"
      Action    = "ec2:DescribeNatGateways"
      Resource  = "*"
      Condition = { StringEquals = { "aws:RequestedRegion" = var.aws_region } }
    },
  ]
}

resource "aws_iam_policy" "ops_block_read_boundary" {
  name        = "ops-exec-block-read-boundary"
  description = "Permissions boundary for ops-exec-block-read: registered user IPs and NAT gateways, read only"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(local.ops_block_read_allow, [{
      Sid       = "DenyEveryOtherAction"
      Effect    = "Deny"
      NotAction = local.ops_block_read_actions
      Resource  = "*"
    }])
  })

  tags = {
    Project = var.project_name
    Purpose = "ops-agent-ip-block"
  }
}

resource "aws_iam_role" "ops_block_read" {
  name                 = local.ops_block_read_name
  description          = "ops-exec block-pre on main (read registered user IPs and NAT gateways only; no cluster access)"
  max_session_duration = 3600
  permissions_boundary = aws_iam_policy.ops_block_read_boundary.arn
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OpsExecProdWorkflowOnMain"
      Effect    = "Allow"
      Principal = { Federated = local.github_oidc_provider }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:sub"              = "repo:${local.ops_exec_repo_path}:ref:refs/heads/main"
          "token.actions.githubusercontent.com:aud"              = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:repository_id"    = local.ops_exec_repo_id
          "token.actions.githubusercontent.com:ref"              = "refs/heads/main"
          "token.actions.githubusercontent.com:job_workflow_ref" = "${local.github_owner}/ops-exec/${local.ops_block_read_workflow}@refs/heads/main"
        }
      }
    }]
  })

  tags = {
    Project = var.project_name
    Purpose = "ops-agent-ip-block"
  }
}

resource "aws_iam_role_policy" "ops_block_read" {
  name   = "read-excluded-ips"
  role   = aws_iam_role.ops_block_read.name
  policy = jsonencode({ Version = "2012-10-17", Statement = local.ops_block_read_allow })
}

resource "aws_iam_role_policies_exclusive" "ops_block_read" {
  role_name    = aws_iam_role.ops_block_read.name
  policy_names = [aws_iam_role_policy.ops_block_read.name]
}

resource "aws_iam_role_policy_attachments_exclusive" "ops_block_read" {
  role_name   = aws_iam_role.ops_block_read.name
  policy_arns = []
}

# ops-exec 저장소 비밀 BLOCK_READ_ROLE_ARN에 넣는다(변수로 두면 계정 ID가 Actions 로그에 찍힌다).
output "ops_block_read_role_arn" {
  description = "IP 차단 제외 대조 역할 ARN(ops-exec 저장소 비밀 BLOCK_READ_ROLE_ARN)"
  value       = aws_iam_role.ops_block_read.arn
}
