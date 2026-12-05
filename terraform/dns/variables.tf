variable "aws_region" {
  description = "AWS 리전(Route 53은 전역이지만 SSM 별칭을 읽는 리전)"
  type        = string
  default     = "ap-northeast-2"
}

variable "expected_account_id" {
  description = "상위 존 bidservice.store가 있는 AWS 계정 ID. 설치 때 조회해 정한다(기본값 없음)"
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "expected_account_id는 숫자 12자리여야 합니다."
  }
}

variable "zone_name" {
  description = "레코드를 둘 하위 존(terraform/dns/zone이 만든다)"
  type        = string
  default     = "ops.bidservice.store"

  validation {
    condition     = var.zone_name == "ops.bidservice.store"
    error_message = "이 root는 ops.bidservice.store 하위 존만 다룬다."
  }
}

variable "alias_parameter_prefix" {
  description = "A 레코드 별칭의 실제 대상(NLB dns_name·zone_id JSON)을 둔 SSM 파라미터 이름 앞부분"
  type        = string
  default     = "/urlshortener/dns-alias/"
}

variable "dns_records" {
  description = "레코드 값. surface.auto.tfvars.json에서 읽고 modules/dns_values가 검증한다"
  type = map(object({
    type  = string
    value = string
    ttl   = optional(number, 300)
  }))
  default = {}
}
