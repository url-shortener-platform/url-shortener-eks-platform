output "zone_id" {
  description = "하위 존 ID(gha-dns 역할의 권한 범위에 쓴다)"
  value       = aws_route53_zone.sub.zone_id
}

output "name_servers" {
  description = "하위 존 네임서버(상위 존 위임 줄과 같아야 한다)"
  value       = aws_route53_zone.sub.name_servers
}
