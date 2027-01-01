# 6단계-3d 시험: 핵심 root를 가짜 provider로 돌려 노드 SG 규칙·EKS 접근 역할 3개·접근 항목 3개의 모양을 고정한다.
# AWS 접속 없음. 무거운 모듈(VPC·EKS·RDS·접근 등)은 출력만 정해 건너뛴다(override_module).
# 돌리기: terraform -chdir=terraform init -backend=false && terraform -chdir=terraform test
mock_provider "aws" {}
mock_provider "archive" {}
mock_provider "tls" {}
mock_provider "time" {}
mock_provider "cloudinit" {}
mock_provider "null" {}
mock_provider "random" {}

override_module {
  target = module.vpc
  outputs = {
    vpc_id          = "vpc-0test"
    private_subnets = ["subnet-0priv0", "subnet-0priv1"]
    public_subnets  = ["subnet-0pub0", "subnet-0pub1"]
  }
}

override_module {
  target = module.eks
  outputs = {
    cluster_name           = "urlshortener"
    cluster_arn            = "arn:aws:eks:ap-northeast-2:123456789012:cluster/urlshortener"
    cluster_endpoint       = "https://example.test"
    cluster_version        = "1.35"
    oidc_provider_arn      = "arn:aws:iam::123456789012:oidc-provider/oidc.eks.ap-northeast-2.amazonaws.com/id/TEST"
    node_security_group_id = "sg-0node"
  }
}

override_module {
  target = module.access
  outputs = {
    apply_role_arn                = "arn:aws:iam::123456789012:role/urlshortener-gha-access-apply"
    bastion_public_ip             = null
    bastion_security_group_id     = "sg-0bastion"
    db_function_security_group_id = "sg-0dbfn"
    grant_function_name           = "urlshortener-access-grant"
    ops_exec_role_arns            = {}
    revoke_alarm_name             = "urlshortener-access-revoke-failed"
  }
}

override_module {
  target = module.rds
  outputs = {
    db_instance_address     = "primary.test"
    db_instance_arn         = "arn:aws:rds:ap-northeast-2:123456789012:db:urlshortener-db"
    db_instance_endpoint    = "primary.test:5432"
    db_instance_name        = "urlshortener"
    db_instance_resource_id = "db-PRIMARY"
  }
}

override_module {
  target = module.rds_replica
  outputs = {
    db_instance_address     = "replica.test"
    db_instance_endpoint    = "replica.test:5432"
    db_instance_resource_id = "db-REPLICA"
  }
}

override_module {
  target = module.karpenter
  outputs = {
    iam_role_arn      = "arn:aws:iam::123456789012:role/karpenter"
    node_iam_role_arn = "arn:aws:iam::123456789012:role/karpenter-node"
    queue_name        = "karpenter"
  }
}

override_module {
  target  = module.ebs_csi_irsa
  outputs = { arn = "arn:aws:iam::123456789012:role/ebs-csi" }
}

override_module {
  target  = module.alb_controller_irsa
  outputs = { arn = "arn:aws:iam::123456789012:role/alb" }
}

override_module {
  target  = module.ecr
  outputs = { repository_url = "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com/urlshortener" }
}

override_module {
  target  = module.github_actions_role
  outputs = { arn = "arn:aws:iam::123456789012:role/urlshortener-github-actions-role" }
}

# 역할 ARN을 역할마다 다르게 둔다(접근 항목이 같은 키의 역할을 가리키는지 구별하려고). 가짜 provider도 ARN 꼴은 검사한다.
override_resource {
  target = aws_iam_role.eks_ops["ops-hermes-eks-read"]
  values = { arn = "arn:aws:iam::123456789012:role/ops-hermes-eks-read" }
}

override_resource {
  target = aws_iam_role.eks_ops["ops-exec-eks-act"]
  values = { arn = "arn:aws:iam::123456789012:role/ops-exec-eks-act" }
}

override_resource {
  target = aws_iam_role.eks_ops["ops-exec-eks-verify"]
  values = { arn = "arn:aws:iam::123456789012:role/ops-exec-eks-verify" }
}

override_resource {
  target = aws_iam_policy.eks_ops_deny_all
  values = { arn = "arn:aws:iam::123456789012:policy/ops-eks-access-deny-all-boundary" }
}

