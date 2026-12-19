# terraform/github-oidc — GitHub Actions가 AWS 역할을 받는 입구(4단계-3)

계정에 하나뿐인 GitHub OIDC 공급자와, 4단계 DNS 경로(`apply.yml`)의 역할 2개를 둔다. apply는 **사용자 터미널에서만** 한다.

| 역할 | 받을 수 있는 job | 권한 |
|---|---|---|
| `urlshortener-gha-dns-plan` | main의 `apply.yml`, 환경 없는 job(승인 전 plan) | 하위 존 레코드·SSM 별칭 읽기, 레코드 state 읽기(plan은 `-lock=false`) |
| `urlshortener-gha-dns-apply` | main의 `apply.yml`, 환경 `dns-apply` job(화면 승인 뒤) | 위 읽기 + `ops.bidservice.store` 존의 A·CNAME·TXT 바꾸기(존 이름 자체의 NS·SOA 제외), 레코드 state·잠금 쓰기 |

## 신뢰 조건(두 역할 공통)

- `aud` = `sts.amazonaws.com`, `repository_id` = 저장소 ID, `ref` = `refs/heads/main`
- `job_workflow_ref` = `url-shortener-platform/url-shortener-eks-platform/.github/workflows/apply.yml@refs/heads/main`
- `sub`: plan은 `repo:<owner>@<id>/<repo>@<id>:ref:refs/heads/main`, apply는 `…:environment:dns-apply`(+ `environment` 조건)

AWS STS는 2026-01부터 GitHub 클레임(`job_workflow_ref`·`repository_id`·`ref`·`environment` 등)을 조건 키로 검증한다.
그래서 **저장소 전체의 sub 형식(사용자 지정)은 바꾸지 않는다.** 바꾸면 핵심 root의 ECR push 역할과 ai-ops-* 역할의 sub가 모두 달라진다.
조건 키가 맞지 않으면 역할 받기가 조용히 실패하므로, 아래 3의 시험으로 실제 클레임 값을 먼저 본다.

## 설치(사용자 터미널)

1. 계정·준비물 확인
   - 지금 자격 증명의 계정이 하위 존을 둘 계정인지: `aws sts get-caller-identity --query Account --output text`
   - state 버킷: `aws s3api head-bucket --bucket urlshortener-tfstate-<계정ID>-ap-northeast-2`(없으면 `../bootstrap-state-bucket.sh`)
   - 상위 존이 이 계정에 있는지: `aws route53 list-hosted-zones-by-name --dns-name bidservice.store --max-items 1 --query 'HostedZones[].Name'`
   - 이미 GitHub OIDC 공급자가 있는지: `aws iam list-open-id-connect-providers --query 'OpenIDConnectProviderList[].Arn'`
2. 하위 존(`../dns/zone`) apply가 먼저다(이 root가 존을 조회한다). 그다음 이 폴더에서:
   ```bash
   terraform init -backend-config=backend.hcl -backend-config="bucket=urlshortener-tfstate-<계정ID>-ap-northeast-2"
   # 1에서 공급자가 이미 있었다면 한 번만: terraform import aws_iam_openid_connect_provider.github arn:aws:iam::<계정ID>:oidc-provider/token.actions.githubusercontent.com
   terraform plan -var expected_account_id=<계정ID> -var state_bucket=urlshortener-tfstate-<계정ID>-ap-northeast-2 -out=tfplan
   terraform apply tfplan
   ```
   plan에는 공급자 1, 역할 2, 역할 정책 2만 나와야 한다(import했다면 공급자는 0 또는 태그 변경).
3. 클레임 시험: dev에 병합된 `oidc-claims.yml`을 dev에서 한 번 돌려(`workflow_dispatch`), 로그의 `job_workflow_ref` 형식이
   `<owner>/<repo>/.github/workflows/oidc-claims.yml@refs/heads/dev` 꼴인지 본다. 다르면 같은 꼴로
   `-var job_workflow_ref_override=…/apply.yml@refs/heads/main`을 주고 다시 apply한다. 끝나면 `oidc-claims.yml`을 dev에서 지운다.
4. 확인
   - `terraform output trusted_job_workflow_ref`
   - `aws iam get-role --role-name urlshortener-gha-dns-apply --query Role.AssumeRolePolicyDocument` — sub·environment·job_workflow_ref·repository_id·ref 조건이 모두 있는지
   - `dig +short NS ops.bidservice.store`(상위 존 위임) 또는 `dig +short NS ops.bidservice.store @<하위 존 네임서버>`
5. 저장소 변수(비밀 아님): `DNS_PLAN_ROLE_ARN`·`DNS_APPLY_ROLE_ARN`에 `terraform output` 값.
   환경 `dns-apply`: 필수 승인자 1명, 자기 승인 방지 끔, **관리자 우회 끔**, 배포 브랜치 main만(exec-prod와 같게).

## 핵심 root와의 관계

핵심 root(`../github_actions.tf`)에 있던 공급자는 여기로 옮겼다. 핵심 root는 `removed { destroy = false }`로 state에서만 놓아준다.
**핵심 root를 apply하기 전에 이 root를 먼저 apply한다**(ECR push 역할이 이 공급자를 믿는다. 접근 부여 함수 로그 그룹 `/ops/access/grant`와 DB 전용 함수 로그 그룹 `/ops/access/db`(6-2e)도 여기 있어, 없으면 핵심 plan이 멈춘다). 정리(destroy) 때 이 root는 남긴다(공급자·역할은 요금 없음).
