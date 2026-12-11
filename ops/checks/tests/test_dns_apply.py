"""DNS apply 관문 판정 시험(네트워크 없음, 4단계-4)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dns_apply as d  # noqa: E402

BOT = "url-shortener-hermes-pr[bot]"


def rc(addr, actions, before=None, after=None, typ="aws_route53_record", mode="managed"):
    return {"address": addr, "type": typ, "mode": mode,
            "change": {"actions": actions, "before": before, "after": after, "after_unknown": {}}}


def show(*changes):
    return {"resource_changes": list(changes)}


TXT = {"name": "t.ops.bidservice.store", "type": "TXT", "ttl": 300, "records": ["v"]}


class ExpectTest(unittest.TestCase):
    def test_changed_names(self):
        before = {"a": {"type": "TXT", "value": "1"}, "b": {"type": "TXT", "value": "2"}}
        after = {"a": {"type": "TXT", "value": "1"}, "b": {"type": "TXT", "value": "3"}, "c": {"type": "TXT", "value": "x"}}
        self.assertEqual(d.changed_names(before, after), ["b", "c"])
        self.assertEqual(d.changed_names(after, {}), ["a", "b", "c"])

    def test_records_reads_value_file(self):
        self.assertEqual(d.records('{"dns_records": {"a": {"type": "TXT", "value": "1"}}}'), {"a": {"type": "TXT", "value": "1"}})
        self.assertEqual(d.records(""), {})
        self.assertEqual(d.records('{"dns_records": []}'), {})


class PlanTest(unittest.TestCase):
    def test_expected_record_passes_with_stable_digest(self):
        s = show(rc('aws_route53_record.plain["t"]', ["create"], None, TXT),
                 rc("data.aws_route53_zone.sub", ["read"], mode="data"))
        v = d.plan_view(s, ["t"])
        self.assertEqual(v["problems"], [])
        self.assertEqual(v["rows"], ["create t"])
        self.assertRegex(v["digest"], r"^[0-9a-f]{12}$")
        self.assertEqual(d.plan_view(s, ["t"])["digest"], v["digest"], "같은 변경은 같은 해시")

    def test_different_value_changes_digest(self):
        a = d.plan_view(show(rc('aws_route53_record.plain["t"]', ["create"], None, TXT)), ["t"])
        b = d.plan_view(show(rc('aws_route53_record.plain["t"]', ["create"], None, dict(TXT, records=["w"]))), ["t"])
        self.assertNotEqual(a["digest"], b["digest"])

    def test_other_resource_is_refused(self):
        v = d.plan_view(show(rc('aws_route53_record.plain["t"]', ["create"], None, TXT),
                             rc("aws_route53_zone.sub", ["delete"], typ="aws_route53_zone")), ["t"])
        self.assertTrue(any("레코드 밖" in p for p in v["problems"]))

    def test_leftover_record_from_rejected_push_is_refused(self):
        """거절·만료로 main에 남은 값(old)이 다음 push(new)의 plan에 섞이면 막는다."""
        v = d.plan_view(show(rc('aws_route53_record.plain["old"]', ["create"], None, TXT),
                             rc('aws_route53_record.plain["new"]', ["create"], None, TXT)), ["new"])
        self.assertTrue(any("되돌리기 먼저" in p and "old" in p for p in v["problems"]))

    def test_type_change_moves_between_maps_is_one_name(self):
        v = d.plan_view(show(rc('aws_route53_record.alias["s"]', ["delete"], TXT, None),
                             rc('aws_route53_record.plain["s"]', ["create"], None, TXT)), ["s"])
        self.assertEqual(v["problems"], [])

    def test_noop_and_empty(self):
        v = d.plan_view(show(rc('aws_route53_record.plain["t"]', ["no-op"], TXT, TXT)), ["t"])
        self.assertTrue(v["empty"])
        self.assertEqual(v["digest"], "")
        self.assertEqual(v["problems"], [], "되돌리기처럼 실제로 바뀔 것이 없으면 통과(apply 없음)")

    def test_main_want_mismatch_fails(self):
        p = Path(self.id().replace(".", "_") + ".json")
        p.write_text('{"resource_changes": []}', encoding="utf-8")
        try:
            self.assertEqual(d.main(["plan", "--show", str(p), "--expected", "", "--want", "abcdefabcdef"]), 1)
            self.assertEqual(d.main(["plan", "--show", str(p), "--expected", ""]), 0)
        finally:
            p.unlink()


class RequestTest(unittest.TestCase):
    def pr(self, **kw):
        base = {"number": 7, "merged_at": "x", "user": {"login": BOT}, "base": {"ref": "main"},
                "head": {"ref": "ops/op-1234abcd-1796351617"}}
        base.update(kw)
        return base

    def test_ai_value_pr(self):
        self.assertEqual(d.request_of([self.pr()]), ("op-1234abcd", "7"))

    def test_human_or_unmerged_or_other_base_is_empty(self):
        self.assertEqual(d.request_of([self.pr(user={"login": "joungGo"})]), ("", ""))
        self.assertEqual(d.request_of([self.pr(merged_at=None)]), ("", ""))
        self.assertEqual(d.request_of([self.pr(base={"ref": "dev"})]), ("", ""))
        self.assertEqual(d.request_of([self.pr(head={"ref": "promote/op-1234abcd-abcdef0"})]), ("", ""))
        self.assertEqual(d.request_of([]), ("", ""))


def appr(state, env="dns-apply"):
    return {"state": state, "environments": [{"name": env}], "user": {"login": "joungGo"}}


class OutcomeTest(unittest.TestCase):
    def test_outcomes(self):
        o = d.outcome_of
        self.assertEqual(o("failure", "", [], False, 0, 0), "refused")
        self.assertEqual(o("success", "skipped", [], True, 0, 0), "noop")
        self.assertEqual(o("success", "success", [appr("approved")], False, 100, 50), "applied")
        self.assertEqual(o("success", "failure", [appr("rejected")], False, 100, 50), "rejected")
        self.assertEqual(o("success", "cancelled", [], False, 100, 200), "expired")
        self.assertEqual(o("success", "failure", [appr("approved")], False, 100, 200, "expired"), "expired", "늦은 클릭")
        self.assertEqual(o("success", "failure", [appr("approved")], False, 100, 50, "digest"), "failed")

    def test_applied_needs_verify(self):
        o = d.outcome_of
        self.assertEqual(o("success", "success", [appr("approved")], False, 100, 50, "", "true"), "applied")
        self.assertEqual(o("success", "success", [appr("approved")], False, 100, 50, "", "false"), "applied_unverified")
        self.assertEqual(o("success", "success", [appr("approved")], False, 100, 50, "", ""), "applied_unverified",
                         "verify job이 돌지 못했으면 확인 안 됨")

    def test_other_environment_approval_is_ignored(self):
        self.assertEqual(d.outcome_of("success", "cancelled", [appr("approved", "exec-prod")], False, 100, 200), "expired")


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class VerifyTest(unittest.TestCase):
    AFTER = {"status": {"type": "TXT", "value": "hello", "ttl": 300},
             "docs": {"type": "CNAME", "value": "api.bidservice.store"},
             "app": {"type": "A", "value": "traefik-nlb"}}

    def test_record_ok(self):
        ok = d.record_ok
        self.assertTrue(ok(self.AFTER["status"], {"TXT": ['"hello"']}))
        self.assertTrue(ok({"type": "TXT", "value": "a" * 300}, {"TXT": ['"' + "a" * 255 + '" "' + "a" * 45 + '"']}), "긴 TXT 조각")
        self.assertFalse(ok(self.AFTER["status"], {"TXT": ['"old"']}))
        self.assertFalse(ok(self.AFTER["status"], {"TXT": ['"hello"', '"x"']}), "값이 하나 더 있음")
        self.assertTrue(ok(self.AFTER["docs"], {"CNAME": ["API.bidservice.store."]}))
        self.assertFalse(ok(self.AFTER["docs"], {"CNAME": []}))
        self.assertTrue(ok(self.AFTER["app"], {"A": ["192.0.2.10"]}))
        self.assertFalse(ok(self.AFTER["app"], {"A": []}))
        self.assertTrue(ok(None, {"A": [], "CNAME": [], "TXT": []}), "지운 이름")
        self.assertFalse(ok(None, {"TXT": ['"hello"']}))

    def test_retries_until_visible_then_stops(self):
        seen = {"n": 0}

        def ask(fqdn, typ):
            seen["n"] += 1
            self.assertEqual(fqdn, "status.ops.bidservice.store")
            return ['"hello"'] if seen["n"] >= 3 else []
        c = Clock()
        self.assertEqual(d.verify_names(["status"], self.AFTER, ask, sleep=c.sleep, clock=c), (True, []))
        self.assertEqual(c.t, 30)

    def test_gives_up_at_deadline(self):
        c = Clock()
        ok, left = d.verify_names(["status", "gone"], self.AFTER, lambda f, t: ['"old"'] if t == "TXT" else [],
                                  sleep=c.sleep, clock=c, deadline_s=60)
        self.assertEqual((ok, left), (False, ["status", "gone"]))
        self.assertLessEqual(c.t, 75)


if __name__ == "__main__":
    unittest.main()
