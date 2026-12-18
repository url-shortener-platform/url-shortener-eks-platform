# ops/access — 접근 부여·회수 (ops-agent 6단계-2)

Slack 요청 하나로 요청자의 공인 IP에서 bastion SSH(tcp 22)를 정해진 시간만 열고, 만료되면 사람 클릭 없이 닫는다.
설계와 결정은 설계 사이트 `65-stage6-plan.html#s6p-t2rev`(결정 3·11 수정, 12-18 확정)에 있다.

| 파일 | 어디서 도나 | 하는 일 |
|---|---|---|
| `access_rules.py` | 아래 둘이 같이 씀 | 확인 코드 계산, 공인 /32 판정, 규칙을 남겨도 되는지 판정(fail-closed), 계정 잠금 판정 |
| `grant.py` | AWS Lambda(6-2b에서 배포) | 부여 함수. 아래 순서로 만든다 |
| `bastion_timer.py` | bastion, root, 1분마다(6-2b) | 근거가 다 맞는 규칙만 남기고 나머지를 지운다. 살아 있는 규칙이 없는 요청 계정은 세션을 끊고 잠근다 |

## 부여 함수 순서

1. 입력 검사: 요청 번호 `op-xxxxxxxx`, 별칭, 10~240분, `not_after`(지금 ≤ not_after ≤ 지금+60분), IP 버전, 확인 코드, 게이트 run 번호.
2. SSM SecureString `/ops/access/ip/<별칭>`에서 `{"cidr", "salt"}`와 버전을 읽는다. 버전이 승인 때와 다르면 거절한다(승인 뒤 IP를 다시 등록함).
3. 확인 코드 = 정규화 JSON `{rid, alias, minutes, not_after, ip_hash, ip_version}`의 sha256 앞 12자리, `ip_hash` = sha256(salt + CIDR).
   salt는 IP와 함께 비밀로 둔다. IPv4는 2^32개뿐이라 salt가 없으면 공개 run 이름의 코드로 IP가 역산된다.
4. SSM `/ops/access/used/<요청 번호>`를 덮어쓰기 금지로 만든다. 이미 있으면 거절한다(다시 실행 0회).
5. 규칙 1개(tcp 22, 공인 /32)를 태그 `ops:managed=access`·`ops:rid`·`ops:created`·`ops:expires`(UTC)·`ops:run`과 함께 만든다.
6. EventBridge Scheduler 1회 예약 `ops-access-<요청 번호>`(그룹 `ops-access`, `at()` UTC, `DELETE`, 범용 대상 EC2 규칙 삭제)을 만든다. 못 만들면 규칙을 지운다.
7. 규칙을 다시 조회해 SG·CIDR·포트·태그가 만든 값과 같은지 본다(조회 지연은 1·2·4초 뒤 다시 봄). 어긋나면 규칙을 지운다.

실패 뒤에도 회수 예약은 지우지 않는다(규칙 삭제 실패·조회 지연으로 규칙이 남았을 때의 뒷받침). 5에서 예외가 나면 같은 요청 번호 태그의 규칙을 찾아 지운다.

결과 `outcome`: `granted`, `refused`(아무것도 만들지 않음), `failed`(`rule_left`: `false`·`true`·`"unknown"`). 결과는 공개 러너 로그에 보일 수 있어 오류는 코드만 싣는다. 자세한 문구는 IPv4를 `<ip>`로 가려 CloudWatch에만 남긴다(AWS 오류 문구에는 IP·계정 ID·역할 ARN이 들어갈 수 있음).

## 회수가 서로 기대지 않는 세 경로(결정 3 수정)

1. AWS 1회 예약: 규칙마다 만료 시각에 그 규칙만 지운다(주 경로).
2. bastion 1분 타이머: 태그와 규칙 내용만 보고 지운다. 열린 SSH 세션을 끊고 계정을 잠그는 것(만료일 1, `!!` 기본 계정도. 잠금이 실패해도 세션은 끊음)도 여기서 한다. 규칙을 지워도 추적 중인 연결은 시간 초과(기본 5일)까지 남기 때문이다. 조회·판정·설정 파일이 어떤 이유로든 실패하면 5분 안의 마지막 성공 조회로, 그보다 오래되면 모든 요청 계정을 잠근다. 설정 파일 `/etc/ops-access/config.json`: `{"region", "group_id", "core_sources": [고정 규칙이 출처로 참조할 수 있는 SG id]}`.
3. ops-exec `ops-sweep`: 승인 기록과 대조한다(6-2c).

IAM은 SG까지만 묶고 포트·CIDR은 묶지 못한다(EC2 서비스 권한 참조, 12-18 확인). 그래서 규칙 추가 권한은 부여 함수 역할에만 두고, 부여 함수를 거치지 않은 규칙은 타이머가 지운다. 6-2b에서 더할 것: 규칙 내용·태그를 나중에 바꾸는 `ec2:ModifySecurityGroupRules`와 생성 때 밖의 `ec2:CreateTags`를 거부(태그는 `ec2:CreateAction=AuthorizeSecurityGroupIngress`일 때만), 회수 예약의 실패 큐(SQS)와 알람, 함수 시간 제한 120초(함수는 남은 시간이 60초 미만이면 요청 번호를 쓰기 전에, 45초 미만이면 규칙을 만들기 전에 거절한다), bastion 설정 파일을 타이머보다 먼저 배치(bastion SG에 핵심 인프라 고정 규칙이 있으면 출처 SG를 `core_sources`에 넣는다. 빠지면 타이머가 1분 안에 지운다).

## 시험

```bash
python3 -m unittest discover -s ops/access/tests
```

boto3와 aws CLI는 부르지 않는다. 가짜 클라이언트로 호출 모양과 오류 코드 처리까지 본다. Python 3.9 호환(bastion Amazon Linux 2023 기본 python3).
실물에서 확인할 것(3.5 리허설): EC2 범용 대상 1회 예약이 실제로 규칙을 지우는지, ingress 인자 없는 bastion SG에 규칙이 있어도 terraform plan 변경이 0인지.
