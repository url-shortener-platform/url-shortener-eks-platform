output "primary_endpoint" {
  description = "쓰기·읽기 접속 주소(TLS 필수, 6379)"
  value       = aws_elasticache_replication_group.cache.primary_endpoint_address
}

output "connect_resource_arns" {
  description = "앱 역할에 elasticache:Connect를 줄 때 쓰는 ARN(캐시, 계정). 둘 다 필요하다"
  value       = [aws_elasticache_replication_group.cache.arn, aws_elasticache_user.app.arn]
}
