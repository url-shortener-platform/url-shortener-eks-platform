data "aws_partition" "this" {}

# 하위 존은 terraform/dns/zone이 먼저 만든다. 역할 권한은 이 존 하나로만 좁힌다.
data "aws_route53_zone" "sub" {
  name         = var.zone_name
  private_zone = false
}

locals {
  issuer    = "token.actions.githubusercontent.com"
  repo_path = "${var.github_owner}@${var.github_owner_id}/${var.github_repo}@${var.github_repo_id}"
  # 일반 workflow의 job_workflow_ref는 "<owner>/<repo>/<경로>@<ref>" 형식으로 본다(AWS·GitHub 문서 예시).
  # 실제 값은 oidc-claims 시험으로 확인하고, 다르면 job_workflow_ref_override로 바꾼다(README 3).
  job_workflow_ref = var.job_workflow_ref_override != "" ? var.job_workflow_ref_override : "${var.github_owner}/${var.github_repo}/${var.apply_workflow}@refs/heads/main"

  zone_arn     = "arn:${data.aws_partition.this.partition}:route53:::hostedzone/${data.aws_route53_zone.sub.zone_id}"
  bucket_arn   = "arn:${data.aws_partition.this.partition}:s3:::${var.state_bucket}"
  state_arn    = "${local.bucket_arn}/${var.records_state_key}"
  lock_arn     = "${local.state_arn}.tflock"
  alias_params = "arn:${data.aws_partition.this.partition}:ssm:${var.aws_region}:${var.expected_account_id}:parameter${var.alias_parameter_prefix}*"

  # 두 역할 공통 신뢰 조건: 이 저장소(ID), main의 apply.yml, AWS STS용 토큰.
  # AWS STS는 2026-01부터 GitHub 클레임(job_workflow_ref·repository_id·ref·environment)을 조건 키로 검증한다.
  # 저장소 전체의 sub 형식(사용자 지정)은 바꾸지 않는다. 바꾸면 기존 역할(ECR push, ai-ops-*)의 sub가 모두 달라진다.
  common_conditions = {
    "${local.issuer}:aud"              = "sts.amazonaws.com"
    "${local.issuer}:repository_id"    = var.github_repo_id
    "${local.issuer}:ref"              = "refs/heads/main"
    "${local.issuer}:job_workflow_ref" = local.job_workflow_ref
  }
}

# 계정에 하나뿐인 GitHub OIDC 공급자. 핵심 root에서 옮겨 왔다(핵심 root는 removed 블록으로 놓아준다).
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://${local.issuer}"
  client_id_list = ["sts.amazonaws.com"]

  tags = { Name = "urlshortener-github-oidc" }
}

# ---------- gha-plan: 승인 전 plan(읽기만) ----------
# 환경 없는 job이 main의 apply.yml에서 돌 때만. state는 읽기만 하므로 plan은 -lock=false로 돈다.
data "aws_iam_policy_document" "plan_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.issuer}:sub"
      values   = ["repo:${local.repo_path}:ref:refs/heads/main"]
    }
    dynamic "condition" {
      for_each = local.common_conditions
      content {
        test     = "StringEquals"
        variable = condition.key
        values   = [condition.value]
      }
    }
  }
}

data "aws_iam_policy_document" "read" {
  statement {
    sid       = "FindZone"
    actions   = ["route53:ListHostedZones", "route53:ListHostedZonesByName"]
    resources = ["*"]
  }
  statement {
    sid       = "ReadSubZone"
    actions   = ["route53:GetHostedZone", "route53:ListResourceRecordSets", "route53:ListTagsForResource"]
    resources = [local.zone_arn]
  }
  statement {
    sid       = "ReadAliasTargets"
    actions   = ["ssm:GetParameter"]
    resources = [local.alias_params]
  }
  statement {
    sid       = "ListRecordsState"
    actions   = ["s3:ListBucket"]
    resources = [local.bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = [var.records_state_key, "${var.records_state_key}.tflock"]
    }
  }
  statement {
    sid       = "ReadRecordsState"
    actions   = ["s3:GetObject"]
    resources = [local.state_arn]
  }
}

