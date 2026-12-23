# 인프라 재설치 및 DevOps/SRE 개선 검증 가이드

이 문서는 현재 저장소의 Terraform, Argo CD, Helm 구성을 기준으로 한다. 과거 설치 기록의 완료 표시는 이번 재설치 결과가 아니다. 명령 실행 전에 현재 AWS 계정, 대상 클러스터, Git 브랜치를 확인한다. 비밀번호·접속 URL·Webhook·토큰은 이 문서나 Git에 기록하지 않는다.

기준 저장소: /Users/jounghyeon/dev/Url-Shortener-EKS-Platform  
AWS 리전: ap-northeast-2  
운영 EKS 클러스터와 Helm release: urlshortener, url-shortener

### 재설치용 로컬 자격 파일 위치

재설치 전에 [로컬 자격 원본 보존·확인 절차](local-credential-preservation.md)를 실행하고 `/Users/jounghyeon/.local/share/url-shortener-install/credentials/`를 먼저 확인한다. 이 프로젝트 전용 디렉터리와 파일은 각각 소유자 권한 `0700`, `0600`으로 관리하며 Git에 넣지 않는다. 파일의 **존재·권한·형식만 확인하고 값은 출력하지 않는다.** 2026-10-26 설치에서 새로 만든 `db-password`, `redis-password`, `grafana-admin-password`, `grafana-admin-user`는 이 위치에 보관했다. DB 비밀번호 회전 버전은 이번 신규 설치 기준 `1`이다.

Slack·Watchdog URL은 각각 `slack-webhook-url`, `watchdog-heartbeat-url`로 같은 디렉터리에 보관한다. 재설치 때 이 두 파일이 있으면 그대로 읽어 모니터링 Secret을 복원하고 다시 묻지 않는다. 파일이 없다면 이전 임시 설치 디렉터리나 삭제된 Kubernetes Secret에서 값이 복구된다고 가정하지 않는다. 정확한 보관 파일이나 새 URL을 **한 번만** 확보해 이 위치에 `0600`으로 저장한 뒤 이후 설치에서 재사용한다. URL 원문은 채팅·문서·Git·명령 출력에 넣지 않는다.

AI CI 전달기의 GitHub Actions 읽기 토큰 원본은 같은 디렉터리의 `github-actions-read-token`이다. 새 클러스터의 `ai-ci/ci-relay-github` Secret은 이 파일의 만료·저장소 읽기 권한을 확인한 뒤 복원한다. 이전 클러스터용 Argo CD 토큰은 재사용하지 않고 새로 발급한다. AI API 키의 로컬 보존은 모델 자동 전송 승인이 아니며, 모델 서비스는 캠페인별 검토·승인 전까지 꺼 둔다. 설치 작업의 `/private/tmp` 폴더를 원본 자격 저장소로 사용하지 않는다.

## 저장소 이전 뒤 첫 설치에서 추가로 할 일 (한 번만)

2026-12-01 플랫폼 저장소를 `f-lab-edu/F-Lab-DevOps`에서 `joungGo/url-shortener-eks-platform`로 복사·이전했다. 2026-12-03에는 같은 저장소를 조직 `url-shortener-platform`(조직 ID 364376356)으로 이전했다(저장소 ID 1478972208은 그대로). 커밋 SHA는 같고, 코드의 저장소 이름·AWS OIDC 신뢰 조건·Argo CD 주소는 바꿔 두었다. 아래는 **새 저장소로 처음 설치할 때만** 더 하는 일이다. 각 줄을 끝내면 날짜를 적고, 모두 끝나면 이 절을 정리한다. 토큰 값은 출력하거나 기록하지 않는다.

| 언제 | 할 일 | 통과 기준 |
|---|---|---|
| 시작 전 | 2026-12-03 조직 이전 뒤 fine-grained 토큰은 리소스 소유자를 `url-shortener-platform` 조직으로 골라 발급한다. 조직 설정에서 fine-grained 토큰 허용·승인 정책을 확인한다. | 토큰 목록에서 리소스 소유자가 조직 |
| 시작 전 | 옛 조직 저장소용 fine-grained 토큰(c03 읽기, F-Lab Actions 읽기)이 폐기됐는지 확인한다. | GitHub 토큰 목록에 없음 |
| 시작 전 | `url-shortener-platform/url-shortener-eks-platform`의 **Actions 읽기 전용** fine-grained 토큰을 새로 발급해 `~/.local/share/url-shortener-install/credentials/github-actions-read-token`(0600)을 교체한다. 지금 파일(2026-10-26)은 옛 저장소용이다. | 새 토큰으로 `gh api repos/url-shortener-platform/url-shortener-eks-platform/actions/runs?per_page=1 --jq .total_count` 1회 성공 |
| 1절 | production Terraform plan에서 `urlshortener-github-actions-role` 신뢰 조건을 확인한다. | `repo:url-shortener-platform@364376356/url-shortener-eks-platform@1478972208:`로 시작하고, `repo:f-lab-edu/F-Lab-DevOps:`가 없음 |
| 8-4절 | `ARGOCD_AUTH_TOKEN`을 새 저장소에 등록한다(8-4절 명령 그대로). 새 저장소에는 아직 secret이 하나도 없다. | `gh secret list --repo url-shortener-platform/url-shortener-eks-platform`에 이름이 보임 |
| 9절 전 | 이전 중 꺼 둔 `ci-cd.yml`을 켠다: `gh workflow enable ci-cd.yml --repo url-shortener-platform/url-shortener-eks-platform` | `gh workflow list --repo url-shortener-platform/url-shortener-eks-platform --all`에서 active |
| 11-1절 → AI runbook 2절 1단계 | AI Terraform root(AI 저장소 `terraform/ai-ops-registry`) plan에서 이미지·lab CI·정상 CI 역할의 신뢰 조건을 확인한다. **AI 저장소 사본은 12-03 조직 이전을 반영하지 않았다**(그 저장소는 바꾸지 않기로 함). 이 플랫폼 저장소의 `terraform/ai-ops-registry`는 반영했다. 어느 root를 적용할지 먼저 정한다. | 위 1절과 같은 새 형식(`repo:url-shortener-platform@364376356/…`) |
| AI runbook 2절 6단계 | `NORMAL_CI_BINDING`을 새 저장소 환경 `ai-ops-normal-ci`에 등록한다. `NORMAL_CI_ROLE_ARN`은 이미 있으니 새 Terraform 출력과 같은지만 본다. | 두 변수가 환경에 있음 |
| AI runbook 2절 9단계 | `ai-ops-ci-github` Secret은 위에서 새로 발급한 토큰으로 만든다. | 읽기 호출 1회 성공(값 비출력) |
| 필요할 때만 | S10 lab CI(`ai-ops-lab-ci.yml`)나 C-02 원복(`ai-ops-c2-rollback.yml`)을 다시 돌릴 때만 환경 `ai-ops-lab-ci`에 `S10_ARGOCD_TOKEN`을 등록한다. 현재 WF10/WF11 절차에는 필요 없다. | |
| 13절 철거 뒤 | `ci-cd.yml`을 다시 끌지 정한다. 인프라가 없을 때 main push로 배포 실행이 시작되지 않게 하려면 `gh workflow disable ci-cd.yml --repo url-shortener-platform/url-shortener-eks-platform` | |

- 첫 실행에서 `Not authorized to perform sts:AssumeRoleWithWebIdentity`가 나오면 먼저 역할 신뢰 조건이 위의 새 형식인지 본다. 새 저장소는 불변 subject를 쓴다(`gh api repos/url-shortener-platform/url-shortener-eks-platform/actions/oidc/customization/sub`).
- 새 저장소의 기본 workflow 토큰은 read이고 PR 승인 권한이 없다(원본은 write). 모든 workflow가 `permissions:`를 직접 선언하므로 동작은 같다.
- main 보호(PR 필수·승인 1명·필수 검사 `C03 Main PR Gate`·관리자 우회 허용)는 원본과 같다. 0절의 `values.prod.yaml` push 확인 항목도 그대로 적용된다.
- `ai-ops-image.yml`은 원본에서도 꺼져 있었으므로 켜지 않는다.

## 0. 배포 전 확인과 단계 통과 원칙

