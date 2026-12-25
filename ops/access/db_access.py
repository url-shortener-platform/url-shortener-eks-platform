"""DB 전용 Lambda(ops-agent 6단계-2e, 12-19 확정안 ㉠㉡㉣). VPC 안에서 관리 계정으로 RDS 기본·복제본에 붙는다.

관리 계정 ops_access_admin은 IAM 로그인 전용이다(저장된 비밀번호 없음). rds-db:connect는 이 함수들의 역할에만 있다.
그래서 "관리 자격이 VPC 안 Lambda에만 있다"가 실제 경계다(관리 계정은 자기가 만든 op_ 역할을 자기에게 건넬 수 있다:
R1 ③l 재현). 그 위의 탐지는 sweep(아래)과 ops-sweep 대조가 맡는다.

함수 셋이 이 파일 하나를 쓰고 handler만 다르다. 누가 무엇을 부를 수 있는지는 함수별 호출 권한(IAM)이 정한다.
IAM은 입력값을 묶지 못하므로 함수를 나눴다: 하나로 두면 점검을 부르는 ops-sweep이 승인 없이 계정을 만들 수 있다.
- create(부여 함수만): 요청 번호의 op_<8자리> 역할을 한 트랜잭션으로 만든다. LOGIN, 동시 접속 3, VALID UNTIL 만료,
  rds_iam·pg_read_all_data, 역할 기본값(읽기 전용·시간 제한). 만든 뒤 속성·소속·기본값을 다시 읽어 대조하고,
  복제본에 보이는지 잠깐 기다린다.
- revoke(부여 함수의 되돌리기·1회 예약·ops-sweep): NOLOGIN → 기본 세션 종료 → 복제본이 NOLOGIN을 볼 때까지 기다림 →
  복제본 세션 종료 → 기본 세션 한 번 더 → DROP → 복제본에서 사라질 때까지 기다림 → 양쪽 고아 세션 종료 → 양쪽 0 확인.
  역할이 이미 없어도 고아 세션 종료와 확인은 한다(다시 불러도 같은 결과). 하나라도 어긋나면 예외로 끝나
  비동기 재시도·실패 대상(SQS)·오류 경보로 간다.
- sweep(ops-sweep만): 역할 목록(op_ 이름이거나 관리 계정이 ADMIN을 가진 모든 역할, 속성과 함께), op_%·pg_read_all_data·
  rds_iam의 소속 전부(pg_auth_members, 소속자가 op_여도), 양쪽 고아 세션 종료. 판정(승인 기록 대조, 허용 목록)은 ops-sweep이 한다.
  여기서는 설계대로인 것만 expected로 표시한다: 역할은 op_<8자리>·관리 대상·특수 속성 없음, 소속은 관리 계정의 ADMIN
  (op_·pg_read_all_data는 INHERIT·SET 없이)과 op_<8자리>가 받은 pg_read_all_data·rds_iam(ADMIN 없이).

관리 계정 문장은 한 질의에 한 문장이다(기록 대조가 쉽게). 결과·예외 문구에 토큰·주소를 넣지 않는다(오류는 코드만,
자세한 문구는 IP 모양을 가려 CloudWatch 로그에만). Python 3.9 호환.
"""
import datetime as dt
import json
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import access_rules as ar
import pgwire

