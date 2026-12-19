"""접근 부여 함수 시험(가짜 AWS, 네트워크 없음, ops-agent 6단계-2a)."""
import base64
import datetime as dt
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import access_rules as ar  # noqa: E402
import grant as g  # noqa: E402

NOW = dt.datetime(2026, 12, 18, 6, 0, 0, 500000, tzinfo=dt.timezone.utc)
IP, SALT, RID, ALIAS = "8.8.8.8/32", "c0ffee" * 6, "op-0123abcd", "jh-home"
NOT_AFTER = "2026-12-18T06:30:00Z"
KEY = "ssh-ed25519 " + base64.b64encode(ar.KEY_BLOB_HEAD + bytes(range(32))).decode()
KEY2 = "ssh-ed25519 " + base64.b64encode(ar.KEY_BLOB_HEAD + bytes(range(1, 33))).decode()
CFG = {"group_id": "sg-bastion", "schedule_group": "ops-access", "schedule_role_arn": "arn:role/sched", "dlq_arn": "arn:sqs/dlq",
       "db_create_arn": "arn:fn/db-create", "db_revoke_arn": "arn:fn/db-revoke", "db_dlq_arn": "arn:sqs/db-dlq"}
DB_USER = "op_0123abcd"


SLEPT, LOGS = [], []
g.LOG = LOGS.append


def grant_(*a):
    return g.grant(*a, sleep=SLEPT.append)


def code(minutes=60, version=3, salt=SALT, cidr=IP, not_after=NOT_AFTER, alias=ALIAS, rid=RID, key=KEY):
    return ar.confirm_code(rid, alias, minutes, not_after, ar.ip_hash(salt, cidr), version, ar.key_fp(key))


def reg(**kw):
    v = {"cidr": IP, "salt": SALT, "key": KEY + " jh@laptop"}
    v.update(kw)
    return json.dumps({k: x for k, x in v.items() if x is not None})


def event(**kw):
    ev = {"rid": RID, "alias": ALIAS, "minutes": 60, "not_after": NOT_AFTER, "ip_version": 3, "code": code(), "run_id": "987654"}
    ev.update(kw)
    return ev


