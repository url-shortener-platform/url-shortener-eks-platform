variable "aws_region" {
  description = "state 버킷과 SSM 별칭이 있는 리전"
  type        = string
  default     = "ap-northeast-2"
}

variable "expected_account_id" {
  description = "하위 존 ops.bidservice.store가 있는 AWS 계정 ID. 설치 때 조회해 정한다(기본값 없음)"
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "expected_account_id는 숫자 12자리여야 합니다."
  }
}

variable "state_bucket" {
  description = "terraform/dns 레코드 root의 state 버킷(역할이 그 key만 읽고 쓴다)"
  type        = string
}

variable "records_state_key" {
  description = "terraform/dns 레코드 root의 state key(README 설치 순서 2)"
  type        = string
  default     = "urlshortener/dns/records.tfstate"
}

variable "zone_name" {
  description = "레코드를 바꿀 수 있는 유일한 하위 존(terraform/dns/zone이 만든다)"
  type        = string
  default     = "ops.bidservice.store"

  validation {
    condition     = var.zone_name == "ops.bidservice.store"
    error_message = "이 root는 ops.bidservice.store 하위 존만 다룬다."
  }
}

variable "alias_parameter_prefix" {
  description = "A 레코드 별칭 대상(NLB)을 둔 SSM 파라미터 이름 앞부분. terraform/dns와 같아야 한다"
  type        = string
  default     = "/urlshortener/dns-alias/"
}

# 저장소 식별. 이름은 바뀔 수 있으므로 sub에는 바뀌지 않는 ID 형식을 쓰고(12-01 생성 저장소),
# repository_id 조건을 따로 한 번 더 건다. 값은 핵심 root github_actions.tf의 sub와 같다.
variable "github_owner" {
  type    = string
  default = "url-shortener-platform"
}

variable "github_owner_id" {
  type    = string
  default = "364376356"
}

variable "github_repo" {
  type    = string
  default = "url-shortener-eks-platform"
}

variable "github_repo_id" {
  type    = string
  default = "1478972208"
}

variable "apply_workflow" {
  description = "두 역할을 받을 수 있는 유일한 workflow 파일(main 브랜치)"
  type        = string
  default     = ".github/workflows/apply.yml"
}

variable "apply_environment" {
  description = "레코드 쓰기 역할을 받는 job의 GitHub 환경(화면 승인)"
  type        = string
  default     = "dns-apply"
}

variable "job_workflow_ref_override" {
  description = "토큰의 job_workflow_ref 실제 값이 기본 조합과 다르면 oidc-claims 시험 결과로 채운다. 빈 값이면 기본 조합"
  type        = string
  default     = ""
}

variable "access_log_retention_days" {
  description = "접근 부여 함수 로그 보관 일수(감사 기록, 6-2c)"
  type        = number
  default     = 90
}
