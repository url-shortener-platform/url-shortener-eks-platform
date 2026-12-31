# 관리형 캐시(ops-agent T4). 자원은 modules/cache에 있고 기본 꺼짐이다. 꺼져 있으면 자원도 비용도 없다.
# 켜도 앱은 아직 이 캐시를 쓰지 않는다. 앱의 IAM 토큰 로그인, 파드 역할의 elasticache:Connect, NetworkPolicy의 6379 egress가 먼저 필요하다.
module "cache" {
  count  = var.cache_enabled ? 1 : 0
  source = "./modules/cache"

  name_prefix              = var.project_name
  vpc_id                   = module.vpc.vpc_id
  subnet_ids               = module.vpc.private_subnets
  client_security_group_id = module.eks.node_security_group_id
}
