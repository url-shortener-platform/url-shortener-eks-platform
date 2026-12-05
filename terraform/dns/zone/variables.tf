variable "aws_region" {
  description = "AWS 리전(Route 53은 전역)"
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

variable "parent_zone_name" {
  description = "이미 있는 공개 상위 존(가비아에서 Route 53으로 위임됨). 이 root는 읽기만 하고 NS 위임 한 줄만 더한다"
  type        = string
  default     = "bidservice.store"
}

variable "zone_name" {
  description = "새로 만들 하위 존"
  type        = string
  default     = "ops.bidservice.store"

  validation {
    condition     = endswith(var.zone_name, ".${var.parent_zone_name}") && var.zone_name != var.parent_zone_name
    error_message = "zone_name은 상위 존 아래의 하위 이름이어야 합니다."
  }
}
