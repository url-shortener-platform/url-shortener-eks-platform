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
  mock_data "aws_cloudwatch_log_group" {
    defaults = {
      arn = "arn:aws:logs:ap-northeast-2:123456789012:log-group:/ops/access/grant"
    }
  }
  mock_data "aws_ssm_parameter" {
    defaults = {
      insecure_value = "ami-0123456789abcdef0"
    }
  }
}

# DB 함수 로그 그룹(6-2e)은 부여 함수 로그 그룹과 다른 ARN으로 둔다(정책이 제 그룹만 가리키는지 구별).
override_data {
  target = data.aws_cloudwatch_log_group.db
  values = {
    arn  = "arn:aws:logs:ap-northeast-2:123456789012:log-group:/ops/access/db"
    name = "/ops/access/db"
  }
}

override_resource {
  target = aws_sqs_queue.db_dlq
  values = {
    arn  = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-db-dlq"
    url  = "https://sqs.ap-northeast-2.amazonaws.com/123456789012/urlshortener-access-db-dlq"
    name = "urlshortener-access-db-dlq"
  }
}

override_resource {
  target = aws_security_group.db_fn
  values = {
    id = "sg-0dbfn00000000000"
  }
}

# 예약 역할 ARN만 따로 둔다: PassRole이 이 역할 하나만 가리키는지 시험에서 구별하려고.
# (run 안에 두면 앞 run에서 만든 상태가 이어져 적용되지 않는다.)
override_resource {
  target = aws_iam_role.schedule
  values = {
    arn = "arn:aws:iam::123456789012:role/urlshortener-access-revoke-schedule"
  }
}

variables {
  name_prefix           = "urlshortener"
  aws_region            = "ap-northeast-2"
  account_id            = "123456789012"
  vpc_id                = "vpc-0test"
  bastion_subnet_id     = "subnet-0public"
  rds_security_group_id = "sg-0rds000000000000"
  oidc_provider_arn     = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"
  github_repository     = "example-org/example-repo"
  github_repo_path      = "example-org@111/example-repo@222"
  github_repo_id        = "222"
  ops_exec_repository   = "example-org/example-exec"
  ops_exec_repo_path    = "example-org@111/example-exec@333"
  ops_exec_repo_id      = "333"
  db_subnet_ids         = ["subnet-0a", "subnet-0b"]
  db_hosts = {
    primary = "primary.test.ap-northeast-2.rds.amazonaws.com"
    replica = "replica.test.ap-northeast-2.rds.amazonaws.com"
  }
  db_resource_ids = {
    primary = "db-PRIMARY0TEST"
    replica = "db-REPLICA0TEST"
  }
  db_name = "urldb"
}