CONNECTION_LIMIT = 3
ROLE_DEFAULTS = (
    ("default_transaction_read_only", "on"),
    ("statement_timeout", "5min"),
    ("idle_session_timeout", "15min"),
    ("idle_in_transaction_session_timeout", "5min"),
)
GRANTED_ROLES = ("pg_read_all_data", "rds_iam")
# 관리 계정 세션 설정. createrole_self_grant를 비워 CREATEROLE 자동 소속이 ADMIN만 갖게 한다(INHERIT·SET 없음).
# search_path: public 등 남이 CREATE할 수 있는 스키마를 빼고 pg_temp를 맨 뒤로 둔다. public에 심은 함수·연산자
# (예: ||(name, name))가 관리 계정 권한으로 도는 것을 막는다(6-2e 검토 5, 리허설 ②l에서 재현 후 막음).
SESSION_SETUP = (
    "SET search_path = pg_catalog, pg_temp",
    "SET createrole_self_grant = ''",
    "SET statement_timeout = '20s'",
    "SET lock_timeout = '5s'",
    "SET idle_in_transaction_session_timeout = '30s'",
)
CONNECT_TIMEOUT = 10.0  # 초. 연결·TLS·인증. 새 RDS의 첫 IAM 로그인은 쪽마다 한 번 5초를 넘긴다(12-25 실측)
READ_TIMEOUT = 30.0     # 초. 질의 응답. statement_timeout(20초)보다 길게: 서버가 먼저 끊고 오류로 답하게(검토 2)
MIN_TTL = dt.timedelta(minutes=2)
MAX_TTL = dt.timedelta(minutes=ar.MAX_MINUTES) + ar.CLOCK_SLACK
CREATE_REPLICA_WAIT = 10.0  # 초. 복제본에 역할이 보이기를 기다리는 시간(못 보면 replica_ready=False, 실패는 아님)
CREATE_REPLICA_BUDGET = 15.0  # 초. 만들기의 복제본 연결 + 기다림 합. 기본 연결(10)과 더해 함수 시간 제한(30초) 안에 끝나게
REVOKE_REPLICA_WAIT = 20.0  # 초. NOLOGIN·DROP이 복제본에 닿기를 기다리는 시간(못 보면 문제로 남기고 계속)
POLL = 0.5
LIST_MAX = 200
SIDES = ("primary", "replica")
CONFIG_ENV = {"primary_host": "ACCESS_DB_PRIMARY_HOST", "replica_host": "ACCESS_DB_REPLICA_HOST",
              "database": "ACCESS_DB_NAME", "admin_user": "ACCESS_DB_ADMIN_USER", "region": "AWS_REGION"}
DEFAULT_CA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rds-ca-ap-northeast-2.pem")

LOG: Callable[[str], None] = print  # Lambda에서는 CloudWatch(비공개)로 간다. 시험은 목록으로 바꾼다.


class Refused(Exception):
    """입력이 형식에 맞지 않음. 아무것도 하지 않았다."""


class Incomplete(Exception):
    """회수가 끝까지 확인되지 않음. 문구는 단계 코드만(주소·토큰 없음)."""


def _short(err: BaseException) -> str:
    if isinstance(err, pgwire.PgError):
        return "pg:" + (err.code or "unknown")
    return type(err).__name__


def _log(action: str, rid: Optional[str], step: str, err: Optional[BaseException] = None, **kv: Any) -> None:
    rec: Dict[str, Any] = {"action": action, "rid": rid, "step": step}
    if err is not None:
        rec["error"] = ar.mask_ips(f"{type(err).__name__}: {err}")[:500]
    rec.update(kv)
    LOG(json.dumps(rec, ensure_ascii=False))


def _rid(event: Any) -> Tuple[str, str]:
    rid = event.get("rid") if isinstance(event, dict) else None
    if not isinstance(rid, str) or not ar.RID_RE.match(rid):
        raise Refused("요청 번호 형식이 아님")
    return rid, ar.db_user(rid)


