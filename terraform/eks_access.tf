# EKS 연결 접근(ops-agent 6단계-3d, 결정 ㉠·㉡·㉢). 역할 3개와 접근 항목 3개.
# - Hermes 읽기 역할에는 IAM 권한 정책을 하나도 두지 않는다. 조치·검증 역할에는 이 클러스터 하나의 eks:DescribeCluster만
#   둔다(6-3g 결정 A: GitHub 러너가 접속 주소·CA를 AWS에서 바로 읽게. 저장소 변수에 옮겨 적지 않는다).
#   아래 *_exclusive 두 자원이 인라인·관리 정책을 이대로 고정한다(밖에서 붙인 정책도 다음 apply가 뗀다).
#   그 사이에 밖에서 붙인 정책·같은 계정 리소스 정책·역할 연쇄는 권한 경계가 명시적 거부로 막는다
#   (Hermes는 Deny *, 조치·검증은 "그 하나 빼고 거부"). EKS 토큰(STS GetCallerIdentity 서명)은 IAM 권한이 필요 없고
#   명시적 거부로도 막히지 않는다(6-3a ①).
# - 접근 항목에는 관리 접근 정책(aws_eks_access_policy_association)을 붙이지 않는다. kubernetes_groups로만
#   cluster-addons/ops-access의 RBAC에 잇는다(6-3a ②). 맞는 RBAC가 없으면 권한도 0이다.
# - 역할과 접근 항목은 같은 state에서 함께 만들고 지운다. 같은 ARN으로 역할을 다시 만들면 예전 항목이 듣지 않는다(6-3a ②).
#   핵심 인프라를 끄면 셋 다 없어진다(세션 밖에 상시 남는 IAM 0, 결정 ㉢).
# - 이름은 고정이다. ops-agent bin/ops-power.py up·renew가 ops-hermes-eks-read를 이 이름으로 AssumeRole하고,
#   ops-exec 저장소 비밀은 나머지 두 ARN을 쓴다(6-3g. 변수로 두면 계정 ID가 Actions 로그에 찍힌다). 그래서 한 계정에 이 묶음은 하나만 있을 수 있다.
locals {
  # Kubernetes 그룹 이름(접두어 없음, system: 금지). cluster-addons/ops-access/manifests/rbac.yaml의 Group subject와 같다.
  eks_ops_read_group = "ops-agent-read"
  eks_ops_act_group  = "ops-exec-act"

  # 사람 운영자(aws login 주체). 새 계정 전용 작업자를 켜면 그 사용자, 아니면 관리자 접근 항목의 주체다.
  eks_ops_human_principal_arn = var.enable_project_operator ? aws_iam_user.project_operator[0].arn : var.eks_admin_principal_arn

  # prod 실행 경로(결정 ㉢, 6-3a ③): ops-exec main의 재사용 워크플로(workflow_call만)에서 돈 job만 맡는다.
  # 역할마다 파일이 다르다(6-3g 결정): 읽기·검증 파일의 job은 조치 역할을 맡을 수 없고 그 반대도 같다.
  # sub·ref는 ops-exec main, job_workflow_ref는 그 파일@main으로 고정한다(6-2 ops-exec 역할과 같은 꼴).
  ops_exec_prod_workflows = {
    "ops-exec-eks-act"    = ".github/workflows/ops-run-prod-act.yml"
    "ops-exec-eks-verify" = ".github/workflows/ops-run-prod-read.yml"
  }
  github_oidc_provider = "arn:aws:iam::${var.expected_account_id}:oidc-provider/token.actions.githubusercontent.com"
  ops_exec_prod_trust = { for role, workflow in local.ops_exec_prod_workflows : role => jsonencode({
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
          "token.actions.githubusercontent.com:job_workflow_ref" = "${local.github_owner}/ops-exec/${workflow}@refs/heads/main"
        }
      }
    }]
  }) }

  eks_ops_roles = {
    # 결정 ㉠: Hermes 읽기. 사람 운영자 한 명만 맡는다. 세션 이름 조건(ops-power.py가 쓰는 ops-hermes-<UTC>)은
    # 부르는 쪽이 정하는 값이라 통제 수단이 아니고, 다른 용도로 잘못 맡는 실수를 막는 표시일 뿐이다.
    # 최대 세션 4시간(결정 9). aws login 자격에서 역할 연쇄면 AWS가 1시간으로 막고, up이 1시간으로 받아 renew를 안내한다(6-3a ⑥).
    "ops-hermes-eks-read" = {
      description          = "ops-agent Hermes EKS read (no IAM policy; RBAC group ops-agent-read only)"
      max_session_duration = 14400
      kubernetes_groups    = [local.eks_ops_read_group]
      assume_role_policy = jsonencode({
        Version = "2012-10-17"
        Statement = [{
          Sid       = "HumanOperatorOnly"
          Effect    = "Allow"
          Principal = { AWS = local.eks_ops_human_principal_arn }
          Action    = "sts:AssumeRole"
          Condition = {
            StringLike = { "sts:RoleSessionName" = "ops-hermes-*" }
          }
        }]
      })
    }
    # 결정 ㉢: prod 조치(재시작). 클러스터 안에서는 url-shortener-api Deployment 하나의 get·patch뿐이다.
    "ops-exec-eks-act" = {
      description          = "ops-exec act-prod on main (IAM: describe this cluster only; RBAC group ops-exec-act only)"
      max_session_duration = 3600
      kubernetes_groups    = [local.eks_ops_act_group]
      assume_role_policy   = local.ops_exec_prod_trust["ops-exec-eks-act"]
    }
    # 결정 ㉢: prod 시작 전 확인과 복구 검증. Hermes와 같은 읽기 그룹이다.
    "ops-exec-eks-verify" = {
      description          = "ops-exec pre-prod and verify-prod on main (IAM: describe this cluster only; RBAC group ops-agent-read only)"
      max_session_duration = 3600
      kubernetes_groups    = [local.eks_ops_read_group]
      assume_role_policy   = local.ops_exec_prod_trust["ops-exec-eks-verify"]
    }
  }
}

