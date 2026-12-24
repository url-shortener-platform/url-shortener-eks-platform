"""bastion 1분 타이머 시험(가짜 AWS·가짜 계정, 네트워크 없음, ops-agent 6단계-2a)."""
import base64
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import access_rules as ar  # noqa: E402
import bastion_timer as bt  # noqa: E402

NOW = dt.datetime(2026, 12, 18, 6, 0, 0, tzinfo=dt.timezone.utc)
KEY = "ssh-ed25519 " + base64.b64encode(ar.KEY_BLOB_HEAD + bytes(range(32))).decode()
EXP50 = "2026-12-18T06:50:00Z"  # rule()의 기본 만료(minutes_left=50)
REPLICA = "replica.test.ap-northeast-2.rds.amazonaws.com"


def key_rec(rid, expires=EXP50, key=KEY):
    return json.dumps({"rid": rid, "key": key, "expires": expires})


def rule(rule_id, rid="op-0123abcd", minutes_left=50, **kw):
    r = {"SecurityGroupRuleId": rule_id, "GroupId": "sg-b", "IsEgress": False, "IpProtocol": "tcp", "FromPort": 22,
         "ToPort": 22, "CidrIpv4": "8.8.8.8/32",
         "Tags": [{"Key": k, "Value": v} for k, v in ar.access_tags(
             rid, NOW - dt.timedelta(minutes=10), NOW + dt.timedelta(minutes=minutes_left), "55").items()]}
    r.update(kw)
    return r


class FakeAws:
    def __init__(self, rules, fail_list=None, fail_revoke=()):
        self.rules, self.fail_list, self.fail_revoke, self.revoked = list(rules), fail_list, set(fail_revoke), []
        self.keys, self.key_calls = {}, []

    def get_key(self, rid):
        self.key_calls.append(rid)
        if rid not in self.keys:
            raise RuntimeError("aws ssm get-parameter 실패(254): ParameterNotFound")
        return self.keys[rid]

    def list_rules(self, gid):
        if self.fail_list:
            raise self.fail_list
        return list(self.rules)

    def revoke(self, gid, rule_id):
        if rule_id in self.fail_revoke:
            raise RuntimeError("Throttling for 8.8.8.8/32")
        self.revoked.append(rule_id)


class FakeLocal:
    def __init__(self, accounts, already_locked=()):
        self.accounts, self.already, self.locked, self.created = list(accounts), set(already_locked), [], []
        self.fail_list = None

    def create(self, name, key, expires):
        self.created.append((name, key, expires))

    def list_accounts(self):
        if self.fail_list:
            raise self.fail_list
        return [a for a in self.accounts if ar.RID_RE.match(a)]

    def lock(self, name):
        if name in self.already:
            return False
        self.locked.append(name)
        return True


class RunOnceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "sub", "state.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_revokes_invalid_keeps_valid_and_locks_orphans(self):
        aws = FakeAws([rule("sgr-ok"), rule("sgr-old", rid="op-aaaabbbb", minutes_left=0),
                       rule("sgr-wide", rid="op-ccccdddd", CidrIpv4="0.0.0.0/0"),
                       rule("sgr-hand", Tags=[]),
                       {"SecurityGroupRuleId": "sgr-egress", "GroupId": "sg-b", "IsEgress": True, "IpProtocol": "-1",
                        "CidrIpv4": "0.0.0.0/0"}])
        local = FakeLocal(["op-0123abcd", "op-aaaabbbb", "op-ccccdddd", "ec2-user"])
        rep = bt.run_once(aws, local, "sg-b", NOW, self.state)
        self.assertEqual(sorted(aws.revoked), ["sgr-hand", "sgr-old", "sgr-wide"])
        self.assertEqual(local.locked, ["op-aaaabbbb", "op-ccccdddd"])
        self.assertEqual(rep["live"], ["op-0123abcd"])
        self.assertNotIn("8.8.8.8", json.dumps(rep, ensure_ascii=False))
        self.assertNotIn("0.0.0.0", json.dumps(rep, ensure_ascii=False))

    def test_revoke_error_is_reported_masked_and_others_continue(self):
        aws = FakeAws([rule("sgr-a", minutes_left=0), rule("sgr-b", minutes_left=0)], fail_revoke={"sgr-a"})
        rep = bt.run_once(aws, FakeLocal([]), "sg-b", NOW, self.state)
        self.assertEqual(aws.revoked, ["sgr-b"])
        self.assertEqual([e["rule_id"] for e in rep["revoke_errors"]], ["sgr-a"])
        self.assertNotIn("8.8.8.8", json.dumps(rep, ensure_ascii=False))

    def test_locks_before_revoking(self):
        order = []

        class SlowAws(FakeAws):
            def revoke(self, gid, rule_id):
                order.append("revoke")
                FakeAws.revoke(self, gid, rule_id)

        class OrderLocal(FakeLocal):
            def lock(self, name):
                order.append("lock")
                return FakeLocal.lock(self, name)
        rep = bt.run_once(SlowAws([rule("sgr-old", minutes_left=0)]), OrderLocal(["op-0123abcd"]), "sg-b", NOW, self.state)
        self.assertEqual(order, ["lock", "revoke"])
        self.assertEqual(rep["locked"], ["op-0123abcd"])

    def test_revokes_stop_at_budget_and_are_deferred(self):
        ticks = iter([0.0, 1.0, 31.0])
        aws = FakeAws([rule("sgr-1", minutes_left=0), rule("sgr-2", minutes_left=0)])
        rep = bt.run_once(aws, FakeLocal([]), "sg-b", NOW, self.state, clock=lambda: next(ticks), revoke_budget=30.0)
        self.assertEqual((aws.revoked, rep["revoke_deferred"]), (["sgr-1"], ["sgr-2"]))

    def test_account_list_failure_still_revokes(self):
        class BrokenLocal(FakeLocal):
            def list_accounts(self):
                raise OSError("passwd")
        aws = FakeAws([rule("sgr-old", minutes_left=0)])
        rep = bt.run_once(aws, BrokenLocal([]), "sg-b", NOW, self.state)
        self.assertEqual((aws.revoked, rep["lock_errors"][0]["account"]), (["sgr-old"], "*"))

    def test_already_locked_account_not_reported_again(self):
        rep = bt.run_once(FakeAws([]), FakeLocal(["op-aaaabbbb"], already_locked={"op-aaaabbbb"}), "sg-b", NOW, self.state)
        self.assertEqual(rep["locked"], [])

    def test_lookup_failure_uses_fresh_state_then_locks_all_when_stale(self):
        bt.run_once(FakeAws([rule("sgr-ok", minutes_left=3)]), FakeLocal([]), "sg-b", NOW, self.state)
        broken = FakeAws([], fail_list=RuntimeError("RequestLimitExceeded"))
        local = FakeLocal(["op-0123abcd", "op-eeeeffff"])
        rep = bt.run_once(broken, local, "sg-b", NOW + dt.timedelta(minutes=1), self.state)
        self.assertEqual((rep["using"], local.locked), ("stored", ["op-eeeeffff"]))
        local = FakeLocal(["op-0123abcd"])
        bt.run_once(broken, local, "sg-b", NOW + dt.timedelta(minutes=4), self.state)  # 저장된 만료(3분)가 지남
        self.assertEqual(local.locked, ["op-0123abcd"])
        bt.run_once(FakeAws([rule("sgr-ok")]), FakeLocal([]), "sg-b", NOW, self.state)
        local = FakeLocal(["op-0123abcd"])
        rep = bt.run_once(broken, local, "sg-b", NOW + dt.timedelta(minutes=6), self.state)  # 상태가 5분 넘게 오래됨
        self.assertTrue(rep["using"].startswith("none"))
        self.assertEqual(local.locked, ["op-0123abcd"])

    def test_lookup_failure_without_state_locks_all(self):
        local = FakeLocal(["op-0123abcd", "op-aaaabbbb"])
        rep = bt.run_once(FakeAws([], fail_list=RuntimeError("x")), local, "sg-b", NOW, self.state)
        self.assertEqual(local.locked, ["op-0123abcd", "op-aaaabbbb"])
        self.assertIn("lookup_error", rep)

    def test_unexpected_error_in_decision_locks_all(self):
        local = FakeLocal(["op-0123abcd"])
        rep = bt.run_once(FakeAws([rule("sgr-ok"), "이상한 값"]), local, "sg-b", NOW, self.state)
        self.assertIn("lookup_error", rep)
        self.assertEqual(local.locked, ["op-0123abcd"])

    def test_core_allowlist(self):
        mon = rule("sgr-mon", Tags=[{"Key": "ops:managed", "Value": "core"}], CidrIpv4=None, FromPort=9100, ToPort=9100,
                   ReferencedGroupInfo={"GroupId": "sg-mon"})
        aws = FakeAws([mon])
        bt.run_once(aws, FakeLocal([]), "sg-b", NOW, self.state, ["sg-mon"])
        self.assertEqual(aws.revoked, [])
        bt.run_once(aws, FakeLocal([]), "sg-b", NOW, self.state)
        self.assertEqual(aws.revoked, ["sgr-mon"])

    def test_creates_account_only_for_live_grant_with_matching_key(self):
        aws = FakeAws([rule("sgr-ok"), rule("sgr-2", rid="op-aaaabbbb"), rule("sgr-old", rid="op-eeeeffff", minutes_left=0)])
        aws.keys = {"op-0123abcd": key_rec("op-0123abcd"), "op-aaaabbbb": key_rec("op-aaaabbbb"),
                    "op-eeeeffff": key_rec("op-eeeeffff")}
        local = FakeLocal(["op-aaaabbbb"], already_locked={"op-aaaabbbb"})
        rep = bt.run_once(aws, local, "sg-b", NOW, self.state)
        self.assertEqual(local.created, [("op-0123abcd", KEY, EXP50)])  # 만료 규칙(op-eeeeffff)·이미 있는 계정은 안 만듦
        self.assertEqual((rep["created"], rep["create_errors"], aws.key_calls), (["op-0123abcd"], [], ["op-0123abcd"]))
        self.assertEqual(local.locked, [])  # 이미 있는 계정은 다시 열지도 잠그지도 않는다(살아 있는 규칙)

    def test_key_record_must_match_rule(self):
        cases = {"만료 다름": key_rec("op-0123abcd", expires="2026-12-18T09:00:00Z"),
                 "번호 다름": key_rec("op-aaaabbbb"), "키 아님": key_rec("op-0123abcd", key="ssh-rsa AAAA"),
                 "옵션 붙은 키": key_rec("op-0123abcd", key='command="sh" ' + KEY), "JSON 아님": "{", "없음": None}
        for name, body in cases.items():
            aws = FakeAws([rule("sgr-ok")])
            if body is not None:
                aws.keys["op-0123abcd"] = body
            local = FakeLocal([])
            rep = bt.run_once(aws, local, "sg-b", NOW, self.state)
            self.assertEqual(local.created, [], name)
            self.assertEqual([e["account"] for e in rep["create_errors"]], ["op-0123abcd"], name)
            self.assertNotIn(KEY.split()[1], json.dumps(rep, ensure_ascii=False), name)

    def test_no_account_created_without_fresh_lookup_or_account_list(self):
        aws = FakeAws([rule("sgr-ok")])
        aws.keys["op-0123abcd"] = key_rec("op-0123abcd")
        bt.run_once(aws, FakeLocal(["op-0123abcd"]), "sg-b", NOW, self.state)  # 상태 저장
        aws.fail_list = RuntimeError("Throttling")
        local = FakeLocal([])
        rep = bt.run_once(aws, local, "sg-b", NOW + dt.timedelta(minutes=1), self.state)
        self.assertEqual((rep["using"], local.created), ("stored", []))  # 저장된 상태로는 잠그기만 하고 만들지 않는다
        aws.fail_list = None
        local = FakeLocal([])
        local.fail_list = OSError("passwd")
        rep = bt.run_once(aws, local, "sg-b", NOW, self.state)
        self.assertEqual(local.created, [])
        self.assertNotIn("created", rep)

    def test_creates_are_capped_and_budgeted(self):
        rids = ["op-0000000%d" % i for i in range(5)]
        aws = FakeAws([rule("sgr-%d" % i, rid=r) for i, r in enumerate(rids)])
        aws.keys = {r: key_rec(r) for r in rids}
        local = FakeLocal([])
        rep = bt.run_once(aws, local, "sg-b", NOW, self.state)
        self.assertEqual(([c[0] for c in local.created], rep["create_deferred"]), (rids[:3], rids[3:]))
        ticks = iter([0.0, 1.0, 21.0])
        local = FakeLocal([])
        rep = bt.run_once(aws, local, "sg-b", NOW, self.state, clock=lambda: next(ticks), create_limit=20.0)
        self.assertEqual(([c[0] for c in local.created], rep["create_deferred"]), (rids[:1], rids[1:]))

    def test_no_account_for_grant_about_to_expire(self):
        aws = FakeAws([rule("sgr-a", rid="op-aaaabbbb", minutes_left=1), rule("sgr-b", rid="op-ccccdddd", minutes_left=3)])
        aws.keys = {"op-aaaabbbb": key_rec("op-aaaabbbb", "2026-12-18T06:01:00Z"),
                    "op-ccccdddd": key_rec("op-ccccdddd", "2026-12-18T06:03:00Z")}
        local = FakeLocal([])
        bt.run_once(aws, local, "sg-b", NOW, self.state)
        self.assertEqual([c[0] for c in local.created], ["op-ccccdddd"])

    def test_load_config(self):
        path = os.path.join(self.tmp.name, "config.json")
        base = {"region": "ap-northeast-2", "group_id": "sg-b", "db_replica_host": REPLICA}
        for body, ok in [(json.dumps(dict(base, core_sources=["sg-mon"])), True),
                         (json.dumps(base), True),
                         (json.dumps(dict(base, group_id="x")), False),
                         (json.dumps(dict(base, core_sources="sg-mon")), False),
                         # 6-2e-2: 복제본 주소가 없거나 RDS 이름이 아니면 깨진 설정(permitopen= 없는 키 줄을 만들지 않음 → 모두 잠금)
                         (json.dumps({"region": "ap-northeast-2", "group_id": "sg-b"}), False),
                         (json.dumps(dict(base, db_replica_host="169.254.169.254")), False),
                         (json.dumps(dict(base, db_replica_host="evil.example.com")), False),
                         (json.dumps(dict(base, db_replica_host=REPLICA + '",command="sh')), False),
                         ("{", False)]:
            with open(path, "w") as f:
                f.write(body)
            aws, gid, core, host = bt.load(path)
            self.assertEqual(isinstance(aws, bt.AwsCli), ok, body)
            self.assertEqual(host, REPLICA if ok else "", body)
            if not ok:
                local = FakeLocal(["op-0123abcd"])
                rep = bt.run_once(aws, local, gid, NOW + dt.timedelta(hours=1), self.state, core)
                self.assertEqual(local.locked, ["op-0123abcd"], body)
                self.assertIn("설정 파일 오류", rep["lookup_error"])
        aws, gid, core, host = bt.load(os.path.join(self.tmp.name, "없음.json"))
        self.assertIsInstance(aws, bt._BrokenConfig)

    def test_corrupt_or_future_state_is_ignored(self):
        os.makedirs(os.path.dirname(self.state))
        for body in ["{", json.dumps({"at": "2026-12-18T07:00:00Z", "live": {"op-0123abcd": "2026-12-18T08:00:00Z"}}),
                     json.dumps({"at": "2026-12-18T06:00:00Z", "live": ["op-0123abcd"]})]:
            with open(self.state, "w") as f:
                f.write(body)
            local = FakeLocal(["op-0123abcd"])
            bt.run_once(FakeAws([], fail_list=RuntimeError("x")), local, "sg-b", NOW, self.state)
            self.assertEqual(local.locked, ["op-0123abcd"], body)


