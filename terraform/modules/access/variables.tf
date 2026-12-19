variable "name_prefix" {
  description = "자원 이름 앞머리(핵심 root의 project_name)"
  type        = string
}

variable "aws_region" {
  description = "AWS 리전"
  type        = string
}

variable "account_id" {
  description = "AWS 계정 ID(정책 ARN을 이 계정으로 좁힌다)"
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "account_id는 숫자 12자리여야 합니다."
  }
}

variable "vpc_id" {
  description = "bastion SG를 둘 VPC"
  type        = string
}

variable "bastion_subnet_id" {
  description = "bastion을 둘 공인 서브넷(요청자 공인 IP에서 SSH로 들어온다)"
  type        = string
}

variable "rds_security_group_id" {
  description = "RDS SG. bastion SG의 5432 출구 대상"
  type        = string
}

variable "rds_hosts" {
  description = "요청자 터널이 열 수 있는 RDS 주소(sshd PermitOpen). 이 주소의 5432 말고는 열 수 없다. 순서는 [기본, 읽기 복제본](접속 정보 endpoint.tf가 이 순서로 이름 붙임)"
  type        = list(string)

  validation {
    condition     = length(var.rds_hosts) > 0 && alltrue([for h in var.rds_hosts : can(regex("^[A-Za-z0-9.-]+$", h))])
    error_message = "rds_hosts는 비어 있지 않은 호스트 이름 목록이어야 합니다."
  }
}

variable "bastion_enabled" {
  description = "bastion을 켤지. 기본 꺼짐(결정 ㉯). 켜고 끄는 것은 사용자 터미널 apply(결정 1)"
  type        = bool
  default     = false
}

variable "bastion_instance_type" {
  description = "bastion 인스턴스 종류. AMI가 arm64라 t4g만 받는다"
  type        = string
  default     = "t4g.nano"

  validation {
    condition     = can(regex("^t4g\\.(nano|micro|small)$", var.bastion_instance_type))
    error_message = "bastion_instance_type은 t4g.nano, t4g.micro, t4g.small 중 하나여야 합니다(arm64 AMI)."
  }
}

variable "bastion_ami_parameter" {
  description = "AL2023 arm64 AMI의 AWS 공개 SSM 파라미터(bastion 타이머는 이 AMI의 python3.9·aws CLI v2를 쓴다)"
  type        = string
  default     = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

variable "oidc_provider_arn" {
  description = "GitHub OIDC 공급자 ARN(terraform/github-oidc 소유)"
  type        = string
}

variable "github_repository" {
  description = "플랫폼 저장소 owner/name(job_workflow_ref 조건)"
  type        = string
}

variable "github_repo_path" {
  description = "사용자 지정 sub 형식의 저장소 부분: owner@owner_id/repo@repo_id"
  type        = string
}

variable "github_repo_id" {
  description = "플랫폼 저장소 숫자 ID(repository_id 조건)"
  type        = string
}

variable "apply_environment" {
  description = "부여 함수를 부를 수 있는 GitHub 환경(필수 승인자·main만, 6-2c에서 사용자가 만듦)"
  type        = string
  default     = "access-apply"
}

variable "apply_workflow" {
  description = "부여 함수를 부를 수 있는 workflow 경로(6-2c)"
  type        = string
  default     = ".github/workflows/access-apply.yml"
}

variable "schedule_group_name" {
  description = "회수 1회 예약 그룹. 부여 함수의 ACCESS_SCHEDULE_GROUP"
  type        = string
  default     = "ops-access"
}

variable "grant_log_group_name" {
  description = "부여 함수 로그 그룹. 상시 root(terraform/github-oidc)가 만든다: 핵심 인프라를 끄고 켜도 감사 기록이 남게(6-2c 결정 A)"
  type        = string
  default     = "/ops/access/grant"

  validation {
    condition     = can(regex("^/ops/access/[a-z-]+$", var.grant_log_group_name))
    error_message = "로그 그룹은 /ops/access/ 아래 이름이어야 합니다."
  }
}

variable "alarm_actions" {
  description = "회수 실패(실패 큐에 메시지) 알람의 알림 대상 ARN. 비면 알람 상태만 남고 ops-sweep이 읽는다(6-2c)"
  type        = list(string)
  default     = []
}

# ---------- DB 전용 함수(6-2e, db.tf) ----------
variable "db_subnet_ids" {
  description = "DB 전용 함수가 붙는 사설 서브넷(RDS와 같은 VPC). 인터넷 길은 필요 없다(IAM 토큰 서명은 로컬 계산)"
  type        = list(string)

  validation {
    condition     = length(var.db_subnet_ids) > 0 && alltrue([for s in var.db_subnet_ids : can(regex("^subnet-[0-9a-f]+$", s))])
    error_message = "db_subnet_ids는 subnet-로 시작하는 id가 하나 이상이어야 합니다."
  }
}

variable "db_hosts" {
  description = "RDS 기본·읽기 복제본 주소. DB 전용 함수가 TLS verify-full로 이 이름에 붙는다"
  type        = object({ primary = string, replica = string })

  validation {
    condition     = alltrue([for h in [var.db_hosts.primary, var.db_hosts.replica] : can(regex("^[a-z0-9][a-z0-9.-]+[a-z0-9]$", h))]) && var.db_hosts.primary != var.db_hosts.replica
    error_message = "db_hosts는 서로 다른 DNS 이름 두 개여야 합니다."
  }
}

variable "db_resource_ids" {
  description = "RDS 기본·읽기 복제본의 DbiResourceId(rds-db:connect 자원 ARN에 쓴다)"
  type        = object({ primary = string, replica = string })

  validation {
    condition     = alltrue([for r in [var.db_resource_ids.primary, var.db_resource_ids.replica] : can(regex("^db-[A-Z0-9]+$", r))])
    error_message = "db_resource_ids는 db-로 시작하는 DbiResourceId여야 합니다."
  }
}

variable "db_name" {
  description = "접속할 데이터베이스 이름"
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9_]{0,62}$", var.db_name))
    error_message = "db_name은 소문자 식별자여야 합니다."
  }
}