resource "aws_iam_role" "plan" {
  name = "urlshortener-gha-dns-plan"
  # IAM 설명은 ASCII만 받는다(12-10 apply에서 한글 설명이 ValidationError).
  description          = "Stage 4 apply.yml pre-approval plan: read ops.bidservice.store records only"
  assume_role_policy   = data.aws_iam_policy_document.plan_trust.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "plan" {
  name   = "read-sub-zone"
  role   = aws_iam_role.plan.id
  policy = data.aws_iam_policy_document.read.json
}

# ---------- gha-dns: 화면 승인 뒤 apply(하위 존 레코드만) ----------
# dns-apply 환경(필수 승인자·main만)에 묶인 job이 main의 apply.yml에서 돌 때만.
data "aws_iam_policy_document" "dns_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.issuer}:sub"
      values   = ["repo:${local.repo_path}:environment:${var.apply_environment}"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.issuer}:environment"
      values   = [var.apply_environment]
    }
    dynamic "condition" {
      for_each = local.common_conditions
      content {
        test     = "StringEquals"
        variable = condition.key
        values   = [condition.value]
      }
    }
  }
}

data "aws_iam_policy_document" "write" {
  source_policy_documents = [data.aws_iam_policy_document.read.json]

  # 하위 존 안의 A·CNAME·TXT만. 존의 NS·SOA(존 이름 그 자체)는 바꾸지 못한다.
  statement {
    sid       = "ChangeRecordsInSubZone"
    actions   = ["route53:ChangeResourceRecordSets"]
    resources = [local.zone_arn]
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "route53:ChangeResourceRecordSetsRecordTypes"
      values   = ["A", "CNAME", "TXT"]
    }
    condition {
      test     = "ForAllValues:StringNotEquals"
      variable = "route53:ChangeResourceRecordSetsNormalizedRecordNames"
      values   = [var.zone_name]
    }
  }
  statement {
    sid       = "WaitForChange"
    actions   = ["route53:GetChange"]
    resources = ["arn:${data.aws_partition.this.partition}:route53:::change/*"]
  }
  statement {
    sid       = "WriteRecordsStateAndLock"
    actions   = ["s3:PutObject", "s3:DeleteObject"]
    resources = [local.state_arn, local.lock_arn]
  }
  statement {
    sid       = "ReadLock"
    actions   = ["s3:GetObject"]
    resources = [local.lock_arn]
  }
}

resource "aws_iam_role" "dns" {
  name                 = "urlshortener-gha-dns-apply"
  description          = "Stage 4 apply.yml after screen approval: change ops.bidservice.store A/CNAME/TXT only"
  assume_role_policy   = data.aws_iam_policy_document.dns_trust.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "dns" {
  name   = "write-sub-zone-records"
  role   = aws_iam_role.dns.id
  policy = data.aws_iam_policy_document.write.json
}

# ---------- 접근 부여 함수 로그(ops-agent 6단계-2c, 결정 A) ----------
# 부여 함수는 핵심 인프라와 함께 생기고 지워지지만, 누가 언제 어떤 요청으로 접근을 받았는지는 상시 남긴다.
# 핵심 root의 modules/access가 이 이름으로 찾아 함수 logging_config에 쓴다(없으면 핵심 plan이 멈춘다).
resource "aws_cloudwatch_log_group" "access_grant" {
  name              = "/ops/access/grant"
  retention_in_days = var.access_log_retention_days
}

# DB 전용 함수 셋(create·revoke·sweep, 6-2e)의 로그. 관리 계정이 무엇을 만들고 닫았는지의 감사 기록이다.
# 핵심 root의 modules/access가 이 이름으로 찾는다(없으면 핵심 plan이 멈춘다).
resource "aws_cloudwatch_log_group" "access_db" {
  name              = "/ops/access/db"
  retention_in_days = var.access_log_retention_days
}
