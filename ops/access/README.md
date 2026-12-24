# ops/access — 접근 부여·회수 (ops-agent 6단계-2)

Slack 요청 하나로 요청자의 공인 IP에서 bastion SSH(tcp 22)를 정해진 시간만 열고, 만료되면 사람 클릭 없이 닫는다.
설계와 결정은 설계 사이트 `65-stage6-plan.html#s6p-t2rev`(결정 3·11 수정, 12-18 확정)에 있다.

| 파일 | 어디서 도나 | 하는 일 |
|---|---|---|
| `access_rules.py` | 아래 둘이 같이 씀 | 확인 코드 계산, 공인 /32 판정, 규칙을 남겨도 되는지 판정(fail-closed), 계정 잠금 판정 |
| `grant.py` | AWS Lambda(6-2b에서 배포) | 부여 함수. 아래 순서로 만든다 |
| `bastion_timer.py` | bastion, root, 1분마다(6-2b) | 근거가 다 맞는 규칙만 남기고 나머지를 지운다. 살아 있는 규칙이 없는 요청 계정은 세션을 끊고 잠근다 |
| `db_access.py` | AWS Lambda 셋, VPC 안(6-2e) | 요청 번호의 DB 계정 `op_<8자리>`를 만들고(create), 기본·복제본 세션까지 닫고(revoke), 점검한다(sweep) |
| `pgwire.py` | 위 함수 | 표준 라이브러리만 쓰는 PostgreSQL 최소 클라이언트(TLS verify-full·X.509 엄격 검사, 평문 비밀번호 = IAM 토큰, 단순 질의. 두 문장 이상 응답은 탐지해 오류, 시간 초과·끊김이면 연결을 버림) |
| `sql/first-time.sql`, `sql/admin-log.sql` | prod RDS 기본, master가 한 번 | 관리 계정 `ops_access_admin`, 세션 종료 함수 둘, 관리 계정 DDL 기록 |
| `rds-ca-ap-northeast-2.pem` | 위 함수 | RDS 지역 CA 묶음(공개 인증서 3개, sha256 `913fb5b8…b229`, 12-19). verify-full의 유일한 신뢰 근거 |

## 부여 함수 순서

1. 입력 검사: 요청 번호 `op-xxxxxxxx`, 별칭, 10~240분, `not_after`(지금 ≤ not_after ≤ 지금+60분), IP 버전, 확인 코드, 게이트 run 번호.
2. SSM SecureString `/ops/access/ip/<별칭>`에서 `{"cidr", "salt", "key"}`와 버전을 읽는다. 버전이 승인 때와 다르면 거절한다(승인 뒤 IP·공개키를 다시 등록함).
   `key`는 요청자의 ed25519 공개키 한 줄이다(옵션 없음, 주석은 버림). ops-exec가 신원 대응표에서 옮겨 IP와 함께 등록한다(6-2c).
   등록 값이 SecureString이 아니면(평문 IP) 거절한다. ops-exec 등록 역할의 PutParameter는 형식을 IAM으로 묶지 못하기 때문이다.
3. 확인 코드 = 정규화 JSON `{rid, alias, minutes, not_after, ip_hash, ip_version, key_fp}`의 sha256 앞 12자리, `ip_hash` = sha256(salt + CIDR),
   `key_fp` = OpenSSH 지문(`SHA256:…`, 승인 카드에 보인다). salt는 IP와 함께 비밀로 둔다. IPv4는 2^32개뿐이라 salt가 없으면 공개 run 이름의 코드로 IP가 역산된다.
4. SSM `/ops/access/used/<요청 번호>`를 덮어쓰기 금지로 만든다. 이미 있으면 거절한다(다시 실행 0회).
4-1. SSM `/ops/access/key/<요청 번호>`에 `{"rid", "key", "expires"}`를 덮어쓰기 금지로 쓴다(6-2c). 못 쓰면 규칙을 만들지 않는다. bastion 타이머가 이 값으로 계정을 만든다.
5. 규칙 1개(tcp 22, 공인 /32)를 태그 `ops:managed=access`·`ops:rid`·`ops:created`·`ops:expires`(UTC)·`ops:run`과 함께 만든다.
6. EventBridge Scheduler 1회 예약 `ops-access-<요청 번호>`(그룹 `ops-access`, `at()` UTC, `DELETE`, 범용 대상 EC2 규칙 삭제)을 만든다. 못 만들면 규칙을 지운다.
7. 규칙을 다시 조회해 SG·CIDR·포트·태그가 만든 값과 같은지 본다(조회 지연은 1·2·4초 뒤 다시 봄). 어긋나면 규칙을 지운다.

