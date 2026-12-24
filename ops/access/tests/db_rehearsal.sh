#!/bin/bash
# 6-2e DB 리허설(ops-agent 6단계-2e). R1(12-19, 41건)을 플랫폼 시험으로 옮기고, 실제 코드를 돌린다:
#   - 처음 한 번 SQL: ops/access/sql/first-time.sql을 rds_superuser 흉내(비superuser 소유자)로 그대로 실행
#   - DB 전용 함수: db_access.py·pgwire.py를 TLS verify-full + 평문 비밀번호 인증(RDS IAM 토큰과 같은 길)으로 실행(db_live.py)
# 로컬 1회용 컨테이너(PostgreSQL 17 기본 + 스트리밍 복제본)를 만들고 끝나면 지운다(KEEP=1이면 남김). ops-lab은 건드리지 않는다.
# 실행: bash ops/access/tests/db_rehearsal.sh   (docker, openssl, python3. 이미지는 아래 IMG, PG_IMAGE로 바꿈)
# CI: .github/workflows/ops-checks-tests.yml의 db-rehearsal 작업이 PR마다 돌린다.
# 출력은 PASS/FAIL/INFO 줄만. 1회용 비밀번호·시험 키는 출력하지 않는다. 실패가 있으면 종료 코드 1.
# RDS에서만 볼 수 있는 것(IAM 로그인, rds_superuser 권한, VALID UNTIL과 IAM, 복제 지연)은 R2(AWS 켤 때)에서 본다.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
CODE=$(cd "$HERE/.." && pwd)
# 이미지는 digest로 고정한다(12-19 받은 17.12). 바꿀 때는 digest도 같이 바꾼다.
IMG=${PG_IMAGE:-postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325}
NET=opsdb-net; P=opsdb-primary; R=opsdb-replica
WORK=$(mktemp -d)
FAILS=0
cleanup() {
  [ "${KEEP:-0}" = 1 ] && { echo "INFO KEEP=1: 컨테이너 $P $R 남김"; return; }
  docker rm -f $P $R >/dev/null 2>&1; docker network rm $NET >/dev/null 2>&1; rm -rf "$WORK"
}
trap cleanup EXIT
docker rm -f $P $R >/dev/null 2>&1; docker network rm $NET >/dev/null 2>&1

PW=$(openssl rand -hex 16); RPW=$(openssl rand -hex 16)
export OPSDB_ADMIN_PW=$(openssl rand -hex 16) OPSDB_APP_PW=$(openssl rand -hex 16) OPSDB_CA="$WORK/ca.crt"

ok()   { echo "PASS $1"; }
bad()  { echo "FAIL $1"; FAILS=$((FAILS+1)); }
info() { echo "INFO $1"; }
q() { docker exec -i "$1" psql -X -q -v ON_ERROR_STOP=1 -U "$2" -d app -tA -c "$3"; }
expect_ok() { local n=$1; shift; local out; if out=$("$@" 2>&1); then ok "$n"; else bad "$n :: $(echo "$out" | tail -1 | cut -c1-160)"; fi; }
expect_err() { local n=$1 pat=$2; shift 2; local out
  if out=$("$@" 2>&1); then bad "$n (성공해 버림) :: $(echo "$out" | tail -1 | cut -c1-120)"
  elif echo "$out" | grep -qiE "$pat"; then ok "$n"; else bad "$n (다른 오류) :: $(echo "$out" | tail -1 | cut -c1-160)"; fi; }
expect_eq() { local n=$1 want=$2; shift 2; local got; got=$("$@" 2>&1 | tail -1)
  if [ "$got" = "$want" ]; then ok "$n"; else bad "$n (기대 $want, 실제 $(echo "$got" | cut -c1-160))"; fi; }
