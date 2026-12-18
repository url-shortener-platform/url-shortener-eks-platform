# ---------- bastion(기본 꺼짐) ----------
# 요청자는 공인 IP에서 SSH로 들어와 RDS 주소의 5432로만 터널을 연다(셸 없음, sshd PermitOpen).
# 1분 타이머(ops/access/bastion_timer.py)가 근거 없는 규칙을 지우고, 살아 있는 규칙 없는 요청 계정을 잠그고 세션을 끊는다.
# 관리 입구(키 쌍·SSM 세션)는 두지 않는다. 고칠 일이 있으면 끄고 다시 켠다.

# bastion 역할: 자기 SG 규칙의 조회·삭제(결정 3 수정)와 요청 번호별 공개키 읽기(6-2c). IP 등록 값은 못 읽는다.
resource "aws_iam_role" "bastion" {
  name        = "${var.name_prefix}-access-bastion"
  description = "ops access bastion timer: read and revoke rules of its own SG, read per-request public keys"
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
    ], local.guard_statements)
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
  timer_config = jsonencode({
    region       = var.aws_region
    group_id     = aws_security_group.bastion.id
    core_sources = []
  })

  # 파일을 먼저 쓰고(write_files는 runcmd보다 앞 단계) 타이머는 runcmd 마지막에 켠다.
  # 인스턴스에는 gzip으로 넣는다(EC2 user data 16KB 한도, cloud-init이 풀어 읽음). 원문은 출력 bastion_user_data.
  bastion_user_data = templatefile("${path.module}/bastion-cloud-init.yaml.tftpl", {
    rules_py     = file("${local.code_dir}/access_rules.py")
    timer_py     = file("${local.code_dir}/bastion_timer.py")
    timer_config = local.timer_config
    permit_open  = join(" ", [for h in var.rds_hosts : "${h}:5432"])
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

  # IMDSv2만, 홉 1: 인스턴스 밖(터널 너머 포함)에서 역할 자격을 꺼내지 못한다.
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

  # 켜 둔 동안 새 AMI가 나와도 바꾸지 않는다. 껐다 켜면 그때의 최신 AMI로 만든다.
  lifecycle {
    ignore_changes = [ami]
  }
}