- 운영 CI/CD는 `main`에 `url-shortener/app/**`, `url-shortener/Dockerfile`, `url-shortener/requirements.txt`, `url-shortener/requirements.lock` 변경이 push될 때 자동 실행된다. 일반 배포용 새 앱 코드 PR은 **8절의 Argo CD HTTPS·CI 토큰과 9절의 현재 이미지·앱 상태가 준비되기 전에는 병합하지 않는다.** 첫 이미지가 없는 경우에는 9절의 수동 image-only 절차로 먼저 이미지를 확보한다. 이미 병합한 경우에는 과거 실행을 무작정 재시도하지 말고 현재 ECR 태그와 GitOps 상태부터 조사한다.
- Argo CD의 애플리케이션, Traefik 라우팅, Prometheus values는 `main`을 추적한다. 로컬 또는 PR 브랜치의 values 변경은 `main`에 반영되기 전까지 클러스터에 적용되지 않는다. 설치에 필요한 구성 수정은 앱 코드 변경과 분리해 `main`에 먼저 반영한다. 부트스트랩은 현재 `main`의 선언을 기준으로 하고, 새 코드의 배포 판정은 병합 후에 한다.
- CI의 `values.prod.yaml` 커밋·push에는 워크플로의 `contents: write` 권한이 필요하다. 병합 전 실제 브랜치 보호 규칙과 push 권한도 다시 확인한다.
- Argo CD 서버는 4절에서 TLS가 켜진 내부 `ClusterIP`로 설치하고, 8절에서 공개 인증서와 Traefik의 검증형 HTTPS 백엔드, `ARGOCD_SERVER`·`ARGOCD_AUTH_TOKEN`을 준비한다. 기존 `argocd-ingress.yaml`은 공개 HTTP ALB이므로 적용하지 않는다. CI 토큰은 이 애플리케이션의 상태 조회 권한만 부여한다.
- 배포 검증은 클러스터 내부 PostSync Job이 `/readyz`와 `/items`를 호출한다. GitHub 러너가 IP 제한된 `api.bidservice.store`에 접근할 필요가 없고 `SMOKE_TEST_BASE_URL`도 사용하지 않는다.
- **각 적용 직후 명시된 검증이 통과해야만 다음 적용으로 넘어간다.** `Synced`만으로는 부족하며 필요한 `Healthy`, Pod `Ready`, PVC `Bound`, 실제 HTTP/DB 응답을 확인한다. 실패·시간 초과·예상 밖 Terraform 변경이면 중단하고 원인을 조사한다.
- 첫 이미지가 ECR에 없으면 앱 Application 등록은 보류하고, 9절의 수동 `image-only` 실행으로 이미지를 확보한다. 이 실행은 GitOps 설정을 수정하지 않으며 배포·롤백도 하지 않는다. 결과의 태그를 별도 GitOps 변경으로 main에 반영하고 ECR digest를 확인한 뒤 앱을 등록한다. 로컬 Docker Desktop 실행·수동 빌드·ECR 직접 푸시는 하지 않는다.

### 0-1. ops-agent로 한 번에 켜고 끄기 (6단계, practice)

ops-agent 6단계의 AWS 세션은 아래 명령으로 켜고 끈다. 2~7절, 8-1~8-3절, 9절, 11절의 설치를 같은 원본·같은 순서로 하고, 단계마다 준비됐는지 확인한다. 명령은 모두 사용자 터미널에서 돌린다. 2절 이후의 손 명령은 원리 설명과, 한 단계만 따로 고칠 때 쓴다.

신원은 둘로 나눈다. **인프라(Terraform·DNS·ECR)는 root 로그인, 클러스터(kubectl·Hermes 자격)는 IAM 사용자 `urlshortener-operator`다.** AWS는 root의 AssumeRole을 막고, root는 EKS 접근 항목에 넣지 않는다([계정 이전 기록](aws-account-migration-2026-11.md)).

| 프로필 | 쓰는 곳 | 로그인 |
| --- | --- | --- |
| `urlshortener-terraform` | Terraform과 AWS 조회. `credential_process`로 `urlshortener-new`의 임시 자격을 받는다. Terraform 1.14.7의 S3 backend는 `aws login` 프로필을 직접 읽지 못한다 | `aws login --profile urlshortener-new` (root) |
| `urlshortener-operator` | `ops-power.sh`가 kubectl 토큰과 Hermes 역할에만 쓴다. 명령에 따로 적지 않는다 | `aws login --profile urlshortener-operator` (브라우저의 root는 먼저 로그아웃) |
| `urlshortener-readonly` | `ops-power.sh down` 마지막의 잔존 점검 | `aws login --profile urlshortener-readonly` (끄기 전에) |

처음 한 번, 또는 `plat-main`을 새로 복제했을 때:

~~~bash
aws configure set credential_process "aws configure export-credentials --profile urlshortener-new --format process" --profile urlshortener-terraform
aws configure set region ap-northeast-2 --profile urlshortener-terraform
AWS_PROFILE=urlshortener-terraform terraform -chdir=/Users/jounghyeon/dev/plat-main/terraform init -input=false -backend-config=backend.new-account.practice.hcl -lockfile=readonly
~~~

세션마다. 가드 두 줄이 모두 통과한 뒤에 다음으로 간다:

~~~bash
export AWS_PROFILE=urlshortener-terraform TF_VAR_environment=practice
cd /Users/jounghyeon/dev/ops-agent
python3 bin/aws-guard.py tf /Users/jounghyeon/dev/plat-main/terraform
python3 bin/aws-guard.py cluster /Users/jounghyeon/dev/plat-main/terraform
bin/ops-apply.sh --tfdir /Users/jounghyeon/dev/plat-main/terraform
bin/ops-power.sh up --tfdir /Users/jounghyeon/dev/plat-main/terraform
bin/ops-power.sh down --tfdir /Users/jounghyeon/dev/plat-main/terraform
~~~

- `plat-main`은 이 저장소의 `main`만 두는 폴더다. 로컬이 GitHub main과 다르거나 바뀐 파일이 있으면 설치하지 않는다.
- 중간에 멈추면 이유를 고치고 `up`을 다시 돌린다. 이미 된 단계는 확인만 하고 지나간다.
- 켜기 전에 플랫폼 저장소의 변수 `OPS_AUTOMERGE`를 `off`로 두고, 끈 뒤에 `on`으로 되돌린다. 설치 중에 봇이 PR을 병합하면 설치 원본이 main과 달라져 멈춘다. main 끝이 봇 병합이면 "사람이 병합한 main만"이라는 확인에 걸려, 사람이 다음 PR을 병합할 때까지 설치할 수 없다.
- practice에서는 철거 때 ECR도 비워진다. `ops-apply`가 끝나면 바로 9절의 `image-only`를 돌리고, 그동안 `up`을 시작한다. 이미지가 ECR에 없으면 `up`은 앱 앞에서 멈춘다. 태그 PR을 병합하고 `git pull --ff-only` 한 뒤 다시 돌린다.
- 실패로 끝난 Argo CD 동기화는 `up`이 한 번 다시 하고, 옛 커밋에 걸린 동기화는 끝낸다. helm 설치가 중간에 끊겼으면 푸는 명령을 보여 주고 멈춘다.
- api 인증서가 늦으면 경고만 하고 계속한다. Let's Encrypt는 같은 이름의 인증서를 7일에 5장까지만 내주므로, 한 주에 여러 번 새로 설치하면 걸릴 수 있다.
- 설치가 끝난 뒤 다시 돌릴 때는 `ops-rules`가 이미 있다. 앱이 3분 넘게 내려가면 실제 장애와 똑같이 알람이 오고, 20분 안에 풀리지 않으면 휴대폰이 울린다.
- 하지 않는 것: 1-1절과 11-1절의 AI 구성, 8-4절의 Argo CD 외부 공개와 CI 토큰. 지금 배포 경로가 쓰지 않으므로 관리 화면을 인터넷에 열지 않는다. 필요하면 8-4절을 손으로 한다.
- 손으로 설치할 때도 순서는 같다: 앱이 Healthy → `ops-probe` 지표 1 → `ops-rules`.

## 1. Terraform 원격 state와 인프라

Terraform CLI는 1.14.7을 사용한다. 운영과 실습은 서로 다른 작업 디렉터리, backend key, project_name을 쓴다. 아래는 운영 기준이다. **Terraform 단계에 필요한 비밀 입력은 DB 비밀번호와 회전 버전뿐이다.** `APP_SECRET_FILE`은 RDS endpoint가 만들어진 뒤 6절에서 준비한다.

~~~bash
cd /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/terraform
terraform version
aws sts get-caller-identity --query Account --output text
bash bootstrap-state-bucket.sh
terraform init -backend-config=backend.production.hcl -reconfigure -lockfile=readonly
terraform state list
~~~

AWS 계정은 716174522908이어야 한다. state에 예상 밖 리소스가 있으면 중단한다. `TF_VAR_db_password`와 양의 정수 `TF_VAR_db_password_rotation_version`을 보호된 입력 경로에서 **같은 셸의 plan·apply에** 제공한다. 최초 회전 버전은 `1`; 기존 환경이면 마지막 적용 버전보다 낮추지 않는다. 로컬 `terraform.tfvars`, `*.auto.tfvars`, 명시적인 `-var-file`의 `db_password`는 `TF_VAR_db_password`보다 우선할 수 있다. 다음 조회는 비밀번호 **값이 아닌 충돌 파일 경로만** 출력한다. 출력이 있으면 어느 입력을 쓸지 확정하기 전까지 진행하지 않는다.

~~~bash
test -n "${TF_VAR_db_password:-}"
test -n "${TF_VAR_db_password_rotation_version:-}"
find . -maxdepth 1 -type f \( -name 'terraform.tfvars' -o -name '*.auto.tfvars' \) -exec rg -l '^[[:space:]]*db_password[[:space:]]*=' {} +
terraform validate
terraform plan
~~~

`terraform plan`에서 예상 리소스·변경만 있는지 **사람이 확인한 뒤에만**, 동일한 입력과 버전으로 별도 실행한다. 계획 검토 없이 아래 명령까지 한꺼번에 붙여넣지 않는다. 예상하지 못한 RDS Replica 설정 변경이나 비밀번호 회전이 보이면 멈춘다.

