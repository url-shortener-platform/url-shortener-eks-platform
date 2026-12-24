# 접근 부여·회수(ops-agent 6단계-2b). 자원은 modules/access에 있고 시험도 그 모듈에서 한다(가짜 provider).
# bastion은 기본 꺼짐이다. 켜고 끄기: 사용자 터미널에서 -var access_bastion_enabled=true|false로 apply(결정 1).
# GitHub OIDC 공급자는 terraform/github-oidc가 소유한다. 여기서는 ARN만 만들어 쓴다.
locals {
  # github_actions.tf의 sub와 같은 저장소(사용자 지정 sub 형식: owner@id/repo@id). 공개 저장소의 공개 ID다.
  github_owner     = "url-shortener-platform"
  github_repo      = "url-shortener-eks-platform"
  github_repo_id   = "1478972208"
  github_repo_path = "${local.github_owner}@364376356/${local.github_repo}@${local.github_repo_id}"

  # 비공개 ops-exec(6-2c). 저장소 sub 형식은 고정 형식(owner@id/repo@id)이다(GET .../actions/oidc/customization/sub, 12-18 확인).
  ops_exec_repo_id   = "1482064642"
  ops_exec_repo_path = "${local.github_owner}@364376356/ops-exec@${local.ops_exec_repo_id}"
}

module "access" {
  source = "./modules/access"

  name_prefix           = var.project_name
  aws_region            = var.aws_region
  account_id            = var.expected_account_id
  vpc_id                = module.vpc.vpc_id
  bastion_subnet_id     = module.vpc.public_subnets[0]
  rds_security_group_id = aws_security_group.rds.id
  bastion_enabled       = var.access_bastion_enabled

  # DB 전용 함수(6-2e): RDS와 같은 사설 서브넷, 관리 계정 IAM 로그인(기본·복제본), 로그 그룹 /ops/access/db(상시 root)
  # bastion(6-2e-2): 요청자 터널(sshd PermitOpen)·토큰 서명은 db_hosts.replica, rds-db:connect는 db_resource_ids.replica의 op_만
  db_subnet_ids = module.vpc.private_subnets
  db_hosts = {
    primary = module.rds.db_instance_address
    replica = module.rds_replica.db_instance_address
  }
  db_resource_ids = {
    primary = module.rds.db_instance_resource_id
    replica = module.rds_replica.db_instance_resource_id
  }
  db_name = module.rds.db_instance_name

  oidc_provider_arn = "arn:aws:iam::${var.expected_account_id}:oidc-provider/token.actions.githubusercontent.com"
  github_repository = "${local.github_owner}/${local.github_repo}"
  github_repo_path  = local.github_repo_path
  github_repo_id    = local.github_repo_id

  # 로그 그룹(/ops/access/grant, /ops/access/db)은 terraform/github-oidc가 만든다. 그 root를 먼저 apply해야 이 plan이 된다.
  ops_exec_repository = "${local.github_owner}/ops-exec"
  ops_exec_repo_path  = local.ops_exec_repo_path
  ops_exec_repo_id    = local.ops_exec_repo_id
}
