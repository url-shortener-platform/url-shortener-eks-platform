output "bastion_security_group_id" {
  description = "bastion SG. 핵심 root의 RDS SG가 이 SG에서 오는 5432를 받는다"
  value       = aws_security_group.bastion.id
}

output "grant_function_name" {
  description = "부여 함수 이름(access-apply.yml이 부른다, 6-2c)"
  value       = aws_lambda_function.grant.function_name
}

output "apply_role_arn" {
  description = "access-apply 환경 job이 맡을 역할. 비밀이 아니다(플랫폼 저장소 변수 ACCESS_APPLY_ROLE_ARN, 6-2c)"
  value       = aws_iam_role.apply.arn
}

output "schedule_group_name" {
  description = "회수 1회 예약 그룹"
  value       = aws_scheduler_schedule_group.access.name
}

output "revoke_dlq_url" {
  description = "회수 실패 큐(ops-sweep이 읽는다, 6-2c)"
  value       = aws_sqs_queue.revoke_dlq.url
}

output "revoke_alarm_name" {
  description = "회수 실패 알람"
  value       = aws_cloudwatch_metric_alarm.revoke_failed.alarm_name
}

output "bastion_instance_id" {
  description = "bastion 인스턴스 ID(꺼져 있으면 null)"
  value       = try(aws_instance.bastion[0].id, null)
}

output "bastion_public_ip" {
  description = "bastion 공인 IP(꺼져 있으면 null). 보고·문서에는 가려 쓴다"
  value       = try(aws_instance.bastion[0].public_ip, null)
}

output "bastion_user_data" {
  description = "bastion cloud-init 원문(gzip 전). 시험·검토용이며 비밀값은 없다(SG id, 리전, RDS 주소, 타이머 코드)"
  value       = local.bastion_user_data
}

output "ops_exec_role_arns" {
  description = "ops-exec 역할 두 개(access: ops-access.yml, sweep: ops-sweep.yml). 비밀이 아니다(ops-exec 저장소 변수, 6-2c)"
  value       = { for k, r in aws_iam_role.ops_exec : k => r.arn }
}

output "hostkey_parameter_name" {
  description = "bastion이 부팅 때 공개 호스트 키·인스턴스 id를 쓰는 SSM 파라미터(bastion이 켜져 있을 때만, 6-2e-2)"
  value       = try(aws_ssm_parameter.hostkey[0].name, null)
}

output "endpoint_parameter_name" {
  description = "접속 정보 SSM 파라미터(bastion 공개 DNS 이름·DB 주소, 비밀 아님). bastion을 켤 때만 있다(6-2c-3)"
  value       = try(aws_ssm_parameter.endpoint[0].name, null)
}

output "db_function_security_group_id" {
  description = "DB 전용 함수 SG. 핵심 root rds.tf의 RDS SG 입구 고정 규칙이 참조한다(6-2e)"
  value       = aws_security_group.db_fn.id
}

output "db_function_names" {
  description = "DB 전용 함수 이름(create·revoke·sweep). ops-exec ops-sweep이 sweep·revoke를 부른다(6-2e-3)"
  value       = local.db_function_names
}

output "db_dlq_url" {
  description = "DB 회수 실패 큐. ops-sweep이 비운다(6-2e-3)"
  value       = aws_sqs_queue.db_dlq.url
}
