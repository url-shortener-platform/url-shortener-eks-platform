# 접근 모듈 시험: AWS 없이 가짜 aws provider로 apply해서 자원 모양과 정책 문서를 본다(6-2b).
# archive provider는 진짜로 돈다(부여 함수 코드 두 파일이 zip에 들어가는지까지 확인된다).
mock_provider "aws" {
  mock_resource "aws_security_group" {
    defaults = {
      id = "sg-0bastion0000000000"
    }
  }
  mock_resource "aws_scheduler_schedule_group" {
    defaults = {
      arn = "arn:aws:scheduler:ap-northeast-2:123456789012:schedule-group/ops-access"
    }
  }
  mock_resource "aws_sqs_queue" {
    defaults = {
      arn = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-revoke-dlq"
      url = "https://sqs.ap-northeast-2.amazonaws.com/123456789012/urlshortener-access-revoke-dlq"
    }
  }
  mock_resource "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::123456789012:role/mock-role"
    }
  }
  mock_resource "aws_lambda_function" {
    defaults = {
      arn = "arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-grant"
    }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = {
      arn = "arn:aws:logs:ap-northeast-2:123456789012:log-group:/aws/lambda/urlshortener-access-grant"
    }
  }
  mock_data "aws_ssm_parameter" {
    defaults = {
      insecure_value = "ami-0123456789abcdef0"
    }
  }
}

variables {
  name_prefix           = "urlshortener"
  aws_region            = "ap-northeast-2"
  account_id            = "123456789012"
  vpc_id                = "vpc-0test"
  bastion_subnet_id     = "subnet-0public"
  rds_security_group_id = "sg-0rds000000000000"
  rds_hosts             = ["primary.test.ap-northeast-2.rds.amazonaws.com", "replica.test.ap-northeast-2.rds.amazonaws.com"]
  oidc_provider_arn     = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"
  github_repository     = "example-org/example-repo"
  github_repo_path      = "example-org@111/example-repo@222"
  github_repo_id        = "222"
}

run "bastion_is_off_by_default_and_function_is_wired" {
  assert {
    condition     = length(aws_instance.bastion) == 0 && output.bastion_public_ip == null
    error_message = "bastion은 기본 꺼짐이어야 합니다."
  }
  assert {
    condition = (
      aws_lambda_function.grant.timeout == 120 &&
      aws_lambda_function.grant.handler == "grant.handler" &&
      aws_lambda_function.grant.runtime == "python3.13"
    )
    error_message = "부여 함수는 grant.handler, python3.13, 시간 제한 120초여야 합니다(grant.py 남은 시간 하한과 맞춤)."
  }
  assert {
    condition = aws_lambda_function.grant.environment[0].variables == tomap({
      ACCESS_SG_ID             = "sg-0bastion0000000000"
      ACCESS_SCHEDULE_GROUP    = "ops-access"
      ACCESS_SCHEDULE_ROLE_ARN = "arn:aws:iam::123456789012:role/mock-role"
      ACCESS_SCHEDULE_DLQ_ARN  = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-revoke-dlq"
    })
    error_message = "부여 함수 환경 변수 네 개가 bastion SG·예약 그룹·예약 역할·실패 큐를 가리켜야 합니다."
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.revoke_failed.dimensions["QueueName"] == "urlshortener-access-revoke-dlq" && aws_cloudwatch_metric_alarm.revoke_failed.threshold == 0
    error_message = "회수 실패 알람은 실패 큐에 메시지가 하나라도 있으면 울려야 합니다."
  }
}

run "bastion_sg_has_only_fixed_egress" {
  assert {
    condition = (
      aws_vpc_security_group_egress_rule.bastion_rds.referenced_security_group_id == "sg-0rds000000000000" &&
      aws_vpc_security_group_egress_rule.bastion_rds.from_port == 5432 &&
      aws_vpc_security_group_egress_rule.bastion_https.from_port == 443
    )
    error_message = "bastion SG 출구는 RDS SG 5432와 HTTPS 443뿐이어야 합니다."
  }
}

