# 역할 ARN은 비밀이 아니다. 플랫폼 저장소 변수(DNS_PLAN_ROLE_ARN·DNS_APPLY_ROLE_ARN)에 넣는다(README 5).
output "oidc_provider_arn" {
  value = aws_iam_openid_connect_provider.github.arn
}

output "plan_role_arn" {
  value = aws_iam_role.plan.arn
}

output "dns_role_arn" {
  value = aws_iam_role.dns.arn
}

output "trusted_job_workflow_ref" {
  description = "두 역할이 믿는 job_workflow_ref 값. oidc-claims 시험 결과와 같아야 한다"
  value       = local.job_workflow_ref
}

output "sub_zone_id" {
  value = data.aws_route53_zone.sub.zone_id
}
