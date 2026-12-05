# DNS 값 파일(terraform/dns/surface.auto.tfvars.json)의 검증 전용 모듈.
# 공급자(provider)가 없어 자격증명·네트워크 없이 terraform plan/test로 값이 성립하는지만 본다(설계 G7·T3).
# terraform/dns root가 이 모듈을 거쳐 레코드를 만들므로, 검증을 통과하지 못한 값은 apply까지 가지 못한다.
# 규칙은 ops/catalog.yaml의 dns_records 항목과 ops/checks/catalog.py의 dns_record_errors와 같아야 한다(시험이 대조).

variable "dns_records" {
  description = "ops.bidservice.store 하위 존 안의 레코드. 키는 상대 이름(예: status), 값은 type(A·CNAME·TXT)·value·ttl"
  type = map(object({
    type  = string
    value = string
    ttl   = optional(number, 300)
  }))
  default = {}

  validation {
    condition     = length(var.dns_records) <= 20
    error_message = "레코드는 20개까지입니다."
  }

  validation {
    condition = alltrue([for name, r in var.dns_records :
    length(name) <= 100 && can(regex("^_?[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\\._?[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$", name))])
    error_message = "이름은 하위 존 안의 상대 이름만 됩니다(소문자·숫자·하이픈, 점으로 구분, 100자 이하)."
  }

  validation {
    condition     = alltrue([for name, r in var.dns_records : contains(["A", "CNAME", "TXT"], r.type)])
    error_message = "레코드 종류는 A, CNAME, TXT만 됩니다(NS·SOA 등은 거절)."
  }

  validation {
    condition     = alltrue([for name, r in var.dns_records : r.type == "TXT" || !strcontains(name, "_")])
    error_message = "밑줄(_)이 든 이름은 TXT만 됩니다."
  }

  validation {
    condition = alltrue([for name, r in var.dns_records :
    !can(regex("(^|[^0-9])([0-9]{1,3}\\.){3}[0-9]{1,3}([^0-9]|$)", r.value))])
    error_message = "IP 주소는 넣을 수 없습니다(A 레코드는 NLB 별칭만)."
  }

  validation {
    condition = alltrue([for name, r in var.dns_records :
    !can(regex("(AKIA|ASIA)[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abposr]-|sk-[A-Za-z0-9_-]{20,}|-----BEGIN", r.value))])
    error_message = "비밀값 형식의 값은 넣을 수 없습니다."
  }

  validation {
    condition     = alltrue([for name, r in var.dns_records : r.type != "A" || contains(["traefik-nlb"], r.value)])
    error_message = "A 레코드 값은 정해진 NLB 별칭(traefik-nlb)만 됩니다."
  }

  validation {
    condition = alltrue([for name, r in var.dns_records : r.type != "CNAME" || (
      can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$", r.value)) &&
    endswith(r.value, ".bidservice.store"))])
    error_message = "CNAME 대상은 .bidservice.store로 끝나는 호스트 이름만 됩니다."
  }

  validation {
    condition = alltrue([for name, r in var.dns_records : r.type != "TXT" || (
    length(r.value) >= 1 && length(r.value) <= 255 && can(regex("^[ -~]+$", r.value)))])
    error_message = "TXT 값은 255자 이하의 출력 가능한 ASCII만 됩니다."
  }

  validation {
    condition     = alltrue([for name, r in var.dns_records : r.ttl == floor(r.ttl) && r.ttl >= 60 && r.ttl <= 86400])
    error_message = "ttl은 60 이상 86400 이하의 정수입니다."
  }
}
