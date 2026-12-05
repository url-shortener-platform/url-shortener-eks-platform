# DNS 값 검증 규칙 시험: 좋은 값은 통과, 나쁜 값(NS·SOA·IP·존 밖 이름·비밀값 등)은 변수 검증에서 실패해야 한다.
# 공급자가 없으므로 자격증명 없이 돈다.

variables {
  dns_records = {}
}

run "empty_passes" {
  command = plan
  assert {
    condition     = length(output.dns_records) == 0
    error_message = "빈 레코드 목록은 그대로 통과해야 합니다."
  }
}

run "good_records_pass" {
  command = plan
  variables {
    dns_records = {
      status                   = { type = "A", value = "traefik-nlb" }
      docs                     = { type = "CNAME", value = "api.bidservice.store", ttl = 600 }
      "_acme-challenge.status" = { type = "TXT", value = "token-abc_123" }
    }
  }
  assert {
    condition     = output.dns_records["status"].ttl == 300 && length(output.alias_keys) == 1 && output.alias_keys[0] == "traefik-nlb"
    error_message = "ttl 기본값 300과 별칭 목록이 나와야 합니다."
  }
}

run "ns_record_fails" {
  command = plan
  variables {
    dns_records = { sub = { type = "NS", value = "ns-1.awsdns-01.org" } }
  }
  expect_failures = [var.dns_records]
}

run "soa_record_fails" {
  command = plan
  variables {
    dns_records = { x = { type = "SOA", value = "ns-1.awsdns-01.org" } }
  }
  expect_failures = [var.dns_records]
}

run "ip_value_fails" {
  command = plan
  variables {
    dns_records = { status = { type = "A", value = "203.0.113.10" } }
  }
  expect_failures = [var.dns_records]
}

run "outside_zone_name_fails" {
  command = plan
  variables {
    dns_records = { "api.bidservice.store." = { type = "A", value = "traefik-nlb" } }
  }
  expect_failures = [var.dns_records]
}

run "secret_in_txt_fails" {
  command = plan
  variables {
    dns_records = { verify = { type = "TXT", value = "AKIAABCDEFGHIJKLMNOP" } }
  }
  expect_failures = [var.dns_records]
}

run "unknown_alias_fails" {
  command = plan
  variables {
    dns_records = { status = { type = "A", value = "some-other-lb" } }
  }
  expect_failures = [var.dns_records]
}

run "external_cname_fails" {
  command = plan
  variables {
    dns_records = { docs = { type = "CNAME", value = "evil.example.com" } }
  }
  expect_failures = [var.dns_records]
}

run "bad_ttl_fails" {
  command = plan
  variables {
    dns_records = { status = { type = "A", value = "traefik-nlb", ttl = 5 } }
  }
  expect_failures = [var.dns_records]
}
