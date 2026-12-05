# 값은 검증 모듈을 거친 것만 쓴다. 검증에 걸리면 plan 단계에서 멈추고 레코드는 하나도 바뀌지 않는다.
module "values" {
  source      = "../modules/dns_values"
  dns_records = var.dns_records
}

data "aws_route53_zone" "sub" {
  name         = var.zone_name
  private_zone = false
}

# A 레코드 값은 IP가 아니라 별칭이다. 실제 NLB 대상은 설치 때 사람이 SSM에 적어 둔 값을 읽는다.
data "aws_ssm_parameter" "alias" {
  for_each = toset(module.values.alias_keys)
  name     = "${var.alias_parameter_prefix}${each.key}"
}

locals {
  # 값 형식: {"dns_name": "<NLB DNS 이름>", "zone_id": "<NLB의 Canonical Hosted Zone ID>"}. 비밀값이 아니다.
  alias_targets = { for k, p in data.aws_ssm_parameter.alias : k => jsondecode(nonsensitive(p.value)) }
  alias_records = { for name, r in module.values.dns_records : name => r if r.type == "A" }
  plain_records = { for name, r in module.values.dns_records : name => r if r.type != "A" }
}

resource "aws_route53_record" "alias" {
  for_each = local.alias_records

  zone_id = data.aws_route53_zone.sub.zone_id
  name    = "${each.key}.${var.zone_name}"
  type    = "A"

  alias {
    name                   = local.alias_targets[each.value.value].dns_name
    zone_id                = local.alias_targets[each.value.value].zone_id
    evaluate_target_health = false
  }
}

resource "aws_route53_record" "plain" {
  for_each = local.plain_records

  zone_id = data.aws_route53_zone.sub.zone_id
  name    = "${each.key}.${var.zone_name}"
  type    = each.value.type
  ttl     = each.value.ttl
  records = [each.value.value]
}
