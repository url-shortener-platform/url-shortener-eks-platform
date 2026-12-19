-- 6-2e 처음 한 번(ops-agent 6단계-2e, 12-19 확정안 ㉡). prod RDS 기본에서 master(rds_superuser)가 한 번 실행한다.
--   psql "host=<기본 주소> dbname=urldb user=<master> sslmode=verify-full sslrootcert=ops/access/rds-ca-ap-northeast-2.pem" \
--        -v ON_ERROR_STOP=1 -f ops/access/sql/first-time.sql
-- 복제본에는 실행하지 않는다(역할·스키마·함수가 복제된다). 다시 실행하면 첫 문장에서 멈춘다(이미 있음).
-- 시험: ops/access/tests/db_rehearsal.sh가 이 파일을 비superuser 소유자(rds_superuser 흉내)로 그대로 실행한다.
--
-- 관리 계정 ops_access_admin
-- - IAM 로그인 전용(비밀번호 없음). rds-db:connect는 DB 전용 Lambda 역할에만 있다(terraform/modules/access/db.tf).
-- - CREATEROLE: PG16부터 자기가 만든 역할만 관리한다. 앱 역할은 바꾸거나 지우지 못한다(R1 ③).
-- - pg_read_all_data는 남에게 건네기만(ADMIN) 하고 자신은 쓰지 못한다(INHERIT FALSE, SET FALSE).
-- - pg_signal_backend는 주지 않는다. 세션은 아래 두 함수로만 끊는다(op_ 역할, 그리고 역할이 지워진 고아 세션만).
-- - 자기가 만든 op_ 역할을 자기에게 건네면 전체를 읽을 수 있다(R1 ③l 재현). 막을 수 없으므로 자격 위치(VPC Lambda)가
--   경계이고, ops-sweep이 pg_auth_members를 대조해 찾는다(DB sweep 함수). DDL 기록은 admin-log.sql(R2에서 확인).
BEGIN;

-- 연결 한도: DB 함수 셋이 겹쳐 돌 때(만료가 겹침, ops-sweep 점검) 헛 "too many connections"가 나지 않게 넉넉히(검토 9).
CREATE ROLE ops_access_admin LOGIN CREATEROLE CONNECTION LIMIT 10;
GRANT rds_iam TO ops_access_admin WITH ADMIN TRUE;
GRANT pg_read_all_data TO ops_access_admin WITH ADMIN TRUE, INHERIT FALSE, SET FALSE;

CREATE SCHEMA ops_access;  -- master 소유. 관리 계정은 USAGE만(함수를 바꾸지 못함)
REVOKE ALL ON SCHEMA ops_access FROM PUBLIC;
GRANT USAGE ON SCHEMA ops_access TO ops_access_admin;

-- 두 함수 모두 search_path에 pg_temp를 맨 뒤로 적고 이름을 pg_catalog로 한정한다. 경로에 pg_temp가 없으면 표 이름은
-- pg_catalog보다 호출자의 임시 표에서 먼저 찾는다: 관리 계정이 임시 표 pg_stat_activity·pg_roles를 만들어 master 권한으로
-- 앱 세션을 끊을 수 있었다(6-2e 검토 1, 리허설 ③r·③s에서 재현 후 막음).

-- op_ 역할의 세션 끊기. 호출한 관리 계정이 ADMIN으로 가진(= 자기가 만든) 역할만.
CREATE FUNCTION ops_access.end_sessions(target name) RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE n integer := 0; r record;
BEGIN
  IF target !~ '^op_[0-9a-f]{8}$' THEN RAISE EXCEPTION 'op_ 역할만'; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m
      WHERE m.roleid = (SELECT x.oid FROM pg_catalog.pg_roles x WHERE x.rolname = target)
        AND m.member = (SELECT x.oid FROM pg_catalog.pg_roles x WHERE x.rolname = session_user)
        AND m.admin_option) THEN RAISE EXCEPTION '관리 대상 아님'; END IF;
  FOR r IN SELECT a.pid FROM pg_catalog.pg_stat_activity a WHERE a.usename = target LOOP
    IF pg_catalog.pg_terminate_backend(r.pid, 5000) THEN n := n + 1; END IF;
  END LOOP;
  RETURN n;
END $$;
REVOKE ALL ON FUNCTION ops_access.end_sessions(name) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops_access.end_sessions(name) TO ops_access_admin;

-- 역할이 이미 지워진(고아) 세션 끊기(R1 ⑤: 기본에서 DROP해도 복제본 세션은 계속 읽는다).
-- op_가 아닌 역할의 고아 세션도 끊는다(의도: 지워진 역할의 세션이 살아 있을 까닭이 없다). 점검(sweep)에서도 승인 없이 돈다.
-- backend_type은 권한 없는 사용자에게 NULL로 보이므로 조건에 쓰지 않는다(R1에서 0건이던 원인).
CREATE FUNCTION ops_access.end_orphan_sessions() RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE n integer := 0; r record;
BEGIN
  FOR r IN SELECT a.pid FROM pg_catalog.pg_stat_activity a
      WHERE a.usesysid IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles x WHERE x.oid = a.usesysid) LOOP
    IF pg_catalog.pg_terminate_backend(r.pid, 5000) THEN n := n + 1; END IF;
  END LOOP;
  RETURN n;
END $$;
REVOKE ALL ON FUNCTION ops_access.end_orphan_sessions() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops_access.end_orphan_sessions() TO ops_access_admin;

COMMIT;