실패 뒤에도 회수 예약은 지우지 않는다(규칙 삭제 실패·조회 지연으로 규칙이 남았을 때의 뒷받침). 5에서 예외가 나면 같은 요청 번호 태그의 규칙을 찾아 지운다.

결과 `outcome`: `granted`, `refused`(아무것도 만들지 않음), `failed`(`rule_left`: `false`·`true`·`"unknown"`). 결과는 공개 러너 로그에 보일 수 있어 오류는 코드만 싣는다. 자세한 문구는 IPv4를 `<ip>`로 가려 CloudWatch에만 남긴다(AWS 오류 문구에는 IP·계정 ID·역할 ARN이 들어갈 수 있음).

DB 계정(6-2e) 단계는 7 뒤에 붙는다. 8. DB 회수 1회 예약 `ops-access-db-<rid>`(같은 그룹, 대상은 DB 회수 함수, 입력 `{"rid"}`)을 먼저 만든다.
9. DB 생성 함수를 동기로 한 번 부른다(다시 부르지 않음, 읽기 50초 = 함수 30초 + 콜드 스타트 10초 + 여유).
`created`이고 이름·만료가 맞을 때만 `granted`다. 그 밖이면(호출 오류·`failed`·`refused`·어긋남) 규칙을 먼저 지우고
DB 회수 함수를 비동기로 부른다(`step: "db"`, `db_revoke`: `requested`·`failed`). 읽기 제한이 생성 함수보다 길어서,
회수 요청은 생성 함수가 끝났거나 시간 제한으로 끊긴 뒤에 돈다(끊기면 커밋 전 트랜잭션은 되돌려짐).
남은 시간이 110초(DB 단계 앞)·90초(생성 바로 앞) 밖이면 DB를 건드리지 않고 규칙을 지운다(`db_time`). 실패 경로까지 덮는 값이다.
결과의 `db_schedule`·`db_user`는 만든(만들려 한) 뒤에만 싣는다. 함수 시간 제한은 180초다(access-apply 읽기 210초).

## 회수가 서로 기대지 않는 세 경로(결정 3 수정)

1. AWS 1회 예약: 규칙마다 만료 시각에 그 규칙만 지운다(주 경로).
2. bastion 1분 타이머: 태그와 규칙 내용만 보고 지운다. 살아 있는 규칙이 있는데 계정이 없는 요청은 키 기록(`/ops/access/key/<rid>`)의 요청 번호·만료가 규칙 태그와 같을 때만 계정을 만든다(6-2c, 아래). 열린 SSH 세션을 끊고 계정을 잠그는 것(만료일 1, `!!` 기본 계정도. 잠금이 실패해도 세션은 끊음)도 여기서 한다. 규칙을 지워도 추적 중인 연결은 시간 초과(기본 5일)까지 남기 때문이다. 조회·판정·설정 파일이 어떤 이유로든 실패하면 5분 안의 마지막 성공 조회로, 그보다 오래되면 모든 요청 계정을 잠근다. 설정 파일 `/etc/ops-access/config.json`: `{"region", "group_id", "core_sources": [고정 규칙이 출처로 참조할 수 있는 SG id]}`.
3. ops-exec `ops-sweep`: 승인 기록과 대조한다(6-2c).

IAM은 SG까지만 묶고 포트·CIDR은 묶지 못한다(EC2 서비스 권한 참조, 12-18 확인). 그래서 규칙 추가 권한은 부여 함수 역할에만 두고, 부여 함수를 거치지 않은 규칙은 타이머가 지운다.

## AWS 자리(6-2b, `terraform/modules/access`)