~~~bash
terraform apply
terraform output
aws rds wait db-instance-available --db-instance-identifier urlshortener-postgres --region ap-northeast-2
aws rds wait db-instance-available --db-instance-identifier urlshortener-postgres-replica --region ap-northeast-2
~~~

적용 후 RDS 상태뿐 아니라 6절의 Secret을 준비한 다음 실제 Primary·Replica DB 접속을 검증한다. `available`만으로 새 비밀번호의 인증 성공을 의미하지 않는다. 비밀번호 회전 절차와 `secretRevision` 롤아웃은 `docs/runbooks/32-rds-password-rotation.md`를 따른다.

실습용 backend 파일(새 계정은 backend.new-account.practice.hcl)을 운영 작업 디렉터리에서 -migrate-state와 함께 사용하지 않는다. 세부 내용은 31-terraform-remote-state.md와 32-rds-password-rotation.md를 따른다.

### 1-1. AI 이미지 등록 전용 Terraform root

기존 production root가 **GitHub OIDC provider를 생성·검증한 뒤**, Kubernetes 단계 전에 [AI 전용 root 설치·정리 절차](ai-ops-registry-lifecycle.md)의 설치 단계를 수행한다. `terraform/ai-ops-registry/`는 같은 state bucket의 `urlshortener/ai-ops/practice/terraform.tfstate`를 사용하지만 별도 root·잠금이다. 이 root의 `enable_ai_ops_registry` 기본값은 `false`이므로 설치 계획과 적용에서 `true`를 명시한다. ECR·lifecycle policy·IAM Role·inline policy 네 개와 별도 state를 확인한 뒤 2절로 넘어간다. 기존 OIDC는 AI root에서 **조회만** 하며 재생성·state 이전을 하지 않는다.

S10 실습 CI와 B-06 정상 관측 CI는 별도 선택 연결이다. 활성화할 때는 같은 AI root에서 `enable_b6_lab_ci=true`, `enable_b6_normal_ci=true` 중 필요한 값을 **후속 적용 때마다 모두** 명시한다. 정상 관측 CI는 이미지·실습 수집기 설치 후 현재 Pod를 다시 고정하고 전용 권한과 GitHub 승인 환경을 연결한다. 세부 순서는 [AI root 수명주기](ai-ops-registry-lifecycle.md)와 [정상 관측 CI 실행자](../../ai-ops/docs/B6-normal-ci-executor.md)를 따른다.

정상 관측 원본을 보관하는 구성에서는 `ai-ops-lab/lab-collector-source` 1Gi 암호화 PVC를 만들고 `Bound`와 EBS 암호화를 확인한 뒤 수집기를 배포한다. 새 Pod UID·설정 해시로 `NORMAL_CI_BINDING`, 전용 RBAC, `ai-ci/ci-config`를 다시 생성한다. 기존 실습 Pod의 `emptyDir` 원본이 남아 있는 재설치·전환은 [이관 절차](../../ai-ops/docs/B6-normal-source-persistence.md)를 먼저 따른다. 이전 캠페인 승인이나 영수증을 새 Pod의 현재 증거로 사용하지 않는다.

2026-10-28 확인 사항: 모델 gateway의 전송 전 검사는 `ai-ci/ci-config`에 `bindings.json`·`runtime.json`·`metric-queries.json` 세 항목만 허용한다. `prepare_ci_service.py --normal-binding`은 정상 결합값을 별도 `ai-ci/ci-normal-binding` ConfigMap에 두고 worker·relay의 `/etc/ai-ops` 투영 볼륨에 함께 마운트하도록 수정했다. 현재 클러스터는 이 형태로 Ready와 영수증 `ready`를 확인했다. 변경 전 이미지·소스나 기존에 저장한 매니페스트를 재적용하면 설정이 단일 ConfigMap으로 돌아갈 수 있으므로 배포 시 소스 버전과 생성물의 두 ConfigMap을 확인한다.

