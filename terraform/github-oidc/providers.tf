# GitHub Actions가 AWS 역할을 받는 입구(OIDC 공급자)와 4단계 DNS 경로의 역할 2개를 둔다(4단계-3).
# 계정에 하나뿐인 OIDC 공급자를 여기서 소유한다. 핵심 root(terraform/)는 EKS와 함께 자주 지우므로 공급자를 거기 두지 않는다.
# apply는 사용자 터미널에서만 한다(README).
terraform {
  required_version = "= 1.14.7"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # bucket·region·use_lockfile은 설치 때 backend 설정 파일로 준다(backend.hcl.example). key는 다른 root와 겹치지 않게 둔다.
  backend "s3" {}
}

provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.expected_account_id]
}
