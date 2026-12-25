"""DB 전용 Lambda 시험(가짜 기본·복제본, 네트워크 없음, ops-agent 6단계-2e).
문장 순서·멈춤 조건·결과 모양을 본다. 실제 PostgreSQL 17 동작(권한·세션 종료·복제)은 db_rehearsal.sh가 본다."""
import datetime as dt
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db_access as d  # noqa: E402
import pgwire as pw  # noqa: E402

NOW = dt.datetime(2026, 12, 18, 6, 0, 0, 700000, tzinfo=dt.timezone.utc)
RID, USER, EXP = "op-0123abcd", "op_0123abcd", "2026-12-18T07:00:00Z"
ADMIN = "ops_access_admin"
LOGS = []
d.LOG = LOGS.append


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Cluster:
    """기본의 역할·세션과, lag회 조회 뒤에 따라오는 복제본 사본."""

    def __init__(self):
        self.roles = {}       # 이름 -> {"login", "until", "limit", "member_of", "config", "holders", "special", "creatable"}
        self.replica = {}
        self.lag = 0
        self.pending = 0
        self.sessions = {"primary": [], "replica": []}  # 역할 이름 목록(지워진 역할의 세션은 고아)
        self.log = []          # (쪽, 문장)
        self.fail = {}         # 문장 앞부분 -> 예외
        self.members = []      # sweep용 pg_auth_members 행

    def commit(self):
        self.pending = self.lag
        if not self.lag:
            self.replica = json.loads(json.dumps(self.roles))

    def tick(self):
        if self.pending:
            self.pending -= 1
            if not self.pending:
                self.replica = json.loads(json.dumps(self.roles))


def res(cols, rows, tag="SELECT"):
    return pw.Result(cols, rows, tag)