| 자원 | 내용 |
|---|---|
| bastion SG | ingress 인자 없음(요청 규칙은 terraform이 건드리지 않음). 출구는 RDS SG 5432와 HTTPS 443뿐. RDS SG 쪽 입구는 핵심 root `rds.tf`의 고정 규칙. 교체할 때는 새 SG를 먼저 만든다(`create_before_destroy`) |
| bastion(기본 꺼짐) | AL2023 arm64 `t4g.nano`, 공인 서브넷, IMDSv2·홉 1. 키 쌍이 없다. EC2 Instance Connect는 지우고, 남아 있으면 sshd를 막는다(옆문보다 SSH 없음). SSM 에이전트는 부팅 초기(`bootcmd`)에 막는다. cloud-init이 이 디렉터리의 `access_rules.py`·`bastion_timer.py`, 설정 파일, sshd 설정을 쓰고 마지막에 1분 타이머를 켠다. sshd는 `ops-access` 그룹만 받고, TTY 없이 읽기 복제본의 5432로만 터널을 연다(`PermitOpen`, 6-2e-2부터 기본(primary) 없음). 세션은 강제 명령(`ForceCommand ops-access-token`)으로 토큰 스크립트만 돈다(아래 "DB 토큰"). 호스트 키는 ed25519 하나만 내놓는다(`HostKey`). 접속 하나에 세션 하나(`MaxSessions 1`), 요청 계정마다 `MemoryMax=256M`·`TasksMax=64`(`user-.slice.d`) 타이머가 비정상으로 끝나면(잡지 못한 예외·50초 시간 제한·import 실패·계정 잠금 실패) 비상 유닛이 모든 요청 계정을 잠그고 세션을 끊는다. 조회·규칙 삭제 오류는 종료 코드 3이고 비상 유닛을 부르지 않는다 |
| 부여 함수 | `grant.handler`, python3.13 arm64, 시간 제한 120초(함수의 남은 시간 하한 60·45초와 맞춤). 환경 변수 `ACCESS_SG_ID`·`ACCESS_SCHEDULE_GROUP`·`ACCESS_SCHEDULE_ROLE_ARN`·`ACCESS_SCHEDULE_DLQ_ARN`. 로그는 상시 root(`terraform/github-oidc`)의 `/ops/access/grant`(90일)에 쓴다(`logging_config`, 6-2c 결정 A). 그 root를 먼저 apply해야 핵심 plan이 된다 |
| 부여 함수 역할 | IP 읽기(`/ops/access/ip/*`), 요청 번호 표지(`/ops/access/used/*`)·요청 번호별 공개키(`/ops/access/key/*`) 쓰기(둘 다 `ssm:Overwrite=false`만), bastion SG에만 규칙 추가(새 규칙 자원은 `ops:managed=access`·태그 키 다섯 개 조건), 생성 때 태그만, 되돌리기 삭제, 그룹 안 예약 만들기(지우기 권한 없음), 예약 역할을 Scheduler에만 넘기기 |
| 예약 역할 | 이 계정의 `ops-access` 그룹 예약만 맡음(`aws:SourceArn`·`aws:SourceAccount`). bastion SG 규칙 삭제, 실패 큐 보내기 |
| bastion 역할 | 규칙 조회, bastion SG 규칙 삭제, 요청 번호별 공개키 읽기(`/ops/access/key/*`). IP 등록 값은 못 읽는다. 6-2e-2: 읽기 복제본의 `op_????????` DB 사용자로 `rds-db:connect`(토큰 서명), 자기 호스트 키 쓰기(`/ops/access/hostkey` 하나, 별도 정책에서 지금 인스턴스 자격으로만: `ec2:SourceInstanceARN`. 옛 bastion에서 빼낸 자격으로 새 키 기록을 위조하지 못하게) |
| access-apply 호출 역할 | main의 `access-apply.yml`이 `access-apply` 환경 승인 뒤에만 맡음. 부여 함수 호출 하나 |
| ops-exec 역할 둘(6-2c) | 비공개 ops-exec main의 workflow 하나씩에만 묶는다(환경 없음). `access`(`ops-access.yml`): IP·공개키 등록(`/ops/access/ip/*` 쓰기), 규칙 조회. `sweep`(`ops-sweep.yml`): 규칙 조회, bastion SG 규칙 삭제(승인 기록 대조, fail-closed), 실패 큐 비우기, `/ops/access/used`·`/ops/access/key` 목록·삭제. 둘 다 규칙 추가·예약·등록 값 읽기 없음. 단 규칙 조회로 부여 규칙의 CIDR(요청자 IP)은 보이므로(자원 단위 권한 없음), ops-exec 코드는 규칙 id·태그만 쓰고 CIDR을 기록·출력하지 않는다. 두 workflow에는 `workflow_call`을 두지 않는다(다른 workflow가 같은 `job_workflow_ref`로 역할을 얻지 못하게) |
| 접속 정보(6-2c-3, 6-2e-2) | bastion을 켤 때만 SSM `/ops/access/endpoint`(String, 비밀 아님)에 `{"bastion": EC2 공개 DNS 이름, "instance_id": "i-…", "db": {"replica": 주소}, "dbname": 이름}`을 쓴다. `db.replica`는 sshd `PermitOpen`·키 줄 `permitopen=`과 글자까지 같은 `db_hosts.replica`이고 TLS `verify-full`의 이름이다. 기본(primary)은 터널로 닿지 않으므로 싣지 않는다. 호스트 키는 따로 `/ops/access/hostkey`(아래 "DB 토큰"). ops-exec access 역할만 이 두 파라미터를 읽는다(`ReadEndpoint`·`ReadBastionHostKey`). 등록 전에 없으면(bastion 꺼짐) IP를 등록하지 않고 거절하고, 부여 확인 때 결과 표지에 실어 Hermes가 결과물의 접속 명령(`ssh -N -L 5432:<DB 주소>:5432 op-xxxxxxxx@<bastion>`)에 쓴다. IP가 아니라 이름인 까닭: ops-agent·ops-exec가 IPv4 모양을 모두 가린다. bastion을 끄면 함께 지워져 낡은 주소가 남지 않는다 |
| 실패 큐·알람 | 예약이 재시도까지 실패하면 SQS로 간다. 새 메시지가 들어올 때마다 CloudWatch 알람이 울린다(`NumberOfMessagesSent`, 1분 지표를 15분 창으로). 규칙이 이미 지워진 뒤의 예약(부여 되돌리기, 타이머가 먼저 지움)도 NotFound로 여기 오며 무해하다. 알림 대상은 비어 있고 6-2c ops-sweep이 큐를 비우며 가른다 |