run "grant_policy_limits_rules_to_bastion_sg" {
  assert {
    # 규칙 추가 허용은 bastion SG ARN과 태그 조건이 붙은 security-group-rule 자원뿐이다.
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.grant.policy).Statement :
      alltrue([
        for r in flatten([s.Resource]) :
        contains([
          "arn:aws:ec2:ap-northeast-2:123456789012:security-group/sg-0bastion0000000000",
          "arn:aws:ec2:ap-northeast-2:123456789012:security-group-rule/*",
        ], r)
      ])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "ec2:AuthorizeSecurityGroupIngress")
    ])
    error_message = "부여 함수의 규칙 추가 허용은 bastion SG와 그 규칙 자원에만 걸려야 합니다(다른 SG 거부)."
  }
  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.grant.policy).Statement :
      try(s.Condition.StringEquals["aws:RequestTag/ops:managed"], "") == "access" &&
      try(s.Condition["ForAllValues:StringEquals"]["aws:TagKeys"], []) == ["ops:created", "ops:expires", "ops:managed", "ops:rid", "ops:run"] &&
      try(s.Condition.Null["aws:TagKeys"], "") == "false"
      if s.Effect == "Allow" && contains(flatten([s.Resource]), "arn:aws:ec2:ap-northeast-2:123456789012:security-group-rule/*")
    ])
    error_message = "새 규칙 자원 허용에는 ops:managed=access와 태그 키 다섯 개 조건이 붙어야 합니다."
  }
  assert {
    condition = length([
      for s in jsondecode(aws_iam_role_policy.grant.policy).Statement : s
      if s.Effect == "Allow" && anytrue([for a in flatten([s.Action]) : a == "*" || a == "ec2:*" || a == "ec2:ModifySecurityGroupRules" || a == "scheduler:DeleteSchedule" || a == "ssm:DeleteParameter"])
    ]) == 0
    error_message = "부여 함수에 넓은 권한·규칙 수정·예약 삭제·표지 삭제 허용이 있으면 안 됩니다."
  }
  assert {
    condition = anytrue([
      for s in jsondecode(aws_iam_role_policy.grant.policy).Statement :
      s.Effect == "Allow" && s.Action == "ssm:PutParameter" && s.Resource == "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/used/*" && s.Condition.StringEquals["ssm:Overwrite"] == "false"
    ])
    error_message = "요청 번호 표지는 /ops/access/used/ 아래에 덮어쓰기 없이만 쓸 수 있어야 합니다."
  }
  assert {
    condition = anytrue([
      for s in jsondecode(aws_iam_role_policy.grant.policy).Statement :
      s.Effect == "Allow" && s.Action == "iam:PassRole" && s.Condition.StringEquals["iam:PassedToService"] == "scheduler.amazonaws.com"
    ])
    error_message = "예약 역할 넘기기는 Scheduler에게만이어야 합니다."
  }
}

run "every_role_denies_rule_edits" {
  assert {
    condition = alltrue([
      for p in [aws_iam_role_policy.grant.policy, aws_iam_role_policy.schedule.policy, aws_iam_role_policy.bastion.policy] :
      anytrue([
        for s in jsondecode(p).Statement :
        s.Effect == "Deny" && contains(flatten([s.Action]), "ec2:ModifySecurityGroupRules") && s.Resource == "*"
      ]) &&
      anytrue([
        for s in jsondecode(p).Statement :
        s.Effect == "Deny" && s.Action == "ec2:CreateTags" && s.Condition.StringNotEquals["ec2:CreateAction"] == "AuthorizeSecurityGroupIngress"
      ])
    ])
    error_message = "세 역할 모두 규칙 수정과 생성 때 밖의 태그 붙이기를 거부해야 합니다."
  }
}

run "schedule_and_bastion_roles_only_revoke_own_sg" {
  assert {
    condition = alltrue([
      for p in [aws_iam_role_policy.schedule.policy, aws_iam_role_policy.bastion.policy] :
      alltrue([
        for s in jsondecode(p).Statement :
        contains(["ec2:RevokeSecurityGroupIngress", "ec2:DescribeSecurityGroupRules", "sqs:SendMessage"], s.Action)
        if s.Effect == "Allow"
      ])
    ])
    error_message = "예약·bastion 역할의 허용은 규칙 조회·삭제(와 예약의 실패 큐 보내기)뿐이어야 합니다."
  }
  assert {
    condition = alltrue([
      for p in [aws_iam_role_policy.schedule.policy, aws_iam_role_policy.bastion.policy] :
      alltrue([
        for s in jsondecode(p).Statement :
        s.Resource == "arn:aws:ec2:ap-northeast-2:123456789012:security-group/sg-0bastion0000000000"
        if s.Effect == "Allow" && s.Action == "ec2:RevokeSecurityGroupIngress"
      ])
    ])
    error_message = "규칙 삭제는 bastion SG에만 걸려야 합니다."
  }
  assert {
    condition = (
      jsondecode(aws_iam_role.schedule.assume_role_policy).Statement[0].Condition.ArnEquals["aws:SourceArn"] == "arn:aws:scheduler:ap-northeast-2:123456789012:schedule-group/ops-access" &&
      jsondecode(aws_iam_role.schedule.assume_role_policy).Statement[0].Condition.StringEquals["aws:SourceAccount"] == "123456789012"
    )
    error_message = "예약 역할은 이 계정의 ops-access 그룹 예약만 맡을 수 있어야 합니다(혼동된 대리인 방지)."
  }
}