class FakeConn:
    def __init__(self, cl, side):
        self.cl, self.side, self.closed, self.tx = cl, side, False, None

    def view(self):
        return self.cl.roles if self.side == "primary" else self.cl.replica

    def query(self, sql):
        cl, side = self.cl, self.side
        cl.log.append((side, sql))
        for head, err in cl.fail.items():
            if sql.startswith(head):
                raise err
        if side == "replica":
            cl.tick()
        name = re.search(r"'(op_[0-9a-f]{8}|op_[a-z]+)'", sql)
        name = name.group(1) if name else None
        if sql.startswith("SET "):
            return res([], [], "SET")
        if sql == "BEGIN":
            self.tx = json.loads(json.dumps(cl.roles))
            return res([], [], "BEGIN")
        if sql == "COMMIT":
            self.tx = None
            cl.commit()
            return res([], [], "COMMIT")
        if sql == "ROLLBACK":
            cl.roles = self.tx
            self.tx = None
            return res([], [], "ROLLBACK")
        if sql.startswith("SELECT rolcanlogin FROM pg_roles"):
            r = self.view().get(name)
            return res(["rolcanlogin"], [] if r is None else [("t" if r["login"] else "f",)])
        m = re.match(r"CREATE ROLE (\w+) LOGIN CONNECTION LIMIT (\d+) VALID UNTIL '(.+)'$", sql)
        if m:
            until = dt.datetime.strptime(m.group(3), "%Y-%m-%d %H:%M:%S+00").strftime("%Y-%m-%dT%H:%M:%SZ")
            cl.roles[m.group(1)] = {"login": True, "until": until, "limit": m.group(2), "member_of": [], "config": [],
                                    "holders": f"{ADMIN}:100", "special": "f", "creatable": "0", "member_admin": "0"}
            return res([], [], "CREATE ROLE")
        m = re.match(r"GRANT (\w+) TO (\w+)$", sql)
        if m:
            cl.roles[m.group(2)]["member_of"].append(m.group(1))
            return res([], [], "GRANT ROLE")
        m = re.match(r"ALTER ROLE (\w+) SET (\w+) = '(.+)'$", sql)
        if m:
            cl.roles[m.group(1)]["config"].append(f"{m.group(2)}={m.group(3)}")
            return res([], [], "ALTER ROLE")
        if sql.startswith("SELECT r.rolcanlogin, r.rolconnlimit"):
            r = cl.roles.get(name)
            if r is None:
                return res(["x"] * 9, [])
            return res(["x"] * 9, [("t" if r["login"] else "f", r["limit"], r["until"], r["special"],
                                    ",".join(sorted(r["member_of"])), ",".join(sorted(r["config"])), r["holders"],
                                    r["creatable"], r["member_admin"])])
        m = re.match(r"ALTER ROLE (\w+) NOLOGIN$", sql)
        if m:
            if m.group(1) not in cl.roles:
                raise pw.PgError({"C": "42704", "M": "role does not exist"})
            cl.roles[m.group(1)]["login"] = False
            cl.commit()
            return res([], [], "ALTER ROLE")
        if sql.startswith("SELECT ops_access.end_sessions("):
            if name not in self.view():
                raise pw.PgError({"C": "P0001", "M": "관리 대상 아님"})
            n = cl.sessions[side].count(name)
            cl.sessions[side] = [s for s in cl.sessions[side] if s != name]
            return res(["end_sessions"], [(str(n),)])
        m = re.match(r"DROP ROLE IF EXISTS (\w+)$", sql)
        if m:
            cl.roles.pop(m.group(1), None)
            cl.commit()
            return res([], [], "DROP ROLE")
        if sql == "SELECT ops_access.end_orphan_sessions()":
            live = [s for s in cl.sessions[side] if s in self.view() or s == "app_user"]
            n = len(cl.sessions[side]) - len(live)
            cl.sessions[side] = live
            return res(["end_orphan_sessions"], [(str(n),)])
        if sql.startswith("SELECT (SELECT count(*) FROM pg_roles"):
            roles = 1 if name in self.view() else 0
            sess = sum(1 for s in cl.sessions[side] if s == name or (s not in self.view() and s != "app_user"))
            return res(["a", "b"], [(str(roles), str(sess))])
        if sql.startswith("WITH adm AS"):
            return res(["a", "b", "c", "d", "e"], [(n, "t" if r["login"] else "f", r["until"], r.get("managed", "t"),
                                                    r.get("special", "f")) for n, r in sorted(cl.roles.items())])
        if sql.startswith("SELECT g.rolname, m.rolname"):
            return res(["a"] * 6, list(cl.members))
        raise AssertionError("모르는 문장: " + sql)

    def close(self):
        self.closed = True


class FakeDb:
    admin_user = ADMIN

    def __init__(self, cl=None):
        self.cl = cl or Cluster()
        self.conns = []
        self.fail_connect = {}

    def connect(self, side):
        if side in self.fail_connect:
            raise self.fail_connect[side]
        c = FakeConn(self.cl, side)
        self.conns.append(c)
        return c


def statements(cl, side=None):
    return [s for sd, s in cl.log if side in (None, sd) and not s.startswith("SET ")]