class FakeAws:
    def __init__(self, value=None, version=3):
        self.value = reg() if value is None else value
        self.version = version
        self.calls, self.used, self.rules, self.schedules, self.keys = [], set(), {}, {}, {}
        self.fail = {}
        self.tamper = None
        self.describe_none = 0
        self.db_schedules, self.db_roles, self.db_revokes = {}, set(), []
        self.db_result = None  # None이면 정상 생성 결과

    def _maybe_fail(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise self.fail[name]

    def get_ip(self, alias):
        self._maybe_fail("get_ip")
        if self.value == "missing":
            raise LookupError(alias)
        return self.value, self.version

    def claim(self, rid, body):
        self._maybe_fail("claim")
        if rid in self.used:
            return False
        self.used.add(rid)
        self.claim_body = body
        return True

    def put_key(self, rid, body):
        self._maybe_fail("put_key")
        if rid in self.keys:
            return False
        self.keys[rid] = json.loads(body)
        return True

    def authorize(self, gid, cidr, desc, tags):
        self._maybe_fail("authorize")
        rid = f"sgr-{len(self.rules) + 1}"
        self.rules[rid] = {"SecurityGroupRuleId": rid, "GroupId": gid, "IsEgress": False, "IpProtocol": "tcp",
                           "FromPort": 22, "ToPort": 22, "CidrIpv4": cidr, "Description": desc,
                           "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}
        return rid

    def create_schedule(self, group, name, at, gid, rule_id, role, dlq):
        self._maybe_fail("create_schedule")
        self.schedules[name] = {"group": group, "at": at, "gid": gid, "rule_id": rule_id, "role": role, "dlq": dlq}

    def create_db_schedule(self, group, name, at, fn, role, dlq, rid):
        self._maybe_fail("create_db_schedule")
        self.db_schedules[name] = {"group": group, "at": at, "fn": fn, "role": role, "dlq": dlq, "rid": rid}

    def create_db(self, fn, rid, expires):
        self._maybe_fail("create_db")
        self.db_call = (fn, rid, expires)
        if self.db_result is not None:
            return self.db_result
        self.db_roles.add("op_" + rid[3:])
        return {"outcome": "created", "rid": rid, "db_user": "op_" + rid[3:], "valid_until": expires, "replica_ready": True}

    def revoke_db(self, fn, rid):
        self._maybe_fail("revoke_db")
        self.db_revokes.append((fn, rid))
        self.db_roles.discard("op_" + rid[3:])

    def delete_schedule(self, group, name):
        self._maybe_fail("delete_schedule")
        self.schedules.pop(name, None)

    def revoke(self, gid, rule_id):
        self._maybe_fail("revoke")
        self.rules.pop(rule_id, None)

    def find_rules(self, gid, rid):
        self._maybe_fail("find_rules")
        return [i for i, r in self.rules.items() if ar.tag_map(r).get("ops:rid") == rid]

    def describe_rule(self, gid, rule_id):
        self._maybe_fail("describe_rule")
        if self.describe_none > 0:
            self.describe_none -= 1
            return None
        r = self.rules.get(rule_id)
        if r and self.tamper:
            r = dict(r, **self.tamper)
        return r


class GrantTest(unittest.TestCase):
    def test_granted_creates_rule_and_schedule_without_ip_in_result(self):
        aws = FakeAws()
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual(res["outcome"], "granted", res)
        self.assertEqual(aws.calls, ["get_ip", "claim", "put_key", "authorize", "create_schedule", "describe_rule",
                                     "create_db_schedule", "create_db"])
        self.assertEqual((res["db_user"], res["db_schedule"], res["replica_ready"]), (DB_USER, "ops-access-db-" + RID, True))
        # DB 회수 예약이 생성보다 먼저, 규칙과 같은 만료로, DB 회수 함수를 부른다
        self.assertEqual(aws.db_schedules, {"ops-access-db-" + RID: {
            "group": "ops-access", "at": "2026-12-18T07:00:00Z", "fn": "arn:fn/db-revoke", "role": "arn:role/sched",
            "dlq": "arn:sqs/db-dlq", "rid": RID}})
        self.assertEqual(aws.db_call, ("arn:fn/db-create", RID, "2026-12-18T07:00:00Z"))
        self.assertEqual(res["expires"], "2026-12-18T07:00:00Z")
        # 공개키는 주석을 버린 정규형으로, 규칙 만료와 같은 만료를 붙여 요청 번호별로 옮겨 쓴다(타이머가 대조)
        self.assertEqual(aws.keys, {RID: {"rid": RID, "key": KEY, "expires": "2026-12-18T07:00:00Z"}})
        self.assertEqual(res["key_fp"], ar.key_fp(KEY))
        self.assertNotIn(KEY.split()[1], json.dumps(res))
        rule = aws.rules[res["rule_id"]]
        tags = ar.tag_map(rule)
        self.assertEqual(tags, {"ops:managed": "access", "ops:rid": RID, "ops:created": "2026-12-18T06:00:00Z",
                                "ops:expires": "2026-12-18T07:00:00Z", "ops:run": "987654"})
        self.assertNotIn("8.8.8.8", rule["Description"])
        self.assertEqual(aws.schedules["ops-access-" + RID],
                         {"group": "ops-access", "at": "2026-12-18T07:00:00Z", "gid": "sg-bastion", "rule_id": res["rule_id"],
                          "role": CFG["schedule_role_arn"], "dlq": CFG["dlq_arn"]})
        self.assertNotIn("8.8.8.8", json.dumps(res) + aws.claim_body)

    def test_refused_inputs_create_nothing(self):
        cases = {
            "rid": event(rid="op-XYZ"), "alias": event(alias="JH Home"), "code 형식": event(code="zz"),
            "run": event(run_id="0"), "9분": event(minutes=9, code=code(minutes=9)),
            "241분": event(minutes=241, code=code(minutes=241)), "bool": event(minutes=True), "문자 분": event(minutes="60"),
            "버전 0": event(ip_version=0), "not_after 형식": event(not_after="2026-12-18 06:30"),
            "not_after 지남": event(not_after="2026-12-18T05:59:59Z", code=code(not_after="2026-12-18T05:59:59Z")),
            "not_after 멂": event(not_after="2026-12-18T07:01:00Z", code=code(not_after="2026-12-18T07:01:00Z")),
            "코드 다름": event(code=code(minutes=61)), "목록 아님": ["rid"],
        }
        for name, ev in cases.items():
            aws = FakeAws()
            res = grant_(ev, aws, NOW, CFG)
            self.assertEqual(res["outcome"], "refused", name)
            self.assertNotIn("authorize", aws.calls, name)
            self.assertNotIn("claim", aws.calls, name)

    def test_ip_reregistered_after_approval_is_refused(self):
        aws = FakeAws(version=4)
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["check"]), ("refused", "ip_version"))
        aws = FakeAws(value=reg(cidr="8.8.4.4/32"))
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["check"]), ("refused", "code"))
        self.assertEqual(aws.rules, {})

    def test_key_changed_after_approval_is_refused(self):
        aws = FakeAws(value=reg(key=KEY2))
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["check"]), ("refused", "code"))
        self.assertEqual((aws.rules, aws.keys), ({}, {}))
        self.assertEqual(grant_(event(code=code(key=KEY2)), FakeAws(value=reg(key=KEY2)), NOW, CFG)["outcome"], "granted")

    def test_bad_registered_values_refused(self):
        for value in ["missing", "not json", json.dumps([IP]), reg(cidr="10.0.0.1/32"), reg(cidr="8.8.8.0/24"),
                      reg(salt=None), reg(salt="short"), reg(key=None), reg(key="ssh-rsa AAAAB3NzaC1yc2E"),
                      reg(key='command="sh" ' + KEY), reg(key=KEY + "\nssh-ed25519 x"), reg(key=KEY[:-4] + "AAAA"), reg(key=5)]:
            aws = FakeAws(value=value)
            res = grant_(event(), aws, NOW, CFG)
            self.assertEqual(res["outcome"], "refused", value)
            self.assertNotIn("authorize", aws.calls)
            self.assertNotIn("10.0.0.1", json.dumps(res))

    def test_ip_lookup_error_is_masked(self):
        aws = FakeAws()
        aws.fail["get_ip"] = RuntimeError("AccessDenied for 8.8.8.8/32")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual(res["outcome"], "refused")
        self.assertNotIn("8.8.8.8", json.dumps(res))

    def test_second_run_same_rid_refused(self):
        aws = FakeAws()
        self.assertEqual(grant_(event(), aws, NOW, CFG)["outcome"], "granted")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["check"]), ("refused", "rid"))
        self.assertEqual(len(aws.rules), 1)

    def test_key_write_failure_creates_no_rule(self):
        aws = FakeAws()
        aws.fail["put_key"] = FakeError("AccessDeniedException")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["step"], res["rule_left"]), ("failed", "key", False))
        self.assertNotIn("authorize", aws.calls)
        aws = FakeAws()
        aws.keys[RID] = {"rid": RID}  # 다른 경로로 미리 쓴 키: 덮어쓰지 않고 규칙도 만들지 않는다
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["step"]), ("failed", "key"))
        self.assertEqual((aws.rules, aws.keys[RID]), ({}, {"rid": RID}))

    def test_claim_error_refuses(self):
        aws = FakeAws()
        aws.fail["claim"] = RuntimeError("Throttling")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["check"]), ("refused", "claim"))
        self.assertNotIn("authorize", aws.calls)

    def test_empty_config_refuses_before_aws(self):
        aws = FakeAws()
        res = grant_(event(), aws, NOW, dict(CFG, schedule_role_arn=""))
        self.assertEqual((res["outcome"], res["check"]), ("refused", "config"))
        self.assertEqual(aws.calls, [])

    def test_authorize_error_masks_ip(self):
        aws = FakeAws()
        aws.fail["authorize"] = RuntimeError('InvalidPermission.Duplicate: the specified rule "peer: 8.8.8.8/32, TCP" already exists')
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["step"], res["rule_left"]), ("failed", "authorize", "unknown"))
        self.assertNotIn("8.8.8.8", json.dumps(res))
        self.assertNotIn("8.8.8.8", LOGS[-1])  # CloudWatch 기록에서도 IP는 가린다

    def test_schedule_failure_revokes_rule(self):
        aws = FakeAws()
        aws.fail["create_schedule"] = RuntimeError("AccessDenied")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["step"], res["rule_left"]), ("failed", "schedule", False))
        self.assertEqual(aws.rules, {})
        self.assertNotIn("delete_schedule", aws.calls)

    def test_schedule_and_revoke_failure_reports_rule_left(self):
        aws = FakeAws()
        aws.fail["create_schedule"] = RuntimeError("AccessDenied")
        aws.fail["revoke"] = RuntimeError("Throttling")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["rule_left"]), ("failed", True))
        self.assertIn(res["rule_id"], aws.rules)

    def test_verify_mismatch_revokes_rule_and_schedule(self):
        for tamper in [{"CidrIpv4": "8.8.4.4/32"}, {"FromPort": 0, "ToPort": 65535}, {"Tags": []},
                       {"IsEgress": True}, {"GroupId": "sg-other"}]:
            aws = FakeAws()
            aws.tamper = tamper
            res = grant_(event(), aws, NOW, CFG)
            self.assertEqual((res["outcome"], res["step"], res["rule_left"]), ("failed", "verify", False), tamper)
            self.assertEqual(aws.rules, {})
            self.assertIn("ops-access-" + RID, aws.schedules)  # 예약은 뒷받침으로 남긴다
            self.assertNotIn("delete_schedule", aws.calls)
            self.assertNotIn("8.8.4.4", json.dumps(res))

    def test_verify_missing_or_error_revokes_and_keeps_schedule(self):
        for kind in ["error", "none"]:
            aws = FakeAws()
            if kind == "error":
                aws.fail["describe_rule"] = RuntimeError("RequestLimitExceeded")
            else:
                aws.describe_none = 99
            del SLEPT[:]
            res = grant_(event(), aws, NOW, CFG)
            self.assertEqual((res["outcome"], res["step"], res["rule_left"]), ("failed", "verify", "unknown"), kind)
            self.assertEqual(aws.rules, {})
            self.assertIn("ops-access-" + RID, aws.schedules)
            self.assertEqual(SLEPT, [1, 2, 4])
            self.assertEqual(aws.calls.count("describe_rule"), 4)

    def test_describe_lag_then_found_is_granted(self):
        aws = FakeAws()
        aws.describe_none = 2
        del SLEPT[:]
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual(res["outcome"], "granted")
        self.assertEqual(SLEPT, [1, 2])

    def test_revoke_failure_after_verify_mismatch_keeps_schedule(self):
        aws = FakeAws()
        aws.tamper = {"FromPort": 0}
        aws.fail["revoke"] = FakeError("RequestLimitExceeded")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["rule_left"]), ("failed", True))
        self.assertIn("ops-access-" + RID, aws.schedules)

    def test_authorize_exception_cleans_rules_with_same_rid(self):
        class DupAws(FakeAws):  # 응답을 잃고 재시도해 Duplicate가 난 경우: 규칙은 이미 있다
            def authorize(self, gid, cidr, desc, tags):
                FakeAws.authorize(self, gid, cidr, desc, tags)
                raise FakeError("InvalidPermission.Duplicate")
        aws = DupAws()
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["step"], res["rule_left"]), ("failed", "authorize", False))
        self.assertEqual(aws.rules, {})
        self.assertIn("InvalidPermission.Duplicate", res["reason"])
        aws = FakeAws()
        aws.fail["authorize"] = FakeError("RequestLimitExceeded")
        self.assertEqual(grant_(event(), aws, NOW, CFG)["rule_left"], "unknown")  # 못 찾음(조회 지연일 수 있음)
        aws = DupAws()
        aws.fail["find_rules"] = FakeError("RequestLimitExceeded")
        self.assertEqual(grant_(event(), aws, NOW, CFG)["rule_left"], "unknown")
        aws = DupAws()
        aws.fail["revoke"] = FakeError("RequestLimitExceeded")
        self.assertEqual(grant_(event(), aws, NOW, CFG)["rule_left"], True)

    def test_low_time_left_refuses_before_creating(self):
        aws = FakeAws()
        res = g.grant(event(), aws, NOW, CFG, sleep=SLEPT.append, time_left=lambda: 30.0)
        self.assertEqual((res["outcome"], res["check"]), ("refused", "time"))
        self.assertNotIn("claim", aws.calls)
        left = iter([90.0, 20.0])
        aws = FakeAws()
        res = g.grant(event(), aws, NOW, CFG, sleep=SLEPT.append, time_left=lambda: next(left))
        self.assertEqual((res["outcome"], res["check"]), ("refused", "time"))
        self.assertIn("claim", aws.calls)
        self.assertNotIn("authorize", aws.calls)
        aws = FakeAws()
        res = g.grant(event(), aws, NOW, CFG, sleep=SLEPT.append, time_left=lambda: 170.0)
        self.assertEqual(res["outcome"], "granted")

    def test_sweep_waits_for_lagging_rule(self):
        class LagDupAws(FakeAws):
            lag = 2

            def authorize(self, gid, cidr, desc, tags):
                FakeAws.authorize(self, gid, cidr, desc, tags)
                raise FakeError("InvalidPermission.Duplicate")

            def find_rules(self, gid, rid):
                if self.lag:
                    self.lag -= 1
                    return []
                return FakeAws.find_rules(self, gid, rid)
        aws = LagDupAws()
        del SLEPT[:]
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["rule_left"]), ("failed", False))
        self.assertEqual((aws.rules, SLEPT), ({}, [1, 2]))

    def test_results_carry_only_error_codes(self):
        secret = "User: arn:aws:sts::123456789012:assumed-role/fn/x is not authorized; peer 8.8.8.8/32"
        for step in ["get_ip", "claim", "put_key", "authorize", "create_schedule", "create_db_schedule", "create_db"]:
            aws = FakeAws()
            aws.fail[step] = FakeError("UnauthorizedOperation", secret)
            res = grant_(event(), aws, NOW, CFG)
            text = json.dumps(res, ensure_ascii=False)
            self.assertIn("UnauthorizedOperation", text, step)
            for leak in ["123456789012", "8.8.8.8", "assumed-role"]:
                self.assertNotIn(leak, text, step)

    def test_unexpected_shape_is_refused(self):
        class OddAws(FakeAws):
            def get_ip(self, alias):
                return "only-one"
        res = grant_(event(), OddAws(), NOW, CFG)
        self.assertEqual((res["outcome"], res["check"]), ("refused", "unexpected"))