override_resource {
  target = aws_iam_policy.eks_ops_describe_only
  values = { arn = "arn:aws:iam::123456789012:policy/ops-eks-access-describe-only-boundary" }
}

override_resource {
  target = aws_iam_policy.ops_block_read_boundary
  values = { arn = "arn:aws:iam::123456789012:policy/ops-exec-block-read-boundary" }
}

override_resource {
  target = aws_iam_role.ops_block_read
  values = { arn = "arn:aws:iam::123456789012:role/ops-exec-block-read" }
}

# 로컬 terraform.tfvars(gitignore)가 있어도 시험 값이 이기도록 쓰는 변수를 모두 여기서 정한다.
variables {
  aws_region                      = "ap-northeast-2"
  expected_account_id             = "123456789012"
  eks_admin_principal_arn         = "arn:aws:iam::123456789012:user/test-operator"
  enable_project_operator         = false
  project_name                    = "urlshortener"
  environment                     = "practice"
  rds_instance_class              = "db.t4g.micro"
  rds_allocated_storage           = 20
  rds_apply_immediately           = false
  rds_restore_snapshot_identifier = null
  db_password                     = "not-a-real-password-test-only"
  db_password_rotation_version    = 1
  access_bastion_enabled          = false
}

run "node_sg_rules" {
  command = plan

  # 6-3d가 더한 규칙은 정확히 3개(9090·9093·Loki 읽기 gateway 8080). 나머지 하나는 main에 이미 있던 WF11 lab-api 8000 규칙이다.
  assert {
    condition     = length(local.node_security_group_additional_rules) == 4
    error_message = "노드 SG 추가 규칙은 WF11 8000 1개 + 6-3d 3개여야 한다"
  }
  assert {
    condition = sort([
      for k, r in local.node_security_group_additional_rules : format("%s=%d", k, r.from_port) if k != "cluster_api_to_lab_api"
    ]) == tolist(["cluster_api_to_alertmanager=9093", "cluster_api_to_loki_gateway=8080", "cluster_api_to_prometheus=9090"])
    error_message = "6-3d 규칙은 Prometheus 9090·Alertmanager 9093·Loki 읽기 gateway 8080 셋뿐이어야 한다(Loki 본체 3100은 열지 않는다)"
  }
  assert {
    condition = alltrue([
      for r in values(local.node_security_group_additional_rules) :
      r.type == "ingress" && r.protocol == "tcp" && r.from_port == r.to_port && r.source_cluster_security_group == true
    ])
    error_message = "모든 추가 규칙은 클러스터 SG에서 오는 단일 TCP 포트 ingress여야 한다"
  }
  assert {
    condition = alltrue([
      for r in values(local.node_security_group_additional_rules) :
      length(setintersection(keys(r), ["cidr_blocks", "ipv6_cidr_blocks", "prefix_list_ids", "source_security_group_id", "self"])) == 0
    ])
    error_message = "추가 규칙에 CIDR·다른 SG·self 출처가 있으면 안 된다(출처는 클러스터 SG만)"
  }
  assert {
    condition     = !strcontains(jsonencode(local.node_security_group_additional_rules), "0.0.0.0/0") && !strcontains(jsonencode(local.node_security_group_additional_rules), "::/0")
    error_message = "0.0.0.0/0·::/0이 있으면 안 된다"
  }
}

