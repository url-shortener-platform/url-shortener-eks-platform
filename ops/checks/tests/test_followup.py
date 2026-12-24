"""후속 요청서 검사(V6)와 후속 알림 대기(followup.py) 시험(네트워크 없음, ops-agent 6단계-1 C1·C2)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import catalog as c  # noqa: E402
import check_surface as cs  # noqa: E402
import followup as fu  # noqa: E402

CAT = c.load()
DNS = "terraform/dns/surface.auto.tfvars.json"
RID = "op-0123abcd"
REQ = f"ops/requests/{RID}.json"
SPEC = {"version": 1, "request_id": RID, "after": "dns-apply", "playbook": "noop", "args": {}, "until_hours": 24}
DNS_TEXT = json.dumps({"dns_records": {"status": {"type": "TXT", "value": "hello"}}})
SHA, BEFORE = "a" * 40, "b" * 40


def evaluate(spec=SPEC, req_status="added", extra=(), with_dns=True):
    files = ([{"filename": DNS, "status": "modified"}] if with_dns else []) + [{"filename": REQ, "status": req_status}]
    files += [{"filename": n, "status": "added"} for n in extra]
    texts = {DNS: DNS_TEXT, REQ: json.dumps(spec) if isinstance(spec, dict) else spec}
    texts.update({n: json.dumps(dict(SPEC, request_id=n.split("/")[-1][:-5])) for n in extra})
    return cs.evaluate(CAT, files, texts.get, lambda p: json.dumps({"dns_records": {}}) if p == DNS else None)


class RequestFileTest(unittest.TestCase):
    def rules(self, **kw):
        return {(f["rule"], f["field"]) for f in evaluate(**kw)["findings"]}

    def test_catalog_lists_followups(self):
        self.assertEqual(CAT["followups"]["after"], {"dns-apply": DNS})
        self.assertEqual(CAT["followups"]["playbooks"], ["noop"])

    def test_good_request_passes(self):
        res = evaluate()
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["roots"], ["dns"])

    def test_bad_requests_fail(self):
        bad = {
            "playbook": dict(SPEC, playbook="rolling-restart"),     # 후속 허용 목록 밖
            "request_id": dict(SPEC, request_id="op-ffffffff"),     # 파일 이름과 다름
            "after": dict(SPEC, after="rds-apply"),                 # 모르는 앞 작업
            "until_hours": dict(SPEC, until_hours=200),             # 기한 너무 김
            "keys": dict(SPEC, command="kubectl delete ns x"),     # 모르는 키
            "args": dict(SPEC, args={"x": "a b; rm -rf /"}),        # 자유 문장
            "version": dict(SPEC, version=True),
        }
        for field, spec in bad.items():
            with self.subTest(field=field):
                self.assertIn(("V6", f"{REQ}:{field}"), self.rules(spec=spec))
        self.assertIn("V2", {f["rule"] for f in evaluate(spec="{not json")["findings"]})

    def test_needs_dns_change_in_same_pr(self):
        self.assertIn(("V6", f"{REQ}:after"), self.rules(with_dns=False))

    def test_modify_rename_bad_name_and_two_requests_fail(self):
        self.assertIn(("V6", REQ), self.rules(req_status="modified"))
        self.assertIn(("V6", REQ), self.rules(req_status="renamed"))
        self.assertIn(("V6", "ops/requests"), self.rules(extra=["ops/requests/op-0123abce.json"]))
        res = cs.evaluate(CAT, [{"filename": "ops/requests/r1.json", "status": "added"}], lambda p: "{}", lambda p: None)
        self.assertEqual([f["rule"] for f in res["findings"]], ["V6"])

    def test_removal_is_cancel_and_allowed(self):
        self.assertEqual(evaluate(req_status="removed")["findings"], [])


class FakeApi:
    def __init__(self, files, runs):
        self.files, self.runs, self.calls = files, list(runs), []

    def __call__(self, path):
        self.calls.append(path)
        if "/compare/" in path:
            return {"files": self.files}
        if "/actions/workflows/apply.yml/runs" in path:
            return {"workflow_runs": self.runs.pop(0) if len(self.runs) > 1 else self.runs[0]}
        raise AssertionError(path)


def run(status, conclusion=None, sha=SHA, rid=101):
    return {"id": rid, "head_sha": sha, "path": ".github/workflows/apply.yml", "status": status, "conclusion": conclusion}


class WaitTest(unittest.TestCase):
    FILES = [{"filename": DNS, "status": "modified"}, {"filename": REQ, "status": "added"}]

    def decide(self, api, spec=SPEC, before=BEFORE, poll_max=5):
        sleeps = []
        out = fu.decide(api, "o/r", SHA, before, CAT, lambda p: json.dumps(spec), sleeps.append, poll_max=poll_max)
        return out, sleeps

    def test_waits_until_apply_run_completes(self):
        api = FakeApi(self.FILES, [[], [run("queued")], [run("in_progress")], [run("completed", "success")]])
        out, sleeps = self.decide(api)
        self.assertEqual(out, {"request_id": RID, "apply_run": "101", "phase": "ready"})
        self.assertEqual(len(sleeps), 3)

    def test_ready_even_when_apply_failed(self):
        # 실패·거절도 ready로 알린다. 0회 판정은 ops-exec가 DNS 결과 기록으로 한다
        out, _ = self.decide(FakeApi(self.FILES, [[run("completed", "failure")]]))
        self.assertEqual(out["phase"], "ready")

    def test_timeout_hands_over_to_sweep(self):
        out, sleeps = self.decide(FakeApi(self.FILES, [[run("waiting")]]), poll_max=3)
        self.assertEqual(out, {"request_id": RID, "apply_run": "101", "phase": "waiting"})
        self.assertEqual(len(sleeps), 2)

    def test_ignores_runs_of_other_commits(self):
        out, _ = self.decide(FakeApi(self.FILES, [[run("completed", "success", sha=BEFORE)]]), poll_max=2)
        self.assertEqual((out["phase"], out["apply_run"]), ("waiting", "0"))

    def test_no_dns_change_goes_to_waiting_without_polling(self):
        api = FakeApi([{"filename": REQ, "status": "added"}], [[]])
        out, sleeps = self.decide(api)
        self.assertEqual((out["phase"], sleeps), ("waiting", []))

    def test_nothing_to_notify(self):
        self.assertEqual(self.decide(FakeApi([{"filename": REQ, "status": "removed"}], [[]]))[0], {})
        self.assertEqual(self.decide(FakeApi(self.FILES, [[]]), before="0" * 40)[0], {})
        self.assertEqual(self.decide(FakeApi(self.FILES, [[]]), spec=dict(SPEC, request_id="op-ffffffff"))[0], {})
        two = self.FILES + [{"filename": "ops/requests/op-0123abce.json", "status": "added"}]
        self.assertEqual(self.decide(FakeApi(two, [[]]))[0], {})


if __name__ == "__main__":
    unittest.main()