variable "db_admin_user" {
  description = "관리 계정(IAM 로그인 전용, ops/access/sql/first-time.sql이 만든다). op_로 시작하면 안 된다(op_는 요청 계정)"
  type        = string
  default     = "ops_access_admin"

  validation {
    condition     = can(regex("^[a-z][a-z0-9_]{0,62}$", var.db_admin_user)) && !startswith(var.db_admin_user, "op_")
    error_message = "db_admin_user는 op_가 아닌 소문자 식별자여야 합니다."
  }
}

variable "db_log_group_name" {
  description = "DB 전용 함수 셋의 로그 그룹. 상시 root(terraform/github-oidc)가 만든다(감사 기록 유지)"
  type        = string
  default     = "/ops/access/db"

  validation {
    condition     = can(regex("^/ops/access/[a-z-]+$", var.db_log_group_name))
    error_message = "로그 그룹은 /ops/access/ 아래 이름이어야 합니다."
  }
}

# ---------- ops-exec(비공개) 역할 두 개(6-2c) ----------
# ops-exec에는 환경 승인이 없다. 그래서 IP 등록(승인 전 자동)과 결과 확인, fail-closed 회수·정리만 준다.
# 규칙 추가 권한은 없다(부여 함수만). 각 역할은 ops-exec main의 workflow 파일 하나에만 묶는다.
variable "ops_exec_repository" {
  description = "ops-exec 저장소 owner/repo(job_workflow_ref 앞부분)"
  type        = string
}

variable "ops_exec_repo_path" {
  description = "ops-exec OIDC sub 앞부분의 owner@id/repo@id(저장소 sub 형식이 고정 형식이다)"
  type        = string
}

variable "ops_exec_repo_id" {
  description = "ops-exec 저장소 숫자 ID"
  type        = string
}

variable "ops_exec_access_workflow" {
  description = "IP·공개키 등록과 부여 결과 확인을 하는 ops-exec workflow"
  type        = string
  default     = ".github/workflows/ops-access.yml"
}

variable "ops_exec_sweep_workflow" {
  description = "승인 기록 대조·실패 큐 비우기·표지 정리를 하는 ops-exec workflow"
  type        = string
  default     = ".github/workflows/ops-sweep.yml"
}