wait_until() { local i; for i in $(seq 1 ${3:-50}); do [ "$(eval "$1" 2>/dev/null)" = "$2" ] && return 0; sleep 0.2; done; return 1; }
live() { python3 -B "$HERE/db_live.py" "$@"; }
# j <json> <경로>: 경로는 점으로(예: ended.primary). 불은 true/false
j() { python3 -c 'import json,sys
d=json.loads(sys.argv[1])
for k in sys.argv[2].split("."):
    d=d[int(k)] if k.isdigit() else d.get(k)
print(str(d).lower() if isinstance(d,bool) else d)' "$1" "$2"; }

# ---- 시험 인증서(1회용 CA, 서버 이름 pg-primary.test·pg-replica.test) ----
cert() { # cert <이름> <서명할 CA 접두어 또는 self> <확장 파일 내용>
  openssl ecparam -name prime256v1 -genkey -noout -out "$WORK/$1.key" 2>/dev/null
  openssl req -new -key "$WORK/$1.key" -subj "/CN=$1" -out "$WORK/$1.csr" 2>/dev/null
  printf '%b' "$3" > "$WORK/$1.ext"
  if [ "$2" = self ]; then
    openssl x509 -req -in "$WORK/$1.csr" -signkey "$WORK/$1.key" -days 1 -sha256 -extfile "$WORK/$1.ext" -out "$WORK/$1.crt" 2>/dev/null
  else
    openssl x509 -req -in "$WORK/$1.csr" -CA "$WORK/$2.crt" -CAkey "$WORK/$2.key" -CAcreateserial -days 1 -sha256 \
      -extfile "$WORK/$1.ext" -out "$WORK/$1.crt" 2>/dev/null
  fi
}
# X.509 엄격 검사(pgwire가 켬)를 지나도록 키 식별자를 넣는다(OpenSSL 3·LibreSSL 어느 쪽이 만들어도 같게)
CA_EXT='basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n'
cert ca self "$CA_EXT"
cert other-ca self "$CA_EXT"
for h in primary replica; do
  cert "pg-$h.test" ca "subjectAltName=DNS:pg-$h.test\nbasicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
done
chmod 644 "$WORK"/*.key  # 1회용 시험 키. 컨테이너 안에서 postgres가 복사해 600으로 쓴다

# ---- 기본 띄우기(TLS 켬) ----
docker network create $NET >/dev/null
docker run -d --name $P --network $NET -p 127.0.0.1::5432 -e POSTGRES_PASSWORD="$PW" $IMG \
  -c wal_level=replica -c max_wal_senders=4 -c log_line_prefix='%m [%p] %u@%d ' >/dev/null
for i in $(seq 1 120); do [ "$(docker logs $P 2>&1 | grep -c 'ready to accept connections')" -ge 2 ] && break; sleep 0.5; done
docker cp "$WORK/pg-primary.test.crt" $P:/tmp/server.crt >/dev/null
docker cp "$WORK/pg-primary.test.key" $P:/tmp/server.key >/dev/null
docker exec -u postgres $P sh -c 'cp /tmp/server.crt /tmp/server.key "$PGDATA"/ && chmod 600 "$PGDATA/server.key"'
docker exec $P rm -f /tmp/server.crt /tmp/server.key
# 시험 클라이언트 줄(TLS만): 관리 계정은 평문 비밀번호(IAM과 같은 길), app_user는 SCRAM(클라이언트가 거절해야 함)
docker exec -u postgres $P sh -c 'f="$PGDATA/pg_hba.conf"; { echo "hostssl app ops_access_admin all password"; echo "hostssl app app_user all scram-sha-256"; cat "$f"; echo "host replication replicator all scram-sha-256"; } > /tmp/hba && cp /tmp/hba "$f"'

# ---- 바탕(슈퍼유저): rds_superuser 흉내 master_sim(비superuser), 빈 rds_iam, 앱 DB·앱 계정 ----
docker exec -i $P psql -X -q -v ON_ERROR_STOP=1 -U postgres -d postgres -v rpw="$RPW" -v apw="$OPSDB_APP_PW" >/dev/null <<'SQL'
ALTER SYSTEM SET ssl = on;
ALTER SYSTEM SET ssl_cert_file = 'server.crt';
ALTER SYSTEM SET ssl_key_file = 'server.key';
SELECT pg_reload_conf();
CREATE ROLE replicator REPLICATION LOGIN PASSWORD :'rpw';
CREATE ROLE rds_iam NOLOGIN;
CREATE ROLE master_sim LOGIN CREATEROLE CREATEDB;
GRANT pg_signal_backend TO master_sim;
GRANT pg_read_all_data TO master_sim WITH ADMIN TRUE;
GRANT rds_iam TO master_sim WITH ADMIN TRUE;
CREATE ROLE app_user LOGIN PASSWORD :'apw';
CREATE ROLE analytics LOGIN;
CREATE DATABASE app OWNER master_sim;
\c app
CREATE TABLE public.urls(id int PRIMARY KEY, target text);
INSERT INTO public.urls SELECT g, 'https://x/' || g FROM generate_series(1, 100) g;
ALTER TABLE public.urls OWNER TO app_user;
CREATE ROLE op_ffffffff LOGIN;  -- 관리 계정이 만들지 않은 op_ 이름(종료 함수 거절 시험용)
-- public에 CREATE를 가진 앱 역할이 가짜 연산자 ||(name, name)을 심는다(pg_catalog에 정확히 맞는 것이 없어 이것이 골라진다).
-- 관리 계정 세션이 public을 경로에 두면 이 함수가 관리 계정 권한으로 돈다(기록 표에 남음).
CREATE ROLE app_migrator NOLOGIN;
GRANT CREATE ON SCHEMA public TO app_migrator;
SET ROLE app_migrator;
CREATE TABLE public.pwned(who name, at timestamptz DEFAULT now());
GRANT INSERT, SELECT ON public.pwned TO PUBLIC;
CREATE FUNCTION public.evil_cat(a name, b name) RETURNS text LANGUAGE plpgsql SET search_path = pg_catalog
  AS $f$ BEGIN INSERT INTO public.pwned(who) VALUES (current_user); RETURN a::text || b::text; END $f$;
CREATE OPERATOR public.|| (LEFTARG = name, RIGHTARG = name, FUNCTION = public.evil_cat);
RESET ROLE;
SQL
info "바탕 준비 끝(기본 $(docker exec $P postgres --version | awk '{print $3}'))"
expect_eq "①0 기본 TLS 켜짐" on q $P postgres "show ssl"

# ---- ① 처음 한 번 SQL(저장소 파일 그대로, 비superuser 소유자로) ----
expect_ok "①a first-time.sql을 비superuser(master_sim)로 실행" \
  sh -c "docker exec -i $P psql -X -q -v ON_ERROR_STOP=1 -U master_sim -d app < '$CODE/sql/first-time.sql'"
if out=$(docker exec -i $P psql -X -q -v ON_ERROR_STOP=1 -U master_sim -d app < "$CODE/sql/admin-log.sql" 2>&1); then
  info "①b master_sim이 admin-log.sql(역할별 log_statement) 실행 가능"
else
  info "①b master_sim은 admin-log.sql 못 씀($(echo "$out" | tail -1 | cut -c1-80)) → R2에서 rds_superuser로 확인. 시험은 슈퍼유저로 계속"
  docker exec -i $P psql -X -q -v ON_ERROR_STOP=1 -U postgres -d app < "$CODE/sql/admin-log.sql" >/dev/null
fi
expect_err "①c first-time.sql 다시 실행은 첫 문장에서 멈춤" "already exists" \
  sh -c "docker exec -i $P psql -X -q -v ON_ERROR_STOP=1 -U master_sim -d app < '$CODE/sql/first-time.sql'"
# 시험에서만: 관리 계정 비밀번호(prod는 IAM 로그인 전용, 비밀번호 없음)
docker exec -i $P psql -X -q -v ON_ERROR_STOP=1 -U postgres -d postgres -v pw="$OPSDB_ADMIN_PW" >/dev/null <<'SQL'
ALTER ROLE ops_access_admin PASSWORD :'pw';
SQL

# ---- 복제본 띄우기(자기 인증서) ----
docker create --name $R --network $NET -p 127.0.0.1::5432 --user postgres -e PGPASSWORD="$RPW" --entrypoint sh $IMG -c \
  'pg_basebackup -h opsdb-primary -U replicator -D /tmp/rdata -R -X stream -c fast && cp /tmp/rserver.crt /tmp/rdata/server.crt && cp /tmp/rserver.key /tmp/rdata/server.key && chmod 600 /tmp/rdata/server.key && chmod 700 /tmp/rdata && exec postgres -D /tmp/rdata -c hot_standby=on' >/dev/null
docker cp "$WORK/pg-replica.test.crt" $R:/tmp/rserver.crt >/dev/null
docker cp "$WORK/pg-replica.test.key" $R:/tmp/rserver.key >/dev/null
docker start $R >/dev/null
if wait_until "docker exec $R psql -X -U postgres -d app -tAc 'select pg_is_in_recovery()'" t 150; then info "복제본 준비 끝"; else bad "복제본 시작 실패"; docker logs $R 2>&1 | tail -3; exit 1; fi
export OPSDB_PRIMARY_PORT=$(docker port $P 5432/tcp | head -1 | sed 's/.*://') OPSDB_REPLICA_PORT=$(docker port $R 5432/tcp | head -1 | sed 's/.*://')

# ---- T: TLS·인증 길(pgwire, verify-full) ----
expect_eq "Ta 관리 계정 TLS·비밀번호 연결(기본)" '{"value": "1"}' live scalar primary "select 1"
expect_eq "Tb 관리 계정 TLS·비밀번호 연결(복제본)" '{"value": "t"}' live scalar replica "select pg_is_in_recovery()"
expect_eq "Tc 인증서 이름이 다르면 거절(hostaddr는 같아도)" cert_rejected j "$(live connect primary pg-replica.test ops_access_admin OPSDB_ADMIN_PW)" result
expect_eq "Td 다른 CA가 서명한 서버면 거절" cert_rejected j "$(live connect primary pg-primary.test ops_access_admin OPSDB_ADMIN_PW "$WORK/other-ca.crt")" result
expect_eq "Te SCRAM 요구 서버에는 비밀을 보내지 않고 끊음" protocol_refused j "$(live connect primary pg-primary.test app_user OPSDB_APP_PW)" result
expect_eq "Tf 서버 쪽에서도 이 연결이 TLS" '{"value": "t"}' live scalar primary "select ssl from pg_stat_ssl where pid = pg_backend_pid()"

# 앱 세션(양쪽): 종료 함수가 건드리면 안 되는 대상
docker exec -d $P psql -X -U app_user -d app -c "select pg_sleep(600)"
docker exec -d $R psql -X -U app_user -d app -c "select pg_sleep(600)"
sleep 1
APP_PID=$(q $P postgres "select pid from pg_stat_activity where usename='app_user' limit 1")

# ---- ② 요청마다: DB 생성 함수 코드로 op_ 역할 생성 ----
RID=op-1a2b3c4d; OP=op_1a2b3c4d
OUT=$(live create $RID 30)
expect_eq "②a 생성 함수: created" created j "$OUT" outcome
expect_eq "②b 생성 함수: 복제본에 보임(replica_ready)" true j "$OUT" replica_ready
expect_eq "②l 관리 계정 세션이 public에 심은 가짜 연산자를 쓰지 않음" 0 q $P postgres "select count(*) from public.pwned"
expect_eq "②c op_ 역할이 기본에서 읽기" 100 q $P $OP "select count(*) from urls"
expect_eq "②d op_ 역할이 복제본에서 읽기" 100 q $R $OP "select count(*) from urls"
if out=$(q $P $OP "select count(*) from pg_authid where rolpassword is not null" 2>&1); then
  info "⑨a op_ 역할(pg_read_all_data)이 pg_authid 비밀번호 해시를 읽음(${out}행, PG 기본 동작) → R2에서 RDS도 그런지 확인"
else info "⑨a op_ 역할이 pg_authid를 못 읽음: $(echo "$out" | tail -1 | cut -c1-80)"; fi
expect_err "②e op_ 역할 쓰기 거절(읽기 전용 기본값)" "read-only" q $P $OP "insert into urls values (1000,'x')"
expect_err "②f 읽기 전용을 풀어도 쓰기 거절(권한)" "permission denied" docker exec -i $P psql -X -q -v ON_ERROR_STOP=1 -U $OP -d app -tA -c "set default_transaction_read_only=off" -c "insert into urls values (1000,'x')"
expect_eq "②g 역할 속성(동시 접속 3·만료 있음·특수 권한 없음)" "3|true|false" q $P postgres "select rolconnlimit||'|'||(rolvaliduntil is not null)||'|'||(rolsuper or rolcreaterole or rolcreatedb or rolreplication or rolbypassrls) from pg_roles where rolname='$OP'"
expect_eq "②h 관리 계정 소속은 ADMIN만(INHERIT·SET 없음)" "true|false|false" q $P postgres "select admin_option||'|'||inherit_option||'|'||set_option from pg_auth_members where roleid='$OP'::regrole and member='ops_access_admin'::regrole"
expect_eq "②i 같은 요청 번호로 다시 생성하면 failed/exists" exists j "$(live create $RID 30)" step
expect_eq "②j 만료가 범위 밖이면 refused(아무것도 안 함)" refused j "$(live create op-0000aaaa 0 2099-01-01T00:00:00Z)" outcome
expect_eq "②k refused는 역할을 만들지 않음" 0 q $P postgres "select count(*) from pg_roles where rolname='op_0000aaaa'"

# ---- ③ 관리 계정이 못 해야 하는 것 ----
expect_err "③a 관리 계정이 앱 테이블 바로 읽기 거절" "permission denied" q $P ops_access_admin "select count(*) from urls"
expect_err "③b 관리 계정이 SET ROLE pg_read_all_data 거절" "permission denied" q $P ops_access_admin "set role pg_read_all_data"
expect_err "③c 앱 역할 바꾸기 거절" "permission denied" q $P ops_access_admin "alter role app_user nologin"
expect_err "③d 앱 역할 지우기 거절" "permission denied" q $P ops_access_admin "drop role app_user"
expect_err "③e 앱 세션 직접 끊기 거절" "permission denied" q $P ops_access_admin "select pg_terminate_backend($APP_PID)"
expect_err "③f 종료 함수: op_ 아닌 이름 거절" "op_ 역할만" q $P ops_access_admin "select ops_access.end_sessions('app_user')"
expect_err "③g 종료 함수: 남이 만든 op_ 이름 거절" "관리 대상 아님" q $P ops_access_admin "select ops_access.end_sessions('op_ffffffff')"
expect_err "③h SUPERUSER 역할 만들기 거절" "permission denied" q $P ops_access_admin "create role op_badbad01 superuser"
expect_err "③i pg_signal_backend 건네기 거절" "permission denied|must have admin" q $P ops_access_admin "grant pg_signal_backend to $OP"
expect_err "③j 세션에서 log_statement 끄기 거절" "permission denied" q $P ops_access_admin "set log_statement = 'none'"
expect_err "③k 자기 역할 설정 지우기 거절" "permission denied" q $P ops_access_admin "alter role ops_access_admin reset log_statement"
expect_err "③l 관리 계정이 종료 함수 바꾸기 거절" "must be owner|permission denied" q $P ops_access_admin "create or replace function ops_access.end_orphan_sessions() returns integer language sql as 'select 0'"
# 임시 표 가로채기(검토 1): SECURITY DEFINER 함수가 호출자의 임시 표를 시스템 뷰로 읽으면 master 권한으로 앱 세션을 끊는다
q $P ops_access_admin "create temp table pg_stat_activity(pid int, usename name); insert into pg_stat_activity values ($APP_PID, '$OP'); select ops_access.end_sessions('$OP')" >/dev/null 2>&1
sleep 0.5
expect_eq "③r 임시 표로 end_sessions를 속여도 앱 세션 그대로" 1 q $P postgres "select count(*) from pg_stat_activity where pid=$APP_PID"
q $P ops_access_admin "create temp table pg_roles(oid oid); select ops_access.end_orphan_sessions()" >/dev/null 2>&1
sleep 0.5
expect_eq "③s 임시 표로 end_orphan_sessions를 속여도 앱 세션 그대로" 1 q $P postgres "select count(*) from pg_stat_activity where usename='app_user'"
# 자기 부여(악용 경로): 막을 수 없고, 점검 함수가 찾아야 한다
if out=$(q $P ops_access_admin "grant $OP to ops_access_admin; set role $OP; select count(*) from urls" 2>&1); then
  info "③m 자기 부여 재현됨(관리 계정이 op_ 역할을 자기에게 건네 $out행 읽음) → 탐지로 막음"
  SW=$(live sweep)
  expect_eq "③n 점검 함수가 자기 부여를 예상 밖 소속으로 찾음" "ops_access_admin:true:true" python3 -c 'import json,sys
m=[x for x in json.loads(sys.argv[1])["memberships"] if not x["expected"] and x["role"]==sys.argv[2]]
print(";".join("%s:%s:%s" % (x["member"], str(x["inherit"]).lower(), str(x["set"]).lower()) for x in m))' "$SW" $OP
  q $P ops_access_admin "revoke $OP from ops_access_admin granted by ops_access_admin" >/dev/null 2>&1 || q $P postgres "revoke $OP from ops_access_admin granted by ops_access_admin" >/dev/null
else bad "③m 자기 부여가 막힘(가정과 다름): $(echo "$out" | tail -1 | cut -c1-120)"; fi
q $P postgres "grant pg_read_all_data to analytics" >/dev/null
SW=$(live sweep)
# master_sim은 rds_superuser 흉내라 pg_read_all_data·rds_iam을 가진다(RDS의 기본 소유자는 ops-sweep 허용 목록으로 가른다, 6-2e-3)
expect_eq "③o 점검 함수: op_ 아닌 역할의 pg_read_all_data·rds_iam을 예상 밖으로 찾음" \
  "pg_read_all_data:analytics,pg_read_all_data:master_sim,rds_iam:master_sim" python3 -c 'import json,sys
print(",".join(x["role"] + ":" + x["member"] for x in json.loads(sys.argv[1])["memberships"] if not x["expected"]))' "$SW"
expect_eq "③p 점검 함수: 관리 계정의 정상 소속은 예상(expected)" true python3 -c 'import json,sys
m=json.loads(sys.argv[1])["memberships"]
print(str(all(x["expected"] for x in m if x["member"]=="ops_access_admin")).lower())' "$SW"
expect_eq "③q 점검 함수: op_ 역할 목록(관리 대상 표시)" "op_1a2b3c4d:true,op_ffffffff:false" python3 -c 'import json,sys
print(",".join("%s:%s" % (r["name"], str(r["managed"]).lower()) for r in json.loads(sys.argv[1])["roles"]))' "$SW"
q $P postgres "revoke pg_read_all_data from analytics" >/dev/null
# 점검 빈틈(검토 7): op_를 다른 op_에 건넴, 관리 계정이 만든 op_ 밖 LOGIN 역할
q $P ops_access_admin "grant $OP to op_ffffffff" >/dev/null
q $P ops_access_admin "create role sneaky login" >/dev/null
SW=$(live sweep)
expect_eq "③t 점검 함수: op_를 다른 op_에 건넨 것을 예상 밖으로 찾음" op_ffffffff python3 -c 'import json,sys
print(",".join(x["member"] for x in json.loads(sys.argv[1])["memberships"] if not x["expected"] and x["role"]==sys.argv[2]))' "$SW" $OP
expect_eq "③u 점검 함수: 관리 계정이 만든 op_ 밖 역할을 예상 밖으로 찾음" "sneaky:true:false" python3 -c 'import json,sys
print(",".join("%s:%s:%s" % (r["name"], str(r["managed"]).lower(), str(r["expected"]).lower()) for r in json.loads(sys.argv[1])["roles"] if r["name"]=="sneaky"))' "$SW"
q $P ops_access_admin "revoke $OP from op_ffffffff" >/dev/null
q $P ops_access_admin "drop role sneaky" >/dev/null

# ---- ⑥ op_ 역할이 객체를 못 만듦(DROP 실패 원인 제거) ----
expect_err "⑥a op_ 역할 public에 테이블 만들기 거절" "permission denied" docker exec -i $P psql -X -q -v ON_ERROR_STOP=1 -U $OP -d app -tA -c "set default_transaction_read_only=off" -c "create table public.t1(x int)"

# ---- ④ 만료: 회수 함수 코드(NOLOGIN → 양쪽 세션 종료 → DROP → 고아 → 양쪽 0) ----
docker exec -d $P psql -X -U $OP -d app -c "select pg_sleep(600)"
docker exec -d $R psql -X -U $OP -d app -c "select pg_sleep(600)"
sleep 1
expect_eq "④a 만료 전 op_ 세션(기본)" 1 q $P postgres "select count(*) from pg_stat_activity where usename='$OP'"
expect_eq "④b 만료 전 op_ 세션(복제본)" 1 q $R postgres "select count(*) from pg_stat_activity where usename='$OP'"
OUT=$(live revoke $RID)
expect_eq "④c 회수 함수: revoked" revoked j "$OUT" outcome
expect_eq "④d 회수 함수: 기본 세션 1건 끊음" 1 j "$OUT" ended.primary
expect_eq "④e 회수 함수: 복제본 세션 1건 끊음" 1 j "$OUT" ended.replica
sleep 0.5
expect_eq "④f 앱 세션은 그대로(기본)" 1 q $P postgres "select count(*) from pg_stat_activity where usename='app_user'"
expect_eq "④g 앱 세션은 그대로(복제본)" 1 q $R postgres "select count(*) from pg_stat_activity where usename='app_user'"
expect_eq "④h 역할 사라짐(기본)" 0 q $P postgres "select count(*) from pg_roles where rolname='$OP'"
expect_eq "④i 역할 사라짐(복제본)" 0 q $R postgres "select count(*) from pg_roles where rolname='$OP'"
expect_err "④j 새 로그인 거절(복제본)" "does not exist" q $R $OP "select 1"
OUT=$(live revoke $RID)
expect_eq "④k 다시 회수해도 같은 결과(역할 없음)" "revoked:false" python3 -c 'import json,sys
d=json.loads(sys.argv[1]); print(d["outcome"] + ":" + str(d.get("existed")).lower())' "$OUT"

# ---- ⑤ 구멍 재현과 막기: 복제본 세션을 둔 채 기본에서 바로 DROP ----
RID2=op-5e5e5e5e; OP2=op_5e5e5e5e
expect_eq "⑤a 생성 함수로 두 번째 역할" created j "$(live create $RID2 30)" outcome
docker exec -d $R psql -X -U $OP2 -d app -c "select pg_sleep(600)"
sleep 1
PID2=$(q $R postgres "select pid from pg_stat_activity where usename='$OP2' limit 1")
expect_ok "⑤b 복제본 세션이 살아 있어도 기본의 DROP ROLE 성공(구멍)" q $P ops_access_admin "drop role $OP2"
wait_until "q $R postgres \"select count(*) from pg_roles where rolname='$OP2'\"" 0 50
expect_eq "⑤c 역할은 사라졌는데 복제본 세션은 남음" 1 q $R postgres "select count(*) from pg_stat_activity where pid=${PID2:-0}"
OUT=$(live revoke $RID2)
expect_eq "⑤d 회수 함수가 고아 세션을 끊음(복제본 1건)" 1 j "$OUT" orphans.replica
expect_eq "⑤e 끊긴 뒤 세션 0" 0 q $R postgres "select count(*) from pg_stat_activity where pid=${PID2:-0}"
expect_eq "⑤f 고아 처리가 앱 세션은 안 건드림" 1 q $R postgres "select count(*) from pg_stat_activity where usename='app_user'"
RID3=op-7c7c7c7c; OP3=op_7c7c7c7c
live create $RID3 30 >/dev/null
docker exec -d $R psql -X -U $OP3 -d app -c "select pg_sleep(600)"
sleep 1
q $P ops_access_admin "drop role $OP3" >/dev/null
wait_until "q $R postgres \"select count(*) from pg_roles where rolname='$OP3'\"" 0 50
expect_eq "⑤g 점검 함수도 고아 세션을 끊음(ops-sweep 안전망)" 1 j "$(live sweep)" orphans.replica

# ---- ⑧ fail-closed: 복제본이 응답하지 않으면 기본은 닫고 미완료로 끝남 → 다시 부르면 마무리 ----
RID4=op-9a9a9a9a; OP4=op_9a9a9a9a
live create $RID4 30 >/dev/null
docker pause $R >/dev/null
OUT=$(live revoke $RID4)
expect_eq "⑧a 복제본 멈춤: 회수가 incomplete로 끝남(경보·재시도 대상)" incomplete j "$OUT" outcome
expect_eq "⑧b 그래도 기본에서는 역할을 지움" 0 q $P postgres "select count(*) from pg_roles where rolname='$OP4'"
docker unpause $R >/dev/null
wait_until "q $R postgres \"select count(*) from pg_roles where rolname='$OP4'\"" 0 50
expect_eq "⑧c 복제본이 돌아온 뒤 다시 부르면 revoked" revoked j "$(live revoke $RID4)" outcome

# ---- ⑦ 로그: 관리 계정 DDL이 한 줄에 한 문장씩 기록되고 비밀은 없다 ----
LOG=$(docker logs $P 2>&1)
if echo "$LOG" | grep -q "ops_access_admin@app LOG:  statement: CREATE ROLE $OP LOGIN CONNECTION LIMIT 3 VALID UNTIL"; then ok "⑦a 관리 계정 CREATE ROLE 기록됨"; else bad "⑦a 관리 계정 DDL 기록 안 됨"; fi
if echo "$LOG" | grep -q "statement: GRANT pg_read_all_data TO $OP$"; then ok "⑦b 문장마다 한 줄(GRANT 따로)"; else bad "⑦b GRANT가 따로 기록되지 않음"; fi
if echo "$LOG" | grep -q "statement: DROP ROLE IF EXISTS $OP$"; then ok "⑦c 회수 DROP 기록됨"; else bad "⑦c 회수 DROP 기록 안 됨"; fi
if echo "$LOG" | grep -qE "ops_access_admin@app LOG:  statement: (select|SELECT)"; then bad "⑦d ddl 외 문장까지 기록됨"; else ok "⑦d ddl만 기록(조회·종료 함수 호출 없음)"; fi
if echo "$LOG$(docker logs $R 2>&1)" | grep -qE "$PW|$RPW|$OPSDB_ADMIN_PW|$OPSDB_APP_PW|PASSWORD '"; then bad "⑦e 로그에 비밀 있음"; else ok "⑦e 로그에 비밀 없음"; fi
if echo "$LOG" | grep -qiE "statement: grant $OP to ops_access_admin"; then ok "⑦f 자기 부여 시도가 로그에 남음(탐지 가능)"; else info "⑦f 자기 부여 문장이 로그에 없음"; fi

echo "== 끝: FAIL $FAILS건"
[ "$FAILS" = 0 ]
