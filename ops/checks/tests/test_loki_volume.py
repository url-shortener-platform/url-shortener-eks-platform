"""Loki 볼륨 증설 값 PR(I7·C3, ops-agent 6단계-3h) 시험. GitHub 응답만 가짜로 바꾸고 check_surface.main()을 그대로 돌린다."""
from __future__ import annotations

import base64
import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import automerge_gate as ag  # noqa: E402
import catalog as c  # noqa: E402
import check_surface as cs  # noqa: E402
import followup as fu  # noqa: E402
import gh  # noqa: E402
import scope as sc  # noqa: E402

CAT = c.load()
LOKI = "ops/surface/prod/owned/loki.json"
SPEC = CAT["surfaces"][LOKI]["keys"]["loki_volume_gib"]
RID = "op-0123abcd"
REQ = f"ops/requests/{RID}.json"
REQUEST = {"version": 1, "request_id": RID, "after": "loki-volume", "playbook": "disk-grow", "args": {"target": "loki"}, "until_hours": 24}
REPO = "url-shortener-platform/url-shortener-eks-platform"
APP = "url-shortener-hermes-pr[bot]"
OLD, BASE, HEAD, FILL = "0a" * 20, "1b" * 20, "2c" * 20, "3d" * 20


def size(gib):
    return json.dumps({"loki_volume_gib": gib})


def ago(hours):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def act(hours, before, after):
    return {"timestamp": ago(hours), "activity_type": "pr_merge", "before": before, "after": after}


class Server:
    """gh.get 자리의 가짜 GitHub. texts: {(커밋, 파일): 내용}. 모르는 경로는 시험 실패."""

    def __init__(self, texts, acts, pr, files):
        self.texts, self.acts, self.pr, self.files, self.asked = texts, acts, pr, files, []

    def __call__(self, path):
        self.asked.append(path)
        url = urllib.parse.urlparse(path)
        q, tail = urllib.parse.parse_qs(url.query), url.path[len(f"/repos/{REPO}"):]
        if tail == "/pulls/7":
            return self.pr
        if tail == "/pulls/7/files":
            return self.files
        if tail == "/activity":
            if isinstance(self.acts, Exception):
                raise self.acts
            return self.acts if q["ref"] == [f"refs/heads/{self.pr['base']['ref']}"] else []
        if tail.startswith("/compare/"):
            return {"status": "ahead"}
        if tail.startswith("/contents/"):
            text = self.texts.get((q["ref"][0], tail[len("/contents/"):]))
            if text is None:
                raise urllib.error.HTTPError(path, 404, "없음", {}, None)
            return {"type": "file", "size": len(text), "content": base64.b64encode(text.encode()).decode()}
        raise AssertionError(path)


def check(head, base=10, old=10, acts=None, request=REQUEST, base_ref="main", branch="ops/op-0123abcd-loki", login=APP, head_sha=HEAD):
    """(종료 코드, 거절 목록, 출력, 가짜 서버). old: 24시간 전 값(None이면 파일이 없었음)."""
    text = head if isinstance(head, str) else size(head)
    texts = {(head_sha, LOKI): text}
    if old is not None:
        texts[(OLD, LOKI)] = size(old)
    files = [{"filename": LOKI, "status": "modified"}]
    if request:
        texts[(head_sha, REQ)] = json.dumps(request)
        files.append({"filename": REQ, "status": "added"})
    repo = {"full_name": REPO}
    pr = {"user": {"login": login}, "base": {"ref": base_ref, "sha": BASE, "repo": repo}, "head": {"ref": branch, "sha": head_sha, "repo": repo}}
    server = Server(texts, [act(1, OLD, BASE), act(30, FILL, OLD)] if acts is None else acts, pr, files)
    with tempfile.TemporaryDirectory() as d, contextlib.ExitStack() as cm:
        if base is not None:
            (Path(d) / LOKI).parent.mkdir(parents=True)
            (Path(d) / LOKI).write_text(size(base), "utf-8")
            texts[(BASE, LOKI)] = size(base)
        out = Path(d) / "result.json"
        cm.enter_context(mock.patch.dict("os.environ", {
            "GITHUB_REPOSITORY": REPO, "PR_NUMBER": "7", "HEAD_SHA": head_sha, "BASE_TREE": d,
            "OPS_RESULT_FILE": str(out), "GITHUB_STEP_SUMMARY": "", "GITHUB_OUTPUT": ""}))
        cm.enter_context(mock.patch.object(gh, "get", server))
        text = io.StringIO()
        cm.enter_context(contextlib.redirect_stdout(text))
        code = cs.main()
        found = json.loads(out.read_text("utf-8"))["findings"]
    return code, found, text.getvalue(), server