class CreateTest(unittest.TestCase):
    def setUp(self):
        LOGS.clear()
        self.clock = Clock()

    def create(self, db, **ev):
        e = {"rid": RID, "expires": EXP}
        e.update(ev)
        return d.create(e, db, NOW, sleep=self.clock.sleep, clock=self.clock)

    def test_created_in_one_transaction_one_statement_each(self):
        db = FakeDb()
        out = self.create(db)
        self.assertEqual(out, {"outcome": "created", "rid": RID, "db_user": USER, "valid_until": EXP, "replica_ready": True})
        self.assertEqual(statements(db.cl, "primary"), [
            "SELECT rolcanlogin FROM pg_roles WHERE rolname = 'op_0123abcd'",
            "BEGIN",
            "CREATE ROLE op_0123abcd LOGIN CONNECTION LIMIT 3 VALID UNTIL '2026-12-18 07:00:00+00'",
            "GRANT pg_read_all_data TO op_0123abcd",
            "GRANT rds_iam TO op_0123abcd",
            "ALTER ROLE op_0123abcd SET default_transaction_read_only = 'on'",
            "ALTER ROLE op_0123abcd SET statement_timeout = '5min'",
            "ALTER ROLE op_0123abcd SET idle_session_timeout = '15min'",
            "ALTER ROLE op_0123abcd SET idle_in_transaction_session_timeout = '5min'",
            "COMMIT",
            d.VERIFY_SQL.format(name="'op_0123abcd'"),
        ])
        self.assertTrue(all(c.closed for c in db.conns))
        self.assertEqual(statements(db.cl, "replica"), ["SELECT rolcanlogin FROM pg_roles WHERE rolname = 'op_0123abcd'"])

    def test_bad_inputs_touch_nothing(self):
        for ev in ({"rid": "op-XYZ"}, {"rid": "op-0123abcd; drop"}, {"expires": "2026-12-18 07:00"},
                   {"expires": "2026-12-18T06:01:00Z"}, {"expires": "2026-12-18T10:02:00Z"}, {"rid": None}):
            db = FakeDb()
            out = self.create(db, **ev)
            self.assertEqual(out["outcome"], "refused", ev)
            self.assertEqual(db.conns, [], ev)
        self.assertEqual(d.create("x", FakeDb(), NOW)["outcome"], "refused")

    def test_existing_role_is_not_touched(self):
        db = FakeDb()
        db.cl.roles[USER] = {"login": True}
        out = self.create(db)
        self.assertEqual((out["outcome"], out["step"]), ("failed", "exists"))
        self.assertNotIn("BEGIN", statements(db.cl))

    def test_error_mid_transaction_rolls_back(self):
        db = FakeDb()
        db.cl.fail["GRANT rds_iam"] = pw.PgError({"C": "42501", "M": "must have admin option on role \"rds_iam\""})
        out = self.create(db)
        self.assertEqual((out["outcome"], out["step"]), ("failed", "create"))
        self.assertIn("pg:42501", out["reason"])
        self.assertEqual(statements(db.cl)[-1], "ROLLBACK")
        self.assertNotIn(USER, db.cl.roles)

    def test_verify_mismatch_fails(self):
        for key, value, problem in (("holders", f"{ADMIN}:111", "holders"), ("special", "t", "attributes"),
                                    ("creatable", "1", "can_create"), ("member_admin", "1", "member_admin")):
            db = FakeDb()
            orig = FakeConn.query

            def query(self, sql, key=key, value=value):
                out = orig(self, sql)
                if sql.startswith("CREATE ROLE"):
                    self.cl.roles[USER][key] = value
                return out
            FakeConn.query = query
            try:
                out = self.create(db)
            finally:
                FakeConn.query = orig
            self.assertEqual((out["outcome"], out["step"]), ("failed", "verify"), key)
            self.assertIn(problem, out["reason"])

    def test_verify_problems_unit(self):
        exp = dt.datetime(2026, 12, 18, 7, tzinfo=dt.timezone.utc)
        good = ("t", "3", EXP, "f", "pg_read_all_data,rds_iam",
                "default_transaction_read_only=on,idle_in_transaction_session_timeout=5min,idle_session_timeout=15min,"
                "statement_timeout=5min", f"{ADMIN}:100", "0", "0")
        self.assertEqual(d.verify_problems(good, exp, ADMIN), [])
        self.assertEqual(d.verify_problems(None, exp, ADMIN), ["missing"])
        bad = ("f", "4", "2026-12-18T08:00:00Z", "t", "pg_read_all_data", "", f"{ADMIN}:100,someone:111", "2", "1")
        self.assertEqual(d.verify_problems(bad, exp, ADMIN),
                         ["login", "connection_limit", "valid_until", "attributes", "member_of", "defaults", "holders",
                          "can_create", "member_admin"])

    def test_slow_first_logins_still_finish_before_the_function_is_cut(self):
        """새 RDS의 첫 IAM 로그인은 쪽마다 5초를 넘긴다(12-25 실측). 양쪽이 제한까지 느리고 복제본에 역할이 안 보여도
        함수 시간 제한 전에 답해야 한다. 잘리면 만든 계정을 부여 함수가 실패로 보고 거둔다."""
        tf = (Path(__file__).resolve().parents[3] / "terraform/modules/access/db.tf").read_text(encoding="utf-8")
        limit = int(re.search(r'create = \{ handler = "db_access.create_handler", timeout = (\d+)', tf).group(1))
        clock = self.clock

        class SlowDb(FakeDb):
            def connect(self, side):
                clock.sleep(d.CONNECT_TIMEOUT)
                return super().connect(side)
        db = SlowDb()
        db.cl.lag = 1000
        start = clock()
        out = self.create(db)
        self.assertEqual((out["outcome"], out["replica_ready"]), ("created", False))
        self.assertLessEqual(clock() - start, limit - 4)   # 남은 4초는 기본 쪽 문장들과 콜드 스타트 몫
        self.assertGreaterEqual(d.CONNECT_TIMEOUT, 10)

    def test_replica_wait_is_full_when_connect_is_fast(self):
        db = FakeDb()
        db.cl.lag = 1000
        start = self.clock()
        self.create(db)
        self.assertGreaterEqual(self.clock() - start, d.CREATE_REPLICA_WAIT)

    def test_replica_slow_or_down_is_reported_not_failed(self):
        db = FakeDb()
        db.cl.lag = 1000
        out = self.create(db)
        self.assertEqual((out["outcome"], out["replica_ready"]), ("created", False))
        self.assertGreaterEqual(self.clock.t, d.CREATE_REPLICA_WAIT)
        db = FakeDb()
        db.fail_connect["replica"] = OSError("timed out 10.0.1.5")
        out = self.create(db)
        self.assertEqual((out["outcome"], out["replica_ready"]), ("created", False))
        self.assertNotIn("10.0.1.5", "".join(LOGS))

    def test_primary_connect_failure_reports_code_only(self):
        db = FakeDb()
        db.fail_connect["primary"] = pw.PgError({"C": "28000", "M": "PAM authentication failed for 10.0.1.5"})
        out = self.create(db)
        self.assertEqual((out["outcome"], out["step"]), ("failed", "connect"))
        self.assertNotIn("10.0.1.5", json.dumps(out) + "".join(LOGS))