세 역할(부여 함수·예약·bastion)은 모두 `ec2:ModifySecurityGroupRules`·설명 바꾸기·태그 지우기와 생성 때 밖의 `ec2:CreateTags`를 거부한다. 계정 전체는 SCP가 없어 막지 못하므로, 다른 주체가 바꾼 규칙은 타이머·ops-sweep이 내용으로 걸러낸다.

타이머는 계정 잠금·세션 끊기를 규칙 삭제보다 먼저 한다. aws 호출은 하나에 연결 5초·읽기 10초, 재시도 2회로 묶는다. 규칙 삭제는 시작부터 30초까지만 하고 남은 것은 다음 회차로 미룬다(`revoke_deferred`). 그래서 시간 제한에 걸려 비상 잠금이 살아 있는 승인 계정까지 잠그는 일을 피한다.

## 요청 계정 만들기(6-2c, 결정 A: 타이머가 SSM에서 끌어옴)

타이머는 잠금·규칙 삭제 뒤에, 살아 있는 규칙이 있는데 계정이 없는 요청 번호마다:
1. `/ops/access/key/<rid>`를 읽어 요청 번호·만료(규칙 태그 `ops:expires`)·키 형식을 대조한다. 하나라도 다르면 만들지 않는다.
2. 키 파일 `/etc/ssh/authorized_keys/<rid>`(root 0644, `restrict,port-forwarding,permitopen="<복제본>:5432",command="ops-access-token",expiry-time="<규칙 만료>" ssh-ed25519 …`)를 먼저 쓰고, `useradd`(10초 제한, 그룹 `ops-access`, 셸 `/opt/ops-access/db_token.py`, 홈 없음, 계정 만료일 = 규칙 만료 다음 날 UTC)를 한다. 설정 파일에 복제본 주소(`db_replica_host`, RDS 이름)가 없으면 깨진 설정으로 보고 모든 요청 계정을 잠근다. useradd가 실패하면 키 파일을 지운다. `expiry-time`은 시스템 시간대 기준이라 cloud-init이 bastion을 UTC로 둔다. 타이머가 멈춰도 sshd가 만료 뒤 키를 받지 않는다.
3. 한 회차에 3개까지, 시작 뒤 20초 안에서만 새로 시작한다(계정 하나 최악 26초: 키 조회 연결 3초·읽기 5초 × 2회 + useradd 10초 → 50초 시간 제한 안). 만료까지 2분 미만이면 만들지 않는다. 이번 회차 조회가 실패했거나 계정 목록을 못 읽었으면 만들지 않는다.

