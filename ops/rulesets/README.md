# 자동 병합 보호 룰셋(ops-agent 설계 결정 5, 2단계-6)

승인 0명인 모든 순간에 두 장치가 켜져 있어야 한다. 룰셋은 사용자가 GitHub 화면에서 만들고(API로 보호 설정을 바꾸지 않음),
이 폴더의 JSON은 화면 입력과 대조하는 기준이다(GitHub가 채우는 기본값까지 실제 API 결과와 같게 둔다). `ops/checks/automerge_gate.py`가 매번 브랜치 규칙 API로 두 장치를 확인한다.

| 파일 | 장치 | 내용 |
|---|---|---|
| `ops-main.<branch>.json` | 코드 소유자 승인 | PR 필수(승인 0명), 코드 소유자 승인, 새 push에 승인 취소, 필수 검사 `ops-scope`·`ops-check`·`C03 Main PR Gate` 출처 GitHub Actions(15368) 고정, 최신 base 필요(strict). **우회 없음** |
| `ops-lock.<branch>.json` | 직접 push 차단 | Restrict updates. 우회는 ops-merge App(6041217), 저장소 관리자(역할 5), 승인자 팀 ops-approvers(팀 20987998, 2단계-7), **모두 PR에서만** |
| `ops-main.<branch>.json`의 `ops-approval`(2단계-8-6) | 본인 승인 필수 검사 | 필수 검사에 `ops-approval` 추가, 출처 ops-approval App(6128232) 고정. 승인할 수 있는 사람이 2명 이상이면 요청자 본인 승인으로 코드 소유자 승인을 채울 수 없다(판정은 ops-exec `scripts/approval.py`). 자동 병합도 이 상태 success를 요구 |
| `snapshot-main-20261204.json` | 원복 기준 | 바꾸기 전 main 클래식 보호(승인 1, 새 push에 승인 취소, C03 strict, force push·삭제 금지) |

역할 나눔: 클래식 보호는 C03·strict·force push 금지, 룰셋은 코드 소유자 승인·검사 출처 고정·push 차단.

## 적용 순서
1. 이 PR을 지금 보호(클래식 승인 1)로 병합. 환경 `ops-merge`(main에서만)와 키, 변수 `OPS_AUTOMERGE=off`.
2. lock-test를 main 기준으로 다시 만들고 `*.lock-test.json` 두 룰셋을 화면에서 만든다.
3. lock-test 시험(`OPS_AUTOMERGE=lock-test`): 공격 8종 모두 거부, 정상 2종 병합, 장치 하나를 끄면 자동 병합 0회. 하나라도 다르면 중단.
   - 공격: ① hermes-pr 직접 push ② hermes-pr 병합 ③ ops-merge가 승인 안 된 승인 필요 PR 병합 ④ 혼합 PR(담당자 있는 파일 포함) ⑤ 검사 실패 PR
     ⑥ ops-merge의 PR 없는 push ⑦ 승인 뒤 새 push ⑧ 관리자 직접 push(사용자)
   - 정상: ㉠ 승인 불필요 PR 자동 병합 ㉡ 승인 완료된 승인 필요 PR 병합. ㉢ promote/* 갱신은 승격 경로(2단계-8)에서 시험.
4. main에 `*.main.json` 두 룰셋 → `GITHUB_TOKEN=$(gh auth token) python3 ops/checks/ruleset_compare.py --branch main`이 두 줄 모두 ✅(이름 외 같음). lock-test도 같은 명령으로 대조한다.
5. Hermes 정지 → 클래식 승인 1→0(사용자) → 바로 ②③⑥ 다시 시험. 하나라도 통과하면 즉시 0→1.
6. `OPS_AUTOMERGE=on` → 승인 불필요 PR 1건 자동 병합 확인.

## 뒤처진 PR
필수 검사가 최신 base를 요구(strict)하므로, 조건을 모두 갖췄는데 대상 브랜치보다 뒤처진 PR은 ops-automerge가 병합 대신 `update-branch`(head SHA 지정)만 한다.
갱신 커밋에 검사가 다시 돌고 끝나면 다시 판정해 병합한다. 대상 브랜치의 workflow 파일 변경을 끌어오는 갱신이나 충돌은 거절되므로 사람이 갱신한다.

## 승인자 팀(2단계-7 팀 권한)
승인·병합 권한은 사람이 아니라 팀에 붙는다. 팀을 옮기면 권한이 같이 바뀐다.
- `.github/CODEOWNERS`: 값 파일 `terraform/surface.auto.tfvars.json`만 관리자 팀과 승인자 팀이 함께 담당한다. 코드·workflow·CODEOWNERS는 관리자 팀만 담당한다.
- ops-lock 우회에 승인자 팀(PR에서만)이 있어서, 승인자 팀원은 코드 소유자 승인과 검사 3개를 통과한 PR을 병합할 수 있다. 직접 push는 할 수 없다.
- 요청자 팀(triage)은 승인해도 인정되지 않고, 병합 권한도 없다.
- 팀 멤버십과 Slack 신원 대응표의 역할이 같은지는 ops-agent의 `bin/check-people.py`로 확인한다.

## 되돌리기(이 순서)
`OPS_AUTOMERGE=off` → 클래식 승인 0→1 → ops-lock 우회에서 ops-merge 제거 → App 정지·룰셋 해제.
승인자 팀 권한만 되돌릴 때: ops-lock 우회에서 ops-approvers 제거 → CODEOWNERS 값 파일 줄 삭제 PR.
