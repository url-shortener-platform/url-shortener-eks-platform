# 캐시 모듈 시험: AWS 없이 가짜 provider로 자원 모양을 본다.
# 돌리기: terraform -chdir=terraform/modules/cache init -backend=false && terraform -chdir=terraform/modules/cache test
mock_provider "aws" {
  mock_resource "aws_security_group" {
    defaults = { id = "sg-0cache" }
  }
}

variables {
  name_prefix              = "urlshortener"
  vpc_id                   = "vpc-0test"
  subnet_ids               = ["subnet-0priv0", "subnet-0priv1"]
  client_security_group_id = "sg-0node"
}

run "network_is_closed" {
  command = apply

  assert {
    condition = [for r in aws_security_group.cache.ingress : [r.from_port, r.to_port, r.protocol, tolist(r.security_groups), length(r.cidr_blocks == null ? [] : r.cidr_blocks)]] == [
      [6379, 6379, "tcp", tolist(["sg-0node"]), 0]
    ]
    error_message = "들어오는 규칙은 EKS 노드 SG의 6379 하나여야 하고 CIDR는 없어야 한다"
  }

  assert {
    condition     = tolist(aws_elasticache_replication_group.cache.security_group_ids) == tolist(["sg-0cache"])
    error_message = "캐시에는 이 모듈의 보안 그룹만 붙어야 한다"
  }

  assert {
    condition     = aws_elasticache_subnet_group.cache.subnet_ids == toset(["subnet-0priv0", "subnet-0priv1"])
    error_message = "캐시는 받은 사설 서브넷에만 있어야 한다"
  }
}

run "encrypted_and_iam_only" {
  command = apply

  assert {
    condition = (
      tobool(aws_elasticache_replication_group.cache.at_rest_encryption_enabled) &&
      aws_elasticache_replication_group.cache.transit_encryption_enabled &&
      aws_elasticache_replication_group.cache.transit_encryption_mode == "required"
    )
    error_message = "저장·전송 암호화가 모두 켜져 있고 평문 접속을 받지 않아야 한다"
  }

  assert {
    condition = (
      aws_elasticache_user.app.authentication_mode[0].type == "iam" &&
      aws_elasticache_user.app.user_id == aws_elasticache_user.app.user_name &&
      aws_elasticache_replication_group.cache.auth_token == null &&
      aws_elasticache_replication_group.cache.user_group_ids == toset(["urlshortener-cache"])
    )
    error_message = "로그인은 IAM 사용자 그룹으로만 하고 비밀번호가 state에 남지 않아야 한다"
  }

  assert {
    condition     = aws_elasticache_user.app.access_string == "on ~item:* ~items:* -@all +@connection -@dangerous +get +setex +exists +incr +del"
    error_message = "앱 계정은 앱이 쓰는 키와 명령만 가져야 한다"
  }
}

run "survives_one_zone_and_leaves_nothing" {
  command = apply

  assert {
    condition = (
      aws_elasticache_replication_group.cache.num_cache_clusters == 2 &&
      aws_elasticache_replication_group.cache.automatic_failover_enabled &&
      aws_elasticache_replication_group.cache.multi_az_enabled
    )
    error_message = "노드 2대가 다른 가용 영역에 있고 자동으로 이어받아야 한다"
  }

  assert {
    condition = (
      aws_elasticache_replication_group.cache.snapshot_retention_limit == 0 &&
      aws_elasticache_replication_group.cache.final_snapshot_identifier == null
    )
    error_message = "철거 뒤 스냅샷이 남지 않아야 한다"
  }

  assert {
    condition     = aws_elasticache_replication_group.cache.node_type == "cache.t4g.micro"
    error_message = "기본 노드는 cache.t4g.micro여야 한다"
  }
}

run "rejects_expensive_node" {
  command = plan

  variables {
    node_type = "cache.r7g.large"
  }

  expect_failures = [var.node_type]
}

run "rejects_single_subnet" {
  command = plan

  variables {
    subnet_ids = ["subnet-0priv0"]
  }

  expect_failures = [var.subnet_ids]
}