잠글 때는 키 파일부터 지운다. 잠긴 계정은 규칙이 다시 보여도 열지 않는다(다시 요청). 비상 유닛도 `op-*` 키 파일을 모두 지운다. 계정을 못 만들면 들어갈 수 없을 뿐이다(fail-closed, 종료 코드 3).

## DB 계정(6-2e, 12-19 확정안: 사이트 65 `#s6p-t2e`)

요청자는 bastion 터널로 RDS **읽기 복제본**에 `op_<8자리>`(요청 번호 `op-<8자리>`와 짝)로 로그인한다. 비밀번호는 없고 IAM 토큰(15분)을 쓴다
(토큰은 bastion이 준다: 아래 "DB 토큰"). 계정은 VPC 안 DB 전용 함수가 관리 계정 `ops_access_admin`(IAM 로그인 전용)으로 만들고 닫는다.

| 함수 | 부르는 쪽(IAM으로 묶음) | 하는 일 |
|---|---|---|
| `…-access-db-create` | 부여 함수만(동기) | 한 트랜잭션: `CREATE ROLE op_x LOGIN CONNECTION LIMIT 3 VALID UNTIL <만료>`, `GRANT pg_read_all_data`·`rds_iam`, 역할 기본값(읽기 전용, `statement_timeout` 5분, `idle_session_timeout` 15분, `idle_in_transaction_session_timeout` 5분). 다시 읽어 속성·소속(받은 역할을 남에게 건넬 수 없음 포함)·기본값·관리 계정 소속(ADMIN만)·객체 생성 권한 없음을 대조. 복제본에 보이는지 10초 기다림(`replica_ready`) |
| `…-access-db-revoke` | 부여 함수(되돌리기)·DB 회수 예약·ops-sweep(비동기 재시도 2회 → 실패 큐) | NOLOGIN → 기본 세션 종료 → 복제본이 NOLOGIN을 볼 때까지(20초) → 복제본 세션 종료 → 기본 한 번 더 → DROP → 복제본에서 사라질 때까지 → 양쪽 고아 세션 종료 → 양쪽 역할·세션 0 확인. 하나라도 어긋나면 예외(재시도·실패 큐·알람). 역할이 없어도 고아 종료·확인은 한다 |
| `…-access-db-sweep` | ops-sweep만(동기) | 역할 목록(`op_` 이름이거나 관리 계정이 만든 모든 역할, 속성 포함. `op_<8자리>`·관리 대상·특수 속성 없음만 `expected`), `op_%`·`pg_read_all_data`·`rds_iam`의 소속 전부(관리 계정의 ADMIN(INHERIT·SET 없이)과 `op_<8자리>`가 ADMIN 없이 받은 두 역할만 `expected`), 양쪽 고아 세션 종료 |

- 함수를 셋으로 나눈 까닭: IAM은 입력값을 묶지 못한다. 하나로 두면 점검을 부르는 ops-sweep이 승인 없이 계정을 만들 수 있다.
- 관리 계정은 자기가 만든 `op_` 역할을 자기에게 건네 전체를 읽을 수 있다(R1 ③l, 리허설 ③m 재현). 막을 수 없으므로 자격 위치가 경계이고, sweep 함수와 ops-sweep 대조로 찾는다.
  자격 위치: 명시 정책으로 `rds-db:connect`(관리 계정)를 가진 것은 VPC 안 함수 역할뿐이다. 계정 관리자처럼 `*` 권한을 가진 주체는 예외다(사람 계정, 이 설계의 신뢰 범위 안).
  관리 계정 문장은 한 질의에 한 문장이라 로그에 한 줄씩 남는다(`sql/admin-log.sql`의 역할별 `log_statement=ddl`은 R2에서 rds_superuser로 되는지 본다).
- 관리 계정 세션은 `search_path = pg_catalog, pg_temp`로 시작한다. public에 CREATE를 가진 역할이 심은 함수·연산자가 관리 계정 권한으로 돌지 않게(리허설 ②l).
  종료 함수 둘도 같은 경로에 이름을 `pg_catalog.`로 한정한다. 경로에 pg_temp가 없으면 표 이름은 호출자의 임시 표에서 먼저 찾아, 관리 계정이 master 권한으로 앱 세션을 끊을 수 있었다(리허설 ③r·③s, 6-2e 검토에서 찾고 재현 후 막음).