class RevokeTest(unittest.TestCase):
    def setUp(self):
        LOGS.clear()
        self.clock = Clock()

    def revoke(self, db, rid=RID):
        return d.revoke({"rid": rid}, db, sleep=self.clock.sleep, clock=self.clock)

    def live_db(self, lag=0):
        db = FakeDb()
        db.cl.roles[USER] = {"login": True}
        db.cl.replica = {USER: {"login": True}}
        db.cl.lag = lag
        db.cl.sessions = {"primary": [USER, "app_user"], "replica": [USER, USER, "app_user"]}
        return db

    def test_order_nologin_end_both_drop_orphans_check(self):
        db = self.live_db(lag=2)
        out = self.revoke(db)
        self.assertEqual(out, {"outcome": "revoked", "rid": RID, "db_user": USER, "existed": True,
                               "ended": {"primary": 1, "replica": 2}, "orphans": {"primary": 0, "replica": 0}})
        p = statements(db.cl, "primary")
        self.assertEqual(p[:3], ["SELECT rolcanlogin FROM pg_roles WHERE rolname = 'op_0123abcd'",
                                 "ALTER ROLE op_0123abcd NOLOGIN", "SELECT ops_access.end_sessions('op_0123abcd')"])
        self.assertEqual(p[3:5], ["SELECT ops_access.end_sessions('op_0123abcd')", "DROP ROLE IF EXISTS op_0123abcd"])
        self.assertEqual(p[5], "SELECT ops_access.end_orphan_sessions()")
        # 복제본: NOLOGIN이 닿은 것을 본 뒤에야 끊는다
        log = db.cl.log
        end_r = log.index(("replica", "SELECT ops_access.end_sessions('op_0123abcd')"))
        self.assertTrue(any(s == "replica" and q.startswith("SELECT rolcanlogin") for s, q in log[:end_r]))
        self.assertLess(log.index(("primary", "ALTER ROLE op_0123abcd NOLOGIN")), end_r)
        self.assertLess(end_r, log.index(("primary", "DROP ROLE IF EXISTS op_0123abcd")))
        self.assertEqual(db.cl.sessions, {"primary": ["app_user"], "replica": ["app_user"]})
        self.assertTrue(all(c.closed for c in db.conns))

    def test_already_gone_still_sweeps_orphans_and_checks(self):
        db = FakeDb()
        db.cl.sessions = {"primary": [], "replica": [USER, "app_user"]}  # 복제본 고아(R1 ⑤)
        out = self.revoke(db)
        self.assertEqual((out["existed"], out["orphans"]), (False, {"primary": 0, "replica": 1}))
        self.assertNotIn("ALTER ROLE op_0123abcd NOLOGIN", statements(db.cl))
        self.assertEqual(db.cl.sessions["replica"], ["app_user"])

    def test_replica_down_closes_primary_then_raises(self):
        db = self.live_db()
        db.fail_connect["replica"] = OSError("connect 10.0.2.9 timed out")
        with self.assertRaises(d.Incomplete) as cm:
            self.revoke(db)
        self.assertIn("connect_replica", str(cm.exception))
        self.assertNotIn("10.0.2.9", str(cm.exception) + "".join(LOGS))
        self.assertNotIn(USER, db.cl.roles)  # 기본 쪽은 끝까지 닫았다
        self.assertEqual(db.cl.sessions["primary"], ["app_user"])

    def test_replica_lag_beyond_wait_raises_after_closing(self):
        db = self.live_db(lag=10000)
        with self.assertRaises(d.Incomplete) as cm:
            self.revoke(db)
        self.assertIn("replica_lag_nologin", str(cm.exception))
        self.assertIn("replica_lag_drop", str(cm.exception))
        self.assertNotIn(USER, db.cl.roles)

    def test_leftover_session_raises(self):
        db = self.live_db()
        orig = FakeConn.query

        def query(self, sql):
            out = orig(self, sql)
            if sql == "SELECT ops_access.end_orphan_sessions()" and self.side == "replica":
                self.cl.sessions["replica"].append(USER)  # 끊었는데도 남은 세션
            return out
        FakeConn.query = query
        try:
            with self.assertRaises(d.Incomplete) as cm:
                self.revoke(db)
        finally:
            FakeConn.query = orig
        self.assertIn("left_replica:role=0,sessions=1", str(cm.exception))

    def test_primary_unreachable_raises_without_touching(self):
        db = self.live_db()
        db.fail_connect["primary"] = OSError("boom")
        with self.assertRaises(d.Incomplete):
            self.revoke(db)
        self.assertEqual(db.cl.log, [])

    def test_state_read_error_still_goes_closing_way(self):
        db = self.live_db()
        db.cl.fail["SELECT rolcanlogin FROM pg_roles"] = pw.PgError({"C": "57014", "M": "canceling statement"})
        with self.assertRaises(d.Incomplete):
            self.revoke(db)
        self.assertIn(("primary", "ALTER ROLE op_0123abcd NOLOGIN"), db.cl.log)
        self.assertIn(("primary", "DROP ROLE IF EXISTS op_0123abcd"), db.cl.log)

    def test_bad_rid_raises(self):
        with self.assertRaises(d.Refused):
            self.revoke(FakeDb(), rid="op_0123abcd")


