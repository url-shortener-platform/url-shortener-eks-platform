# ops/ — AI 운영 에이전트의 변경 관문

AI 운영 에이전트([url-shortener-ops-agent](https://github.com/url-shortener-platform/url-shortener-ops-agent))가 이 저장소에 여는 PR을
사람 없이도 안전한지 기계가 먼저 판정하기 위한 파일이다. 에이전트는 `url-shortener-hermes-pr` App으로 PR만 열 수 있고, 병합은 하지 못한다.

| 경로 | 내용 |
|---|---|
| `catalog.yaml` | AI가 제안할 수 있는 값의 원본 목록(파일·키·형식·범위·승인 등급), AI App의 base별 허용·금지 경로, 비용 기준 |
| `checks/scope.py` | `ops-scope` 검사: AI App PR의 작성자·base·경로(규칙 S1~S6) |
| `checks/check_surface.py` | `ops-check` 값 검사: 엄격 스키마(허용 외 키 거절)·늘리기만(규칙 V1~V6) |
| `checks/preflight.py` | 빠른 실패 점검: 형식·만료·버전(PR), 인프라 가동·시계(실행 직전, 3단계에서 연결) |
| `checks/cost_guard.py` | 비용 검사: Infracost 월 비용 증가가 $10 초과면 승인 필요, $50 초과면 거절 |
| `cost/unit-prices.yaml` | Infracost가 모르는 값(PVC·Karpenter)의 단가표. 해당 값 파일이 생길 때 출처와 함께 채운다 |
| `surface/prod/open/` | 승인 불필요(자동 병합 대상) 값 파일. 배포와 연결하는 단계에서 추가한다 |
| `surface/prod/owned/` | 승인 필요 값 파일. 위와 같음 |
| `requests/` | 후속 실행 요청서. 요청 상태 Issue가 생기는 단계 전에는 받지 않는다(규칙 V6) |
| `access/` | 접근 부여 함수(AWS Lambda)와 bastion 1분 타이머, 둘이 같이 쓰는 규칙 판정(6단계-2, [access/README.md](access/README.md)) |

검사는 `pull_request`로 돌되 검사 코드는 **base 쪽(base.sha)**에서 받아 돌리고, PR에서는 카탈로그 값 파일의 내용만 API로 읽는다. PR 코드는 실행하지 않는다.
첫 값 파일은 `terraform/surface.auto.tfvars.json`(RDS 인스턴스 종류·저장공간)이며, 값 검증은 `terraform/modules/surface`가 한다.
DNS 레코드 값 파일 `terraform/dns/surface.auto.tfvars.json`(하위 존 `ops.bidservice.store`, 2단계-8-2)은 `terraform/modules/dns_values`가 검증하고, 같은 규칙을 `checks/catalog.py`의 `dns_record_errors`가 먼저 본다. apply 연결은 4단계다(`terraform/dns/README.md`).

시험: `python3 -m unittest discover -s ops/checks/tests`, `python3 -m unittest discover -s ops/access/tests`, `terraform -chdir=terraform/modules/surface test`, `terraform -chdir=terraform/modules/dns_values test`, `terraform -chdir=terraform/modules/access test`, `terraform -chdir=terraform/dns test`

거절 이유는 사람용 요약(step summary)과 함께 **기계가 읽는 annotation**으로도 남긴다: 제목 `ops-finding`(본문 JSON `{rule, field, reason, allowed, check}`), 비용은 `ops-cost`(`{level, delta_usd, …}`).
에이전트는 hermes-pr App(checks:read)으로 이 annotation을 읽어 값을 고쳐 다시 낸다(설계 G5, 2회까지). 카탈로그의 `reversible: false` 키는 되돌리기 PR을 열지 않는다(설계 R4).
검사가 끝나면 `ops-notify`(workflow_run, main의 파일)가 `notify_gate.py`로 필수 검사 3개(ops-scope·ops-check·C03)의 완료와 판정을 보고, ops-gate App(ops-exec actions 쓰기만)으로 비공개 ops-exec의 `ops-notify`를 부른다. ops-exec는 같은 Slack 스레드에서 에이전트에게 "이어보기"를 알리고, 에이전트는 판정을 GitHub에서 다시 읽는다(2단계-5). PR 코드는 받지 않는다.

앱 알람 기준값(2단계-8-4, 설계 P4): `url-shortener/url-shortener-chart/ops-alerts.json`의 기준값·지속 시간 10개를 `templates/prometheusrule.yaml`이 `.Files.Get`으로 읽는다(키가 없으면 렌더 실패). 알람 룰은 자동 조치의 계기라 소유자 승인 PR로만 바꾸고(자동 병합 대상 아님), 규칙 식·끄기·심각도·`ai_ops` 이름표·Watchdog은 템플릿에만 있어 값 PR로는 못 바꾼다. main에 병합된 값은 dev 맞추기 PR(S7)로 dev에 들어가야 minikube Argo CD가 반영한다.

본인 승인 필수 검사(2단계-8-6, 설계 결정 2): PR이 열리거나 바뀌거나 리뷰가 달리면 `ops-approval-signal`(권한·비밀 없음)이 돌고, 그 뒤 main의 `ops-approval-notify`(workflow_run)가 ops-gate App으로 비공개 ops-exec의 `ops-approval`에 PR 번호만 넘긴다. ops-exec는 파일마다 CODEOWNERS 담당 팀 → 신원 대응표 역할로 승인할 수 있는 사람을 세어, 2명 이상인데 요청자 본인 승인만 있으면 failure, 담당자 승인이 없으면 pending, 1명뿐이면 본인 승인을 허용하고 요청 상태 Issue에 기록한다. 상태 `ops-approval`은 ops-approval App(statuses 쓰기만, 키는 ops-exec에만)이 쓰고, main·lock-test 룰셋의 필수 검사가 출처를 그 App으로 고정한다. 자동 병합(`ops-automerge`)도 이 상태가 success일 때만 병합한다. 사람 PR은 작성자 본인 승인을 GitHub가 막으므로 바로 success다.

화면 승인 관문(4단계-1, exec-gate): 자동 4종 밖 조치(`rds-temp-user`·`security-patch`)는 비공개 ops-exec의 `ops-run`이 Slack 요청 원문을 직접 읽어 승인 카드를 올린 뒤, ops-gate App으로 이 저장소의 `exec-gate`(환경 `exec-prod`: 필수 승인자, main만, 관리자 우회 끔)를 부른다. `exec-gate`는 비밀·권한 없이 승인 대기만 한다. ops-run이 그 run의 승인 기록·run 이름(요청 번호·확인 코드)·파일 경로·브랜치·부른 쪽을 API로 조회해 맞을 때만 실행하고, 30분 안에 승인이 없거나 거절하면 그 run을 취소하고 조치 0회다. 요청 원문은 이 공개 저장소에 남기지 않는다.

승격 PR(2단계-8-3 G2): 에이전트가 `promote/op-<요청번호>-<커밋 7자리>` 브랜치를 dev 커밋 그대로 만들어 main으로 연다. `ops-scope` S6는 base가 main인지, head 커밋이 이름의 7자리로 시작하고 dev에 들어 있는지(GitHub compare), 경로가 dev·main 허용 범위 안이고 금지 경로가 아닌지 본다. 검사가 끝나면 값 PR처럼 `ops-notify`가 알리고, 자동 병합(`ops-automerge`)은 `ops/op-` 브랜치만 보므로 승격 PR은 사람이 병합한다.

dev 맞추기 PR(S7): main은 최신 main을 포함한 PR만 병합하므로(ops-lock 최신 요구), dev 배포 커밋에 main이 없으면 에이전트가 먼저 `sync/op-<요청번호>-<main 커밋 7자리>` 브랜치를 main 커밋 그대로 만들어 dev로 PR을 연다. S7은 base가 dev인지, head 커밋이 이름과 같고 main에 들어 있는지만 본다. 이 조건이 모두 확인된 PR은 `ops-check`도 후속 요청서 규칙 V6을 보지 않는다(main에 쌓인 요청서가 한꺼번에 들어오고, 후속 작업은 main push에서만 시작한다. V1~V4는 그대로). 사람이 "Create a merge commit"으로 병합하고, 배포가 Healthy가 되면 다시 승격을 요청한다.

자동 병합(2단계-6): `ops-automerge`(workflow_run + 15분 예약, main의 파일)가 `automerge_gate.py`로 AI App의 값 PR 중 담당자 없는 파일만 바꾸고 검사·비용이 통과한 것을 골라, 대상 브랜치에 두 장치(ops-main·ops-lock, `ops/rulesets/`)가 켜진 것을 확인한 뒤 ops-merge App 토큰으로 head SHA를 지정해 병합한다. 변수 `OPS_AUTOMERGE`(off·lock-test·on)가 off면 아무것도 하지 않는다. 담당자 없는 값 파일은 지금 `ops/surface/prod/open/app.json`(배포 연결은 2단계-8)과 `terraform/dns/surface.auto.tfvars.json`(apply 연결은 4단계)이다.