# Hermes 역할의 권한 경계: 모든 동작을 명시적으로 거부한다. 신원 정책 0개(아래 exclusive)와 함께, 같은 계정 리소스 정책이나
# apply 사이에 밖에서 붙인 정책, 이 역할에서 다른 역할로 넘어가는 연쇄로도 AWS API 권한이 생기지 않게 한다.
# 권한 정책이 아니라 경계라서 "IAM 정책 0개"(붙은 인라인·관리 정책)에 들지 않는다.
resource "aws_iam_policy" "eks_ops_deny_all" {
  name        = "ops-eks-access-deny-all-boundary"
  description = "Permissions boundary for ops EKS access roles: deny every AWS action (EKS token signing is not affected)"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "DenyEverything"
      Effect   = "Deny"
      Action   = "*"
      Resource = "*"
    }]
  })

  tags = {
    Project = var.project_name
    Purpose = "ops-agent-eks-access"
  }
}

# 조치·검증 역할의 권한 경계(6-3g 결정 A): 이 클러스터 하나의 eks:DescribeCluster만 빼고 모두 명시적으로 거부한다.
# 경계는 허용을 주지 않으므로 아래 인라인 정책이 같은 허용 하나를 준다. 다른 클러스터의 DescribeCluster도 거부한다.
resource "aws_iam_policy" "eks_ops_describe_only" {
  name        = "ops-eks-access-describe-only-boundary"
  description = "Permissions boundary for ops-exec EKS roles: only eks:DescribeCluster on this cluster, deny everything else"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "DescribeThisCluster"
        Effect   = "Allow"
        Action   = "eks:DescribeCluster"
        Resource = module.eks.cluster_arn
      },
      {
        Sid       = "DenyEveryOtherAction"
        Effect    = "Deny"
        NotAction = "eks:DescribeCluster"
        Resource  = "*"
      },
      {
        Sid         = "DenyEveryOtherCluster"
        Effect      = "Deny"
        Action      = "eks:DescribeCluster"
        NotResource = module.eks.cluster_arn
      },
    ]
  })

  tags = {
    Project = var.project_name
    Purpose = "ops-agent-eks-access"
  }
}

resource "aws_iam_role" "eks_ops" {
  for_each = local.eks_ops_roles

  name                 = each.key
  description          = each.value.description
  max_session_duration = each.value.max_session_duration
  assume_role_policy   = each.value.assume_role_policy
  permissions_boundary = contains(keys(local.ops_exec_prod_workflows), each.key) ? aws_iam_policy.eks_ops_describe_only.arn : aws_iam_policy.eks_ops_deny_all.arn

  tags = {
    Project = var.project_name
    Purpose = "ops-agent-eks-access"
  }
}

# 조치·검증 역할의 유일한 IAM 권한.
resource "aws_iam_role_policy" "eks_ops_describe" {
  for_each = local.ops_exec_prod_workflows

  name = "describe-this-cluster"
  role = aws_iam_role.eks_ops[each.key].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "DescribeThisCluster"
      Effect   = "Allow"
      Action   = "eks:DescribeCluster"
      Resource = module.eks.cluster_arn
    }]
  })
}

# IAM 권한 정책을 apply마다 이대로 강제한다: Hermes 0개, 조치·검증은 위 하나. 관리 정책은 셋 다 0개
# (목록에 없는 인라인·관리 정책은 모두 뗀다).
resource "aws_iam_role_policies_exclusive" "eks_ops" {
  for_each = aws_iam_role.eks_ops

  role_name    = each.value.name
  policy_names = contains(keys(local.ops_exec_prod_workflows), each.key) ? [aws_iam_role_policy.eks_ops_describe[each.key].name] : []
}

resource "aws_iam_role_policy_attachments_exclusive" "eks_ops" {
  for_each = aws_iam_role.eks_ops

  role_name   = each.value.name
  policy_arns = []
}

# 접근 항목: STANDARD + kubernetes_groups만. 관리 접근 정책 연결 자원은 두지 않는다.
resource "aws_eks_access_entry" "eks_ops" {
  for_each = aws_iam_role.eks_ops

  cluster_name      = module.eks.cluster_name
  principal_arn     = each.value.arn
  type              = "STANDARD"
  kubernetes_groups = local.eks_ops_roles[each.key].kubernetes_groups

  # 같은 이름으로 역할을 다시 만들면 ARN은 같아도 EKS가 저장한 역할 ID가 달라 예전 항목이 듣지 않는다(6-3a ②).
  # 역할 고유 ID가 바뀌면 접근 항목도 바꿔 만든다.
  lifecycle {
    replace_triggered_by = [aws_iam_role.eks_ops[each.key].unique_id]
  }

  tags = {
    Project = var.project_name
    Purpose = "ops-agent-eks-access"
  }
}