def done(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class CliAdapterTest(unittest.TestCase):
    def test_aws_cli_list_and_revoke(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            if "describe-security-group-rules" in cmd:
                return done(out=json.dumps({"SecurityGroupRules": [rule("sgr-1"), rule("sgr-x", GroupId="sg-other")]}))
            if cmd[-1] == "sgr-gone":
                return done(254, err="An error occurred (InvalidSecurityGroupRuleId.NotFound) when calling ...")
            if cmd[-1] == "sgr-bad":
                return done(254, err="An error occurred (UnauthorizedOperation) peer 8.8.8.8/32")
            return done()
        aws = bt.AwsCli("ap-northeast-2", run)
        self.assertEqual([r["SecurityGroupRuleId"] for r in aws.list_rules("sg-b")], ["sgr-1"])
        self.assertEqual(calls[0][:11], ["aws", "--no-cli-pager", "--cli-connect-timeout", "5", "--cli-read-timeout", "10",
                                         "--region", "ap-northeast-2", "--output", "json", "ec2"])
        self.assertIn("Name=group-id,Values=sg-b", calls[0])
        aws.revoke("sg-b", "sgr-1")
        self.assertEqual(calls[-1][-4:], ["--group-id", "sg-b", "--security-group-rule-ids", "sgr-1"])
        aws.revoke("sg-b", "sgr-gone")
        with self.assertRaises(RuntimeError) as cm:
            aws.revoke("sg-b", "sgr-bad")
        self.assertNotIn("8.8.8.8", str(cm.exception))

    def test_aws_cli_bad_output_raises(self):
        with self.assertRaises(RuntimeError):
            bt.AwsCli("r", lambda cmd: done(out=json.dumps({"x": 1}))).list_rules("sg-b")
        with self.assertRaises(RuntimeError):
            bt.AwsCli("r", lambda cmd: done(1, err="boom")).list_rules("sg-b")

    def test_local_accounts_lock_kills_sessions(self):
        with tempfile.TemporaryDirectory() as d:
            pw, sh = os.path.join(d, "passwd"), os.path.join(d, "shadow")
            with open(pw, "w") as f:
                f.write("root:x:0:0::/root:/bin/bash\nop-0123abcd:x:1001:1001::/home/op-0123abcd:/sbin/nologin\n"
                        "op-aaaabbbb:x:1002:1002::/home/x:/sbin/nologin\nop-ccccdddd:x:1004:1004::/:/sbin/nologin\n"
                        "op-bad:x:1003:1003::/:/bin/sh\n")
            with open(sh, "w") as f:
                # op-0123abcd: useradd 기본 '!!'(비밀번호만 없음, 만료일 없음) → 잠긴 것이 아님
                # op-aaaabbbb: 잠금 + 만료일 1 → 이미 잠김, op-ccccdddd: '!'지만 만료일 없음 → 잠긴 것이 아님
                f.write("root:*:1::::::\nop-0123abcd:!!:20000:0:99999:7:::\nop-aaaabbbb:!!:20000:0:99999:7::1:\n"
                        "op-ccccdddd:!:20000::::::\n")
            calls = []
            busy = {"op-aaaabbbb"}

            def run(cmd):
                calls.append(cmd)
                if cmd[0] == "pkill":
                    return done(0 if cmd[-1] in busy else 1)
                return done()
            local = bt.LocalAccounts(run, pw, sh, d)
            self.assertEqual(local.list_accounts(), ["op-0123abcd", "op-aaaabbbb", "op-ccccdddd"])
            self.assertTrue(local.lock("op-0123abcd"))  # '!!' 기본 계정도 만료일을 건다
            self.assertEqual(calls, [["usermod", "--lock", "--expiredate", "1", "op-0123abcd"], ["pkill", "-KILL", "-u", "op-0123abcd"]])
            calls.clear()
            self.assertTrue(local.lock("op-ccccdddd"))
            self.assertEqual(calls[0][0], "usermod")
            calls.clear()
            self.assertTrue(local.lock("op-aaaabbbb"))  # 이미 잠겼지만 세션이 남음 → 끊음
            self.assertEqual(calls, [["pkill", "-KILL", "-u", "op-aaaabbbb"]])
            busy.clear()
            calls.clear()
            self.assertFalse(local.lock("op-aaaabbbb"))  # 이미 잠김·프로세스 없음
            self.assertEqual(calls, [["pkill", "-KILL", "-u", "op-aaaabbbb"]])
            with self.assertRaises(ValueError):
                local.lock("root")

    def test_pkill_error_raises_after_lock(self):
        with tempfile.TemporaryDirectory() as d:
            sh = os.path.join(d, "shadow")
            with open(sh, "w") as f:
                f.write("op-0123abcd:!!:1::::::\n")
            calls = []

            def run(cmd):
                calls.append(cmd)
                return done(3, err="fatal") if cmd[0] == "pkill" else done()
            with self.assertRaises(RuntimeError):
                bt.LocalAccounts(run, shadow=sh, keys_dir=d).lock("op-0123abcd")
            self.assertEqual(calls[0][0], "usermod")  # 잠금이 먼저

    def test_usermod_failure_still_kills_sessions(self):
        with tempfile.TemporaryDirectory() as d:
            sh = os.path.join(d, "shadow")
            with open(sh, "w") as f:
                f.write("op-0123abcd:!!:1::::::\n")
            for mode in ["rc", "raise", "no-shadow"]:
                calls = []

                def run(cmd):
                    calls.append(cmd[0])
                    if cmd[0] == "pkill":
                        return done(0)
                    if mode == "raise":
                        raise subprocess.TimeoutExpired(cmd, 40)
                    return done(0 if mode == "no-shadow" else 6, err="cannot lock /etc/passwd")
                local = bt.LocalAccounts(run, shadow=sh if mode != "no-shadow" else os.path.join(d, "없음"), keys_dir=d)
                if mode == "no-shadow":
                    self.assertTrue(local.lock("op-0123abcd"))  # shadow를 못 읽으면 잠그는 쪽으로
                else:
                    with self.assertRaises(RuntimeError):
                        local.lock("op-0123abcd")
                self.assertEqual(calls, ["usermod", "pkill"], mode)

    def test_create_writes_key_then_adds_account(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            rc = {"useradd": 0}

            def run(cmd):
                calls.append(cmd)
                prog = cmd[2] if cmd[0] == "timeout" else cmd[0]
                return done(rc.get(prog, 0), err="useradd: user exists")
            local = bt.LocalAccounts(run, shadow=os.path.join(d, "shadow"), keys_dir=d, db_host=REPLICA)
            local.create("op-0123abcd", KEY, "2026-12-18T23:30:00Z")
            path = os.path.join(d, "op-0123abcd")
            with open(path) as f:
                # 6-2e-2: 터널은 읽기 복제본 5432만(permitopen=), 세션은 토큰 스크립트만(command=, sshd ForceCommand와 같은 값)
                self.assertEqual(f.read(), 'restrict,port-forwarding,permitopen="' + REPLICA + ':5432",command="ops-access-token",'
                                 'expiry-time="20261218233000" ' + KEY + "\n")
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o644")
            # 로그인 셸은 토큰 스크립트: sshd는 강제 명령을 로그인 셸로 실행한다(nologin이면 막힘)
            self.assertEqual(calls, [["timeout", "10", "useradd", "--no-create-home", "--no-user-group", "--gid", "ops-access", "--shell",
                                      "/opt/ops-access/db_token.py", "--expiredate", "2026-12-19", "--comment", "ops access", "op-0123abcd"]])
            rc["useradd"] = 9
            with self.assertRaises(RuntimeError):
                local.create("op-aaaabbbb", KEY, EXP50)
            self.assertFalse(os.path.exists(os.path.join(d, "op-aaaabbbb")))  # 계정이 없으면 키 파일도 남기지 않는다
            for bad in [("root", KEY, EXP50), ("op-0123abcd", KEY + " c", EXP50), ("op-0123abcd", KEY, "내일")]:
                with self.assertRaises(ValueError):
                    local.create(*bad)
            # 복제본 주소가 없거나 RDS 이름이 아니면 키 파일도 계정도 만들지 않는다
            calls.clear()
            for host in ["", "169.254.169.254", REPLICA + ':5432",permitopen="x']:
                with self.assertRaises(ValueError):
                    bt.LocalAccounts(run, shadow=os.path.join(d, "shadow"), keys_dir=d, db_host=host).create("op-ccccdddd", KEY, EXP50)
            self.assertFalse(os.path.exists(os.path.join(d, "op-ccccdddd")))
            self.assertEqual(calls, [])

    def test_lock_removes_key_file(self):
        with tempfile.TemporaryDirectory() as d:
            sh = os.path.join(d, "shadow")
            with open(sh, "w") as f:
                f.write("op-0123abcd:!:1:0:99999:7::1:\n")  # 이미 잠김
            with open(os.path.join(d, "op-0123abcd"), "w") as f:
                f.write("restrict,port-forwarding " + KEY + "\n")
            local = bt.LocalAccounts(lambda cmd: done(1), shadow=sh, keys_dir=d)
            self.assertTrue(local.lock("op-0123abcd"))  # 키 파일을 지웠으므로 바뀜
            self.assertFalse(os.path.exists(os.path.join(d, "op-0123abcd")))
            self.assertFalse(local.lock("op-0123abcd"))

    def test_aws_cli_put_hostkey(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            return done(out="{}")
        bt.AwsCli("ap-northeast-2", run).put_hostkey('{"hostkey":"k","instance_id":"i-0123456789abcdef0"}')
        self.assertEqual(calls[0][10:], ["ssm", "put-parameter", "--name", "/ops/access/hostkey", "--type", "String", "--overwrite",
                                         "--value", '{"hostkey":"k","instance_id":"i-0123456789abcdef0"}'])

    def test_hostkey_record_drops_comment_and_checks_shapes(self):
        iid = "i-0123456789abcdef0"
        # ssh-keygen 주석(root@ip-10-…: 사설 IP가 든 호스트 이름)은 SSM에 가지 않는다
        value = bt.hostkey_record(KEY + " root@ip-10-0-1-23.ap-northeast-2.compute.internal\n", iid + "\n")
        self.assertEqual(value, '{"hostkey":"' + KEY + '","instance_id":"' + iid + '"}')
        rsa = "ssh-rsa " + base64.b64encode(b"\x00\x00\x00\x07ssh-rsa" + bytes(40)).decode()
        for pub, i in [(rsa, iid), ("", iid), (None, iid), (KEY, "i-xyz"), (KEY, ""), (KEY, iid + "\nx"), (KEY, None)]:
            with self.assertRaises(ValueError):
                bt.hostkey_record(pub, i)

    def test_publish_hostkey_reads_files_and_writes_one_parameter(self):
        class Aws:
            values = []

            def put_hostkey(self, value):
                self.values.append(value)
        with tempfile.TemporaryDirectory() as d:
            pub, iid = os.path.join(d, "key.pub"), os.path.join(d, "instance-id")
            with open(pub, "w") as f:
                f.write(KEY + " root@host\n")
            with open(iid, "w") as f:
                f.write("i-0123456789abcdef0\n")
            aws = Aws()
            out = bt.publish_hostkey(aws, pub, iid)
            self.assertEqual([json.loads(v) for v in aws.values], [{"hostkey": KEY, "instance_id": "i-0123456789abcdef0"}])
            self.assertEqual(out, {"published": "/ops/access/hostkey", "instance_id": "i-0123456789abcdef0", "fp": ar.key_fp(KEY)})
            with self.assertRaises(OSError):
                bt.publish_hostkey(aws, os.path.join(d, "없음"), iid)
        self.assertEqual(bt.HOSTKEY_PUB, "/etc/ssh/ssh_host_ed25519_key.pub")

    def test_aws_cli_get_key(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            return done(out=json.dumps({"Parameter": {"Name": "/ops/access/key/op-0123abcd", "Value": "{}"}}))
        self.assertEqual(bt.AwsCli("r", run).get_key("op-0123abcd"), "{}")
        self.assertEqual(calls[0][2:6], ["--cli-connect-timeout", "3", "--cli-read-timeout", "5"])
        self.assertEqual(calls[0][10:], ["ssm", "get-parameter", "--name", "/ops/access/key/op-0123abcd"])
        with self.assertRaises(ValueError):
            bt.AwsCli("r", run).get_key("../ip/jh-home")
        with self.assertRaises(RuntimeError):
            bt.AwsCli("r", lambda cmd: done(out=json.dumps({"Parameter": {}}))).get_key("op-0123abcd")


if __name__ == "__main__":
    unittest.main()