- `end_orphan_sessions`는 `op_`가 아닌 지워진 역할의 세션도 끊는다(의도: 지워진 역할의 세션이 살아 있을 까닭이 없다). 점검에서도 승인 없이 돈다.
- 관리 계정 동시 접속 한도 10(서버마다). 함수 하나는 기본·복제본에 하나씩 연다. 만료가 겹쳐도 헛 "too many connections"가 나지 않게. 그래도 나면 비동기 재시도가 받는다.
- `pg_read_all_data`는 시스템 카탈로그도 읽는다. 로컬 PG17에서 `op_` 계정이 `pg_authid`의 비밀번호 해시를 읽었다(리허설 ⑨a). RDS도 그런지 R2에서 본다.
- 함수는 AWS 끝점이 필요 없다(토큰 서명은 로컬, 로그는 Lambda 서비스). SG 출구는 RDS 5432뿐이고 RDS SG 입구는 핵심 root `rds.tf`의 고정 규칙이다.
- 결과·로그에 토큰·주소를 넣지 않는다(오류는 코드, 자세한 문구는 IP 모양을 가려 `/ops/access/db` 로그에만). 로그 그룹은 상시 root에 있다.
- 실패 큐 `…-access-db-dlq`: revoke 비동기 실패 대상 + DB 회수 예약의 실패 큐. 새 메시지마다 알람. ops-sweep이 비운다(6-2e-3).

처음 한 번(사용자, AWS 켤 때): master로 `sql/first-time.sql`, 이어서 `sql/admin-log.sql`(R2에서 확인). 그다음 핵심 root apply.

## DB 토큰(6-2e-2, 확정안 ㉢)

같은 SSH 키로 **명령 없이** 접속하면(`ssh -T op-xxxxxxxx@<bastion>`) 그 요청자 자신의 IAM 토큰 한 줄만 stdout에 나온다. 터널은 따로 `ssh -N -L 5432:<복제본>:5432 …`(세션이 없어 토큰 스크립트가 돌지 않는다).

- 왜 로그인 셸인가: sshd는 강제 명령(`ForceCommand`·키 줄 `command=`)을 사용자의 로그인 셸로 `<셸> -c <명령>` 꼴로 실행한다. 셸이 `nologin`이면 그 자리에서 막힌다. 그래서 요청 계정의 셸을 토큰 스크립트 `db_token.py` 자신으로 둔다(0755 root, `#!/usr/bin/python3 -I`).
- 스크립트는 인자가 정확히 `-c ops-access-token`이고 요청자가 보낸 명령(`SSH_ORIGINAL_COMMAND`: 명령·scp·sftp)이 없을 때만 토큰을 만든다. 다른 것은 모두 거절한다.
- DB 사용자는 실제 uid의 계정 이름에서만 정한다(`op-1a2b3c4d` → `op_1a2b3c4d`). 환경 변수·인자는 쓰지 않는다. 요청자는 셸이 없어 다른 이름으로 서명시키지 못한다.
- 서명은 bastion 역할로 aws CLI가 로컬에서 한다(`rds generate-db-auth-token`, 대상은 설정 파일의 복제본 하나, 포트 5432). 역할의 `rds-db:connect`는 복제본 DbiResourceId의 `op_????????`뿐이다. 기본·관리 계정은 없다. aws CLI에는 고정 환경만 넘긴다(요청자가 보낼 수 있는 `LANG`·`LC_*` 등은 넘기지 않음, 설정·자격 파일 `/dev/null`, 자격은 IMDSv2 인스턴스 역할).
- 토큰에는 역할의 액세스 키 id와 세션 토큰이 들어 있지만 비밀 키는 없다. 그래서 다른 AWS 요청에 서명할 수 없다(SigV4 presign, RDS IAM 토큰의 보통 모양).
- 출력이 이 복제본·이 사용자의 토큰 꼴이 아니면 내보내지 않는다. 토큰은 stdout에만 쓴다. syslog(authpriv)에는 계정 이름과 결과 코드만 남긴다(aws 실패 때 stderr 한 줄을 IPv4 모양을 가려 200자까지). 토큰·요청자 명령·IP는 넣지 않는다.
- 이 스크립트는 요청자 권한으로 돈다. 그래서 같은 디렉터리의 모듈을 import하지 않는다. 식(`DB_HOST_RE` 등)은 시험이 `access_rules`와 같은지 본다.