class GrowPrTest(unittest.TestCase):
    def refused(self, rule, word="", **kw):
        code, found, _, _ = check(**kw)
        self.assertEqual((code, {f["rule"] for f in found}), (1, {rule}), kw)
        self.assertTrue(any(word in f["reason"] for f in found), found)

    def test_ten_more_passes_and_shows_cost(self):
        code, found, text, _ = check(20)
        self.assertEqual((code, found), (0, []))
        self.assertIn("10 → 20: 월 +0.91 USD", text)
        self.assertEqual(check(15)[0], 0, "10보다 적게 늘리는 것도 된다")

    def test_wrong_values_are_refused(self):
        self.refused("V3", "10보다 작음", head=9, base=None)
        self.refused("V3", "50보다 큼", head=51, base=45, old=45)
        self.refused("V3", head='{"loki_volume_gib": "20"}')
        self.refused("V3", head='{"loki_volume_gib": 15.5}')
        self.refused("V3", "카탈로그에 없는 키", head='{"loki_volume_gib": 20, "singleBinary": {"replicas": 0}}')
        self.refused("V2", head='{"loki_volume_gib": 20')

    def test_shrink_and_big_step_are_refused(self):
        self.refused("V4", "줄이기 금지", head=20, base=30, old=30)
        self.refused("V4", "한 번에 10까지만", head=21)
        self.refused("V4", "한 번에 10까지만", head=50)

    def test_people_get_the_same_rules(self):
        self.refused("V4", head=30, login="someone", branch="fix", request=None)

    def test_once_a_day(self):
        grew = lambda hours: [act(hours, OLD, BASE), act(hours + 40, FILL, OLD)]   # noqa: E731
        self.refused("V7", "24시간 안에 이미 늘림(10 → 20)", head=30, base=20, old=10, acts=grew(23 + 59 / 60))
        code, found, _, server = check(30, base=20, old=10, acts=grew(24 + 1 / 60))
        self.assertEqual((code, found), (0, []))
        self.assertFalse(any(OLD in p for p in server.asked), "24시간 안에 바뀐 것이 없으면 지금 base가 곧 24시간 전 값")

    def test_many_merges_today_look_back_to_the_day_before(self):
        acts = [act(1, "5e" * 20, BASE), act(2, FILL, "5e" * 20), act(23, OLD, FILL), act(60, "6f" * 20, OLD)]
        self.refused("V7", head=30, base=20, old=10, acts=acts)
        self.assertEqual(check(30, base=20, old=20, acts=acts)[0], 0, "다른 병합만 있었으면 통과")

    def test_file_created_today_can_grow(self):
        self.assertEqual(check(20, old=None)[0], 0)

    def test_unreadable_history_is_not_a_pass(self):
        full = [act(i / 10, OLD, BASE) for i in range(100)]
        for label, acts in (("API 실패", OSError("x")), ("빈 응답", []), ("base가 아직 기록에 없음", [act(30, FILL, OLD)]),
                            ("하루치가 100건을 넘음", full), ("새 브랜치", [act(1, "0" * 40, BASE), act(30, FILL, OLD)]),
                            ("모양이 다름", [{"after": BASE}])):
            with self.subTest(label=label):
                self.refused("V7", "확인하지 못함", head=20, acts=acts)
        res = cs.evaluate(CAT, [{"filename": LOKI, "status": "modified"}], lambda p: size(20), lambda p: size(10))
        self.assertEqual([f["rule"] for f in res["findings"]], ["V7"], "읽을 방법을 주지 않아도 통과하지 않는다")

    def test_same_value_does_not_ask_history(self):
        code, _, text, server = check(10, acts=OSError("x"), request=None)
        self.assertEqual(code, 0)
        self.assertFalse(any("/activity" in p for p in server.asked))
        self.assertNotIn("USD", text)

    def test_verified_sync_brings_two_growths_at_once_but_not_a_shrink(self):
        """main에서 이틀에 걸쳐 늘린 것이 dev에 한꺼번에 들어온다. 가짜 맞추기 PR은 그대로 막는다."""
        kw = dict(base_ref="dev", branch=f"sync/op-0123abcd-{HEAD[:7]}", acts=[act(1, OLD, BASE), act(30, FILL, OLD)])
        self.assertEqual(check(30, **kw)[:2], (0, []))
        self.assertEqual({f["rule"] for f in check(10, base=20, **kw)[1]}, {"V4"})
        self.refused("V4", head=30, login="someone", **kw)

    def test_request_must_be_disk_grow(self):
        self.refused("V6", "부를 수 없는 playbook", head=20, request=dict(REQUEST, playbook="noop"))
        self.refused("V6", "같은 PR에서 바뀌지 않음", head=20, request=dict(REQUEST, after="dns-apply", playbook="noop"))


