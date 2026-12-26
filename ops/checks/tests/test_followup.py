"""후속 요청서 검사(V6)와 후속 알림 대기(followup.py) 시험(네트워크 없음, ops-agent 6단계-1 C1·C2)."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import catalog as c  # noqa: E402
import check_surface as cs  # noqa: E402
import followup as fu  # noqa: E402
import gh  # noqa: E402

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
        self.assertEqual(CAT["followups"]["after"], {"dns-apply": DNS, "loki-volume": "ops/surface/prod/owned/loki.json"})
        self.assertEqual(CAT["followups"]["playbooks"], {"dns-apply": ["noop"], "loki-volume": ["disk-grow"]})
        self.assertEqual(set(fu.APPLY_WORKFLOWS), set(CAT["followups"]["after"]), "앞 작업마다 무엇을 기다릴지 정해 둔다")

    def test_good_request_passes(self):
        res = evaluate()
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["roots"], ["dns"])

    def test_bad_requests_fail(self):
        bad = {
            "playbook": dict(SPEC, playbook="rolling-restart"),     # 후속 허용 목록 밖
            "playbook ": dict(SPEC, playbook="disk-grow"),          # 다른 앞 작업의 후속
            "request_id": dict(SPEC, request_id="op-ffffffff"),     # 파일 이름과 다름
            "after": dict(SPEC, after="rds-apply"),                 # 모르는 앞 작업
            "until_hours": dict(SPEC, until_hours=200),             # 기한 너무 김
            "keys": dict(SPEC, command="kubectl delete ns x"),     # 모르는 키
            "args": dict(SPEC, args={"x": "a b; rm -rf /"}),        # 자유 문장
            "version": dict(SPEC, version=True),
        }
        for field, spec in bad.items():
            with self.subTest(field=field):
                self.assertIn(("V6", f"{REQ}:{field.strip()}"), self.rules(spec=spec))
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


class SyncPrTest(unittest.TestCase):
    """dev 맞추기 PR(S7)만 V6을 건너뛴다. main()을 GitHub 응답만 바꿔 그대로 돌린다(PR 142: 요청서 2개, DNS 값은 안 바뀜)."""
    REPO = "url-shortener-platform/url-shortener-eks-platform"
    APP = "url-shortener-hermes-pr[bot]"
    MAIN_SHA = "19f64a5" + "a" * 33
    REQS = ("ops/requests/op-aa9030c1.json", "ops/requests/op-923a3a59.json")

    def pr(self, login=APP, base="dev", head="sync/op-9f00559c-19f64a5", sha=MAIN_SHA, head_repo=REPO):
        return {"user": {"login": login}, "base": {"ref": base, "repo": {"full_name": self.REPO}},
                "head": {"ref": head, "sha": sha, "repo": {"full_name": head_repo} if head_repo else None}}

    def check(self, pr, on_main=(MAIN_SHA,), head_sha=MAIN_SHA, extra=None, reqs=REQS):
        """(종료 코드, 거절 규칙, contains 호출, 요약). on_main: main에 들어 있는 커밋, extra: {파일: 내용}."""
        texts = {n: json.dumps(dict(SPEC, request_id=n.split("/")[-1][:-5])) for n in reqs}
        texts.update(extra or {})
        files = [{"filename": n, "status": "modified" if n == DNS else "added"} for n in texts]
        with tempfile.TemporaryDirectory() as d, contextlib.ExitStack() as cm:
            (Path(d) / "terraform").mkdir()
            (Path(d) / "terraform/surface.auto.tfvars.json").write_text(
                json.dumps({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 40}), "utf-8")
            out = Path(d) / "result.json"
            cm.enter_context(mock.patch.dict("os.environ", {
                "GITHUB_REPOSITORY": self.REPO, "PR_NUMBER": "142", "HEAD_SHA": head_sha, "BASE_TREE": d,
                "OPS_RESULT_FILE": str(out), "GITHUB_STEP_SUMMARY": "", "GITHUB_OUTPUT": ""}))
            cm.enter_context(mock.patch.object(gh, "get", side_effect=AssertionError("네트워크 호출")))
            cm.enter_context(mock.patch.object(gh, "pr", side_effect=[pr]))
            cm.enter_context(mock.patch.object(gh, "pr_files", return_value=files))
            cm.enter_context(mock.patch.object(gh, "file_at", side_effect=lambda repo, p, ref: texts.get(p)))
            contains = cm.enter_context(mock.patch.object(
                gh, "contains", side_effect=lambda repo, branch, sha: branch == "main" and sha in on_main))
            text = io.StringIO()
            cm.enter_context(contextlib.redirect_stdout(text))
            code = cs.main()
            rules = {f["rule"] for f in json.loads(out.read_text("utf-8"))["findings"]}
        return code, rules, contains.call_args_list, text.getvalue()

    def test_real_sync_pr_with_two_requests_passes(self):
        code, rules, calls, text = self.check(self.pr())
        self.assertEqual((code, rules), (0, set()))
        self.assertEqual(calls, [mock.call(self.REPO, "main", self.MAIN_SHA)])
        self.assertIn("요청서 2개는 V6을 보지 않음", text)

    def test_fake_sync_prs_still_get_v6(self):
        other = "b" * 40
        fakes = {
            "사람이 연 PR": dict(pr=self.pr(login="joungGo")),
            "다른 App": dict(pr=self.pr(login="dependabot[bot]")),
            "이름만 sync/": dict(pr=self.pr(head="sync/x")),
            "이름 뒤에 덧붙임": dict(pr=self.pr(head="sync/op-9f00559c-19f64a5-x")),
            "이름과 다른 커밋": dict(pr=self.pr(sha=other), head_sha=other, on_main=(other,)),
            "main에 없는 커밋": dict(pr=self.pr(), on_main=()),
            "base가 main": dict(pr=self.pr(base="main")),
            "base가 lock-test": dict(pr=self.pr(base="lock-test")),
            "다른 저장소": dict(pr=self.pr(head_repo="evil/fork")),
            "지워진 저장소": dict(pr=self.pr(head_repo=None)),
            "검사 뒤 head가 바뀜": dict(pr=self.pr(), head_sha=other, on_main=(self.MAIN_SHA, other)),
            "AI 값 PR": dict(pr=self.pr(base="main", head="ops/op-9f00559c-x")),
            "승격 PR": dict(pr=self.pr(base="main", head="promote/op-9f00559c-19f64a5")),
            "빈 응답": dict(pr={}),
        }
        for label, kw in fakes.items():
            with self.subTest(label=label):
                code, rules, _, text = self.check(**kw)
                self.assertEqual((code, rules), (1, {"V6"}))
                self.assertNotIn("V6을 보지 않음", text)

    def test_api_failure_is_not_a_pass(self):
        with self.assertRaises(OSError):
            self.check(OSError("PR 정보를 읽지 못함"))

    def test_other_rules_stay_on_in_sync_pr(self):
        tf = "terraform/surface.auto.tfvars.json"
        bad = {
            "V1": {"ops/surface/prod/open/x.yaml": "{}"},
            "V2": {"ops/requests/op-0123abcd.json": "{not json"},
            "V3": {DNS: json.dumps({"dns_records": {"s": {"type": "NS", "value": "ns-1.awsdns-01.org"}}})},
            "V4": {tf: json.dumps({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 20})},
        }
        for rule, extra in bad.items():
            with self.subTest(rule=rule):
                code, rules, _, _ = self.check(self.pr(), extra=extra)
                self.assertEqual(code, 1)
                self.assertIn(rule, rules)
                self.assertNotIn("V6", rules)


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
