data "aws_route53_zone" "parent" {
  name         = var.parent_zone_name
  private_zone = false
}

# 상위 존처럼 정리(destroy) 때도 지우지 않는다. 지워야 하면 사람이 prevent_destroy를 풀고 따로 처리한다.
resource "aws_route53_zone" "sub" {
  name    = var.zone_name
  comment = "AI 운영 에이전트 DNS 레코드용 하위 존(레코드는 terraform/dns)"

  lifecycle {
    prevent_destroy = true
  }
}

# 상위 존에 "ops 아래는 하위 존을 보라"는 위임 한 줄. 상위 존의 다른 레코드(api·argocd 등)는 건드리지 않는다.
resource "aws_route53_record" "delegation" {
  zone_id = data.aws_route53_zone.parent.zone_id
  name    = var.zone_name
  type    = "NS"
  ttl     = 300
  records = aws_route53_zone.sub.name_servers
}
