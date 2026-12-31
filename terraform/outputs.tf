# 생성된 리소스 값을 출력하는 파일 - main.tf에서 값을 가져옴

# output "vpc_id" {
#   description = "생성된 VPC ID"
#   value = aws_vpc.main.id
# }
#
# output "eks_cluster_name" {
#   description = "EKS 클러스터 이름"
#   value = aws_eks_cluster.main.name
# }
#
# output "instance_type" {
#   value = aws_eks_node_group.main.instance_types
# }
#
# output "eks_cluster_endpoint" {
#   description = "EKS API Server 엔드포인트"
#   value = aws_eks_cluster.main.endpoint
# }
#
# output "eks_cluster_version" {
#   description = "EKS Kuberenetes 버전"
#   value = aws_eks_cluster.main.version
# }
#
# output "update_kubeconfig_command" {
#   description = "kubeconfig 업데이트 명령어"
#   value = "aws eks update-kubeconfig --region ${var.aws_region} --name ${aws_eks_cluster.main.name}"
# }
#
# output "ecr_repository_url" {
#   description = "ECR Repository URL (docker push에 사용 목적)"
#   value = aws_ecr_repository.app.repository_url
# }

# --- 모듈 사용 ver.-------------------------
output "vpc_id" {
  description = "생성된 VPC ID"
  value       = module.vpc.vpc_id
}

output "eks_cluster_name" {
  description = "EKS 클러스터 이름"
  value       = module.eks.cluster_name
}

output "instance_type" {
  description = "EKS Worker Node 인스턴스 타입"
  value       = var.node_instance_type
}

output "eks_cluster_endpoint" {
  description = "EKS API Server 엔드포인트"
  value       = module.eks.cluster_endpoint
}

output "eks_cluster_version" {
  description = "EKS Kubernetes 버전"
  value       = module.eks.cluster_version
}

output "update_kubeconfig_command" {
  description = "kubeconfig 업데이트 명령어"
  value       = "aws eks update-kubeconfig --region ${var.aws_region} --name ${module.eks.cluster_name}"
}

## --- github action 관련 output 추가 ------------------------
output "alb_controller_role_arn" {
  description = "ALB Controller IRSA Role ARN"
  value       = module.alb_controller_irsa.arn
}

output "github_actions_role_arn" {
  description = "GitHub Actions OIDC Role ARN"
  value       = module.github_actions_role.arn
}

output "karpenter_controller_role_arn" {
  description = "Karpenter Controller Pod Identity Role ARN"
  value       = module.karpenter.iam_role_arn
}

output "karpenter_node_role_arn" {
  description = "Karpenter Node IAM Role ARN"
  value       = module.karpenter.node_iam_role_arn
}

output "karpenter_queue_name" {
  description = "Karpenter Interruption SQS Queue 이름"
  value       = module.karpenter.queue_name
}

output "ecr_repository_url" {
  description = "ECR Repository URL (docker push에 사용 목적)"
  value       = module.ecr.repository_url
}

# --- RDS 관련 output 추가 ------------------------
output "rds_primary_endpoint" {
  description = "RDS Primary 엔드포인트 (host:port)"
  value       = module.rds.db_instance_endpoint
}

output "rds_replica_endpoint" {
  description = "RDS Read Replica 엔드포인트 (host:port)"
  value       = module.rds_replica.db_instance_endpoint
}
# --- 접근 부여(ops-agent 6단계-2b) ------------------------
output "access_grant_function_name" {
  description = "부여 함수 이름(access-apply.yml, 6-2c)"
  value       = module.access.grant_function_name
}

output "access_apply_role_arn" {
  description = "access-apply 환경 job의 역할(플랫폼 저장소 변수 ACCESS_APPLY_ROLE_ARN, 6-2c)"
  value       = module.access.apply_role_arn
}

output "access_bastion_public_ip" {
  description = "접근 bastion 공인 IP(꺼져 있으면 null). 보고·문서에는 가려 쓴다"
  value       = module.access.bastion_public_ip
}

output "access_revoke_alarm_name" {
  description = "회수 실패 알람 이름"
  value       = module.access.revoke_alarm_name
}

output "access_ops_exec_role_arns" {
  description = "ops-exec 역할(access: ops-access.yml, sweep: ops-sweep.yml). ops-exec 저장소 변수에 넣는다(6-2c)"
  value       = module.access.ops_exec_role_arns
}

# 6단계-3d: EKS 접근 역할 3개(이름 고정). ops-hermes-eks-read는 사용자가 세션 0에서
# ~/.local/share/ops-agent/aws/hermes-eks-role.arn에 둔다(ops-power.py up). 나머지 둘은 ops-exec 저장소 비밀 EKS_ACT_ROLE_ARN·EKS_VERIFY_ROLE_ARN(6-3g).
output "ops_eks_role_arns" {
  description = "EKS 접근 역할 ARN(이름 → ARN). 클러스터 권한은 접근 항목의 kubernetes_groups → RBAC만, IAM 권한은 조치·검증 역할의 이 클러스터 DescribeCluster 하나뿐"
  value       = { for name, role in aws_iam_role.eks_ops : name => role.arn }
}

output "cache_primary_endpoint" {
  description = "관리형 캐시 접속 주소(꺼져 있으면 null)"
  value       = one(module.cache[*].primary_endpoint)
}

output "cache_connect_resource_arns" {
  description = "앱 역할에 elasticache:Connect를 줄 ARN(꺼져 있으면 null)"
  value       = one(module.cache[*].connect_resource_arns)
}
