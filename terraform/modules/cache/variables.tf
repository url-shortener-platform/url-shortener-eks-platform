variable "name_prefix" {
  description = "자원 이름 앞부분"
  type        = string
}

variable "vpc_id" {
  description = "캐시 보안 그룹을 둘 VPC"
  type        = string
}

variable "subnet_ids" {
  description = "캐시 노드를 둘 사설 서브넷. 노드 2대를 다른 가용 영역에 두므로 2개 이상"
  type        = list(string)

  validation {
    condition     = length(var.subnet_ids) >= 2
    error_message = "subnet_ids는 2개 이상이어야 합니다."
  }
}

variable "client_security_group_id" {
  description = "6379로 접속할 수 있는 유일한 보안 그룹(EKS 노드)"
  type        = string
}

# 노드 2대 기준 월 요금(서울, 2026-12-31 AWS 공개 요금표, 730시간): micro 약 $28, small 약 $55.
variable "node_type" {
  description = "캐시 노드 종류"
  type        = string
  default     = "cache.t4g.micro"
  nullable    = false

  validation {
    condition     = contains(["cache.t4g.micro", "cache.t4g.small"], var.node_type)
    error_message = "node_type은 cache.t4g.micro 또는 cache.t4g.small만 허용합니다."
  }
}
