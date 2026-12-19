# ---------- bastion(기본 꺼짐) ----------
# 요청자는 공인 IP에서 SSH로 들어와 읽기 복제본의 5432로만 터널을 연다(sshd PermitOpen·키 줄 permitopen=, 기본(primary) 없음).
# 명령 없이 접속하면 로그인 셸(ops/access/db_token.py)이 자기 DB 계정 op_<8자리>의 IAM 토큰(15분)만 출력한다. 셸은 없다(6-2e-2).
# 1분 타이머(ops/access/bastion_timer.py)가 근거 없는 규칙을 지우고, 살아 있는 규칙 없는 요청 계정을 잠그고 세션을 끊는다.
# 관리 입구(키 쌍·SSM 세션)는 두지 않는다. 고칠 일이 있으면 끄고 다시 켠다.

# bastion 역할: 자기 SG 규칙의 조회·삭제(결정 3 수정)와 요청 번호별 공개키 읽기(6-2c). IP 등록 값은 못 읽는다.
# 6-2e-2: 읽기 복제본의 요청 DB 사용자(op_<8자리>)로 IAM 토큰 서명. 호스트 키 쓰기는 아래 별도 정책(지금 인스턴스만).
resource "aws_iam_role" "bastion" {
  name        = "${var.name_prefix}-access-bastion"
  description = "ops access bastion: revoke rules of its own SG, read per-request public keys, sign replica op_ DB tokens, publish its host key"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "bastion" {
  name = "revoke-own-sg-rules"
  role = aws_iam_role.bastion.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid      = "DescribeRules"
        Effect   = "Allow"
        Action   = "ec2:DescribeSecurityGroupRules"
        Resource = "*"
      },
      {
        Sid      = "RevokeRuleInOwnSg"
        Effect   = "Allow"
        Action   = "ec2:RevokeSecurityGroupIngress"
        Resource = local.sg_arn
      },
      {
        Sid      = "ReadRequestKeys"
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "${local.param_arn}/ops/access/key/*"
      },
      {
        # 토큰 스크립트(요청 계정의 로그인 셸)가 그 계정의 op_<8자리>로 서명한다. 읽기 복제본만, op_ 뒤 정확히 8자만(? 8개).
        # 기본(primary)·관리 계정(ops_access_admin)은 없다. 요청자는 셸이 없어 스크립트가 uid로 정한 이름 말고는 서명시키지 못한다.
        Sid      = "ConnectAsRequestUserOnReplicaOnly"
        Effect   = "Allow"
        Action   = "rds-db:connect"
        Resource = local.bastion_db_user_arn
      },
    ], local.guard_statements)
  })
}

# 부팅 때 자기 공개 호스트 키를 인스턴스 id와 함께 쓴다(결정 3A). 이 파라미터 하나, 그리고 지금 bastion 인스턴스의 자격으로만.
# 옛 bastion에서 빼낸 역할 자격은 만료 전까지 밖에서도 쓸 수 있어, 새 bastion의 키 기록을 위조할 수 있다(6-2e-2 검토).
# ec2:SourceInstanceARN은 인스턴스 역할 자격에 묶인 값이라 다른 곳에서 써도 원래 인스턴스 ARN이 실린다.
# 인스턴스를 만든 뒤에 붙으므로 첫 부팅의 쓰기는 잠시 거절될 수 있다(유닛이 30초마다 다시 돈다). 다른 역할은 이 파라미터에 못 쓴다.
resource "aws_iam_role_policy" "bastion_hostkey" {
  count = var.bastion_enabled ? 1 : 0
  name  = "publish-own-host-key"
  role  = aws_iam_role.bastion.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "PublishOwnHostKeyFromThisInstanceOnly"
      Effect    = "Allow"
      Action    = "ssm:PutParameter"
      Resource  = "${local.param_arn}${local.hostkey_param_name}"
      Condition = { StringEquals = { "ec2:SourceInstanceARN" = aws_instance.bastion[0].arn } }
    }]
  })
}