def _pg_time(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S+00")


def _scalar_int(conn: Any, sql: str) -> int:
    v = conn.query(sql).scalar()
    return int(v) if v is not None else 0


def _role_state(conn: Any, user: str) -> Optional[bool]:
    """역할이 없으면 None, 있으면 LOGIN 여부."""
    rows = conn.query(f"SELECT rolcanlogin FROM pg_roles WHERE rolname = {pgwire.literal(user)}").rows
    return None if not rows else rows[0][0] == "t"


def _wait(cond: Callable[[], bool], limit: float, sleep: Callable[[float], None], clock: Callable[[], float]) -> bool:
    end = clock() + limit
    while True:
        if cond():
            return True
        if clock() >= end:
            return False
        sleep(POLL)


def _close(conn: Any) -> None:
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


VERIFY_SQL = """SELECT r.rolcanlogin, r.rolconnlimit,
 to_char(r.rolvaliduntil AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
 (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls),
 coalesce((SELECT string_agg(g.rolname, ',' ORDER BY g.rolname) FROM pg_auth_members m
   JOIN pg_roles g ON g.oid = m.roleid WHERE m.member = r.oid), ''),
 coalesce((SELECT string_agg(c, ',' ORDER BY c) FROM unnest(r.rolconfig) c), ''),
 coalesce((SELECT string_agg(h.rolname || ':' || a.admin_option::int || a.inherit_option::int || a.set_option::int, ','
   ORDER BY h.rolname) FROM pg_auth_members a JOIN pg_roles h ON h.oid = a.member WHERE a.roleid = r.oid), ''),
 (SELECT count(*) FROM pg_namespace n WHERE has_schema_privilege(r.oid, n.oid, 'CREATE'))
   + has_database_privilege(r.oid, current_database(), 'CREATE')::int,
 (SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid AND m.admin_option)
FROM pg_roles r WHERE r.rolname = {name}"""


def verify_problems(row: Optional[Tuple[Optional[str], ...]], expires: dt.datetime, admin: str) -> List[str]:
    """만든 역할을 다시 읽은 한 행이 기대와 같은지. 다르면 문제 목록(코드)."""
    if row is None:
        return ["missing"]
    login, limit, until, special, member_of, config, holders, creatable, member_admin = row
    want_config = ",".join(sorted(f"{k}={v}" for k, v in ROLE_DEFAULTS))
    problems = []
    if login != "t":
        problems.append("login")
    if limit != str(CONNECTION_LIMIT):
        problems.append("connection_limit")
    if until != ar.utc_text(expires):
        problems.append("valid_until")
    if special != "f":
        problems.append("attributes")
    if member_of != ",".join(sorted(GRANTED_ROLES)):
        problems.append("member_of")
    if config != want_config:
        problems.append("defaults")
    # CREATEROLE 자동 소속: 관리 계정이 ADMIN만 갖고 INHERIT·SET은 없어야 한다. 그 밖의 소속자는 없어야 한다.
    if holders != f"{admin}:100":
        problems.append("holders")
    # 객체를 만들 수 있으면 DROP ROLE이 "의존 객체"로 실패할 수 있다(PG15 전부터 이어진 public 스키마의 PUBLIC CREATE 등).
    # 관리 계정은 남의 객체를 지우지 못하므로(REASSIGN·DROP OWNED는 그 역할의 권한이 필요) 만들 때 막는다.
    if creatable != "0":
        problems.append("can_create")
    # 받은 역할(pg_read_all_data·rds_iam)을 남에게 건넬 수 있으면 안 된다
    if member_admin != "0":
        problems.append("member_admin")
    return problems


def create(event: Any, db: Any, now: dt.datetime, sleep: Callable[[float], None] = time.sleep,
           clock: Callable[[], float] = time.monotonic) -> Dict[str, Any]:
    """op_ 역할 만들기. 결과 outcome: created / refused(아무것도 안 함) / failed(만들지 못함 또는 대조 어긋남).
    failed면 부여 함수가 회수 함수를 부르고 규칙을 지운다(역할이 남았을 수 있으므로)."""
    now = now.astimezone(dt.timezone.utc).replace(microsecond=0)
    try:
        rid, user = _rid(event)
        expires = ar.parse_utc(event.get("expires"))
        if expires is None:
            raise Refused("만료 형식이 아님")
        if expires < now + MIN_TTL or expires > now + MAX_TTL:
            raise Refused("만료가 허용 범위 밖")
    except Refused as r:
        return {"outcome": "refused", "reason": str(r)}
    base: Dict[str, Any] = {"rid": rid, "db_user": user, "valid_until": ar.utc_text(expires)}
    admin = db.admin_user
    p = r = None
    try:
        try:
            p = db.connect("primary")
        except Exception as e:  # noqa: BLE001
            _log("create", rid, "connect_primary", e)
            return dict(base, outcome="failed", step="connect", reason="기본 연결 실패: " + _short(e))
        try:
            if _role_state(p, user) is not None:
                return dict(base, outcome="failed", step="exists", reason="같은 이름의 역할이 이미 있음")
            p.query("BEGIN")
            try:
                p.query(f"CREATE ROLE {pgwire.ident(user)} LOGIN CONNECTION LIMIT {CONNECTION_LIMIT} "
                        f"VALID UNTIL {pgwire.literal(_pg_time(expires))}")
                for role in GRANTED_ROLES:
                    p.query(f"GRANT {pgwire.ident(role)} TO {pgwire.ident(user)}")
                for key, value in ROLE_DEFAULTS:
                    p.query(f"ALTER ROLE {pgwire.ident(user)} SET {pgwire.ident(key)} = {pgwire.literal(value)}")
                p.query("COMMIT")
            except BaseException:
                try:
                    p.query("ROLLBACK")
                except Exception:  # noqa: BLE001
                    pass
                raise
            rows = p.query(VERIFY_SQL.format(name=pgwire.literal(user))).rows
        except Exception as e:  # noqa: BLE001
            _log("create", rid, "create", e)
            return dict(base, outcome="failed", step="create", reason="역할 생성 실패: " + _short(e))
        problems = verify_problems(rows[0] if len(rows) == 1 else None, expires, admin)
        if problems:
            _log("create", rid, "verify", problems=problems)
            return dict(base, outcome="failed", step="verify", reason="만든 역할 대조 어긋남: " + ",".join(problems))
        ready = False
        replica_end = clock() + CREATE_REPLICA_BUDGET
        try:
            r = db.connect("replica")
            ready = _wait(lambda: _role_state(r, user) is not None, min(CREATE_REPLICA_WAIT, replica_end - clock()), sleep, clock)
        except Exception as e:  # noqa: BLE001 - 복제본 확인 실패는 부여 실패가 아니다(로그인만 늦어질 수 있음)
            _log("create", rid, "replica", e)
        _log("create", rid, "created", replica_ready=ready)
        return dict(base, outcome="created", replica_ready=ready)
    finally:
        _close(p)
        _close(r)


LEFT_SQL = """SELECT (SELECT count(*) FROM pg_roles WHERE rolname = {name}),
 (SELECT count(*) FROM pg_stat_activity a WHERE a.usename = {name}
   OR (a.usesysid IS NOT NULL AND NOT EXISTS (SELECT 1 FROM pg_roles x WHERE x.oid = a.usesysid)))"""


def _end_sessions(conn: Any, user: str) -> int:
    return _scalar_int(conn, f"SELECT ops_access.end_sessions({pgwire.literal(user)})")


def _end_orphans(conn: Any) -> int:
    return _scalar_int(conn, "SELECT ops_access.end_orphan_sessions()")


def revoke(event: Any, db: Any, sleep: Callable[[float], None] = time.sleep,
           clock: Callable[[], float] = time.monotonic) -> Dict[str, Any]:
    """op_ 역할 회수. 끝까지 확인되면 outcome=revoked, 아니면 Incomplete(단계 코드 목록)."""
    rid, user = _rid(event)  # Refused는 그대로 예외: 우리 입력이 어긋난 것이라 경보가 맞다
    ended = {"primary": 0, "replica": 0}
    orphans = {"primary": 0, "replica": 0}
    problems: List[str] = []
    p = r = None
    try:
        try:
            p = db.connect("primary")
        except Exception as e:  # noqa: BLE001
            _log("revoke", rid, "connect_primary", e)
            raise Incomplete("connect_primary:" + _short(e))
        try:
            r = db.connect("replica")
        except Exception as e:  # noqa: BLE001 - 기본 쪽은 그대로 닫는다. 복제본은 다음 재시도·ops-sweep이 고아로 끊는다
            _log("revoke", rid, "connect_replica", e)
            problems.append("connect_replica:" + _short(e))

        def step(name: str, fn: Callable[[], Any]) -> Any:
            try:
                return fn()
            except Exception as e:  # noqa: BLE001
                _log("revoke", rid, name, e)
                problems.append(f"{name}:{_short(e)}")
                return None

        def replica_state() -> Any:
            """복제본의 역할 상태(None 없음, True LOGIN, False NOLOGIN). 조회 오류는 'error'(기다림 조건에서 거짓)."""
            try:
                return _role_state(r, user)
            except Exception as e:  # noqa: BLE001
                _log("revoke", rid, "state_replica", e)
                return "error"

        existed = step("state_primary", lambda: _role_state(p, user))
        state_failed = bool(problems and problems[-1].startswith("state_primary:"))
        if existed is not None or state_failed:
            # 상태를 못 읽었어도 닫는 쪽으로 간다(fail-closed). 역할이 없으면 아래 문장들이 오류를 내고 문제로 남는다.
            step("nologin", lambda: p.query(f"ALTER ROLE {pgwire.ident(user)} NOLOGIN"))
            ended["primary"] += step("end_primary", lambda: _end_sessions(p, user)) or 0
            if r is not None:
                if not _wait(lambda: replica_state() in (None, False), REVOKE_REPLICA_WAIT, sleep, clock):
                    problems.append("replica_lag_nologin")
                if replica_state() is not None:
                    ended["replica"] += step("end_replica", lambda: _end_sessions(r, user)) or 0
            # NOLOGIN 직전에 인증을 마친 세션까지: DROP 바로 앞에서 한 번 더
            ended["primary"] += step("end_primary_again", lambda: _end_sessions(p, user)) or 0
            step("drop", lambda: p.query(f"DROP ROLE IF EXISTS {pgwire.ident(user)}"))
        if r is not None and not _wait(lambda: replica_state() is None, REVOKE_REPLICA_WAIT, sleep, clock):
            problems.append("replica_lag_drop")
        for side, conn in (("primary", p), ("replica", r)):
            if conn is None:
                continue
            orphans[side] += step("orphans_" + side, lambda c=conn: _end_orphans(c)) or 0
            left = step("check_" + side, lambda c=conn: c.query(LEFT_SQL.format(name=pgwire.literal(user))).rows[0])
            if left is not None and (left[0] != "0" or left[1] != "0"):
                problems.append(f"left_{side}:role={left[0]},sessions={left[1]}")
        result = {"outcome": "revoked", "rid": rid, "db_user": user, "existed": existed is not None,
                  "ended": ended, "orphans": orphans}
        if problems:
            _log("revoke", rid, "incomplete", problems=problems, ended=ended, orphans=orphans)
            raise Incomplete(",".join(problems)[:500])
        _log("revoke", rid, "revoked", existed=result["existed"], ended=ended, orphans=orphans)
        return result
    finally:
        _close(p)
        _close(r)


# 관리 계정이 만든 역할은 이름과 무관하게 본다(op_ 밖 LOGIN 역할도). 건네기만 하는 두 역할은 빼고 소속 목록에서 본다.
ROLES_SQL = """WITH adm AS (SELECT oid FROM pg_roles WHERE rolname = {admin}),
managed AS (SELECT a.roleid FROM pg_auth_members a, adm WHERE a.member = adm.oid AND a.admin_option)
SELECT r.rolname, r.rolcanlogin,
 to_char(r.rolvaliduntil AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
 r.oid IN (SELECT roleid FROM managed),
 (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls)
FROM pg_roles r
WHERE (r.rolname ~ '^op_' OR r.oid IN (SELECT roleid FROM managed)) AND r.rolname NOT IN ('pg_read_all_data', 'rds_iam')
ORDER BY r.rolname LIMIT {limit}"""

MEMBERS_SQL = """SELECT g.rolname, m.rolname, a.admin_option, a.inherit_option, a.set_option, coalesce(gr.rolname, '')
FROM pg_auth_members a JOIN pg_roles g ON g.oid = a.roleid JOIN pg_roles m ON m.oid = a.member
 LEFT JOIN pg_roles gr ON gr.oid = a.grantor
WHERE g.rolname ~ '^op_' OR g.rolname IN ('pg_read_all_data', 'rds_iam')
ORDER BY g.rolname, m.rolname LIMIT {limit}"""


def membership_expected(granted: str, member: str, admin_opt: bool, inherit: bool, set_opt: bool, admin: str) -> bool:
    """설계대로인 소속인지. 그 밖은 모두 ops-sweep이 승인 기록·허용 목록과 대조한다."""
    if member == admin:
        if granted == "rds_iam":
            return admin_opt  # 관리 계정 자신의 IAM 로그인 + op_에 건네기
        return admin_opt and not inherit and not set_opt  # op_·pg_read_all_data: 건네기만
    if ar.DB_USER_RE.match(member) and granted in GRANTED_ROLES:
        return not admin_opt
    return False


def _bool(v: Optional[str]) -> bool:
    return v == "t"


def sweep(event: Any, db: Any) -> Dict[str, Any]:
    """점검. 목록이 LIST_MAX를 넘으면 truncated=True(ops-sweep은 이것도 경보로 본다)."""
    admin = db.admin_user
    problems: List[str] = []
    orphans = {"primary": 0, "replica": 0}
    p = r = None
    try:
        try:
            p = db.connect("primary")
        except Exception as e:  # noqa: BLE001
            _log("sweep", None, "connect_primary", e)
            raise Incomplete("connect_primary:" + _short(e))
        roles_rows = p.query(ROLES_SQL.format(admin=pgwire.literal(admin), limit=LIST_MAX + 1)).rows
        member_rows = p.query(MEMBERS_SQL.format(limit=LIST_MAX + 1)).rows
        roles = [{"name": n, "can_login": _bool(c), "valid_until": u, "managed": _bool(m), "special": _bool(sp),
                  "expected": bool(ar.DB_USER_RE.match(n)) and _bool(m) and not _bool(sp)}
                 for n, c, u, m, sp in roles_rows[:LIST_MAX]]
        memberships = []
        for granted, member, adm, inh, st, grantor in member_rows[:LIST_MAX]:
            expected = membership_expected(granted, member, _bool(adm), _bool(inh), _bool(st), admin)
            memberships.append({"role": granted, "member": member, "admin": _bool(adm), "inherit": _bool(inh),
                                "set": _bool(st), "grantor": grantor, "expected": expected})
        try:
            r = db.connect("replica")
        except Exception as e:  # noqa: BLE001
            _log("sweep", None, "connect_replica", e)
            problems.append("connect_replica:" + _short(e))
        for side, conn in (("primary", p), ("replica", r)):
            if conn is None:
                continue
            try:
                orphans[side] = _end_orphans(conn)
            except Exception as e:  # noqa: BLE001
                _log("sweep", None, "orphans_" + side, e)
                problems.append(f"orphans_{side}:{_short(e)}")
        out = {"outcome": "swept", "roles": roles, "memberships": memberships, "orphans": orphans,
               "truncated": len(roles_rows) > LIST_MAX or len(member_rows) > LIST_MAX, "problems": problems}
        _log("sweep", None, "swept", roles=len(roles), unexpected_roles=sum(1 for x in roles if not x["expected"]),
             unexpected=sum(1 for m in memberships if not m["expected"]),
             orphans=orphans, problems=problems)
        return out
    finally:
        _close(p)
        _close(r)


class PgSides:
    """기본·복제본 연결을 연다. token(host, user)이 그때그때 비밀번호(IAM 토큰)를 준다. hostaddr·쪽별 포트는 시험에서만 쓴다."""

    def __init__(self, cfg: Dict[str, Any], token: Callable[[str, str], str],
                 opener: Callable[..., Any] = pgwire.Connection.open):
        self.cfg, self.token, self.opener = cfg, token, opener
        self.admin_user = cfg["admin_user"]

    def connect(self, side: str) -> Any:
        if side not in SIDES:
            raise ValueError(side)
        host = self.cfg[side + "_host"]
        user = self.admin_user
        port = int(self.cfg.get(side + "_port") or self.cfg.get("port") or 5432)  # 쪽별 포트는 시험(컨테이너)에서만
        conn = self.opener(host, port, user, self.cfg["database"], self.token(host, user),
                           self.cfg.get("ca_file", DEFAULT_CA), timeout=float(self.cfg.get("timeout", CONNECT_TIMEOUT)),
                           hostaddr=self.cfg.get(side + "_hostaddr"),
                           read_timeout=float(self.cfg.get("read_timeout", READ_TIMEOUT)))
        try:
            for sql in SESSION_SETUP:
                conn.query(sql)
        except BaseException:
            _close(conn)
            raise
        return conn


def config_from_env(env: Dict[str, str]) -> Dict[str, Any]:
    cfg: Dict[str, Any] = {k: env.get(v, "") for k, v in CONFIG_ENV.items()}
    cfg["admin_user"] = cfg["admin_user"] or "ops_access_admin"
    cfg["port"] = 5432
    missing = [k for k in ("primary_host", "replica_host", "database", "region") if not cfg[k]]
    if missing:
        raise Refused("함수 설정이 비어 있음: " + ",".join(missing))
    return cfg


def _aws_db() -> PgSides:  # pragma: no cover - AWS 실물에서만
    import boto3  # Lambda 런타임에 있음. 토큰 서명은 로컬 계산이라 VPC 안에서 AWS 끝점이 필요 없다.
    cfg = config_from_env(dict(os.environ))
    rds = boto3.client("rds", region_name=cfg["region"])
    return PgSides(cfg, lambda host, user: rds.generate_db_auth_token(DBHostname=host, Port=cfg["port"], DBUsername=user,
                                                                      Region=cfg["region"]))


def create_handler(event: Any, context: Any) -> Dict[str, Any]:  # pragma: no cover
    return create(event, _aws_db(), dt.datetime.now(dt.timezone.utc))


def revoke_handler(event: Any, context: Any) -> Dict[str, Any]:  # pragma: no cover
    return revoke(event, _aws_db())


def sweep_handler(event: Any, context: Any) -> Dict[str, Any]:  # pragma: no cover
    return sweep(event, _aws_db())