호스트 키(결정 3A): bastion은 켤 때마다 새로 만들어진다. 부팅 때 `ops-access-hostkey.service`(실패하면 30초 뒤 다시)가 `bastion_timer.py --publish-hostkey`로 `{"hostkey": "ssh-ed25519 …", "instance_id": "i-…"}`를 SSM `/ops/access/hostkey`(String)에 덮어쓴다. 공개키 줄의 주석(사설 IP가 든 호스트 이름일 수 있음)은 버린다. 파라미터는 terraform이 빈 값으로 bastion보다 먼저 만들고(`ignore_changes = [value]`) bastion을 끄면 지운다. ops-exec는 접속 정보의 `instance_id`와 같을 때만 이 키를 안내에 싣는다(6-2e-3). 그래야 바꿔 만든 직후의 낡은 키를 거른다.

접속 안내에 쓰는 값의 출처(6-2e-3에서 ops-exec가 씀):

| 값 | 출처 |
|---|---|
| bastion 이름·인스턴스 id | `/ops/access/endpoint`의 `bastion`·`instance_id`(terraform, bastion과 함께 만들고 지움) |
| 복제본 주소(터널 목적지, psql `host=`, verify-full 이름) | `/ops/access/endpoint`의 `db.replica` = `db_hosts.replica` = sshd `PermitOpen`·키 줄 `permitopen=` |
| DB 이름 | `/ops/access/endpoint`의 `dbname` |
| DB 사용자 | 요청 번호에서 계산(`op_<8자리>`) |
| 호스트 키(known_hosts 줄·지문) | `/ops/access/hostkey`(bastion이 부팅 때 씀). `instance_id`가 접속 정보와 같아야 쓴다 |
| CA 묶음 | `ops/access/rds-ca-ap-northeast-2.pem`(공개 문서, 6-2e-1) |

user_data 크기: 코드 세 파일을 gzip해 넣는다. EC2 한도 16KB에 남은 여유는 약 550바이트다(6-2e-2 기준). bastion 코드를 더 넣으면 terraform 시험(`bastion_on_is_locked_down`)이 먼저 막는다.

남은 위험(6-2e-2 경계 검토 낮음, 받아들임): aws CLI는 요청자 uid로 IMDS에서 bastion 역할 자격을 받는다. 그래서 이 스크립트가 경계다. 여기에 결함이 생겨 요청자가 코드를 돌리게 되면 역할 전체를 얻는다(다른 `op_` 서명, 자기 SG 규칙 삭제). 막는 길은 서명을 다른 uid의 도우미로 옮기고 `ops-access` gid의 IMDS를 막는 것이다(sudo 고정 명령 + iptables owner). 사용자 결정 전까지는 스크립트를 작게 두고 시험으로 지킨다.

AWS를 켤 때(R2) 실물로 볼 것: PAM·sshd가 토큰 스크립트를 로그인 셸로 받는지(SELinux 포함), `ssh-keyscan`에 ed25519 하나만 나오는지, 호스트 키 파라미터가 부팅 뒤 채워지는지, `op_????????` 자원으로 토큰 로그인이 되는지(복제본 되고 기본 거절), 키 줄 `permitopen=`으로 기본 주소 터널이 거절되는지, `HOME=/nonexistent`에서 aws CLI가 토큰을 내는지, 호스트 키 쓰기가 `ec2:SourceInstanceARN` 조건으로 되는지(정책이 인스턴스 뒤에 붙어 첫 몇 번은 거절), `sshd -T`의 hostkey가 하나인지(`HostKey`는 누적), 요청 계정 세션이 `user-<uid>.slice` 상한을 받는지, 동시 세션 때 메모리와 타이머 주기.

## 승인 관문 `access-apply.yml`(6-2c)

비공개 ops-exec가 ops-gate App으로 부른다. 입력은 요청 번호·확인 코드(run 이름)·별칭·시간·not_after·IP 버전뿐이다(IP 없음). 환경 `access-apply` 승인 뒤 호출 역할을 맡아 함수를 **한 번** 부른다(`AWS_MAX_ATTEMPTS=1`, `--cli-read-timeout 150`). CLI가 다시 부르면 두 번째 호출은 `refused`(요청 번호 사용됨)지만 첫 호출은 `granted`일 수 있기 때문이다. 다시 실행·정지 표시(`OPS_EXEC_STOP`≠0)·not_after 지남이면 호출 0회. 결과 줄에는 outcome·단계·만료·규칙 id·키 지문만 쓰고 IPv4 모양은 다시 가린다. `granted`가 아니면 job이 실패한다. 저장소 변수: `ACCESS_APPLY_ROLE_ARN`(핵심 root 출력), `ACCESS_GRANT_FUNCTION`(비우면 `urlshortener-access-grant`).

