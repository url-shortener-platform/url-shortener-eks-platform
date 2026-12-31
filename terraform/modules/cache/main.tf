# 관리형 캐시(ElastiCache for Valkey, ops-agent T4). root의 cache_enabled가 꺼져 있으면 이 모듈은 자원을 만들지 않는다.
# Valkey는 Redis 프로토콜과 호환되고 같은 노드에서 Redis OSS보다 요금이 20% 낮다.

resource "aws_security_group" "cache" {
  name        = "${var.name_prefix}-cache-sg"
  description = "ElastiCache - Allow access from EKS nodes only"
  vpc_id      = var.vpc_id

  # 캐시가 먼저 거는 연결은 없으므로 아웃바운드 규칙을 두지 않는다.
  ingress {
    description     = "Valkey from EKS nodes"
    from_port       = 6379
    to_port         = 6379
    protocol        = "tcp"
    security_groups = [var.client_security_group_id]
  }

  tags = { Name = "${var.name_prefix}-cache-sg" }
}

resource "aws_elasticache_subnet_group" "cache" {
  name        = "${var.name_prefix}-cache"
  description = "Private subnets for ${var.name_prefix} cache"
  subnet_ids  = var.subnet_ids
}

# 로그인은 IAM 토큰으로만 한다. 비밀번호 방식은 provider에 쓰기 전용 속성이 없어 비밀번호가 state에 남는다.
# IAM 로그인은 user_id와 user_name이 같아야 한다.
# 명령은 앱(app/api/routes/item.py, app/core/cache_consistency.py)이 쓰는 다섯 개와 접속용만, 키는 item:*·items:*만 연다.
# @connection에는 CLIENT KILL 같은 위험한 명령도 있어 -@dangerous로 다시 뺀다.
resource "aws_elasticache_user" "app" {
  user_id       = "${var.name_prefix}-app"
  user_name     = "${var.name_prefix}-app"
  engine        = "valkey"
  access_string = "on ~item:* ~items:* -@all +@connection -@dangerous +get +setex +exists +incr +del"

  authentication_mode {
    type = "iam"
  }
}

resource "aws_elasticache_user_group" "cache" {
  user_group_id = "${var.name_prefix}-cache"
  engine        = "valkey"
  user_ids      = [aws_elasticache_user.app.user_id]
}

resource "aws_elasticache_replication_group" "cache" {
  replication_group_id = "${var.name_prefix}-cache"
  description          = "Application cache for ${var.name_prefix}"

  engine         = "valkey"
  engine_version = "8.0"
  node_type      = var.node_type
  port           = 6379

  # 기본 1대 + 복제본 1대를 다른 가용 영역에 두고, 기본이 죽으면 복제본이 자동으로 이어받는다.
  num_cache_clusters         = 2
  automatic_failover_enabled = true
  multi_az_enabled           = true

  subnet_group_name  = aws_elasticache_subnet_group.cache.name
  security_group_ids = [aws_security_group.cache.id]

  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  transit_encryption_mode    = "required"
  user_group_ids             = [aws_elasticache_user_group.cache.user_group_id]

  # 원본은 RDS에 있고 캐시는 다시 채워진다. 스냅샷을 남기지 않아 철거 뒤 잔존도 없다.
  snapshot_retention_limit = 0

  auto_minor_version_upgrade = true
  maintenance_window         = "sun:18:00-sun:19:00" # UTC. 한국 시간 월요일 03:00~04:00
}