class CatalogTest(unittest.TestCase):
    def test_limits(self):
        self.assertEqual([SPEC[k] for k in ("minimum", "maximum", "max_step", "min_interval_hours")], [10, 50, 10, 24])

    def test_largest_growth_stays_under_the_cost_gate(self):
        """비용 job은 terraform 값만 본다. Loki는 끝까지 늘려도 승인 기준 아래라 job이 없어도 된다."""
        prices = c.parse_yaml((c.ROOT / "ops/cost/unit-prices.yaml").read_text("utf-8"))["prices"]
        self.assertGreater(prices[SPEC["price"]], 0)
        self.assertLess((SPEC["maximum"] - SPEC["minimum"]) * prices[SPEC["price"]], CAT["cost"]["approve_over_usd"])

    def test_app_may_propose_but_not_merge(self):
        files = [{"filename": LOKI, "status": "modified"}, {"filename": REQ, "status": "added"}]
        repo = {"full_name": REPO}
        pr = {"user": {"login": APP}, "base": {"ref": "main", "repo": repo}, "head": {"ref": f"ops/{RID}-x", "repo": repo, "sha": HEAD}}
        self.assertEqual(sc.judge(CAT, pr, files), ("app", []))
        owners = (c.ROOT / ".github/CODEOWNERS").read_text("utf-8")
        self.assertEqual(ag.owned_files([LOKI, REQ], owners), [LOKI], "요청서가 같이 있어도 소유자 승인이 필요하다")
        for path in ("cluster-addons/loki/values.yaml", "cluster-addons/loki/application.yaml", "ops/cost/unit-prices.yaml"):
            self.assertTrue(sc.judge(CAT, pr, [{"filename": path, "status": "modified"}])[1], path)


class FollowTest(unittest.TestCase):
    def test_ready_at_once_without_waiting(self):
        def get(path):
            self.assertIn("/compare/", path, "볼 apply run이 없으므로 워크플로를 묻지 않는다")
            return {"files": [{"filename": LOKI, "status": "modified"}, {"filename": REQ, "status": "added"}]}
        out = fu.decide(get, REPO, HEAD, BASE, CAT, lambda p: json.dumps(REQUEST), lambda s: self.fail("기다리지 않는다"))
        self.assertEqual(out, {"request_id": RID, "apply_run": "0", "phase": "ready"})

    def test_request_without_the_value_file_is_not_ready(self):
        out = fu.decide(lambda p: {"files": [{"filename": REQ, "status": "added"}]}, REPO, HEAD, BASE, CAT, lambda p: json.dumps(REQUEST))
        self.assertEqual(out["phase"], "waiting")


if __name__ == "__main__":
    unittest.main()
