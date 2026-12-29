# AI 수정 허용 설정 값의 검증(ops-agent 설계 G7). 값은 surface.auto.tfvars.json.
module "surface" {
  source = "./modules/surface"

  rds_instance_class    = var.rds_instance_class
  rds_allocated_storage = var.rds_allocated_storage
}

# --- Security Group -----------------------
# EKS 노드에서만 5432 포트로 접근 허용
resource "aws_security_group" "rds" {
  name        = "${var.project_name}-rds-sg"
  description = "RDS PostgreSQL - Allow access from EKS nodes only"
  vpc_id      = module.vpc.vpc_id

  # 인바운드 규칙 - EKS 노드에서만 허용 규칙 생성
  ingress {
    description     = "PostgreSQL from EKS nodes"
    from_port       = 5432 # 허용할 포트 시작
    to_port         = 5432 # 허용할 포트 끝
    protocol        = "tcp"
    security_groups = [module.eks.node_security_group_id] # RDS SG에서 TCP 5432 인바운드를 ‘EKS 노드 SG’라는 소스에만 허용해서 접근 대상을 EKS로 한정한다는 의미.
  }

  # 접근 bastion(ops-agent 6단계-2b)에서 오는 5432. 고정 규칙이다. bastion이 꺼져 있으면 오는 연결이 없다.
  # 요청자는 bastion에서 RDS 주소의 5432로만 터널을 열 수 있다(bastion sshd PermitOpen).
  # SG 설명은 그대로 둔다(설명을 바꾸면 SG가 교체된다).
  ingress {
    description     = "PostgreSQL from ops access bastion"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [module.access.bastion_security_group_id]
  }

  # 접근 DB 전용 함수(ops-agent 6단계-2e, VPC 안 Lambda)에서 오는 5432. 관리 계정으로 요청 계정을 만들고 닫는다.
  ingress {
    description     = "PostgreSQL from ops access DB functions"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [module.access.db_function_security_group_id]
  }

  # 아웃바운드 규칙: RDS에서 모든 포트로 외부로 접근 허용
  egress {
    from_port   = 0 # 모든 포트
    to_port     = 0
    protocol    = "-1" # 모든 프로토콜
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "${var.project_name}-rds-sg" }
}

# --- Enhanced Monitoring IAM Role ---------------------
resource "aws_iam_role" "rds_enhanced_monitoring" {
  name = "${var.project_name}-rds-enhanced-monitoring"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "monitoring.rds.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "rds_enhanced_monitoring" {
  role       = aws_iam_role.rds_enhanced_monitoring.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}

# --- RDS Primary --------------------------
# terraform-aws-modules/rds: Subnet Group · Parameter Group · DB Instance 통합 생성
module "rds" {
  source  = "terraform-aws-modules/rds/aws"
  version = "7.2.0"

  identifier = "${var.project_name}-postgres"

  # 계정 이전에서는 새 계정이 소유한 복사본 스냅샷으로만 복원한다.
  snapshot_identifier = var.rds_restore_snapshot_identifier

  # 엔진
  engine         = "postgres"
  engine_version = "17.9"

  # 인스턴스 스펙 & 스토리지
  instance_class        = module.surface.rds_instance_class
  allocated_storage     = module.surface.rds_allocated_storage # 초기(surface.auto.tfvars.json)
  max_allocated_storage = 100                                  # 자동 확장 상한
  storage_type          = "gp3"
  storage_encrypted     = true

  # DB
  db_name  = var.rds_restore_snapshot_identifier == null ? "urldb" : null
  username = var.rds_restore_snapshot_identifier == null ? "postgres" : null
  port     = 5432
  # Read Replica를 사용하기 위해 Secrets Manager 자동관리(ManageMasterUserPassword)는 비활성화
  manage_master_user_password = false
  # 스냅샷 복원 시 두 입력은 null, 복원 후 회전할 때는 새 값과 증가한 버전을 함께 전달한다.
  password_wo         = var.db_password
  password_wo_version = var.db_password_rotation_version

  iam_database_authentication_enabled = true # IAM 인증 -> 일반 계정 사용자를 위한 접근 방법

  # 네트워크
  # DB Subnet Group을 명시적으로 생성/사용해서 "기본 VPC"로 떨어지는 것을 방₩지
  create_db_subnet_group = true
  subnet_ids             = module.vpc.private_subnets # EKS와 동일한 private subnet
  vpc_security_group_ids = [aws_security_group.rds.id]
  publicly_accessible    = false # 인터넷 노출 금지