run "roles_trust_and_minimal_iam" {
  command = apply

  assert {
    condition     = sort(keys(aws_iam_role.eks_ops)) == tolist(["ops-exec-eks-act", "ops-exec-eks-verify", "ops-hermes-eks-read"])
    error_message = "EKS 접근 역할은 정확히 3개, 이름 고정"
  }
  assert {
    condition     = alltrue([for k, r in aws_iam_role.eks_ops : r.name == k])
    error_message = "역할 이름은 키 그대로(접두어 없음, ops-power.py가 이 이름으로 AssumeRole)"
  }

  # Hermes 읽기: 사람 운영자 한 명, sts:AssumeRole만, ops-hermes-* 세션 이름만, 4시간
  assert {
    condition     = aws_iam_role.eks_ops["ops-hermes-eks-read"].max_session_duration == 14400
    error_message = "Hermes 읽기 역할 최대 세션은 4시간(14400초)"
  }
  assert {
    condition = jsondecode(aws_iam_role.eks_ops["ops-hermes-eks-read"].assume_role_policy) == {
      Version = "2012-10-17"
      Statement = [{
        Sid       = "HumanOperatorOnly"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::123456789012:user/test-operator" }
        Action    = "sts:AssumeRole"
        Condition = { StringLike = { "sts:RoleSessionName" = "ops-hermes-*" } }
      }]
    }
    error_message = "Hermes 읽기 역할 신뢰는 관리자 주체 하나·AssumeRole·세션 이름 ops-hermes-*뿐이어야 한다"
  }

  # prod 조치·검증: ops-exec main의 역할별 재사용 워크플로@main에서 돈 job만(파일이 서로 다르다, 6-3g)
  assert {
    condition = alltrue([for k, workflow in {
      "ops-exec-eks-act"    = "ops-run-prod-act.yml"
      "ops-exec-eks-verify" = "ops-run-prod-read.yml"
      } :
      jsondecode(aws_iam_role.eks_ops[k].assume_role_policy) == {
        Version = "2012-10-17"
        Statement = [{
          Sid       = "OpsExecProdWorkflowOnMain"
          Effect    = "Allow"
          Principal = { Federated = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com" }
          Action    = "sts:AssumeRoleWithWebIdentity"
          Condition = {
            StringEquals = {
              "token.actions.githubusercontent.com:sub"              = "repo:url-shortener-platform@364376356/ops-exec@1482064642:ref:refs/heads/main"
              "token.actions.githubusercontent.com:aud"              = "sts.amazonaws.com"
              "token.actions.githubusercontent.com:repository_id"    = "1482064642"
              "token.actions.githubusercontent.com:ref"              = "refs/heads/main"
              "token.actions.githubusercontent.com:job_workflow_ref" = "url-shortener-platform/ops-exec/.github/workflows/${workflow}@refs/heads/main"
            }
          }
        }]
      }
    ])
    error_message = "조치·검증 역할 신뢰는 ops-exec main sub + 역할마다 다른 파일@main job_workflow_ref로 정확히 고정돼야 한다"
  }
  assert {
    condition     = alltrue([for k in ["ops-exec-eks-act", "ops-exec-eks-verify"] : aws_iam_role.eks_ops[k].max_session_duration == 3600])
    error_message = "조치·검증 역할 최대 세션은 1시간"
  }
  assert {
    condition     = alltrue([for r in values(aws_iam_role.eks_ops) : !strcontains(r.assume_role_policy, "*\"") || strcontains(r.assume_role_policy, "ops-hermes-*")])
    error_message = "신뢰 조건에 와일드카드는 Hermes 세션 이름 접두어 하나만 허용"
  }

  # 권한 경계: Hermes는 Deny * 하나뿐인 정책, 조치·검증은 이 클러스터 DescribeCluster 하나만 뺀 거부
  assert {
    condition = { for k, r in aws_iam_role.eks_ops : k => r.permissions_boundary } == {
      "ops-hermes-eks-read" = "arn:aws:iam::123456789012:policy/ops-eks-access-deny-all-boundary"
      "ops-exec-eks-act"    = "arn:aws:iam::123456789012:policy/ops-eks-access-describe-only-boundary"
      "ops-exec-eks-verify" = "arn:aws:iam::123456789012:policy/ops-eks-access-describe-only-boundary"
    }
    error_message = "Hermes 역할은 Deny * 경계, 조치·검증 역할은 describe-only 경계를 달아야 한다"
  }
  assert {
    condition = jsondecode(aws_iam_policy.eks_ops_describe_only.policy) == {
      Version = "2012-10-17"
      Statement = [
        { Sid = "DescribeThisCluster", Effect = "Allow", Action = "eks:DescribeCluster", Resource = "arn:aws:eks:ap-northeast-2:123456789012:cluster/urlshortener" },
        { Sid = "DenyEveryOtherAction", Effect = "Deny", NotAction = "eks:DescribeCluster", Resource = "*" },
        { Sid = "DenyEveryOtherCluster", Effect = "Deny", Action = "eks:DescribeCluster", NotResource = "arn:aws:eks:ap-northeast-2:123456789012:cluster/urlshortener" },
      ]
    }
    error_message = "조치·검증 경계는 이 클러스터 DescribeCluster 하나만 허용하고 나머지는 모두 거부해야 한다"
  }
  assert {
    condition = jsondecode(aws_iam_policy.eks_ops_deny_all.policy) == {
      Version   = "2012-10-17"
      Statement = [{ Sid = "DenyEverything", Effect = "Deny", Action = "*", Resource = "*" }]
    }
    error_message = "Hermes 권한 경계는 모든 동작 거부 하나뿐이어야 한다(Allow 0)"
  }

  # IAM 권한 정책: Hermes 0개, 조치·검증은 describe-this-cluster 하나. 관리 정책은 셋 다 빈 목록으로 강제
  assert {
    condition = length(aws_iam_role_policies_exclusive.eks_ops) == 3 && alltrue([for k, e in aws_iam_role_policies_exclusive.eks_ops :
      e.role_name == k && join(",", sort(tolist(e.policy_names))) == (k == "ops-hermes-eks-read" ? "" : "describe-this-cluster")
    ])
    error_message = "인라인 정책은 Hermes 0개, 조치·검증은 describe-this-cluster 하나로 강제돼야 한다"
  }
  assert {
    condition = sort(keys(aws_iam_role_policy.eks_ops_describe)) == tolist(["ops-exec-eks-act", "ops-exec-eks-verify"]) && alltrue([
      for k, p in aws_iam_role_policy.eks_ops_describe :
      p.role == k && jsondecode(p.policy) == {
        Version = "2012-10-17"
        Statement = [{
          Sid      = "DescribeThisCluster"
          Effect   = "Allow"
          Action   = "eks:DescribeCluster"
          Resource = "arn:aws:eks:ap-northeast-2:123456789012:cluster/urlshortener"
        }]
      }
    ])
    error_message = "조치·검증 역할의 IAM 권한은 이 클러스터 하나의 eks:DescribeCluster뿐이어야 한다"
  }
  assert {
    condition = alltrue([for k, r in aws_iam_role.eks_ops :
      length(aws_iam_role_policy_attachments_exclusive.eks_ops[k].policy_arns) == 0 &&
      aws_iam_role_policy_attachments_exclusive.eks_ops[k].role_name == r.name
    ])
    error_message = "세 역할의 관리 정책은 0개(exclusive 빈 목록)"
  }
}

# IP 차단 제외 대조 역할(7단계 T3): 읽기 둘뿐이고 클러스터에는 들어가지 못한다.
run "ip_block_read_role" {
  command = apply

  assert {
    condition = jsondecode(aws_iam_role.ops_block_read.assume_role_policy).Statement == [
      for s in jsondecode(aws_iam_role.eks_ops["ops-exec-eks-act"].assume_role_policy).Statement : merge(s, { Condition = { StringEquals = merge(s.Condition.StringEquals, {
        "token.actions.githubusercontent.com:job_workflow_ref" = "url-shortener-platform/ops-exec/.github/workflows/ops-run-prod-block.yml@refs/heads/main"
      }) } })
    ]
    error_message = "신뢰는 조치 역할과 같고 파일만 ops-run-prod-block.yml@main이어야 한다"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.ops_block_read.policy).Statement == [
      { Sid = "ReadRegisteredUserIps", Effect = "Allow", Action = "ssm:GetParametersByPath", Resource = ["arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/ip", "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/ip/*"], Condition = { StringEquals = { "ssm:Recursive" = "false" } } },
      { Sid = "DecryptOnlyThoseThroughSsm", Effect = "Allow", Action = "kms:Decrypt", Resource = "arn:aws:kms:ap-northeast-2:123456789012:key/*", Condition = { StringEquals = { "kms:ViaService" = "ssm.ap-northeast-2.amazonaws.com" }, StringLike = { "kms:EncryptionContext:PARAMETER_ARN" = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/ip/*" } } },
      { Sid = "ListNatGateways", Effect = "Allow", Action = "ec2:DescribeNatGateways", Resource = "*", Condition = { StringEquals = { "aws:RequestedRegion" = "ap-northeast-2" } } },
    ]
    error_message = "제외 대조 역할의 권한은 등록 IP 읽기(복호화 포함)와 NAT 목록뿐이어야 한다"
  }
  assert {
    condition = [for s in jsondecode(aws_iam_policy.ops_block_read_boundary.policy).Statement : s if s.Effect == "Deny"] == [
      { Sid = "DenyEveryOtherAction", Effect = "Deny", NotAction = ["ec2:DescribeNatGateways", "kms:Decrypt", "ssm:GetParametersByPath"], Resource = "*" },
    ] && aws_iam_role.ops_block_read.permissions_boundary == aws_iam_policy.ops_block_read_boundary.arn
    error_message = "권한 경계가 세 동작 밖을 모두 거부해야 한다"
  }
  assert {
    condition     = aws_iam_role_policies_exclusive.ops_block_read.policy_names == toset(["read-excluded-ips"]) && length(aws_iam_role_policy_attachments_exclusive.ops_block_read.policy_arns) == 0
    error_message = "인라인 정책 하나, 관리 정책 0개로 고정돼야 한다"
  }
  assert {
    condition     = alltrue([for e in values(aws_eks_access_entry.eks_ops) : e.principal_arn != aws_iam_role.ops_block_read.arn])
    error_message = "이 역할에는 클러스터 접근 항목이 없어야 한다"
  }
}

run "access_entries_groups_only" {
  command = apply

  assert {
    condition     = sort(keys(aws_eks_access_entry.eks_ops)) == tolist(["ops-exec-eks-act", "ops-exec-eks-verify", "ops-hermes-eks-read"])
    error_message = "접근 항목은 역할마다 하나, 정확히 3개"
  }
  assert {
    condition = alltrue([for k, e in aws_eks_access_entry.eks_ops :
      e.type == "STANDARD" && e.cluster_name == "urlshortener" && e.principal_arn == aws_iam_role.eks_ops[k].arn
    ])
    error_message = "접근 항목은 STANDARD, 이 클러스터, 같은 키의 역할이어야 한다"
  }
  assert {
    condition = alltrue([for k, want in {
      "ops-hermes-eks-read" = ["ops-agent-read"]
      "ops-exec-eks-verify" = ["ops-agent-read"]
      "ops-exec-eks-act"    = ["ops-exec-act"]
    } : sort(tolist(aws_eks_access_entry.eks_ops[k].kubernetes_groups)) == tolist(want)])
    error_message = "kubernetes_groups는 읽기 둘 = ops-agent-read, 조치 = ops-exec-act 하나씩"
  }
  assert {
    condition     = alltrue([for e in values(aws_eks_access_entry.eks_ops) : alltrue([for g in e.kubernetes_groups : !startswith(g, "system:")])])
    error_message = "system: 그룹을 쓰면 안 된다"
  }
  assert {
    condition     = output.ops_eks_role_arns == { for k, r in aws_iam_role.eks_ops : k => r.arn }
    error_message = "출력은 세 역할의 이름 → ARN"
  }
}

# 새 계정 전용 작업자를 켜면 Hermes 읽기 역할을 맡는 사람은 그 작업자다(관리자 기본 주체가 아니라).
run "human_principal_follows_project_operator" {
  command = apply

  variables {
    enable_project_operator = true
  }

  override_resource {
    target = aws_iam_user.project_operator[0]
    values = {
      arn = "arn:aws:iam::123456789012:user/urlshortener-operator"
    }
  }

  assert {
    condition     = jsondecode(aws_iam_role.eks_ops["ops-hermes-eks-read"].assume_role_policy).Statement[0].Principal.AWS == "arn:aws:iam::123456789012:user/urlshortener-operator"
    error_message = "전용 작업자를 켜면 Hermes 읽기 역할 신뢰 주체는 그 사용자여야 한다"
  }
}

# T4: 관리형 캐시는 기본 꺼짐이다. cache_enabled를 위 variables에 적지 않아 기본값 자체를 본다.
run "cache_is_off_by_default" {
  command = plan

  assert {
    condition     = length(module.cache) == 0 && output.cache_primary_endpoint == null && output.cache_connect_resource_arns == null
    error_message = "cache_enabled 기본값에서는 캐시 자원이 하나도 없어야 한다"
  }
}

run "cache_turns_on_with_one_switch" {
  command = apply

  variables {
    cache_enabled = true
  }

  assert {
    condition     = length(module.cache) == 1 && length(output.cache_connect_resource_arns) == 2
    error_message = "cache_enabled를 켜면 캐시 하나와 접속 권한용 ARN 두 개가 나와야 한다"
  }
}