class SweepTest(unittest.TestCase):
    def test_lists_roles_flags_unexpected_members_and_sweeps_orphans(self):
        db = FakeDb()
        db.cl.roles = {USER: {"login": True, "until": EXP},
                       "op_ffffffff": {"login": True, "until": None, "managed": "f"},   # 관리 계정이 만들지 않은 op_
                       "sneaky": {"login": True, "until": None},                        # 관리 계정이 만든 op_ 밖 역할
                       "op_00000001x": {"login": True, "until": None},                  # 8자리가 아닌 op_ 이름
                       "op_0000aaaa": {"login": True, "until": None, "special": "t"}}   # 특수 속성
        db.cl.replica = {USER: db.cl.roles[USER]}
        db.cl.sessions = {"primary": ["op_deadbeef"], "replica": ["app_user"]}
        db.cl.members = [
            (USER, ADMIN, "t", "f", "f", "rdsadmin"),
            (USER, ADMIN, "f", "t", "t", ADMIN),          # 자기 부여(R1 ③l)
            (USER, "op_ffffffff", "f", "t", "t", ADMIN),  # op_를 다른 op_에 건넴
            ("pg_read_all_data", ADMIN, "t", "f", "f", "postgres"),
            ("pg_read_all_data", USER, "f", "t", "t", ADMIN),
            ("pg_read_all_data", "op_0123abce", "t", "t", "t", ADMIN),  # op_가 ADMIN으로 받음
            ("pg_read_all_data", "analytics", "f", "t", "t", "postgres"),
            ("rds_iam", ADMIN, "t", "t", "t", "postgres"),
            ("rds_iam", USER, "f", "t", "t", ADMIN),
            ("rds_iam", "sneaky", "f", "t", "t", ADMIN),
        ]
        out = d.sweep({}, db)
        self.assertEqual({r["name"]: r["expected"] for r in out["roles"]},
                         {USER: True, "op_ffffffff": False, "sneaky": False, "op_00000001x": False, "op_0000aaaa": False})
        self.assertEqual(out["roles"][0], {"name": "op_00000001x", "can_login": True, "valid_until": None, "managed": True,
                                           "special": False, "expected": False})
        self.assertEqual([m["expected"] for m in out["memberships"]],
                         [True, False, False, True, True, False, False, True, True, False])
        self.assertEqual(out["orphans"], {"primary": 1, "replica": 0})
        self.assertEqual((out["truncated"], out["problems"]), (False, []))

    def test_replica_down_is_a_problem_not_a_crash(self):
        db = FakeDb()
        db.fail_connect["replica"] = OSError("x")
        out = d.sweep({}, db)
        self.assertEqual(out["problems"], ["connect_replica:OSError"])