run "apply_role_needs_approved_environment_on_main" {
  assert {
    condition = jsondecode(aws_iam_role.apply.assume_role_policy).Statement[0].Condition.StringEquals == {
      "token.actions.githubusercontent.com:sub"              = "repo:example-org@111/example-repo@222:environment:access-apply"
      "token.actions.githubusercontent.com:environment"      = "access-apply"
      "token.actions.githubusercontent.com:aud"              = "sts.amazonaws.com"
      "token.actions.githubusercontent.com:repository_id"    = "222"
      "token.actions.githubusercontent.com:ref"              = "refs/heads/main"
      "token.actions.githubusercontent.com:job_workflow_ref" = "example-org/example-repo/.github/workflows/access-apply.yml@refs/heads/main"
    }
    error_message = "호출 역할은 main의 access-apply.yml이 access-apply 환경 승인 뒤에만 맡아야 합니다."
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.apply.policy).Statement == [{
      Sid      = "InvokeGrantFunctionOnly"
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = "arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-grant"
    }]
    error_message = "호출 역할이 할 수 있는 것은 부여 함수 호출 하나여야 합니다."
  }
}

run "bastion_on_is_locked_down" {
  variables {
    bastion_enabled = true
  }
  assert {
    condition = (
      length(aws_instance.bastion) == 1 &&
      aws_instance.bastion[0].metadata_options[0].http_tokens == "required" &&
      aws_instance.bastion[0].metadata_options[0].http_put_response_hop_limit == 1 &&
      aws_instance.bastion[0].associate_public_ip_address &&
      aws_instance.bastion[0].root_block_device[0].encrypted
    )
    # key_name은 설정에 두지 않는다(키 쌍 없음). 계산 속성이라 가짜 provider가 임의 값을 채우므로 여기서는 단언하지 않는다.
    error_message = "bastion은 IMDSv2·홉 1·공인 IP·암호화 디스크여야 합니다."
  }
  assert {
    condition = (
      strcontains(aws_instance.bastion[0].user_data, "PermitOpen primary.test.ap-northeast-2.rds.amazonaws.com:5432 replica.test.ap-northeast-2.rds.amazonaws.com:5432") &&
      strcontains(aws_instance.bastion[0].user_data, "ForceCommand /usr/sbin/nologin") &&
      strcontains(aws_instance.bastion[0].user_data, "AllowGroups ops-access") &&
      strcontains(aws_instance.bastion[0].user_data, "{\"core_sources\":[],\"group_id\":\"sg-0bastion0000000000\",\"region\":\"ap-northeast-2\"}")
    )
    error_message = "sshd는 RDS 5432 터널만 허용하고, 타이머 설정은 bastion SG를 가리켜야 합니다."
  }
  assert {
    # 설정 파일(write_files)이 타이머 켜기(runcmd 마지막)보다 앞에 있어야 한다.
    condition     = length(split("/etc/ops-access/config.json", aws_instance.bastion[0].user_data)[0]) < length(split("enable, --now, ops-access-timer.timer", aws_instance.bastion[0].user_data)[0])
    error_message = "타이머 설정 파일을 타이머보다 먼저 배치해야 합니다."
  }
  assert {
    condition     = length(aws_instance.bastion[0].user_data) < 16384
    error_message = "user_data는 16KB 아래여야 합니다(EC2 한도)."
  }
}

run "rejects_bad_inputs" {
  command = plan
  variables {
    account_id            = "12345"
    rds_hosts             = []
    bastion_instance_type = "t3.micro"
  }
  expect_failures = [var.account_id, var.rds_hosts, var.bastion_instance_type]
}