## 6-2c에 남은 것(ops-exec·Hermes)

- ops-exec `ops-access.yml`: 신원 대응표의 공개키와 Slack 원문의 IP로 등록 → 확인 코드 → 승인 카드 → `access-apply` 부르기·30분 뒤 취소 → 규칙 조회로 결과 확인 → Slack 결과물(접속 명령, IP·비밀번호 없음).
- ops-sweep이 실패 큐를 비운다. `InvalidSecurityGroupRuleId.NotFound`는 무해로 보고, 그 밖의 실패는 Slack에 알린다.
- 요청 번호 표지 `/ops/access/used/*`는 not_after(최대 60분)가 지나면 다시 쓸 일이 없다. ops-sweep이 이틀 지난 것을 지운다(Standard 파라미터 수 한도).
- 밖에서 볼 수 있는 타이머 heartbeat(후보: `cloudwatch:namespace` 조건을 붙인 PutMetricData와, bastion이 켜져 있을 때만 있는 알람)

## 시험

```bash
python3 -B -m unittest discover -s ops/access/tests   # 토큰 스크립트(test_db_token)·호스트 키(test_bastion_timer) 포함
bash ops/access/tests/db_rehearsal.sh   # 6-2e: PG17 기본+복제본 컨테이너(docker), CI db-rehearsal 작업
```

boto3와 aws CLI는 부르지 않는다. 가짜 클라이언트로 호출 모양과 오류 코드 처리까지 본다. Python 3.9 호환(bastion Amazon Linux 2023 기본 python3).
접근 모듈은 가짜 provider로 시험한다(정책 문서, bastion 기본 꺼짐·잠금, 설정 파일 순서, 입력 거절):

```bash
cd terraform/modules/access && terraform init -backend=false && terraform test
```

실물에서 확인할 것(3.5 리허설, 6-2e는 R2):
- 6-2e: rds_superuser가 `first-time.sql`·`admin-log.sql`을 실행하는지, 관리 계정·`op_` 계정 IAM 로그인(기본·복제본), IAM 로그인에도 VALID UNTIL이 듣는지, 복제 지연, 종료 함수가 RDS에서 도는지, RDS에 `pg_read_all_data`를 가진 기본 역할(ops-sweep 허용 목록), 스케줄러 → Lambda 비동기 호출과 실패 대상, VPC Lambda ENI가 핵심 root destroy를 늦추는지
- EC2 범용 대상 1회 예약이 실제로 규칙을 지우는지(Input 키 대소문자 포함)
- ingress 인자 없는 bastion SG에 규칙이 있어도 terraform plan 변경이 0인지
- 타이머가 만든 계정(비밀번호 `!!`, 만료일 미래)으로 공개키 SSH 터널이 열리는지(UsePAM), 잠금 뒤 바로 끊기는지
- ops-exec 역할의 SecureString 등록(AWS 관리 키 aws/ssm, kms 권한 없이), sweep 역할의 `GetParametersByPath`(경로 ARN)
- 부여 함수가 상시 root의 로그 그룹에 쓰는지(`logging_config`, `/aws/lambda/…` 그룹은 생기지 않음)
- `ssm:Overwrite=false` 조건으로 표지가 써지는지(조건이 안 맞으면 함수가 `claim`으로 거절하므로 열리지는 않음)
- 태그 조건이 붙은 규칙 생성이 실제로 허용되는지
- bastion cloud-init·sshd·타이머가 켜지는지, EC2 Instance Connect 제거·SSM 에이전트 막힘, 타이머를 일부러 실패시키면 비상 유닛이 도는지
- user_data는 cloud-init 원문을 gzip해 넣는다(원문 약 27KB, gzip 약 9KB, EC2 한도 16KB). cloud-init이 풀어 읽는지, 비상 유닛·EC2 Instance Connect 검사가 sshd를 잘못 막지 않는지