class GrantDbTest(unittest.TestCase):
    """6-2e: DB 계정 단계. 회수 예약 먼저, 생성이 확인되지 않으면 회수 요청 + 규칙 삭제(예약은 남김)."""

    def assert_undone(self, aws, res, step):
        self.assertEqual((res["outcome"], res["step"], res["rule_left"]), ("failed", step, False), res)
        self.assertEqual(aws.rules, {})
        self.assertIn("ops-access-" + RID, aws.schedules)  # 규칙 회수 예약은 뒷받침으로 남긴다

    def test_db_schedule_failure_creates_no_db_role(self):
        aws = FakeAws()
        aws.fail["create_db_schedule"] = FakeError("ServiceQuotaExceededException")
        res = grant_(event(), aws, NOW, CFG)
        self.assert_undone(aws, res, "db_schedule")
        self.assertNotIn("create_db", aws.calls)
        self.assertNotIn("revoke_db", aws.calls)
        self.assertNotIn("db_user", res)
        self.assertNotIn("db_schedule", res)

    def test_create_call_error_requests_revoke_and_removes_rule(self):
        aws = FakeAws()
        aws.fail["create_db"] = FakeError("ReadTimeoutError", "10.0.1.5")
        res = grant_(event(), aws, NOW, CFG)
        self.assert_undone(aws, res, "db")
        self.assertEqual((res["db_revoke"], aws.db_revokes), ("requested", [("arn:fn/db-revoke", RID)]))
        self.assertIn("ops-access-db-" + RID, aws.db_schedules)  # DB 회수 예약도 남긴다
        self.assertNotIn("10.0.1.5", json.dumps(res))

    def test_create_not_created_or_mismatched_is_undone(self):
        for result in ({"outcome": "failed", "step": "verify", "reason": "x"}, {"outcome": "refused", "reason": "x"},
                       {"outcome": "created", "db_user": "op_ffffffff", "valid_until": "2026-12-18T07:00:00Z"},
                       {"outcome": "created", "db_user": DB_USER, "valid_until": "2026-12-18T08:00:00Z"},
                       "created", ["created"]):
            aws = FakeAws()
            aws.db_result = result
            res = grant_(event(), aws, NOW, CFG)
            self.assert_undone(aws, res, "db")
            self.assertEqual(res["db_revoke"], "requested", result)

    def test_revoke_request_failure_is_reported(self):
        aws = FakeAws()
        aws.db_result = {"outcome": "failed", "step": "create"}
        aws.fail["revoke_db"] = FakeError("TooManyRequestsException")
        res = grant_(event(), aws, NOW, CFG)
        self.assert_undone(aws, res, "db")
        self.assertEqual(res["db_revoke"], "failed")
        self.assertIn("TooManyRequestsException", res["reason"])

    def test_db_and_rule_undo_both_failing(self):
        aws = FakeAws()
        aws.fail["create_db"] = FakeError("ServiceException")
        aws.fail["revoke"] = FakeError("RequestLimitExceeded")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual((res["outcome"], res["rule_left"], res["db_revoke"]), ("failed", True, "requested"))

    def test_low_time_before_db_undoes_rule_without_touching_db(self):
        left = iter([170.0, 170.0, 109.0])
        aws = FakeAws()
        res = g.grant(event(), aws, NOW, CFG, sleep=SLEPT.append, time_left=lambda: next(left))
        self.assertEqual((res["outcome"], res["step"]), ("failed", "db_time"))
        self.assertEqual(aws.rules, {})
        self.assertNotIn("create_db_schedule", aws.calls)
        self.assertNotIn("db_user", res)  # DB 계정이 있었던 것처럼 보이지 않게(검토 11)
        self.assertNotIn("db_schedule", res)

    def test_low_time_after_db_schedule_stops_before_create(self):
        left = iter([170.0, 170.0, 120.0, 89.0])
        aws = FakeAws()
        res = g.grant(event(), aws, NOW, CFG, sleep=SLEPT.append, time_left=lambda: next(left))
        self.assertEqual((res["outcome"], res["step"]), ("failed", "db_time"))
        self.assertEqual(aws.rules, {})
        self.assertNotIn("create_db", aws.calls)
        self.assertEqual(res["db_schedule"], "ops-access-db-" + RID)  # 예약은 만들어졌고 남긴다
        self.assertNotIn("db_user", res)

    def test_undo_closes_rule_before_requesting_db_revoke(self):
        aws = FakeAws()
        aws.fail["create_db"] = FakeError("ReadTimeoutError")
        res = grant_(event(), aws, NOW, CFG)
        self.assertEqual(aws.calls[-2:], ["revoke", "revoke_db"])
        self.assertEqual(res["db_user"], DB_USER)  # 생성을 시도했으면 이름을 싣는다(되돌리기 대상)

    def test_missing_db_config_refuses_before_aws(self):
        for key in ("db_create_arn", "db_revoke_arn", "db_dlq_arn"):
            aws = FakeAws()
            res = grant_(event(), aws, NOW, dict(CFG, **{key: ""}))
            self.assertEqual((res["outcome"], res["check"]), ("refused", "config"), key)
            self.assertEqual(aws.calls, [])