resource "aws_iam_instance_profile" "bastion" {
  name = "${var.name_prefix}-access-bastion"
  role = aws_iam_role.bastion.name
}

data "aws_ssm_parameter" "bastion_ami" {
  count = var.bastion_enabled ? 1 : 0
  name  = var.bastion_ami_parameter
}

locals {
  # 타이머 설정. core_sources는 비워 둔다: bastion SG에는 핵심 인프라 고정 ingress가 없다
  # (RDS←bastion 고정 규칙은 RDS SG 쪽에 있다). 여기에 SG가 빠진 채 고정 ingress를 더하면 타이머가 1분 안에 지운다.
  # db_replica_host(6-2e-2): 키 줄 permitopen=과 토큰 스크립트의 서명 주소. 없거나 RDS 이름이 아니면 타이머가 모두 잠근다.
  timer_config = jsonencode({
    region          = var.aws_region
    group_id        = aws_security_group.bastion.id
    core_sources    = []
    db_replica_host = var.db_hosts.replica
  })

  # 요청 DB 사용자 IAM 로그인 자원: 읽기 복제본의 op_ + 8자(IAM ? 와일드카드는 한 글자).
  bastion_db_user_arn = "arn:aws:rds-db:${var.aws_region}:${var.account_id}:dbuser:${var.db_resource_ids.replica}/op_????????"

  # 파일을 먼저 쓰고(write_files는 runcmd보다 앞 단계) 타이머는 runcmd 마지막에 켠다.
  # 인스턴스에는 gzip으로 넣는다(EC2 user data 16KB 한도, cloud-init이 풀어 읽음). 원문은 출력 bastion_user_data.
  bastion_user_data = templatefile("${path.module}/bastion-cloud-init.yaml.tftpl", {
    rules_py       = file("${local.code_dir}/access_rules.py")
    timer_py       = file("${local.code_dir}/bastion_timer.py")
    token_py       = file("${local.code_dir}/db_token.py")
    timer_config   = local.timer_config
    permit_open    = "${var.db_hosts.replica}:5432"
    forced_command = "ops-access-token" # bastion_timer.FORCED_COMMAND·db_token.FORCED와 같아야 한다
  })
}

resource "aws_instance" "bastion" {
  count = var.bastion_enabled ? 1 : 0

  ami                         = data.aws_ssm_parameter.bastion_ami[0].insecure_value
  instance_type               = var.bastion_instance_type
  subnet_id                   = var.bastion_subnet_id
  vpc_security_group_ids      = [aws_security_group.bastion.id]
  associate_public_ip_address = true
  iam_instance_profile        = aws_iam_instance_profile.bastion.name
  user_data_base64            = base64gzip(local.bastion_user_data)
  user_data_replace_on_change = true

  # IMDSv2만, 홉 1: 컨테이너 등 한 홉 너머에서 역할 자격을 꺼내지 못한다. 터널은 bastion 자신에서 나가므로 홉으로는 못 막는다:
  # 터널로 IMDS(169.254.169.254)에 닿지 못하게 하는 것은 sshd PermitOpen과 키 줄 permitopen=(복제본 5432만) 두 겹이다.
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    encrypted             = true
    volume_type           = "gp3"
    delete_on_termination = true
  }

  # 버스트 크레딧을 넘겨 쓴 요금이 붙지 않게.
  credit_specification {
    cpu_credits = "standard"
  }

  tags = { Name = "${var.name_prefix}-access-bastion" }

  # 호스트 키 파라미터가 먼저 있어야 부팅 때 덮어쓴다(bastion이 먼저 만들면 terraform 생성이 충돌한다).
  depends_on = [aws_ssm_parameter.hostkey]

  # 켜 둔 동안 새 AMI가 나와도 바꾸지 않는다. 껐다 켜면 그때의 최신 AMI로 만든다.
  lifecycle {
    ignore_changes = [ami]
  }
}
