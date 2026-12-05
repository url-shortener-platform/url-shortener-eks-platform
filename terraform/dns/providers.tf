# ops.bidservice.store 하위 존의 레코드만 다루는 root(설계 결정 2·T3). 핵심 인프라 root(terraform/)와 state를 나눈다.
# apply는 4단계의 apply.yml + dns-apply 화면 승인 클릭으로만 한다(gha-dns 역할, 하위 존 레코드 권한만). 2단계에서는 apply하지 않는다.
terraform {
  required_version = "= 1.14.7"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # bucket·key·region·use_lockfile은 설치 때 backend 설정 파일로 준다. key는 핵심 root와 다르게 둔다(README).
  backend "s3" {}
}

provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.expected_account_id]
}
