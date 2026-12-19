# ---------- 접속 정보(ops-agent 6단계-2c-3 A안, 6-2e-2) ----------
# 요청자에게 줄 접속 안내(ssh -N -L 5432:<DB 주소>:5432 op-xxxxxxxx@<bastion>, psql host=<DB 주소> hostaddr=127.0.0.1
# sslmode=verify-full dbname=<이름>)에 쓰는 이름을 bastion과 함께 만들고 지운다.
# - bastion: EC2 공개 DNS 이름(켤 때마다 바뀜). IP가 아니라 이름이어야 한다: ops-agent·ops-exec가 IPv4 모양을 모두 가린다.
# - instance_id: 이 bastion의 인스턴스 id. 호스트 키 파라미터(아래)의 instance_id와 같아야 그 키를 안내에 싣는다(6-2e-3).
# - db.replica: sshd PermitOpen·키 줄 permitopen=에 넣은 읽기 복제본 주소와 글자까지 같은 값. TLS verify-full 이름이기도 하다.
#   기본(primary)은 싣지 않는다: 터널로 닿지 않는다(6-2e-2). ops-exec·Hermes는 db.replica를 먼저 쓴다(6-2c-3 코드 그대로).
# - dbname: 접속할 데이터베이스 이름.
# 비밀이 아니므로 String이다(KMS 없음). ops-exec access 역할만 이 파라미터와 호스트 키 파라미터를 읽는다(ops_exec.tf).
# ops-exec는 이 파라미터가 없으면(bastion 꺼짐) IP를 등록하기 전에 거절한다: 승인자가 쓸 수 없는 접근을 승인하지 않게.
# bastion을 끄면 함께 지워져 낡은 주소가 남지 않는다. 손으로 넣는 설정이 없다.
locals {
  endpoint_param_name = "/ops/access/endpoint"
  hostkey_param_name  = "/ops/access/hostkey" # access_rules.HOSTKEY_PARAM
}

resource "aws_ssm_parameter" "endpoint" {
  count       = var.bastion_enabled ? 1 : 0
  name        = local.endpoint_param_name
  description = "ops access connection info for the requester guide: bastion public DNS name and RDS hosts (not secret)"
  type        = "String"
  tier        = "Standard"
  value = jsonencode({
    bastion     = aws_instance.bastion[0].public_dns
    instance_id = aws_instance.bastion[0].id
    db          = { replica = var.db_hosts.replica }
    dbname      = var.db_name
  })
}

# 호스트 키(결정 3A): bastion이 부팅 때 {"hostkey": "ssh-ed25519 …", "instance_id": "i-…"}로 덮어쓴다(ops/access/bastion_timer.py --publish-hostkey).
# terraform은 빈 자리만 만들고 값은 보지 않는다(ignore_changes). bastion을 끄면 지워진다. bastion을 바꿔 만들면(user_data 변경)
# 새 인스턴스가 덮어쓸 때까지 옛 instance_id가 남는데, 접속 정보의 instance_id와 달라 ops-exec가 거른다.
resource "aws_ssm_parameter" "hostkey" {
  count       = var.bastion_enabled ? 1 : 0
  name        = local.hostkey_param_name
  description = "ops access bastion SSH host key (ed25519 public) and its instance id, written by the bastion at boot (not secret)"
  type        = "String"
  tier        = "Standard"
  value       = jsonencode({ hostkey = "", instance_id = "" })

  lifecycle {
    ignore_changes = [value]
  }
}
