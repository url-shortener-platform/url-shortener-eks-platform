# 레코드 root 시험: AWS 없이 가짜 provider(mock)로 plan해서, 값 파일이 어떤 레코드가 되는지 본다.
# 나쁜 값 거절은 modules/dns_values 시험이 맡는다(모듈 안 변수 검증은 root 시험에서 expect_failures로 가리킬 수 없음).
mock_provider "aws" {
  mock_data "aws_route53_zone" {
    defaults = {
      zone_id = "ZTESTSUBZONE"
    }
  }
  mock_data "aws_ssm_parameter" {
    defaults = {
      value = "{\"dns_name\":\"traefik-test.elb.ap-northeast-2.amazonaws.com\",\"zone_id\":\"ZTESTNLB\"}"
    }
  }
}

variables {
  expected_account_id = "123456789012"
}

# 지금 값 파일은 운영 중에 바뀐다(AI PR이 레코드를 넣고 뺀다). 그래서 레코드 수는 고정 입력으로만 단언하고,
# 지금 값 파일은 "검증을 통과해 plan이 되고, 레코드가 하나도 빠지지 않는다"만 본다(12-17: 레코드가 있으면 main push 시험이 실패하던 것).
run "empty_records_make_none" {
  command = plan
  variables {
    dns_records = {}
  }
  assert {
    condition     = length(aws_route53_record.alias) == 0 && length(aws_route53_record.plain) == 0
    error_message = "빈 목록은 레코드를 하나도 만들지 않아야 합니다."
  }
}

run "current_file_plans_every_record" {
  command = plan
  assert {
    condition     = length(aws_route53_record.alias) + length(aws_route53_record.plain) == length(var.dns_records)
    error_message = "지금 값 파일의 레코드가 하나도 빠지지 않고 plan에 들어가야 합니다."
  }
  assert {
    condition = alltrue(concat(
      [for r in values(aws_route53_record.alias) : r.zone_id == "ZTESTSUBZONE" && endswith(r.name, ".ops.bidservice.store")],
      [for r in values(aws_route53_record.plain) : r.zone_id == "ZTESTSUBZONE" && endswith(r.name, ".ops.bidservice.store")]
    ))
    error_message = "지금 값 파일의 레코드는 모두 하위 존(ops.bidservice.store) 안이어야 합니다."
  }
}

run "records_are_planned_inside_subzone" {
  command = plan
  variables {
    dns_records = {
      status = { type = "A", value = "traefik-nlb" }
      docs   = { type = "CNAME", value = "api.bidservice.store" }
    }
  }
  assert {
    condition     = aws_route53_record.alias["status"].name == "status.ops.bidservice.store" && aws_route53_record.alias["status"].alias[0].zone_id == "ZTESTNLB"
    error_message = "A 레코드는 하위 존 안의 이름과 SSM 별칭의 NLB 대상을 써야 합니다."
  }
  assert {
    condition     = aws_route53_record.plain["docs"].zone_id == "ZTESTSUBZONE" && aws_route53_record.plain["docs"].ttl == 300
    error_message = "CNAME은 하위 존에 기본 ttl 300으로 만들어져야 합니다."
  }
}

run "other_zone_is_refused" {
  command = plan
  variables {
    zone_name = "bidservice.store"
  }
  expect_failures = [var.zone_name]
}
