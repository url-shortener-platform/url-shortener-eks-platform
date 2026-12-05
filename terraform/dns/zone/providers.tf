# ops.bidservice.store 하위 존과 상위 존의 위임(NS) 한 줄을 만드는 root. 설치 때 사용자 터미널에서만 apply한다.
# AI 경로(apply.yml·gha-dns)는 이 root를 다루지 않는다. 레코드는 상위 폴더(terraform/dns)가 다룬다.
terraform {
  required_version = "= 1.14.7"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  backend "s3" {}
}

provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.expected_account_id]
}