class FakeError(Exception):
    def __init__(self, code, message=""):
        super().__init__(f"An error occurred ({code}): {message}")
        self.response = {"Error": {"Code": code, "Message": message}}


class FakeClient:
    def __init__(self, responses=None, errors=None):
        self.calls, self.responses, self.errors = [], responses or {}, errors or {}

    def __getattr__(self, name):
        def call(**kw):
            self.calls.append((name, kw))
            if name in self.errors:
                raise self.errors[name]
            return self.responses.get(name, {})
        return call


class Boto3AwsTest(unittest.TestCase):
    def test_call_shapes(self):
        ec2 = FakeClient({"authorize_security_group_ingress": {"SecurityGroupRules": [{"SecurityGroupRuleId": "sgr-9"}]},
                          "describe_security_group_rules": {"SecurityGroupRules": [{"SecurityGroupRuleId": "sgr-9", "GroupId": "sg-b"}]}})
        ssm = FakeClient({"get_parameter": {"Parameter": {"Value": "{}", "Version": 7, "Type": "SecureString"}}})
        sch = FakeClient()
        aws = g.Boto3Aws(ec2, ssm, sch)
        self.assertEqual(aws.get_ip(ALIAS), ("{}", 7))
        self.assertEqual(ssm.calls[0], ("get_parameter", {"Name": "/ops/access/ip/jh-home", "WithDecryption": True}))
        self.assertTrue(aws.claim(RID, "{}"))
        self.assertEqual(ssm.calls[1][1], {"Name": "/ops/access/used/op-0123abcd", "Value": "{}", "Type": "String", "Overwrite": False})
        self.assertTrue(aws.put_key(RID, "{}"))
        self.assertEqual(ssm.calls[2][1], {"Name": "/ops/access/key/op-0123abcd", "Value": "{}", "Type": "String", "Overwrite": False})
        self.assertEqual(aws.authorize("sg-b", IP, "ops access x", {"ops:rid": RID}), "sgr-9")
        perm = ec2.calls[0][1]
        self.assertEqual(perm["IpPermissions"], [{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                                                  "IpRanges": [{"CidrIp": IP, "Description": "ops access x"}]}])
        self.assertEqual(perm["TagSpecifications"], [{"ResourceType": "security-group-rule", "Tags": [{"Key": "ops:rid", "Value": RID}]}])
        aws.create_schedule("ops-access", "ops-access-" + RID, "2026-12-18T07:00:00Z", "sg-b", "sgr-9", "arn:role", "arn:dlq")
        s = sch.calls[0][1]
        self.assertEqual((s["ScheduleExpression"], s["ScheduleExpressionTimezone"], s["ActionAfterCompletion"]),
                         ("at(2026-12-18T07:00:00)", "UTC", "DELETE"))
        self.assertEqual(s["Target"]["Arn"], "arn:aws:scheduler:::aws-sdk:ec2:revokeSecurityGroupIngress")
        self.assertEqual(json.loads(s["Target"]["Input"]), {"GroupId": "sg-b", "SecurityGroupRuleIds": ["sgr-9"]})
        self.assertEqual(s["Target"]["DeadLetterConfig"], {"Arn": "arn:dlq"})
        self.assertTrue(s["Description"].isascii())
        ec2.responses["describe_security_group_rules"] = {"SecurityGroupRules": [
            {"SecurityGroupRuleId": "sgr-9", "GroupId": "sg-b", "Tags": [{"Key": "ops:rid", "Value": RID}]},
            {"SecurityGroupRuleId": "sgr-8", "GroupId": "sg-b", "Tags": [{"Key": "ops:rid", "Value": "op-ffffffff"}]},
            {"SecurityGroupRuleId": "sgr-7", "GroupId": "sg-b", "IsEgress": True, "Tags": [{"Key": "ops:rid", "Value": RID}]}]}
        self.assertEqual(aws.find_rules("sg-b", RID), ["sgr-9"])
        self.assertEqual(ec2.calls[-1][1], {"Filters": [{"Name": "group-id", "Values": ["sg-b"]}, {"Name": "tag:ops:rid", "Values": [RID]}]})
        ec2.responses["describe_security_group_rules"] = {"SecurityGroupRules": [{"SecurityGroupRuleId": "sgr-9", "GroupId": "sg-b"}]}
        self.assertEqual(aws.describe_rule("sg-b", "sgr-9")["SecurityGroupRuleId"], "sgr-9")
        self.assertIsNone(aws.describe_rule("sg-other", "sgr-9"))
        aws.revoke("sg-b", "sgr-9")
        self.assertEqual(ec2.calls[-1], ("revoke_security_group_ingress", {"GroupId": "sg-b", "SecurityGroupRuleIds": ["sgr-9"]}))

    def test_db_call_shapes(self):
        sch, lam, lam_create = FakeClient(), FakeClient({"invoke": {"StatusCode": 202}}), FakeClient()
        lam_create.responses["invoke"] = {"StatusCode": 200, "Payload": io.BytesIO(b'{"outcome": "created"}')}
        aws = g.Boto3Aws(FakeClient(), FakeClient(), sch, lam, lam_create)
        aws.create_db_schedule("ops-access", "ops-access-db-" + RID, "2026-12-18T07:00:00Z", "arn:fn/rev", "arn:role",
                               "arn:dbdlq", RID)
        s = sch.calls[0][1]
        self.assertEqual((s["Name"], s["GroupName"], s["ScheduleExpression"], s["ActionAfterCompletion"]),
                         ("ops-access-db-" + RID, "ops-access", "at(2026-12-18T07:00:00)", "DELETE"))
        self.assertEqual((s["Target"]["Arn"], json.loads(s["Target"]["Input"]), s["Target"]["DeadLetterConfig"]),
                         ("arn:fn/rev", {"rid": RID}, {"Arn": "arn:dbdlq"}))
        self.assertTrue(s["Description"].isascii())
        self.assertEqual(aws.create_db("arn:fn/create", RID, "2026-12-18T07:00:00Z"), {"outcome": "created"})
        name, kw = lam_create.calls[0]
        self.assertEqual((name, kw["FunctionName"], kw["InvocationType"], json.loads(kw["Payload"])),
                         ("invoke", "arn:fn/create", "RequestResponse", {"rid": RID, "expires": "2026-12-18T07:00:00Z"}))
        aws.revoke_db("arn:fn/rev", RID)
        name, kw = lam.calls[0]
        self.assertEqual((kw["FunctionName"], kw["InvocationType"], json.loads(kw["Payload"])),
                         ("arn:fn/rev", "Event", {"rid": RID}))

    def test_db_call_errors(self):
        lam_create = FakeClient({"invoke": {"StatusCode": 200, "FunctionError": "Unhandled",
                                            "Payload": io.BytesIO(b'{"errorMessage": "10.0.1.5"}')}})
        aws = g.Boto3Aws(FakeClient(), FakeClient(), FakeClient(), FakeClient({"invoke": {"StatusCode": 500}}), lam_create)
        with self.assertRaises(RuntimeError) as cm:
            aws.create_db("arn:fn/create", RID, "2026-12-18T07:00:00Z")
        self.assertNotIn("10.0.1.5", str(cm.exception))
        with self.assertRaises(RuntimeError):
            aws.revoke_db("arn:fn/rev", RID)

    def test_error_codes(self):
        aws = g.Boto3Aws(FakeClient(errors={"revoke_security_group_ingress": FakeError("InvalidSecurityGroupRuleId.NotFound"),
                                            "authorize_security_group_ingress": FakeError("InvalidPermission.Duplicate")}),
                         FakeClient(errors={"get_parameter": FakeError("ParameterNotFound"),
                                            "put_parameter": FakeError("ParameterAlreadyExists")}),
                         FakeClient(errors={"delete_schedule": FakeError("ResourceNotFoundException")}))
        with self.assertRaises(LookupError):
            aws.get_ip(ALIAS)
        self.assertFalse(aws.claim(RID, "{}"))
        self.assertFalse(aws.put_key(RID, "{}"))
        aws.revoke("sg-b", "sgr-9")
        aws.delete_schedule("ops-access", "x")
        with self.assertRaises(FakeError):
            aws.authorize("sg-b", IP, "d", {})

    def test_plain_string_registration_is_refused(self):
        for typ in ["String", "StringList", None]:
            ssm = FakeClient({"get_parameter": {"Parameter": {"Value": reg(), "Version": 3, "Type": typ}}})
            aws = g.Boto3Aws(FakeClient(), ssm, FakeClient())
            with self.assertRaises(g.NotSecureString):
                aws.get_ip(ALIAS)

            class PlainAws(FakeAws):
                def get_ip(self, alias):
                    raise g.NotSecureString(alias)
            res = grant_(event(), PlainAws(), NOW, CFG)
            self.assertEqual((res["outcome"], res["check"]), ("refused", "ip"), typ)

    def test_authorize_must_return_one_rule(self):
        for rules in [[], [{"SecurityGroupRuleId": "a"}, {"SecurityGroupRuleId": "b"}], [{}]]:
            aws = g.Boto3Aws(FakeClient({"authorize_security_group_ingress": {"SecurityGroupRules": rules}}), FakeClient(), FakeClient())
            with self.assertRaises(RuntimeError):
                aws.authorize("sg-b", IP, "d", {})


if __name__ == "__main__":
    unittest.main()