2026-10-29 이후 실습 GitOps 재설치는 [Helm 인계 최신 기준](../../ai-ops/docs/B6-gitops-adoption.md#2026-10-29-이후-재설치-기준-helm-단일-소스)을 따른다. 현재 ECR의 정상 digest를 `ai-ops/lab/values.yaml`에 고정하고 Chart·values·schema·template의 고정 SHA를 Helm으로 렌더해 관리 대상이 Deployment 하나인지 확인한다. `argocd/lab-target`은 `directory` 입력 없이 `ai-ops/lab` 경로를 수동 동기화한다. S10 실패→원복이나 앱 이미지 변경 뒤에는 앱 Pod UID가 바뀔 수 있으므로 정상 CI 실행 직전 현재 앱·수집기 Pod로 `NORMAL_CI_BINDING`, 이름 제한 Role, `ai-ci/ci-normal-binding`을 다시 계산한다. 수집기·CI 실행기·relay의 이미지 코드 해시가 같아야 하며, `lab-collector-source`와 `ci-queue` PVC는 재사용한다. 모델 gateway·proxy는 새 캠페인의 별도 승인 전까지 복제수 0으로 둔다.

C-02 사건 조회가 필요하면 `ai-ci/ci-worker`와 `ci-queue` PVC가 복구된 **뒤에** [C-02 배포 기록](../../ai-ops/docs/C2-local-request-and-proposal.md)의 조회 sidecar를 별도 선택 연결로 복원한다. 로컬 원본 `c2-projection-identity-20261028`의 소유자 권한·인증서 SAN·만료일을 확인해 새 `ai-ci/ci-projection-identity` Secret을 만든다. 현재 설치의 worker 복제수·PVC·UID와 검증된 AI 이미지 digest를 대조하고 `projection-read` 컨테이너와 Secret 볼륨만 추가한다. `prepare_ci_service.py --projection-read` 출력은 기본 **복제수 0**이므로 활성 worker에 그대로 적용하지 않는다. sidecar Ready·실제 사건의 TLS 조회·잘못된 토큰 거부를 확인하며, 로컬 port-forward는 시험 후 종료한다. 재설치만으로 해결 승인·모델 캠페인을 켜지 않는다.

운영자 조회에 관리자 kubeconfig를 남기지 않는다. sidecar Ready 뒤 [현재 Pod 한정 권한 생성](../../ai-ops/scripts/prepare_c2_portforward.py)으로 `ai-ci` ServiceAccount·Role·RoleBinding 세 개의 계획을 만들고 server dry-run 후 적용한다. [단기 kubeconfig 발급](../../ai-ops/scripts/issue_c2_portforward_kubeconfig.py)은 Role 규칙·현재 Pod UID를 재검사하고 1시간 TokenRequest를 개인 파일에만 기록한다. 실제 자격으로 현재 Pod `get`·`portforward create`와 다른 Pod·목록·exec·Secret의 거부를 확인한다. worker Pod가 교체되면 권한 계획과 토큰을 새 Pod에 다시 묶는다. 조회 자격과 Secret 원본은 설치·정리 과정에서 Git이나 공유 문서로 옮기지 않는다.

현재 작업 checkout과 `origin/main`에 AI root 코드가 실제 포함됐는지 먼저 비교한다. PR이나 로컬 미추적 파일에만 있다면 main 기반 재설치 자동화에 아직 포함되지 않은 것이므로, 검토·병합 없이 생산 환경 설치를 진행하지 않는다. GitHub `ai-ops-image` environment의 네 변수는 재생성된 Terraform output과 비교한다. 저장소 재생성만으로 이미지가 복구되지 않으므로 이미지 등록은 별도 CI 후속 단계다. 두 Terraform root와 AI 이미지 등록 workflow를 동시에 실행하지 않는다.

## 2. kubeconfig와 노드

~~~bash
aws eks update-kubeconfig --region ap-northeast-2 --name urlshortener
kubectl config current-context
kubectl get nodes
~~~

### 2-1. AI 전용 암호화 StorageClass

AI 진단 배포를 준비할 때 계정·CSI를 확인하고 `ai-ops/kubernetes/ai-storageclass.yaml` 원본을 검토한다. 실제 적용은 11-1절에서 함께 수행한다. `ai-ops-gp3-encrypted`는 기본 StorageClass가 아니며 ECR/IAM Terraform state 소유 리소스도 아니다. EKS 재생성 시 별도 재적용해야 한다. 원본 manifest가 사용할 원격 revision에 포함돼 있는지 먼저 확인한다. 선언은 encrypted=true·gp3·WaitForFirstConsumer·reclaim Delete이며 실제 EBS 암호화는 향후 PVC 생성 후 조회한다. API Service/Endpoint 주소는 이전 설치 값을 재사용하지 않고 다시 대조한다. 현재 AI chart의 enabled=false는 유지하며 StorageClass 생성만으로 Pod/PVC를 배포하지 않는다.

### 2-2. AI 수동 조사 worker·PVC 재배포 시점

> **2026-11-27 안내:** AI 설치는 지금 WF10 경로로 한다. 순서와 점검은 AI 저장소의 [AI 운영 재설치와 실습 절차](https://github.com/joungGo/url-shortener-ai-ops/blob/main/docs/runbooks/wf10-wf11-reinstall.md)를 따른다. `ai-ops-gp3-encrypted` StorageClass는 WF10 PVC `ai-ops-data`에 계속 쓴다. 아래 수동 큐 worker 설명은 예전 B 경로 기록이다.

실제 수동 큐 worker·자체 관측 배포는 필요한 앱·Argo·Prometheus 준비 뒤 **11-1절**에서 수행한다. [AI 설치·정리 절차](ai-ops-cluster-lifecycle.md)의 준비 도구가 새 API 주소·승인 이미지·StorageClass 입력을 생성하므로 과거 IP/digest를 그대로 재사용하지 않는다.

## 3. AWS Load Balancer Controller

Terraform output은 이 저장소의 `terraform/`에서 읽는다. 동일 Controller를 직접 Helm과 Argo CD로 동시에 관리하지 않는다. 최초 설치는 Helm으로 하고, Argo CD로 이관할 때 기존 release의 소유권을 확인한다.

~~~bash
helm repo add eks https://aws.github.io/eks-charts
helm repo update
cd /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/terraform
terraform output -raw alb_controller_role_arn
terraform output -raw vpc_id
~~~

최초 설치는 다음처럼 Helm으로 진행한다. cluster-addons/alb-controller/application.yaml에는 아직 Role ARN placeholder가 있으므로 값을 확인하지 않고 적용하지 않는다.

~~~bash
ALB_ROLE_ARN=$(terraform output -raw alb_controller_role_arn)
VPC_ID=$(terraform output -raw vpc_id)
helm upgrade --install aws-load-balancer-controller eks/aws-load-balancer-controller --version 1.14.1 -n kube-system --set clusterName=urlshortener --set serviceAccount.create=true --set serviceAccount.name=aws-load-balancer-controller --set-string "serviceAccount.annotations.eks\\.amazonaws\\.com/role-arn=$ALB_ROLE_ARN" --set region=ap-northeast-2 --set "vpcId=$VPC_ID"
kubectl rollout status deployment/aws-load-balancer-controller -n kube-system --timeout=180s
kubectl get serviceaccount aws-load-balancer-controller -n kube-system -o yaml
~~~

## 4. Argo CD

Argo CD를 기본 TLS 설정의 내부 `ClusterIP`로 설치한다. 외부 인증서가 발급되기 전에는 자체 서명 인증서가 사용되고, 8절에서 공개 인증서를 `argocd-server-tls` Secret으로 발급해 서버와 Traefik이 함께 사용한다. 기존 argocd-ingress.yaml과 grafana-ingress.yaml은 공개 HTTP ALB이므로 적용하지 않는다. 초기 접속은 port-forward 또는 보호된 사설 경로를 사용한다.

~~~bash
helm repo add argo https://argoproj.github.io/argo-helm
helm repo update
helm upgrade --install argocd argo/argo-cd --version 10.11.1 -n argocd --create-namespace --values /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/argocd/values.yaml
kubectl rollout status deployment/argocd-server -n argocd --timeout=300s
kubectl get pods -n argocd
~~~

## 5. Metrics Server와 Namespace

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/metric-server/application.yaml
kubectl wait -n argocd application/metrics-server --for=jsonpath='{.status.sync.status}'=Synced --timeout=300s
kubectl wait -n argocd application/metrics-server --for=jsonpath='{.status.health.status}'=Healthy --timeout=300s
kubectl rollout status -n kube-system deployment/metrics-server --timeout=300s
kubectl top nodes
~~~

초기 Pod 다운로드·Metrics API 등록에는 시간이 걸릴 수 있다. `kubectl top nodes`가 실패하면 잠시 후 **같은 단계에서 재검증**하고, 성공하기 전에는 Namespace·Redis 단계로 넘어가지 않는다. 2026-10-26 EKS 재설치에서는 kubelet TLS 검증 우회 없이 `kubectl top nodes`가 통과했다. 이후 재설치에서도 해당 옵션을 추가하지 말고 실제 지표 수집을 확인한다.

~~~bash
kubectl create namespace url-shortener --dry-run=client -o yaml | kubectl apply -f -
kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f -
kubectl get namespace url-shortener monitoring
~~~

## 6. Redis와 애플리케이션 Secret

Redis 비밀번호는 문서나 쉘 명령에 직접 넣지 않는다. Git 밖의 제한된 권한을 가진 Helm values 파일을 준비해 standalone Redis를 설치한다. 파일의 auth.password와 애플리케이션 Secret의 REDIS_URL 비밀번호는 같아야 한다.

~~~yaml
architecture: standalone
image:
  digest: sha256:94663aefa4f26531c1f63dfe3d0ea175c45a6b70cd3d30323324a86d928532b0   # 8.10.5. 공개 이미지 태그가 latest뿐이라 고정한다
auth:
  password: <비밀 저장소에서 제공>
master:
  persistence:
    enabled: true
    size: 1Gi
    storageClass: gp2
~~~

~~~bash
helm upgrade --install redis oci://registry-1.docker.io/bitnamicharts/redis --version 28.3.16 -n url-shortener --values "$REDIS_HELM_VALUES_FILE"
kubectl wait -n url-shortener pod/redis-master-0 --for=condition=Ready --timeout=300s
kubectl wait -n url-shortener pvc --all --for=jsonpath='{.status.phase}'=Bound --timeout=300s
kubectl get pods,svc,pvc -n url-shortener
~~~

보호된 APP_SECRET_FILE에는 DATABASE_URL, DATABASE_READ_URL, REDIS_URL 세 키를 넣는다. DB host:port는 현재 terraform output의 rds_primary_endpoint와 rds_replica_endpoint를 사용한다. DB 비밀번호의 특수문자는 URL 인코딩한다. 문서에 있던 예전 endpoint와 자격 증명을 재사용하지 않는다.

~~~bash
cd /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/terraform
terraform output -raw rds_primary_endpoint
terraform output -raw rds_replica_endpoint
kubectl create secret generic url-shortener-secret -n url-shortener --from-env-file="$APP_SECRET_FILE" --dry-run=client -o yaml | kubectl apply -f -
kubectl get secret url-shortener-secret -n url-shortener -o json | jq -r '.data | keys[]'
~~~

Redis PVC는 `Bound`, 앱 Secret의 키는 `DATABASE_URL`, `DATABASE_READ_URL`, `REDIS_URL`이어야 한다. 위 명령은 키 이름만 출력한다. Secret 존재와 RDS `available` 상태는 비밀번호 인증 성공의 증거가 아니므로 9절에서 앱의 실제 DB 경로를 반드시 확인한다.

## 7. 모니터링 Secret과 Prometheus

monitoring의 `alert-sender` Secret(키 `token`·`irm-url`·`ops-prod.tmpl`)을 **이 절의 모니터링 Application 적용 전에** 먼저 만든다. main의 Alertmanager가 이 Secret을 마운트하므로 없으면 파드가 뜨지 않고 Watchdog도 멈춘다. 키의 뜻과 파일 꼴은 [wf03 README](../../cluster-addons/prometheus/wf03/README.md)의 6단계-3e 절에 있다. 예전 `ai-ops-alertmanager-auth`는 Alertmanager가 더 쓰지 않는다(ops-agent 6단계-3e).

보호된 파일로 grafana-admin-secret, alertmanager-slack-secret, alertmanager-heartbeat-secret을 만든다. Grafana Secret에는 admin-user와 admin-password, 두 Alertmanager Secret에는 webhook-url 키가 있어야 한다. 각 파일은 의도하지 않은 끝 줄바꿈 없이 준비한다. Secret 값이나 생성 명령의 리터럴을 가이드에 넣지 않는다.

위의 프로젝트 전용 로컬 자격 디렉터리에서 `GRAFANA_ADMIN_USER_FILE`, `GRAFANA_ADMIN_PASSWORD_FILE`, `SLACK_WEBHOOK_FILE`, `HEARTBEAT_WEBHOOK_FILE`의 경로를 지정한다. Slack·Watchdog 파일이 없으면 URL을 추측하거나 임시 가짜 URL로 Secret을 만들지 않는다. 나머지 준비 작업을 계속하되 이 절의 모니터링 완료 판정은 보류한다.

~~~bash
kubectl create secret generic grafana-admin-secret -n monitoring --from-file=admin-user="$GRAFANA_ADMIN_USER_FILE" --from-file=admin-password="$GRAFANA_ADMIN_PASSWORD_FILE" --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret generic alertmanager-slack-secret -n monitoring --from-file=webhook-url="$SLACK_WEBHOOK_FILE" --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret generic alertmanager-heartbeat-secret -n monitoring --from-file=webhook-url="$HEARTBEAT_WEBHOOK_FILE" --dry-run=client -o yaml | kubectl apply -f -
kubectl get secret grafana-admin-secret alertmanager-slack-secret alertmanager-heartbeat-secret alert-sender -n monitoring
~~~

네 Secret이 존재하고 필요한 키가 있는지 **값을 출력하지 않고** 확인한다. 적용 전에 Argo CD가 읽을 `main`의 Prometheus values도 점검한다. 특히 `retentionSize`는 `40GiB`처럼 단위 끝에 `B`가 필요하며 `40Gi`는 Prometheus CR에서 거부된다. 기존 수동 Helm release가 있으면 Argo CD와 이중 관리하지 않는다.

~~~bash
git fetch origin main
git show origin/main:cluster-addons/prometheus/values.yaml | rg 'retentionSize: "40GiB"'
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/prometheus/application.yaml
kubectl wait -n argocd application/kube-prometheus-stack --for=jsonpath='{.status.sync.status}'=Synced --timeout=600s
kubectl wait -n argocd application/kube-prometheus-stack --for=jsonpath='{.status.health.status}'=Healthy --timeout=600s
kubectl get prometheus,alertmanager -n monitoring
kubectl wait -n monitoring pod/prometheus-kube-prometheus-stack-prometheus-0 --for=condition=Ready --timeout=600s
kubectl wait -n monitoring pod/alertmanager-kube-prometheus-stack-alertmanager-0 --for=condition=Ready --timeout=600s
kubectl rollout status -n monitoring deployment/kube-prometheus-stack-grafana --timeout=600s
kubectl wait -n monitoring pvc --all --for=jsonpath='{.status.phase}'=Bound --timeout=600s
kubectl get pods,pvc -n monitoring
~~~

Argo CD Application은 외부 Helm chart 83.7.0과 `main`의 `cluster-addons/prometheus/values.yaml`을 조합한다. Prometheus CR 생성, Prometheus·Grafana·Alertmanager Pod `Ready`, 해당 PVC `Bound`까지 확인한 뒤 다음 단계로 간다. Secret과 Pod가 존재하는 것만으로 Slack/Watchdog의 실제 수신 성공을 단정하지 않는다.

### 7-1. EKS용 heartbeat URL

ops-agent 6단계의 EKS는 `HEARTBEAT_WEBHOOK_FILE`로 `~/.local/share/ops-agent/oncall/hc-eks-watchdog.url`을 쓴다. 자격 디렉터리의 `watchdog-heartbeat-url`은 예전 체크의 URL이라, 그것을 넣으면 EKS 체크에 핑이 오지 않는다.

### 7-2. StorageClass, Loki, Alloy, ops-agent 권한

Loki의 디스크가 `ops-gp3-expand`를 쓰므로 StorageClass를 먼저 넣는다. `ops-access`는 `monitoring`·`url-shortener`·`argocd` 이름공간이 있어야 한다. 이것이 없으면 Hermes의 EKS 읽기와 자동 재시작이 모두 403이 된다. 한 줄씩 Synced·Healthy를 확인하고 다음으로 간다.

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/storage/application.yaml
kubectl wait -n argocd application/ops-storage --for=jsonpath='{.status.health.status}'=Healthy --timeout=300s
kubectl get storageclass ops-gp3-expand
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/loki/application.yaml
kubectl wait -n argocd application/loki --for=jsonpath='{.status.health.status}'=Healthy --timeout=600s
kubectl wait -n monitoring pvc/storage-loki-0 --for=jsonpath='{.status.phase}'=Bound --timeout=300s
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/alloy/application.yaml
kubectl wait -n argocd application/alloy --for=jsonpath='{.status.health.status}'=Healthy --timeout=600s
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/ops-access/application.yaml
kubectl wait -n argocd application/ops-access --for=jsonpath='{.status.sync.status}'=Synced --timeout=300s
~~~

## 8. cert-manager, Traefik, DNS, Argo CD HTTPS·CI 인증

### 8-1. cert-manager

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/cert-manager/application.yaml
kubectl wait -n argocd application/cert-manager --for=jsonpath='{.status.sync.status}'=Synced --timeout=300s
kubectl wait -n argocd application/cert-manager --for=jsonpath='{.status.health.status}'=Healthy --timeout=300s
kubectl wait -n cert-manager deployment --all --for=condition=Available --timeout=300s
kubectl -n cert-manager get deployments,pods
~~~

cert-manager Deployment·Pod가 모두 준비되지 않으면 Traefik·인증서 단계로 넘어가지 않는다.

### 8-2. Traefik과 NLB

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/traefik/application.yaml
kubectl wait -n argocd application/traefik --for=jsonpath='{.status.sync.status}'=Synced --timeout=300s
kubectl wait -n argocd application/traefik --for=jsonpath='{.status.health.status}'=Healthy --timeout=300s
kubectl rollout status -n traefik deployment/traefik --timeout=300s
kubectl -n traefik get pods,svc
kubectl get ingressclass traefik
~~~

`traefik` Service에 NLB 호스트명이 할당되고 AWS Load Balancer 상태·Target Group이 정상인지 확인한 뒤에만 DNS를 갱신한다.

### 8-3. Route53 Alias와 등록기관 NS

아래는 **설치 시에만** 사용하는 `UPSERT` 절차다. `종료`·리소스 정리에서는 Route53 레코드와 Hosted Zone을 절대 삭제하거나 변경하지 않는다. 먼저 실제 공개 Hosted Zone ID와 현재 Traefik NLB의 Canonical Hosted Zone ID를 조회한다. 이름이 같은 사설 Zone이나 과거 nginx NLB를 선택하지 않는다.

~~~bash
TRAEFIK_NLB_DNS=$(kubectl -n traefik get svc traefik -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')
test -n "$TRAEFIK_NLB_DNS"
aws elbv2 describe-load-balancers --region ap-northeast-2 --query "LoadBalancers[?DNSName=='${TRAEFIK_NLB_DNS}'].[LoadBalancerArn,CanonicalHostedZoneId,Type,State.Code]" --output table
aws route53 list-hosted-zones-by-name --dns-name bidservice.store --query 'HostedZones[].[Id,Name,Config.PrivateZone]' --output table
~~~

조회 결과에서 공개 Zone의 ID를 `HOSTED_ZONE_ID`, 현재 `active` 상태인 Traefik `network` NLB의 Canonical Hosted Zone ID를 `NLB_ZONE_ID`로 설정한다. 기존 `api`·`argocd` A 레코드를 조회해 다른 서비스가 사용 중이거나 예상 밖 타입·대상이면 중단한다. 두 변수에 검증한 ID를 지정한 뒤에만 다음을 실행한다.

~~~bash
: "${HOSTED_ZONE_ID:?검증한 공개 Hosted Zone ID를 설정하세요}"
: "${NLB_ZONE_ID:?검증한 현재 Traefik NLB Zone ID를 설정하세요}"
aws route53 list-resource-record-sets --hosted-zone-id "$HOSTED_ZONE_ID" --query "ResourceRecordSets[?Name=='api.bidservice.store.' || Name=='argocd.bidservice.store.']" --output json
~~~

조회 결과의 두 이름·타입·대상이 의도한 운영 레코드인지 확인한다. 예상 밖 레코드가 있으면 **여기서 중단**하고 UPSERT를 실행하지 않는다. 확인이 끝난 경우에만 아래 변경 블록을 별도로 실행한다.

~~~bash
CHANGE_ID=$(aws route53 change-resource-record-sets --hosted-zone-id "$HOSTED_ZONE_ID" --change-batch "$(jq -nc --arg dns "$TRAEFIK_NLB_DNS" --arg zone "$NLB_ZONE_ID" '{Changes: (["api.bidservice.store.", "argocd.bidservice.store."] | map({Action:"UPSERT",ResourceRecordSet:{Name:.,Type:"A",AliasTarget:{HostedZoneId:$zone,DNSName:$dns,EvaluateTargetHealth:false}}}))}')" --query 'ChangeInfo.Id' --output text)
aws route53 wait resource-record-sets-changed --id "$CHANGE_ID"
aws route53 get-hosted-zone --id "$HOSTED_ZONE_ID" --query 'DelegationSet.NameServers' --output text
dig @1.1.1.1 bidservice.store NS +short
dig @1.1.1.1 api.bidservice.store A +short
dig @1.1.1.1 argocd.bidservice.store A +short
~~~

Route53의 NS 목록과 등록기관(가비아)의 NS 설정 및 공개 DNS 응답을 대조한다. NS 불일치나 Alias 미전파 시 다음 단계로 넘어가지 않는다. 기존 Alias를 삭제하지 않고 새 NLB 대상으로 갱신하는 것이 설치 동작이다.

### 8-4. Argo CD HTTPS와 GitHub Actions 인증

Argo CD 서버는 4절에서 내부 HTTPS `ClusterIP`로 설치했다. Traefik은 외부 TLS를 종료한 뒤 **서버 인증서를 검증하는 HTTPS**로 Argo에 연결한다. 앱 라우팅 Application을 적용하기 전 `ClusterIssuer`를 먼저 단독 적용·검증한다. 9절에서 라우팅 Application이 이 선언을 이어서 관리한다. 인증서는 `argocd-server-tls` Secret으로 발급되며 Argo 서버와 Traefik이 함께 사용한다. 인증서 최초 생성 후 Argo 서버를 한 번 재시작해 새 Secret을 읽도록 한다. 갱신된 인증서는 Argo가 자동으로 다시 읽는다. 기존 공개 HTTP ALB Ingress는 적용하지 않는다.

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/url-shortener/k8s/traefik/clusterissuer-traefik.yaml
kubectl wait clusterissuer/letsencrypt-traefik --for=condition=Ready --timeout=300s
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/url-shortener/k8s/argocd/argocd-server-certificate.yaml
kubectl wait -n argocd certificate/argocd-server-tls --for=condition=Ready --timeout=10m
kubectl rollout restart -n argocd deployment/argocd-server
kubectl rollout status -n argocd deployment/argocd-server --timeout=300s
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/url-shortener/k8s/argocd/argocd-backend-transport.yaml
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/url-shortener/k8s/argocd/argocd-traefik-https-ingress.yaml
curl -fsS -o /dev/null -w 'HTTP %{http_code}, TLS %{ssl_verify_result}\n' https://argocd.bidservice.store/
kubectl get ingress -A
~~~

HTTP `200`·TLS 검증 `0`을 확인한다. 이 Ingress는 인터넷에서 HTTPS로 접속할 수 있으므로 관리 UI 접근 제한은 별도 설계 대상이다. 기존 공개 HTTP ALB Ingress가 남았다면 해당 리소스의 소유권을 확인하고 제거한다.

Argo CD 관리자 자격과 GitHub CLI 인증을 준비한다. 기존 `ci-read` 역할이 있으면 새로 만들지 않고 정책을 확인한다. 읽기 권한만 가진 30일 토큰을 **출력·파일 저장 없이** Actions Secret으로 전달한다. 토큰의 값은 다시 조회할 수 없으며 실제 Actions 주입은 10절의 새 실행으로 검증한다.

~~~bash
set -o pipefail
argocd login argocd.bidservice.store --grpc-web
argocd proj role create default ci-read
argocd proj role add-policy default ci-read --resource applications --action get --object url-shortener --permission allow
argocd proj role create-token default ci-read --expires-in 720h --token-only | gh secret set ARGOCD_AUTH_TOKEN --repo url-shortener-platform/url-shortener-eks-platform
gh variable set ARGOCD_SERVER --body https://argocd.bidservice.store --repo url-shortener-platform/url-shortener-eks-platform
gh secret list --repo url-shortener-platform/url-shortener-eks-platform
gh variable list --repo url-shortener-platform/url-shortener-eks-platform
~~~

`ARGOCD_AUTH_TOKEN`과 `ARGOCD_SERVER`의 등록 여부, `ci-read`의 `default/url-shortener` 조회 정책, 토큰 만료일을 확인한다. HTTPS·인증 준비가 끝나기 전에는 앱 코드 변경을 `main`에 push/merge하지 않는다. 현재 Traefik 라우팅에는 IP 허용 목록이 있으므로 접속자 IP가 `url-shortener/k8s/traefik/middleware-ipallowlist.yaml`에 없으면 API HTTPS 요청은 `403`이다. 허용 IP 변경은 `main`에 반영된 뒤 Argo CD가 동기화해야 한다.

## 9. ECR 첫 이미지, 애플리케이션, Traefik 라우팅

두 Application은 `main`을 추적한다. **앱 Application 적용 전에** 현재 `main`의 `values.prod.yaml` 태그가 ECR에 있는지 확인한다. 없는 경우 `ImagePullBackOff`를 정상적인 중간 상태로 취급하지 않는다. `aws ecr describe-images`가 `ImageNotFoundException` 이외의 오류를 내면 권한·리전·저장소부터 조사한다.

~~~bash
cd /Users/jounghyeon/dev/Url-Shortener-EKS-Platform
git fetch origin main
IMAGE_TAG=$(git show origin/main:url-shortener/url-shortener-chart/values.prod.yaml | awk '$1 == "tag:" {print $2; exit}')
test -n "$IMAGE_TAG"
aws ecr describe-images --repository-name urlshortener --region ap-northeast-2 --image-ids "imageTag=$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text
~~~

`ImageNotFoundException`이면 앱 Application 등록을 보류하고 아래 수동 실행으로 이미지를 확보한다. `workflow_dispatch`의 `mode=image-only`는 기본값이며 main에서만 허용한다. 앱 코드를 의미 없이 변경하거나 로컬 Docker로 빌드·직접 ECR push하지 않는다.

~~~bash
gh workflow run ci-cd.yml --repo url-shortener-platform/url-shortener-eks-platform --ref main -f mode=image-only
gh run list --repo url-shortener-platform/url-shortener-eks-platform --workflow ci-cd.yml --limit 5 \
  --json databaseId,headSha,status,conclusion,url
~~~

정확한 실행 ID·source SHA를 확인하고 완료 후 `app-image-<run_id>-<attempt>` artifact의 `image-registration.json`과 실행 요약을 확인한다. 이 결과는 이미지 주소·태그·digest·전체 원본 커밋·신규/재사용 여부를 포함한다. **image-only 성공은 배포 성공이 아니다.** GitOps 커밋·Argo 검증·release 태그 등록·롤백은 실행하지 않는다. 기존 태그가 있으면 digest로 받아 전체 커밋과 linux/amd64를 검증한 뒤 재사용하며, 출처가 없거나 다른 커밋이면 중단한다.

검증된 결과의 태그를 `values.prod.yaml`의 `.api.image.tag`에 반영하는 별도 GitOps 변경을 검토·main 반영한다. 이미지 등록만으로 기존 Helm 태그가 자동 변경되지는 않는다. 아래 변수는 실제 실행 결과와 일치하는 값으로 지정하고, 최신 main이 그 태그를 가리키는지 확인한 뒤 ECR digest를 대조한다.

~~~bash
VERIFIED_IMAGE_TAG=REPLACE_WITH_SUCCESSFUL_RUN_TAG
VERIFIED_IMAGE_DIGEST=REPLACE_WITH_SUCCESSFUL_RUN_DIGEST
git fetch origin main
IMAGE_TAG=$(git show origin/main:url-shortener/url-shortener-chart/values.prod.yaml | awk '$1 == "tag:" {print $2; exit}')
test "$IMAGE_TAG" = "$VERIFIED_IMAGE_TAG"
IMAGE_DIGEST=$(aws ecr describe-images --repository-name urlshortener --region ap-northeast-2 \
  --image-ids "imageTag=$IMAGE_TAG" --query 'imageDetails[0].imageDigest' --output text)
test "$IMAGE_DIGEST" = "$VERIFIED_IMAGE_DIGEST"
~~~

위 비교가 성공해야 아래 앱 Application 등록으로 넘어간다. 앱 설치 후 일반 배포는 기존 자동 push 조건 또는 수동 `mode=deploy`로 검증한다. 수동 deploy도 기존 Argo 인증·정상 앱·롤백 준비 조건을 충족해야 한다. 자세한 재사용·실패 처리와 실행 결과 해석은 [앱 이미지 수동 복구](app-image-recovery.md)를 따른다.

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/url-shortener/k8s/argocd/application.yaml
kubectl wait -n argocd application/url-shortener --for=jsonpath='{.status.sync.status}'=Synced --timeout=600s
kubectl wait -n argocd application/url-shortener --for=jsonpath='{.status.health.status}'=Healthy --timeout=600s
kubectl rollout status -n url-shortener deployment/url-shortener-api --timeout=600s
kubectl -n url-shortener get pods,deploy,hpa,networkpolicy
kubectl wait -n argocd application/url-shortener --for=jsonpath='{.status.operationState.phase}'=Succeeded --timeout=600s
~~~

Application `Healthy`, API Pod `Ready`, PostSync `Succeeded`를 확인한다. 실제 Primary·Replica 비밀번호 인증과 역할, **모든 앱 Pod의 Redis PING**도 Secret 값을 출력하지 않고 검증한다. Primary의 `pg_is_in_recovery()`는 `False`, Replica는 `True`여야 한다. 앱은 Redis 장애 시 DB로 우회할 수 있으므로 `/items` 성공만으로 Redis가 정상이라고 판단하지 않는다. 하나라도 실패하면 라우팅 단계로 넘어가지 않는다. DB 인증 실패 시 Terraform 입력·RDS 회전 버전·앱 Secret을 대조하고, Redis 타임아웃 시 Service selector와 앱 NetworkPolicy의 Redis egress selector를 확인한다. DB 비밀번호 변경을 반영할 때는 Helm `secretRevision`도 올려 GitOps로 새 Pod를 만든다.

~~~bash
kubectl -n url-shortener exec deployment/url-shortener-api -- python -c 'from sqlalchemy import text; from app.core.database import write_engine, read_engine; w=write_engine.connect(); r=read_engine.connect(); assert w.scalar(text("select pg_is_in_recovery()")) is False; assert r.scalar(text("select pg_is_in_recovery()")) is True; print("primary_write=ok replica_read=ok")'
REDIS_CHECK_FAILED=0
for pod in $(kubectl -n url-shortener get pods -l app=url-shortener-api -o jsonpath='{.items[*].metadata.name}'); do
  kubectl -n url-shortener exec "$pod" -- python -c 'from app.core.cache import get_redis; c=get_redis(); assert c is not None and c.ping(); print("redis_ping=ok")' || REDIS_CHECK_FAILED=1
done
test "$REDIS_CHECK_FAILED" -eq 0
~~~

앱이 정상인 것을 확인한 뒤 복구 확인용 합성 요청 파드를 설치한다. 이 파드가 없으면 prod api 재시작 뒤 복구 확인이 늘 실패로 끝나 사람을 부른다.

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/ops-probe/application.yaml
kubectl wait -n argocd application/ops-probe --for=jsonpath='{.status.sync.status}'=Synced --timeout=600s
kubectl rollout status -n monitoring deployment/ops-probe --timeout=300s
~~~

Prometheus에서 `min(probe_success{job="ops-probe"})`가 1인지 확인한다. 0이면 앱 응답이나 NetworkPolicy를 본다.

앱이 정상이고 위 지표가 1인 것을 확인한 뒤에 EKS 알람 규칙(I7·I8·api 전체 다운)을 설치한다. 앱보다 먼저 설치하면 `OpsApiDown`이 아직 없는 앱을 장애로 보고 비상 호출까지 간다. `ops-probe`보다 먼저 설치하면 그 사이의 자동 재시작이 복구 확인에서 실패한다.

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/ops-rules/application.yaml
kubectl wait -n argocd application/ops-rules --for=jsonpath='{.status.sync.status}'=Synced --timeout=600s
~~~

DB와 Redis 경로가 모두 정상일 때만 별도 Traefik 라우팅 Application을 적용한다. 이 Application은 `url-shortener/k8s/traefik`의 ClusterIssuer, Middleware, HTTPS·HTTP redirect Ingress와 redirect Service를 관리한다. 과거 `traefik-canary`나 nginx Ingress는 적용하지 않는다.

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/url-shortener/k8s/argocd/application-traefik-routing.yaml
kubectl wait -n argocd application/url-shortener-traefik-routing --for=jsonpath='{.status.sync.status}'=Synced --timeout=600s
kubectl wait -n argocd application/url-shortener-traefik-routing --for=jsonpath='{.status.health.status}'=Healthy --timeout=600s
kubectl get clusterissuer letsencrypt-traefik
kubectl get ingress,middleware,certificate -n url-shortener
kubectl wait -n url-shortener certificate/url-shortener-tls --for=condition=Ready --timeout=10m
~~~

허용된 접속자 IP에서 `https://api.bidservice.store/readyz`와 `/items` 응답을 확인한다. IP 허용 목록 밖의 `403`은 예상된 차단이며 외부 기능 검증 통과로 기록하지 않는다.

## 10. 다음 앱 변경의 자동 CI/CD 검증

일반 배포에서는 8~9절에서 Argo CD HTTPS 인증서, Actions 변수·Secret, ECR의 현재 이미지, 앱·라우팅 Application의 `Synced/Healthy`, PostSync 성공, Primary·Replica 접속, API HTTPS 응답이 모두 확인된 뒤에만 새 앱 코드 변경을 `main`에 병합한다. **첫 이미지가 없는 경우에는 9절의 image-only 실행을 사용**하며, 이 실행은 배포 검증을 수행하지 않는다. 설치용 구성 수정만 있었다면 앱 배포 워크플로는 시작되지 않는다. 단지 CI를 실행하려고 의미 없는 앱 코드 변경을 만들 필요는 없다.

1. 실제 앱 변경 PR에 `url-shortener/app/**`, `Dockerfile`, `requirements.txt`, `requirements.lock` 중 워크플로 paths에 해당하는 변경이 있는지 확인한다.
2. `ARGOCD_SERVER`·`ARGOCD_AUTH_TOKEN` 등록, 토큰 만료·조회 정책, Actions `contents: write`와 `main` push 정책을 확인한다.
3. 승인된 앱 변경을 `main`에 병합한다. 이 `main` push로 `.github/workflows/ci-cd.yml`이 **자동** 시작된다. `develop` 병합이나 paths 밖의 변경은 배포 실행을 만들지 않는다.
4. 해당 실행에서 린트, ECR 이미지 push, `values.prod.yaml` 태그 커밋·push, Argo CD 동기화와 클러스터 내부 PostSync Job 완료, 검증 후 `release-` 태그 digest를 확인한다. Argo CD 토큰의 실제 Actions 주입도 이 새 실행으로 검증된다.
5. 실패하면 그 단계에서 중단한다. 이전 이미지가 없는 첫 실패는 자동 롤백 대상이 아니며, 새 원하는 상태가 실제로 정상인지 확인하기 전에는 배포 완료로 표시하지 않는다. 이전 이미지가 있을 때만 워크플로의 GitOps 롤백과 복구 상태를 확인한다.

이미 앱 변경이 `main`에 반영됐다면 새 병합을 반복하지 않는다. 9절의 ECR·앱·PostSync·DB·API 검증으로 **현재 배포 상태**를 확인한다. 과거 CI 실행을 재실행하면 변경 불가 태그와 충돌할 수 있다. 현재 상태 검증과 새 자동 CI 실행의 성공은 구분해 기록한다. Actions의 `GITHUB_TOKEN`이 만든 values 태그 커밋은 배포 실행을 다시 시작하지 않는다.

~~~bash
gh run list --repo url-shortener-platform/url-shortener-eks-platform --workflow ci-cd.yml --limit 5
kubectl get application url-shortener url-shortener-traefik-routing -n argocd
kubectl get pods,deploy,hpa,networkpolicy -n url-shortener
kubectl get certificate url-shortener-tls -n url-shortener
kubectl get application url-shortener -n argocd -o jsonpath='{.status.operationState.phase}{"\n"}'
curl -fsS https://api.bidservice.store/readyz
curl -fsS https://api.bidservice.store/items
~~~

외부 `curl`은 호출자 IP가 허용된 경우에만 통과한다. PostSync Job은 클러스터 내부 Service를 호출하므로 외부 IP 제한과 독립적으로 앱·DB 읽기 경로를 검사한다.

## 11. Karpenter

Karpenter를 설치할 때는 현재 `terraform output`의 `karpenter_node_role_arn`으로 노드 IAM 인증을 확인한다. 현재 Terraform은 EKS `API_AND_CONFIG_MAP` 인증 모드를 사용한다. 해당 역할의 access entry 또는 `aws-auth` 매핑이 이미 있다면 중복 생성하지 않는다.

~~~bash
cd /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/terraform
terraform output -raw karpenter_node_role_arn
aws eks list-access-entries --cluster-name urlshortener --region ap-northeast-2
eksctl get iamidentitymapping --cluster urlshortener --region ap-northeast-2
~~~

두 곳 모두 노드 역할 ARN이 없을 때만 다음 매핑을 만든다.

~~~bash
eksctl create iamidentitymapping --cluster urlshortener --region ap-northeast-2 --arn "$(terraform output -raw karpenter_node_role_arn)" --group system:bootstrappers,system:nodes --username 'system:node:{{EC2PrivateDNSName}}' --no-duplicate-arns
~~~

Karpenter 적용 전에는 기존 노드의 여유 CPU·메모리, 이미 Pending인 Pod, Controller 리소스 요청을 확인한다. 현재 Application 선언은 Controller Pod당 `500m CPU / 1Gi`를 요청하고 replica가 2개면 합계 `1 CPU / 2Gi`의 여유가 필요하다. 이 환경의 관리형 Node Group 목표 수는 3대다. 초기 Terraform 설치 시 `terraform.tfvars`의 `node_desired_size = 3`을 확인한다. 이미 생성된 Node Group은 EKS 모듈이 `desired_size` 변경을 무시하므로, Terraform 계획에 증설이 없다면 실제 Node Group 이름과 현재 크기를 조회한 뒤 EKS `update-nodegroup-config --scaling-config desiredSize=3`으로 증설하고 업데이트 성공·노드 3대 `Ready`를 확인한다. 수용 여력이 없으면 **적용을 멈춘다**. 기존 노드를 줄일 때는 PodDisruptionBudget이 적용되지 않을 수 있으므로 별도로 계획한다.

~~~bash
kubectl top nodes
kubectl describe nodes
kubectl get pods -A -o wide
rg -n 'replicas:|requests:|cpu:|memory:' /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/karpenter/application.yaml
~~~

여유가 확인되면 Karpenter Application을 적용하고 `Synced/Healthy`, Controller `Available`을 각각 확인한다. 그다음 EC2NodeClass의 `Ready`를 확인한 뒤 NodePool을 적용한다. 어느 단계든 시간 초과·불일치가 있으면 다음 리소스를 만들지 않는다.

~~~bash
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/cluster-addons/karpenter/application.yaml
kubectl wait -n argocd application/karpenter --for=jsonpath='{.status.sync.status}'=Synced --timeout=600s
kubectl wait -n argocd application/karpenter --for=jsonpath='{.status.health.status}'=Healthy --timeout=600s
kubectl wait -n karpenter deployment/karpenter --for=condition=Available --timeout=10m
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/url-shortener/k8s/karpenter/ec2nodeclass.yaml
kubectl wait ec2nodeclass/default --for=condition=Ready --timeout=10m
kubectl apply -f /Users/jounghyeon/dev/Url-Shortener-EKS-Platform/url-shortener/k8s/karpenter/nodepool.yaml
kubectl wait nodepool/default --for=condition=Ready --timeout=10m
kubectl get ec2nodeclass,nodepool,nodeclaim,nodes
kubectl -n url-shortener get pods,deploy
kubectl -n monitoring get pods
~~~

NodeClaim이 생겼다면 해당 노드가 `Ready`가 될 때까지 기다리고, API·Prometheus Pod가 다시 정상인지 확인한다. NodeClaim이 없다면 강제로 만들 필요는 없다.

과거 문서의 Pod 이름과 노드 이름은 재사용하지 않는다. 현재 저장소에는 Loki/로그 수집기를 배포하는 선언이 없으므로, 로그 수집 설치는 별도의 설계와 검증 대상으로 기록한다. 예전 Promtail 설치 명령을 그대로 실행하지 않는다.

### 11-1. AI 재설치 — 필수

앱·Argo·Prometheus·Karpenter의 앞 단계 검증 후 AI 저장소의 [AI 운영 재설치와 실습 절차(WF10 경로 · WF11 시나리오)](https://github.com/joungGo/url-shortener-ai-ops/blob/main/docs/runbooks/wf10-wf11-reinstall.md)를 수행한다. AI Terraform, 이미지 반입, 격리 lab, 정상 CI 준비, WF10 입력·렌더링·적용, S0 점검, 시나리오와 철거 순서가 그 문서에 있다. 1-1절의 AI ECR/IAM 생성만으로 AI 설치 완료로 표시하지 않는다.

**예전 B 경로(지금은 쓰지 않음, 2026-11-27 기준 역사 기록):** 아래 두 문단은 수동 큐 worker StatefulSet/PVC 방식의 설명이다. 새 설치에서 실행하지 않는다.

앱·Argo·Prometheus·Karpenter의 앞 단계 검증 후 [AI 클러스터 설치·정리 절차](ai-ops-cluster-lifecycle.md#설치-순서)를 반드시 수행한다. 1-1절의 AI ECR/IAM 생성만으로 AI 설치 완료로 표시하지 않는다. main 원본의 namespace·암호화 StorageClass, 새 이미지 등록/artifact·ECR 검사, 현재 API Service/Endpoint 주소로 생성한 private values와 `b4-values.worker.yaml` overlay를 이용해 수동 큐 worker StatefulSet/PVC·RBAC·NetworkPolicy·ServiceMonitor를 설치한다. 실습 모델 연결을 선택할 때는 [M6 비활성 gateway/proxy 절차](../../ai-ops/docs/B6-model-service-deployment.md) 후 [M7-2 준비 절차](../../ai-ops/docs/B6-model-campaign-deployment-preparation.md)를 수행한다. 현재 클러스터 API의 사설 `/32`를 다시 조회해 `prepare_model_service.py --prepared --api-cidr <현재 주소>`로 0/0 정의를 생성·검증한다. 기본·준비 배포만으로 실제 모델 활성화나 B 단계 완료를 표시하지 않는다.

이미지 등록은 자동화 담당자가 `ai-ops-image.yml`을 publish=true로 시작한다. GitHub 필수 사용자 승인이 waiting이면 해당 실행 승인에서 중지하고 승인 후 재개한다. 이 승인 설정을 제거하거나 과거 삭제된 digest를 재사용하지 않는다. `prepare_reinstall.py`가 조회만으로 새 환경값을 생성하며, Helm deployed·Ready·Bound·EBS 암호화·Prometheus up/heartbeat까지 확인해야 완료다. B-04 worker와 B-05 내부 경보 수신기를 `b5-values.receiver.yaml` overlay로 함께 복원한다. 이미지에 `alert_receiver.py`가 있고 앞서 준비한 두 Secret의 신뢰·인증값이 일치해야 한다. 외부 모델·운영 변경은 활성화하지 않는다. 수신기는 내부 TLS 9443만 열고 기존 Slack·Watchdog 분기는 보존한다. 예약 보관 정리는 새 이미지·worker overlay로 복원하고 enabled=1·예약 성공 시각·overdue를 함께 확인한다. worker probe·고정 큐 상태·실제 루프 진행 시각을 확인하고 과거 진단 heartbeat로 대신하지 않는다.

### 11-2. 진행 중인 M7 v2 캠페인 작업의 재개 준비

사용자가 진행 중인 **M7 v2 캠페인 작업을 이어가기 위해** `설치해`라고 요청한 경우, 11-1절의 기본 설치에 더해 이 절을 설치 완료 판정에 포함한다. 설치와 재개 준비는 모델 호출 승인이 아니다. [M7-2 비활성 배포](../../ai-ops/docs/B6-model-campaign-deployment-preparation.md), [M7-3 캠페인 검토·승인 경계](../../ai-ops/docs/B6-model-campaign-activation-preparation.md), [v2 연결 기록](../../ai-ops/docs/B6-model-ci-projection-v2-connection.md)을 함께 확인한다.

1. 새 클러스터의 `ai-model` gateway·프록시를 **복제수 0**, worker 모델 연결 꺼짐, 모델 API 키·client 토큰 Secret 없음으로 설치·검증한다. 이전 캠페인의 승인·Secret·PVC 장부·대상 UID·API `/32`·이미지 digest를 재사용하지 않는다.
2. 격리 실습 앱·Argo 연결·`ai-ci` worker/relay를 설치하고 현재 클러스터에서 CI 실패와 원복 자료가 자동 접수돼 규칙 보고서로 이어지는지 확인한다. 기존 실습 실행을 재사용하려면 출처·서명·대상 UID·정책 버전과 현재 클러스터 연결을 다시 확인한다. 새 실습 CI에 GitHub 환경 승인이 필요하면 그 실행의 사용자 승인에서 기다린다.
3. 현재 클러스터의 검증된 실패·원복 자료로 v2 정책의 **정제 샘플**을 만들고, 대상 UID·cluster fingerprint·현재 이미지 digest·구현/설정 해시·샘플 hash·API 키 지문·가격 확인일·기간/건수/비용 한도를 결합한 새 `prepared` 캠페인 검토안을 개인 저장소에 만든다. 두 API 요청 본문과 미래 CI 입력의 자동 전송 범위를 사람이 검토할 수 있게 제시한다. 원문 API 키·client 토큰·원시 로그는 문서·Git·출력에 넣지 않는다.
4. 검토안이 `activation_allowed=false`이며 승인·모델 호출·예산 예약이 0건인지 확인한다. 어제의 로컬 모델 보고서는 의미 검토 자료로 보존하지만 이전 캠페인 승인을 새 클러스터에 이전하지 않는다. 새 검토안의 만료와 Argo 실습 토큰 만료를 기록한다.

1~4가 끝나면 **`M7 재개 준비 완료`**로 기록한다. 기본 앱·AI 설치만 끝났거나 유효한 v2 입력·검토안을 만들지 못했다면 `기본 설치 완료, M7 재개 준비 미완료`로 구분해 남은 일을 알린다. 모델 활성화·유료 호출·향후 24시간 자동 전송은 새 캠페인의 구체적 범위에 대한 별도 명시 승인과 선택적 데이터 공유 설정 확인 후에만 진행한다. 승인이 없더라도 어제 보고서의 오프라인 의미 검토는 계속할 수 있다.

## 12. 미뤄 둔 개선 항목 검증

설치 성공과 개선 검증은 별도로 기록한다.

| 번호 | 확인할 결과 |
| --- | --- |
| 1, 6 | Prometheus Application의 Git values 반영, Prometheus·Alertmanager PVC와 재시작 후 데이터 유지 |
| 2, 33 | Helm 패키지·Docker 컨텍스트의 Secret 제외, 의존성 PR의 Terraform·Python·Docker·Helm 검사 |
| 3, 4 | HPA 확장 중 Argo CD 재동기화 후 replica 수, 최대 Pod 수에서 RDS 연결 수 |
| 5 | 쓰기 직후 Primary 조회 창과 세대별 캐시 키, Replica 지연 중 삭제 데이터 재삽입 방지 |
| 8, 21 | main 이외 OIDC 역할 거부, 허용·비허용 Pod 연결로 NetworkPolicy 실제 집행 확인 |
| 17, 19 | 애플리케이션 범위 알림식, 0/없음 지표 처리, 외부 Watchdog 수신 |
| 28, 30 | PostSync 성공·실패, 이전 이미지가 있는 경우 GitOps 롤백, ECR 현재·이전 이미지 pull과 release 태그 digest |
| 29, 32 | RDS Multi-AZ 장애조치, 격리 스냅샷 복원, 비밀번호 회전 버전·Secret 갱신·secretRevision 롤아웃 |
| 31 | S3 state 객체·버전·잠금, 다른 작업 디렉터리에서 같은 state 확인 |
| 36 | Traefik으로 /items 경로가 rewrite 없이 전달되는지 확인 |

RDS/ECR 보존, state, 비밀번호 회전, 의존성 갱신의 자세한 절차는 `docs/runbooks/`의 30~33번 runbook을 따른다. 34·35·39번은 아직 완료 항목이 아니다.

## 13. 정리할 때

운영 RDS에는 deletion_protection이 있고 운영 ECR에는 강제 삭제 금지가 있다. Terraform destroy를 바로 실행하지 않는다. 정리 순서와 Argo CD HTTPS Ingress·인증서, Traefik NLB, Prometheus Application, PVC 처리 방법은 `docs/runbooks/infrastructure-cleanup.md`를 따른다. **`종료` 때 Route53 Hosted Zone과 모든 레코드는 삭제·변경하지 않는다.** DNS Alias 갱신은 다음 설치의 8절에서만 수행한다. RDS 삭제 보호 해제는 별도 Terraform apply로 진행하고 ECR 이미지와 최종 스냅샷의 보존 대상을 확인한다. `docs/runbooks/30-rds-ecr-retention.md`의 보존 정책을 적용한다.