run "bastion_is_off_by_default_and_function_is_wired" {
  assert {
    condition = (
      length(aws_instance.bastion) == 0 && output.bastion_public_ip == null && length(aws_iam_role_policy.bastion_hostkey) == 0 &&
      length(aws_ssm_parameter.endpoint) == 0 && output.endpoint_parameter_name == null &&
      length(aws_ssm_parameter.hostkey) == 0 && output.hostkey_parameter_name == null
    )
    error_message = "bastion은 기본 꺼짐이어야 하고, 꺼져 있으면 접속 정보·호스트 키 파라미터도 없어야 합니다(낡은 주소·키를 남기지 않음)."
  }
  assert {
    condition = (
      aws_lambda_function.grant.timeout == 180 &&
      aws_lambda_function.grant.handler == "grant.handler" &&
      aws_lambda_function.grant.runtime == "python3.13"
    )
    error_message = "부여 함수는 grant.handler, python3.13, 시간 제한 180초여야 합니다(grant.py 남은 시간 하한과 맞춤)."
  }
  assert {
    condition     = aws_lambda_function.grant.logging_config[0].log_group == "/ops/access/grant"
    error_message = "부여 함수 로그는 상시 root의 /ops/access/grant에 남겨야 합니다(핵심 인프라를 꺼도 감사 기록 유지)."
  }
  assert {
    condition = aws_lambda_function.grant.environment[0].variables == tomap({
      ACCESS_SG_ID             = "sg-0bastion0000000000"
      ACCESS_SCHEDULE_GROUP    = "ops-access"
      ACCESS_SCHEDULE_ROLE_ARN = "arn:aws:iam::123456789012:role/urlshortener-access-revoke-schedule"
      ACCESS_SCHEDULE_DLQ_ARN  = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-revoke-dlq"

      ACCESS_DB_CREATE_FUNCTION_ARN = "arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-db-create"
      ACCESS_DB_REVOKE_FUNCTION_ARN = "arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-db-revoke"
      ACCESS_DB_DLQ_ARN             = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-db-dlq"
    })
    error_message = "부여 함수 환경 변수 일곱 개가 bastion SG·예약 그룹·예약 역할·실패 큐·DB 생성·DB 회수 함수·DB 실패 큐를 가리켜야 합니다."
  }
  assert {
    condition = (
      aws_cloudwatch_metric_alarm.revoke_failed.dimensions["QueueName"] == "urlshortener-access-revoke-dlq" &&
      aws_cloudwatch_metric_alarm.revoke_failed.metric_name == "NumberOfMessagesSent" &&
      aws_cloudwatch_metric_alarm.revoke_failed.statistic == "Sum" &&
      aws_cloudwatch_metric_alarm.revoke_failed.period == 60 &&
      aws_cloudwatch_metric_alarm.revoke_failed.evaluation_periods == 15 &&
      aws_cloudwatch_metric_alarm.revoke_failed.datapoints_to_alarm == 1 &&
      aws_cloudwatch_metric_alarm.revoke_failed.threshold == 0
    )
    error_message = "회수 실패 알람은 실패 큐에 새 메시지가 들어올 때마다 울려야 합니다(쌓인 수로 보면 ALARM에 머물러 뒤의 실패를 가림)."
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

# 세 역할 정책을 문장 전체로 비교한다. 금지 목록만 보면 PassRole·CreateSchedule·GetParameter 자원이
# 넓어지는 것("*")이나 새 허용이 더해지는 것을 놓친다(6-2b 검토 반영).
run "role_policies_match_exactly" {
  assert {
    condition = jsondecode(aws_iam_role_policy.grant.policy).Statement == [
      {
        Sid      = "WriteOwnLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:aws:logs:ap-northeast-2:123456789012:log-group:/ops/access/grant:*"
      },
      {
        Sid      = "ReadRegisteredIp"
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/ip/*"
      },
      {
        Sid       = "ClaimRequestOnce"
        Effect    = "Allow"
        Action    = "ssm:PutParameter"
        Resource  = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/used/*"
        Condition = { StringEquals = { "ssm:Overwrite" = "false" } }
      },
      {
        Sid       = "HandOverKeyOnce"
        Effect    = "Allow"
        Action    = "ssm:PutParameter"
        Resource  = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/key/*"
        Condition = { StringEquals = { "ssm:Overwrite" = "false" } }
      },
      {
        Sid      = "AddRuleToBastionSgOnly"
        Effect   = "Allow"
        Action   = "ec2:AuthorizeSecurityGroupIngress"
        Resource = "arn:aws:ec2:ap-northeast-2:123456789012:security-group/sg-0bastion0000000000"
      },
      {
        Sid      = "NewRuleMustCarryAccessTags"
        Effect   = "Allow"
        Action   = ["ec2:AuthorizeSecurityGroupIngress", "ec2:CreateTags"]
        Resource = "arn:aws:ec2:ap-northeast-2:123456789012:security-group-rule/*"
        Condition = {
          StringEquals                = { "aws:RequestTag/ops:managed" = "access" }
          "ForAllValues:StringEquals" = { "aws:TagKeys" = ["ops:created", "ops:expires", "ops:managed", "ops:rid", "ops:run"] }
          Null                        = { "aws:TagKeys" = "false" }
        }
      },
      {
        Sid      = "UndoRuleInBastionSg"
        Effect   = "Allow"
        Action   = "ec2:RevokeSecurityGroupIngress"
        Resource = "arn:aws:ec2:ap-northeast-2:123456789012:security-group/sg-0bastion0000000000"
      },
      {
        Sid      = "DescribeRules"
        Effect   = "Allow"
        Action   = "ec2:DescribeSecurityGroupRules"
        Resource = "*"
      },
      {
        Sid      = "CreateRevokeScheduleInGroup"
        Effect   = "Allow"
        Action   = "scheduler:CreateSchedule"
        Resource = "arn:aws:scheduler:ap-northeast-2:123456789012:schedule/ops-access/ops-access-*"
      },
      {
        Sid       = "PassScheduleRoleToSchedulerOnly"
        Effect    = "Allow"
        Action    = "iam:PassRole"
        Resource  = "arn:aws:iam::123456789012:role/urlshortener-access-revoke-schedule"
        Condition = { StringEquals = { "iam:PassedToService" = "scheduler.amazonaws.com" } }
      },
      {
        Sid      = "CallDbCreateAndRevoke"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = ["arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-db-create", "arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-db-revoke"]
      },
      {
        Sid      = "NoRuleEditsAfterCreate"
        Effect   = "Deny"
        Action   = ["ec2:ModifySecurityGroupRules", "ec2:UpdateSecurityGroupRuleDescriptionsIngress", "ec2:UpdateSecurityGroupRuleDescriptionsEgress", "ec2:DeleteTags"]
        Resource = "*"
      },
      {
        Sid       = "NoTagsOutsideRuleCreate"
        Effect    = "Deny"
        Action    = "ec2:CreateTags"
        Resource  = "*"
        Condition = { StringNotEquals = { "ec2:CreateAction" = "AuthorizeSecurityGroupIngress" } }
      },
    ]
    error_message = "부여 함수 역할 정책이 정해 둔 문장과 다릅니다. 권한을 바꿨다면 경계 검토를 거친 뒤 이 시험도 고칩니다."
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.schedule.policy).Statement == concat([
      {
        Sid      = "RevokeRuleInBastionSg"
        Effect   = "Allow"
        Action   = "ec2:RevokeSecurityGroupIngress"
        Resource = "arn:aws:ec2:ap-northeast-2:123456789012:security-group/sg-0bastion0000000000"
      },
      {
        Sid      = "SendFailedRevokeToDlq"
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-revoke-dlq"
      },
      {
        Sid      = "InvokeDbRevoke"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = "arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-db-revoke"
      },
      {
        Sid      = "SendFailedDbRevokeToDbDlq"
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-db-dlq"
      },
    ], slice(jsondecode(aws_iam_role_policy.grant.policy).Statement, 11, 13))
    error_message = "예약 역할 정책은 bastion SG 규칙 삭제, 실패 큐 보내기, DB 회수 함수 부르기·DB 실패 큐 보내기, 공통 거부뿐이어야 합니다."
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.bastion.policy).Statement == concat([
      {
        Sid      = "DescribeRules"
        Effect   = "Allow"
        Action   = "ec2:DescribeSecurityGroupRules"
        Resource = "*"
      },
      {
        Sid      = "RevokeRuleInOwnSg"
        Effect   = "Allow"
        Action   = "ec2:RevokeSecurityGroupIngress"
        Resource = "arn:aws:ec2:ap-northeast-2:123456789012:security-group/sg-0bastion0000000000"
      },
      {
        Sid      = "ReadRequestKeys"
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/key/*"
      },
      {
        Sid      = "ConnectAsRequestUserOnReplicaOnly"
        Effect   = "Allow"
        Action   = "rds-db:connect"
        Resource = "arn:aws:rds-db:ap-northeast-2:123456789012:dbuser:db-REPLICA0TEST/op_????????"
      },
    ], slice(jsondecode(aws_iam_role_policy.grant.policy).Statement, 11, 13))
    error_message = "bastion 역할 정책은 규칙 조회, 자기 SG 규칙 삭제, 요청 번호별 공개키 읽기, 복제본 op_ 토큰 서명, 공통 거부뿐이어야 합니다(IP 등록 값 읽기·기본 DB·관리 계정 없음)."
  }
}

run "every_role_denies_rule_edits" {
  assert {
    condition = alltrue([
      for p in [aws_iam_role_policy.grant.policy, aws_iam_role_policy.schedule.policy, aws_iam_role_policy.bastion.policy,
      aws_iam_role_policy.ops_exec_access.policy, aws_iam_role_policy.ops_exec_sweep.policy] :
      anytrue([
        for s in jsondecode(p).Statement :
        s.Effect == "Deny" && contains(flatten([s.Action]), "ec2:ModifySecurityGroupRules") && s.Resource == "*"
      ]) &&
      anytrue([
        for s in jsondecode(p).Statement :
        s.Effect == "Deny" && s.Action == "ec2:CreateTags" && s.Condition.StringNotEquals["ec2:CreateAction"] == "AuthorizeSecurityGroupIngress"
      ])
    ])
    error_message = "규칙을 다루는 다섯 역할 모두 규칙 수정과 생성 때 밖의 태그 붙이기를 거부해야 합니다."
  }
}

run "schedule_and_bastion_roles_only_revoke_own_sg" {
  assert {
    condition = alltrue([
      for p in [aws_iam_role_policy.schedule.policy, aws_iam_role_policy.bastion.policy] :
      alltrue([
        for s in jsondecode(p).Statement :
        contains(["ec2:RevokeSecurityGroupIngress", "ec2:DescribeSecurityGroupRules", "sqs:SendMessage", "ssm:GetParameter", "lambda:InvokeFunction",
        "rds-db:connect"], s.Action)
        if s.Effect == "Allow"
      ])
    ])
    # rds-db:connect는 bastion의 복제본 op_ 토큰 서명(6-2e-2). 자원은 role_policies_match_exactly가 본다. 호스트 키 쓰기는 별도 정책.
    error_message = "예약·bastion 역할의 허용은 규칙 조회·삭제(와 예약의 실패 큐 보내기, bastion의 키 읽기·토큰 서명)뿐이어야 합니다."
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
    # 접속 정보(6-2c-3, 6-2e-2): bastion 공개 DNS 이름·인스턴스 id, PermitOpen과 같은 읽기 복제본 주소(기본 없음), DB 이름. String
    condition = (
      length(aws_ssm_parameter.endpoint) == 1 &&
      aws_ssm_parameter.endpoint[0].name == "/ops/access/endpoint" &&
      aws_ssm_parameter.endpoint[0].type == "String" &&
      jsondecode(aws_ssm_parameter.endpoint[0].value) == {
        bastion     = aws_instance.bastion[0].public_dns
        instance_id = aws_instance.bastion[0].id
        db          = { replica = "replica.test.ap-northeast-2.rds.amazonaws.com" }
        dbname      = "urldb"
      } &&
      output.endpoint_parameter_name == "/ops/access/endpoint"
    )
    error_message = "bastion을 켜면 접속 정보 파라미터(bastion 이름·인스턴스 id·PermitOpen과 같은 복제본 주소·DB 이름)가 있어야 하고 기본 주소는 없어야 합니다."
  }
  assert {
    # 호스트 키(결정 3A): terraform은 빈 자리만 만들고 bastion이 부팅 때 덮어쓴다. 비밀이 아니므로 String
    condition = (
      length(aws_ssm_parameter.hostkey) == 1 &&
      aws_ssm_parameter.hostkey[0].name == "/ops/access/hostkey" &&
      aws_ssm_parameter.hostkey[0].type == "String" &&
      jsondecode(aws_ssm_parameter.hostkey[0].value) == { hostkey = "", instance_id = "" } &&
      output.hostkey_parameter_name == "/ops/access/hostkey"
    )
    error_message = "bastion을 켜면 호스트 키 파라미터(/ops/access/hostkey, 빈 자리)가 있어야 합니다."
  }
  assert {
    # 호스트 키 쓰기는 지금 bastion 인스턴스의 자격으로만(옛 인스턴스에서 빼낸 자격으로 위조 못 함)
    condition = jsondecode(aws_iam_role_policy.bastion_hostkey[0].policy).Statement == [{
      Sid       = "PublishOwnHostKeyFromThisInstanceOnly"
      Effect    = "Allow"
      Action    = "ssm:PutParameter"
      Resource  = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/hostkey"
      Condition = { StringEquals = { "ec2:SourceInstanceARN" = aws_instance.bastion[0].arn } }
    }]
    error_message = "호스트 키 쓰기 정책은 /ops/access/hostkey 하나를 지금 bastion 인스턴스에서만 쓰게 해야 합니다."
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
      strcontains(output.bastion_user_data, "\n      PermitOpen replica.test.ap-northeast-2.rds.amazonaws.com:5432\n") &&
      !strcontains(output.bastion_user_data, "primary.test.ap-northeast-2.rds.amazonaws.com") &&
      strcontains(output.bastion_user_data, "\n      ForceCommand ops-access-token\n") &&
      !strcontains(output.bastion_user_data, "/usr/sbin/nologin") &&
      strcontains(output.bastion_user_data, "\n      HostKey /etc/ssh/ssh_host_ed25519_key\n") &&
      strcontains(output.bastion_user_data, "AllowGroups ops-access") &&
      strcontains(output.bastion_user_data, "{\"core_sources\":[],\"db_replica_host\":\"replica.test.ap-northeast-2.rds.amazonaws.com\",\"group_id\":\"sg-0bastion0000000000\",\"region\":\"ap-northeast-2\"}")
    )
    error_message = "sshd는 읽기 복제본 5432 터널만 허용하고(기본 주소 없음), 강제 명령은 토큰 스크립트, 호스트 키는 ed25519 하나, 타이머 설정은 bastion SG·복제본을 가리켜야 합니다."
  }
  assert {
    # 6-2e-2: 토큰 스크립트는 로그인 셸 자리라 실행 가능(0755)해야 하고, 호스트 키 유닛은 부팅마다 돌며 실패하면 다시 돈다.
    condition = (
      strcontains(output.bastion_user_data, "- path: /opt/ops-access/db_token.py\n    owner: root:root\n    permissions: \"0755\"\n") &&
      strcontains(output.bastion_user_data, "\n      #!/usr/bin/python3 -I\n") &&
      strcontains(output.bastion_user_data, "FORCED = \"ops-access-token\"") &&
      strcontains(output.bastion_user_data, "TOKEN_SHELL = \"/opt/ops-access/db_token.py\"") &&
      strcontains(output.bastion_user_data, "ExecStart=/usr/bin/python3 -I /opt/ops-access/bastion_timer.py --config /etc/ops-access/config.json --publish-hostkey") &&
      strcontains(output.bastion_user_data, "Restart=on-failure") &&
      strcontains(output.bastion_user_data, "[systemctl, enable, --now, --no-block, ops-access-hostkey.service]")
    )
    error_message = "토큰 스크립트(0755, 로그인 셸)와 호스트 키 공개 유닛(부팅마다·실패하면 다시)이 user_data에 있어야 합니다."
  }
  assert {
    condition = alltrue([for line in [
      "PermitRootLogin no",
      "PasswordAuthentication no",
      "KbdInteractiveAuthentication no",
      "AuthorizedKeysFile /etc/ssh/authorized_keys/%u",
      "AuthorizedKeysCommand none",
      "PermitTTY no",
      "AllowTcpForwarding local",
      "AllowStreamLocalForwarding no",
      "AllowAgentForwarding no",
      "X11Forwarding no",
      "PermitTunnel no",
      "GatewayPorts no",
      "MaxSessions 1",
      "MemoryMax=256M",
      "TasksMax=64",
    ] : strcontains(output.bastion_user_data, "\n      ${line}\n")])
    error_message = "sshd 잠금 설정 줄(비밀번호·TTY·전달 제한·키 파일 위치)이 모두 있어야 합니다."
  }
  assert {
    condition = (
      strcontains(output.bastion_user_data, "OnFailure=ops-access-failsafe.service") &&
      strcontains(output.bastion_user_data, "SuccessExitStatus=3") &&
      strcontains(output.bastion_user_data, "usermod --lock --expiredate 1 \"$u\"") &&
      strcontains(output.bastion_user_data, "rm -f /etc/ssh/authorized_keys/op-*") &&
      strcontains(output.bastion_user_data, "\ntimezone: Etc/UTC\n") &&
      strcontains(output.bastion_user_data, "rpm -e ec2-instance-connect") &&
      strcontains(output.bastion_user_data, "bootcmd:\n  - [systemctl, mask, --now, amazon-ssm-agent]") &&
      strcontains(output.bastion_user_data, "then systemctl mask --now sshd; fi")
    )
    error_message = "타이머가 비정상으로 끝나면 모든 요청 계정을 잠그는 비상 유닛이 있어야 하고, EC2 Instance Connect·SSM 에이전트 입구는 막아야 합니다."
  }
  assert {
    # 설정 파일(write_files)이 타이머 켜기(runcmd 마지막)보다 앞에 있어야 한다.
    condition     = length(split("/etc/ops-access/config.json", output.bastion_user_data)[0]) < length(split("enable, --now, ops-access-timer.timer", output.bastion_user_data)[0])
    error_message = "타이머 설정 파일을 타이머보다 먼저 배치해야 합니다."
  }
  assert {
    # 인스턴스에는 원문을 gzip해 넣는다. EC2 한도는 base64 전 16KB(base64로 약 21.8KB).
    condition     = aws_instance.bastion[0].user_data_base64 == base64gzip(output.bastion_user_data) && length(aws_instance.bastion[0].user_data_base64) < 21800
    error_message = "bastion user_data는 cloud-init 원문의 gzip이어야 하고 16KB 아래여야 합니다(EC2 한도)."
  }
}

run "ops_exec_roles_are_pinned_to_one_workflow_each" {
  assert {
    condition = alltrue([
      for k, wf in { access = "ops-access.yml", sweep = "ops-sweep.yml" } :
      jsondecode(aws_iam_role.ops_exec[k].assume_role_policy).Statement[0].Condition.StringEquals == {
        "token.actions.githubusercontent.com:sub"              = "repo:example-org@111/example-exec@333:ref:refs/heads/main"
        "token.actions.githubusercontent.com:aud"              = "sts.amazonaws.com"
        "token.actions.githubusercontent.com:repository_id"    = "333"
        "token.actions.githubusercontent.com:ref"              = "refs/heads/main"
        "token.actions.githubusercontent.com:job_workflow_ref" = "example-org/example-exec/.github/workflows/${wf}@refs/heads/main"
      }
    ])
    error_message = "ops-exec 역할은 각각 main의 workflow 파일 하나에만 묶여야 합니다."
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.ops_exec_access.policy).Statement == concat([
      {
        Sid      = "RegisterIpAndKey"
        Effect   = "Allow"
        Action   = "ssm:PutParameter"
        Resource = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/ip/*"
      },
      {
        Sid      = "DescribeRules"
        Effect   = "Allow"
        Action   = "ec2:DescribeSecurityGroupRules"
        Resource = "*"
      },
      {
        Sid      = "ReadEndpoint"
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/endpoint"
      },
      {
        Sid      = "ReadBastionHostKey"
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/hostkey"
      },
    ], slice(jsondecode(aws_iam_role_policy.grant.policy).Statement, 11, 13))
    error_message = "ops-exec access 역할은 IP·공개키 등록, 규칙 조회, 접속 정보·호스트 키 읽기뿐이어야 합니다(규칙 추가·IP 읽기 없음)."
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.ops_exec_sweep.policy).Statement == concat([
      {
        Sid      = "DescribeRules"
        Effect   = "Allow"
        Action   = "ec2:DescribeSecurityGroupRules"
        Resource = "*"
      },
      {
        Sid      = "RevokeRuleInBastionSg"
        Effect   = "Allow"
        Action   = "ec2:RevokeSecurityGroupIngress"
        Resource = "arn:aws:ec2:ap-northeast-2:123456789012:security-group/sg-0bastion0000000000"
      },
      {
        Sid      = "DrainRevokeDlq"
        Effect   = "Allow"
        Action   = ["sqs:GetQueueUrl", "sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-revoke-dlq"
      },
      {
        Sid    = "ListMarkersAndKeys"
        Effect = "Allow"
        Action = "ssm:GetParametersByPath"
        Resource = [
          "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/used",
          "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/key",
        ]
        Condition = { StringEquals = { "ssm:Recursive" = "false" } }
      },
      {
        Sid    = "DeleteOldMarkersAndKeys"
        Effect = "Allow"
        Action = "ssm:DeleteParameter"
        Resource = [
          "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/used/*",
          "arn:aws:ssm:ap-northeast-2:123456789012:parameter/ops/access/key/*",
        ]
      },
      {
        Sid      = "DbSweepAndRevoke"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = ["arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-db-sweep", "arn:aws:lambda:ap-northeast-2:123456789012:function:urlshortener-access-db-revoke"]
      },
      {
        Sid      = "DrainDbDlq"
        Effect   = "Allow"
        Action   = ["sqs:GetQueueUrl", "sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-db-dlq"
      },
    ], slice(jsondecode(aws_iam_role_policy.grant.policy).Statement, 11, 13))
    error_message = "ops-exec sweep 역할은 규칙 조회·bastion SG 규칙 삭제·실패 큐 비우기·표지와 키 정리·DB 점검과 회수·DB 실패 큐 비우기뿐이어야 합니다."
  }
}

run "db_functions_are_wired_inside_the_vpc" {
  assert {
    condition = alltrue([
      for k, want in {
        create = ["db_access.create_handler", 30]
        revoke = ["db_access.revoke_handler", 120]
        sweep  = ["db_access.sweep_handler", 60]
      } :
      aws_lambda_function.db[k].function_name == "urlshortener-access-db-${k}" &&
      aws_lambda_function.db[k].handler == want[0] &&
      aws_lambda_function.db[k].timeout == want[1] &&
      aws_lambda_function.db[k].runtime == "python3.13" &&
      aws_lambda_function.db[k].vpc_config[0].subnet_ids == toset(["subnet-0a", "subnet-0b"]) &&
      aws_lambda_function.db[k].vpc_config[0].security_group_ids == toset(["sg-0dbfn00000000000"]) &&
      aws_lambda_function.db[k].logging_config[0].log_group == "/ops/access/db" &&
      aws_lambda_function.db[k].environment[0].variables == tomap({
        ACCESS_DB_PRIMARY_HOST = "primary.test.ap-northeast-2.rds.amazonaws.com"
        ACCESS_DB_REPLICA_HOST = "replica.test.ap-northeast-2.rds.amazonaws.com"
        ACCESS_DB_NAME         = "urldb"
        ACCESS_DB_ADMIN_USER   = "ops_access_admin"
      })
    ])
    error_message = "DB 함수 셋은 같은 코드의 handler 셋, VPC 사설 서브넷·전용 SG, 로그 /ops/access/db, 기본·복제본 주소와 관리 계정 이름만 가져야 합니다."
  }
  assert {
    condition = (
      aws_lambda_function_event_invoke_config.db_revoke.maximum_retry_attempts == 2 &&
      aws_lambda_function_event_invoke_config.db_revoke.destination_config[0].on_failure[0].destination == "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-db-dlq" &&
      alltrue([for k in ["create", "sweep"] : aws_lambda_function_event_invoke_config.db_sync_only[k].maximum_retry_attempts == 0])
    )
    error_message = "DB 회수는 비동기 재시도 2회 뒤 DB 실패 큐로, 생성·점검은 비동기 재시도 0회여야 합니다."
  }
  assert {
    condition = (
      aws_cloudwatch_metric_alarm.db_revoke_failed.dimensions["QueueName"] == "urlshortener-access-db-dlq" &&
      aws_cloudwatch_metric_alarm.db_revoke_failed.metric_name == "NumberOfMessagesSent" &&
      aws_cloudwatch_metric_alarm.db_revoke_failed.threshold == 0 &&
      aws_cloudwatch_metric_alarm.db_revoke_failed.datapoints_to_alarm == 1
    )
    error_message = "DB 회수 실패 알람은 DB 실패 큐에 새 메시지가 들어올 때마다 울려야 합니다."
  }
  assert {
    condition = (
      aws_vpc_security_group_egress_rule.db_fn_rds.security_group_id == "sg-0dbfn00000000000" &&
      aws_vpc_security_group_egress_rule.db_fn_rds.referenced_security_group_id == "sg-0rds000000000000" &&
      aws_vpc_security_group_egress_rule.db_fn_rds.from_port == 5432 &&
      aws_vpc_security_group_egress_rule.db_fn_rds.to_port == 5432 &&
      output.db_function_security_group_id == "sg-0dbfn00000000000"
    )
    error_message = "DB 함수 SG의 출구는 RDS SG 5432뿐이어야 합니다(AWS 끝점 불필요)."
  }
}

run "db_role_logs_in_as_admin_only" {
  assert {
    condition = jsondecode(aws_iam_role_policy.db.policy).Statement == [
      {
        Sid      = "WriteOwnLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:aws:logs:ap-northeast-2:123456789012:log-group:/ops/access/db:*"
      },
      {
        Sid    = "ConnectAsDbAdminOnly"
        Effect = "Allow"
        Action = "rds-db:connect"
        Resource = [
          "arn:aws:rds-db:ap-northeast-2:123456789012:dbuser:db-PRIMARY0TEST/ops_access_admin",
          "arn:aws:rds-db:ap-northeast-2:123456789012:dbuser:db-REPLICA0TEST/ops_access_admin",
        ]
      },
      {
        Sid      = "LambdaVpcNetworkInterfaces"
        Effect   = "Allow"
        Action   = ["ec2:CreateNetworkInterface", "ec2:DescribeNetworkInterfaces", "ec2:DescribeSubnets", "ec2:DeleteNetworkInterface", "ec2:AssignPrivateIpAddresses", "ec2:UnassignPrivateIpAddresses"]
        Resource = "*"
      },
      {
        Sid      = "SendFailedDbRevokeToDlq"
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = "arn:aws:sqs:ap-northeast-2:123456789012:urlshortener-access-db-dlq"
      },
    ]
    error_message = "DB 함수 역할은 제 로그, 관리 계정 하나로 기본·복제본 IAM 로그인, VPC ENI, DB 실패 큐뿐이어야 합니다(op_ 계정 로그인 없음)."
  }
}

run "db_functions_callers_are_split" {
  assert {
    condition = (
      # 생성 함수를 부를 수 있는 것은 부여 함수 역할뿐이다(ops-exec·예약·access-apply는 못 부름).
      length([for p in [aws_iam_role_policy.schedule.policy, aws_iam_role_policy.ops_exec_access.policy, aws_iam_role_policy.ops_exec_sweep.policy, aws_iam_role_policy.apply.policy, aws_iam_role_policy.bastion.policy] :
      p if strcontains(p, "urlshortener-access-db-create")]) == 0 &&
      strcontains(aws_iam_role_policy.grant.policy, "function:urlshortener-access-db-create") &&
      # 점검 함수는 ops-exec sweep 역할만.
      length([for p in [aws_iam_role_policy.grant.policy, aws_iam_role_policy.schedule.policy, aws_iam_role_policy.ops_exec_access.policy, aws_iam_role_policy.apply.policy, aws_iam_role_policy.bastion.policy] :
      p if strcontains(p, "urlshortener-access-db-sweep")]) == 0 &&
      # ops-exec access 역할과 bastion 역할은 DB 함수를 하나도 못 부른다.
      !strcontains(aws_iam_role_policy.ops_exec_access.policy, "lambda:InvokeFunction") &&
      !strcontains(aws_iam_role_policy.bastion.policy, "lambda:InvokeFunction")
    )
    error_message = "DB 함수를 부르는 쪽이 나뉘어 있어야 합니다: 생성=부여 함수만, 점검=ops-sweep만, 회수=부여 함수·예약·ops-sweep."
  }
  assert {
    condition     = output.db_function_names == { create = "urlshortener-access-db-create", revoke = "urlshortener-access-db-revoke", sweep = "urlshortener-access-db-sweep" }
    error_message = "DB 함수 이름 출력이 ops-exec가 쓸 이름과 같아야 합니다."
  }
}

run "rejects_bad_inputs" {
  command = plan
  variables {
    account_id            = "12345"
    bastion_instance_type = "t3.micro"
    db_subnet_ids         = ["sg-0a"]
    db_hosts              = { primary = "same.example", replica = "same.example" }
    db_resource_ids       = { primary = "db-ok", replica = "arn:aws:rds:x" }
    db_name               = "UrlDb"
    db_admin_user         = "op_admin"
  }
  expect_failures = [var.account_id, var.bastion_instance_type, var.db_subnet_ids, var.db_hosts,
  var.db_resource_ids, var.db_name, var.db_admin_user]
}

run "only_the_bastion_signs_request_db_users_on_the_replica" {
  assert {
    # 요청 DB 사용자(op_)로 IAM 로그인할 수 있는 역할은 bastion뿐이고, 그것도 복제본 자원 하나다(기본·관리 계정 없음).
    condition = (
      length([for p in [aws_iam_role_policy.grant.policy, aws_iam_role_policy.schedule.policy, aws_iam_role_policy.apply.policy,
        aws_iam_role_policy.ops_exec_access.policy, aws_iam_role_policy.ops_exec_sweep.policy, aws_iam_role_policy.db.policy] :
      p if strcontains(p, "/op_")]) == 0 &&
      length(regexall("rds-db:connect", aws_iam_role_policy.bastion.policy)) == 1 &&
      !strcontains(aws_iam_role_policy.bastion.policy, "db-PRIMARY0TEST") &&
      !strcontains(aws_iam_role_policy.bastion.policy, "ops_access_admin")
    )
    error_message = "op_ DB 사용자 IAM 로그인은 bastion 역할만, 읽기 복제본에만 있어야 합니다."
  }
}

run "rejects_db_hosts_that_are_not_rds_names" {
  command = plan
  variables {
    db_hosts = { primary = "primary.test.ap-northeast-2.rds.amazonaws.com", replica = "169.254.169.254" }
  }
  expect_failures = [var.db_hosts]
}