  # Parameter Group
  # pg_stat_statements: 느린 쿼리 분석용
  family                 = "postgres17"
  create_db_option_group = false

  parameters = [
    {
      name         = "shared_preload_libraries"
      value        = "pg_stat_statements" # 
      apply_method = "pending-reboot"     # 파라미터 변경이 재부팅 후 적용되도록 설정
    },
    {
      name         = "pg_stat_statements.track"
      value        = "ALL" # 모든 쿼리 추적 (top: 상위 쿼리만)
      apply_method = "pending-reboot"
    }
  ]

  # 백업
  backup_retention_period = 7             # 백업 보관 기간
  backup_window           = "03:00-04:00" # 백업 시작 시간 설정

  # 유지보수 윈도우: AWS가 RDS에 패치, 업그레이드, 설정 변경 등을 적용하는 시간대 설정
  maintenance_window = "sun:18:00-sun:19:00"
  # 기본 false면 저장공간 변경 등을 위 시간까지 미룬다. T1을 하는 세션에서만 켠다(variables.tf).
  apply_immediately = var.rds_apply_immediately

  # Enhanced Monitoring: RDS 인스턴스가 올라가 있는 EC2 호스트의 메트릭 수집 / 대상: OS
  monitoring_interval = 60                                       # 메트릭 수집 간격 설정
  monitoring_role_arn = aws_iam_role.rds_enhanced_monitoring.arn # 메트릭 수집 대상

  # Performance insights: RDS에서 어떤 쿼리가 DB를 얼마나 점유하고 있는지 시각화 / 대상: DB 엔진 내부
  performance_insights_enabled          = true
  performance_insights_retention_period = 7 # 보관 기간

  # CloudWatch 로그 내보내기
  enabled_cloudwatch_logs_exports = ["postgresql", "upgrade"]

  # Primary 장애 시 Standby로 자동 장애조치한다. Standby는 읽기 트래픽을 처리하지 않는다.
  multi_az = true

  # 운영 DB는 보호를 해제하고 별도 apply한 뒤에만 삭제할 수 있다.
  deletion_protection = var.environment == "production"

  # 운영 DB를 삭제할 때 final snapshot을 남긴다. 실습 환경은 정리할 수 있다.
  # final_snapshot_identifier_prefix는 삭제마다 충돌하지 않는 식별자를 생성한다.
  skip_final_snapshot              = var.environment != "production"
  final_snapshot_identifier_prefix = "${var.project_name}-postgres-final-snapshot"

  tags = { Name = "${var.project_name}-postgres-primary" }
}

# --- RDS Read Replica ---------------------
# Read Replica는 읽기 확장용이며 Primary 장애 시 자동 승격되지 않는다.
# Multi-AZ Standby가 write endpoint의 자동 장애조치를 담당한다.
# Read Replica를 수동 승격하는 비상 복구에서는 DATABASE_URL 변경, Pod rollout,
# 새 Read Replica 생성, Terraform state 정리가 필요하다.

# replicate_source_db 한 줄이 Primary → Replica 복제를 설정
module "rds_replica" {
  source  = "terraform-aws-modules/rds/aws"
  version = "7.2.0"

  identifier = "${var.project_name}-postgres-replica"

  # Subnet group을 지정하는 경우, AWS 제약상 replicate_source_db는 identifier가 아니라 ARN이어야 함
  replicate_source_db = module.rds.db_instance_arn

  instance_class = module.surface.rds_instance_class
  storage_type   = "gp3"

  # Replica의 실제 운영 정책을 명시해 Primary와 동일한 인증·용량 확장 기준을 유지한다.
  iam_database_authentication_enabled = true
  max_allocated_storage               = 100

  vpc_security_group_ids = [aws_security_group.rds.id]

  # Replica도 동일 VPC(private subnet)에서 Subnet Group을 명시적으로 생성/사용
  create_db_subnet_group = true
  subnet_ids             = module.vpc.private_subnets
  # Replica 전용 Parameter Group을 생성하지 않는다.
  # 별도 parameter_group_name을 지정하지 않으면 AWS가 Source DB의 설정을 사용한다.
  create_db_parameter_group = false

  # PostgreSQL은 별도 Option Group이 필요하지 않으므로 생성하지 않는다.
  create_db_option_group = false

  # Primary와 같은 때 적용한다(인스턴스 종류는 두 DB에 함께 들어간다).
  apply_immediately = var.rds_apply_immediately

  # 백업
  backup_retention_period = 0 # 비활성화

  # 삭제 시 백업
  skip_final_snapshot = true

  tags = { Name = "${var.project_name}-postgres-replica" }
}
