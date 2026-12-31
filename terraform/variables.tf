# Terraform에서 사용할 변수 선언 파일

variable "aws_region" {
  description = "AWS 리전"
  type        = string
  default     = "ap-northeast-2"
}

variable "expected_account_id" {
  description = "Terraform 실행을 허용할 AWS 계정 ID"
  type        = string
  default     = "716174522908"

  validation {
    condition     = can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "expected_account_id는 숫자 12자리여야 합니다."
  }
}

variable "eks_admin_principal_arn" {
  description = "EKS 관리자 접근 항목에 등록할 같은 계정의 IAM 사용자 또는 역할 ARN"
  type        = string
  default     = "arn:aws:iam::716174522908:user/IAM-jounghyeon"

  validation {
    condition     = can(regex("^arn:aws:iam::${var.expected_account_id}:(user|role)/[A-Za-z0-9+=,.@_/-]+$", var.eks_admin_principal_arn))
    error_message = "eks_admin_principal_arn은 expected_account_id와 같은 계정의 IAM 사용자 또는 역할이어야 합니다."
  }
}

variable "enable_project_operator" {
  description = "새 계정에서 프로젝트 전용 IAM 사용자와 EKS 관리자 접근 항목 생성 여부"
  type        = bool
  default     = false
}

variable "project_name" {
  description = "프로젝트 이름 - 리소스의 prefix로 사용"
  type        = string
  default     = "urlshortener"
}

# 실습 환경은 운영과 별도 state 및 project_name을 사용한다.
variable "environment" {
  description = "리소스 보존 정책을 적용할 환경 (production 또는 practice)"
  type        = string
  default     = "production"

  validation {
    condition     = contains(["production", "practice"], var.environment)
    error_message = "environment는 production 또는 practice여야 합니다."
  }
}

variable "vpc_cidr" {
  description = "VPC CIDR 블록"
  type        = string
  default     = "10.0.0.0/16"
}

variable "availability_zones" {
  description = "사용할 가용 영역 목록"
  type        = list(string)
  default     = ["ap-northeast-2a", "ap-northeast-2c"]
}

variable "eks_cluster_version" {
  description = "EKS Kubernetes 버전"
  type        = string
  default     = "1.35"
}

variable "node_instance_type" {
  description = "EKS Worker Node EC2 인스턴스 타입"
  type        = string
  default     = "t3.large"
}

# terraform apply 시 생성되는 노드 수
variable "node_desired_size" {
  description = "NodeGroup 기본 노드 수"
  type        = number
  default     = 3
}

# 스케일 다운 시 보장되는 최소 노드 수
variable "node_min_size" {
  description = "NodeGroup 최소 노드 수"
  type        = number
  default     = 1
}

# 스케일 업 시 보장되는 최대 노드 수
variable "node_max_size" {
  description = "NodeGroup 최대 노드 수"
  type        = number
  default     = 4
}

variable "db_password" {
  description = "신규 RDS 생성 또는 스냅샷 복원 후 회전에 필요한 master(user=postgres) 비밀번호"
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null

  validation {
    condition     = var.rds_restore_snapshot_identifier == null ? (var.db_password != null && var.db_password_rotation_version != null) : ((var.db_password == null) == (var.db_password_rotation_version == null))
    error_message = "신규 DB 생성에는 비밀번호와 회전 버전이 필요하고 스냅샷 복원 후 회전에는 두 값을 함께 지정해야 합니다."
  }
}

variable "db_password_rotation_version" {
  description = "신규 RDS 생성 또는 스냅샷 복원 후 회전에 필요한 master 비밀번호 회전 버전"
  type        = number
  default     = null

  validation {
    condition     = var.db_password_rotation_version == null || (var.db_password_rotation_version >= 1 && floor(var.db_password_rotation_version) == var.db_password_rotation_version)
    error_message = "db_password_rotation_version은 null 또는 1 이상의 정수여야 합니다."
  }
}

variable "rds_restore_snapshot_identifier" {
  description = "새 계정에서 이미 복사해 소유한 RDS 수동 스냅샷 이름. null이면 신규 DB 생성"
  type        = string
  default     = null

  validation {
    condition     = var.rds_restore_snapshot_identifier == null || can(regex("^[a-z][a-z0-9-]{0,254}$", var.rds_restore_snapshot_identifier))
    error_message = "rds_restore_snapshot_identifier는 같은 계정의 스냅샷 이름만 허용합니다."
  }
}

# AI 수정 허용 설정 값(ops-agent 설계 T1). 값은 surface.auto.tfvars.json에 두고,
# 검증은 modules/surface가 한다. 범위·허용 목록은 ops/catalog.yaml과 같다.
variable "rds_instance_class" {
  description = "RDS Primary·Replica 인스턴스 종류(surface.auto.tfvars.json)"
  type        = string
}

variable "rds_allocated_storage" {
  description = "RDS 초기 저장공간 GB(surface.auto.tfvars.json)"
  type        = number
}

# RDS 변경을 바로 적용할지(ops-agent T1). 평소에는 false: 다음 유지 관리 시간에 적용한다.
# AWS 세션에서 T1을 할 때만, DB를 만드는 첫 apply부터 TF_VAR_rds_apply_immediately=true로 켠다. 파일에 적어 두지 않는다.
# DB를 만든 뒤에 켜면 바꿀 것이 없는 Replica에도 이 값만 바뀐 수정 요청이 나간다.
# 켜면 미뤄 둔 다른 RDS 변경도 함께 바로 적용된다. 재시작이 필요한 변경(인스턴스 종류 등)이면 연결이 끊긴다.
variable "rds_apply_immediately" {
  description = "RDS Primary·Replica 변경을 유지 관리 시간까지 미루지 않고 바로 적용할지"
  type        = bool
  default     = false
  nullable    = false
}

# 접근 bastion(ops-agent 6단계-2b). 기본 꺼짐. 켤 때만 시간당 비용(인스턴스·공인 IPv4)이 붙는다.
variable "access_bastion_enabled" {
  description = "접근 bastion을 켤지(modules/access). 켜고 끄기는 사용자 터미널 apply"
  type        = bool
  default     = false
}

# 관리형 캐시(ops-agent T4). 기본 꺼짐. 켜면 노드 2대 요금이 월 약 $28 붙는다(서울, cache.t4g.micro).
variable "cache_enabled" {
  description = "ElastiCache를 만들지(modules/cache). 켜고 끄기는 사용자 터미널 apply"
  type        = bool
  default     = false
  nullable    = false
}