class SidesTest(unittest.TestCase):
    def test_connect_uses_token_per_host_and_session_setup(self):
        calls = []

        class Conn:
            def __init__(self):
                self.q, self.closed = [], False

            def query(self, sql):
                self.q.append(sql)

            def close(self):
                self.closed = True

        conn = Conn()

        def opener(*a, **kw):
            calls.append((a, kw))
            return conn
        cfg = {"primary_host": "p.example", "replica_host": "r.example", "database": "urldb", "admin_user": ADMIN,
               "region": "ap-northeast-2", "replica_hostaddr": "127.0.0.1"}
        sides = d.PgSides(cfg, lambda host, user: f"tok:{host}:{user}", opener=opener)
        sides.connect("replica")
        (a, kw), = calls
        self.assertEqual(a[:5], ("r.example", 5432, ADMIN, "urldb", f"tok:r.example:{ADMIN}"))
        self.assertEqual(kw["hostaddr"], "127.0.0.1")
        self.assertEqual((kw["timeout"], kw["read_timeout"]), (d.CONNECT_TIMEOUT, d.READ_TIMEOUT))
        self.assertEqual(conn.q, list(d.SESSION_SETUP))
        self.assertEqual(conn.q[0], "SET search_path = pg_catalog, pg_temp")  # public을 경로에서 뺀다(검토 5)
        with self.assertRaises(ValueError):
            sides.connect("other")

    def test_config_from_env(self):
        env = {"ACCESS_DB_PRIMARY_HOST": "p", "ACCESS_DB_REPLICA_HOST": "r", "ACCESS_DB_NAME": "urldb",
               "AWS_REGION": "ap-northeast-2"}
        cfg = d.config_from_env(env)
        self.assertEqual((cfg["admin_user"], cfg["port"]), (ADMIN, 5432))
        with self.assertRaises(d.Refused):
            d.config_from_env({})

    def test_default_ca_is_bundled_next_to_code(self):
        self.assertEqual(Path(d.DEFAULT_CA).name, "rds-ca-ap-northeast-2.pem")
        self.assertEqual(Path(d.DEFAULT_CA).parent, Path(d.__file__).resolve().parent)


if __name__ == "__main__":
    unittest.main()
