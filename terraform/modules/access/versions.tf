terraform {
  required_version = ">= 1.14.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    # 부여 함수 코드(ops/access/grant.py·access_rules.py)를 Lambda zip으로 묶는다.
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
  }
}
