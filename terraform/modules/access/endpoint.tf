# ---------- 접속 정보(ops-agent 6단계-2c-3, A안) ----------
# 요청자에게 줄 접속 안내(ssh -N -L 5432:<DB 주소>:5432 op-xxxxxxxx@<bastion>)의 두 이름을 bastion과 함께 만들고 지운다.
# - bastion: EC2 공개 DNS 이름(켤 때마다 바뀜). IP가 아니라 이름이어야 한다: ops-agent·ops-exec가 IPv4 모양을 모두 가린다.
# - db: sshd PermitOpen에 넣은 RDS 주소와 글자까지 같은 값(primary = rds_hosts[0], replica = rds_hosts[1]).
# 비밀이 아니므로 String이다(KMS 없음). ops-exec access 역할만 이 파라미터 하나를 읽는다(ops_exec.tf ReadEndpoint).
# ops-exec는 이 파라미터가 없으면(bastion 꺼짐) IP를 등록하기 전에 거절한다: 승인자가 쓸 수 없는 접근을 승인하지 않게.
# bastion을 끄면 함께 지워져 낡은 주소가 남지 않는다. 손으로 넣는 설정이 없다.
locals {
  endpoint_param_name = "/ops/access/endpoint"
  endpoint_db_keys    = ["primary", "replica"]
}

resource "aws_ssm_parameter" "endpoint" {
  count       = var.bastion_enabled ? 1 : 0
  name        = local.endpoint_param_name
  description = "ops access connection info for the requester guide: bastion public DNS name and RDS hosts (not secret)"
  type        = "String"
  tier        = "Standard"
  value = jsonencode({
    bastion = aws_instance.bastion[0].public_dns
    db      = { for i, k in local.endpoint_db_keys : k => var.rds_hosts[i] if i < length(var.rds_hosts) }
  })
}
