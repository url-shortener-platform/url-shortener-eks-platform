output "dns_records" {
  description = "검증을 통과한 레코드(ttl 기본값 300 채움)"
  value       = var.dns_records
}

output "alias_keys" {
  description = "A 레코드가 쓰는 NLB 별칭 목록(apply 때 SSM에서 실제 대상을 읽는다)"
  value       = sort(distinct([for r in values(var.dns_records) : r.value if r.type == "A"]))
}
