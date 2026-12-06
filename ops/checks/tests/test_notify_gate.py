"""ops-notify 판정 시험(네트워크 없음)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import notify_gate as ng  # noqa: E402

REPO = "org/platform"
BOT = "url-shortener-hermes-pr[bot]"
SHA = "a" * 40
BRANCH = "ops/op-1234abcd-1796351617"


def run(i, name, concl, status="completed"):
    return {"id": i, "name": name, "status": status, "conclusion": concl if status == "completed" else None}


ALL_OK = [run(1, "ops-scope", "success"), run(2, "ops-check", "success"), run(3, "C03 Main PR Gate", "success")]


def fake_get(pulls, runs):
    def get(path):
        if path.startswith(f"/repos/{REPO}/pulls?"):
            return pulls
        if path == f"/repos/{REPO}/commits/{SHA}/check-runs?per_page=100":
            return {"check_runs": runs}
        raise AssertionError(path)
    return get


PR = {"number": 60, "user": {"login": BOT}, "head": {"ref": BRANCH, "sha": SHA}}
ENV = {"HEAD_BRANCH": BRANCH, "HEAD_SHA": SHA, "HEAD_REPO": REPO}


class NotifyGateTest(unittest.TestCase):
    def decide(self, env=ENV, pulls=(PR,), runs=ALL_OK):
        return ng.decide(dict(env), REPO, get=fake_get(list(pulls), runs), app_logins=[BOT])

    def test_ready_when_required_done(self):
        ready, out, _ = self.decide()
        self.assertTrue(ready)
        self.assertEqual(out, {"request_id": "op-1234abcd", "pr": "60", "sha": SHA, "overall": "passed"})
        ready, out, _ = self.decide(runs=ALL_OK[:1] + [run(2, "ops-check", "failure")] + ALL_OK[2:])
        self.assertEqual(out["overall"], "failed")

    def test_waits_while_pending_or_missing(self):
        self.assertFalse(self.decide(runs=ALL_OK[:2])[0])
        self.assertFalse(self.decide(runs=ALL_OK[:2] + [run(3, "C03 Main PR Gate", None, "in_progress")])[0])

    def test_cancelled_duplicate_does_not_hide_result(self):
        runs = ALL_OK[:1] + [run(2, "ops-check", "failure"), run(9, "ops-check", "cancelled")] + ALL_OK[2:]
        self.assertEqual(self.decide(runs=runs)[1]["overall"], "failed")
        only_cancel = ALL_OK[:1] + [run(9, "ops-check", "cancelled")] + ALL_OK[2:]
        self.assertEqual(self.decide(runs=only_cancel)[1]["overall"], "cancelled")

    def test_promotion_branch_notifies(self):
        b = "promote/op-1234abcd-aaaaaaa"
        ready, out, _ = self.decide(env={**ENV, "HEAD_BRANCH": b}, pulls=({**PR, "head": {"ref": b, "sha": SHA}},))
        self.assertTrue(ready)
        self.assertEqual(out["request_id"], "op-1234abcd")
        self.assertTrue(ng.PROMOTE_RE.match("sync/op-1234abcd-aaaaaaa"))
        for bad in ("promote/op-1234abcd-aaaaaa", "sync/op-1234abcd", "promote/abc", "promote/op-1234abcd-aaaaaaa/x"):
            self.assertFalse(ng.PROMOTE_RE.match(bad) or ng.BRANCH_RE.match(bad), bad)

    def test_rejects_other_branches_forks_humans_and_stale_sha(self):
        for env in ({**ENV, "HEAD_BRANCH": "feature/x"}, {**ENV, "HEAD_BRANCH": "ops/op-1234abcd-1; rm -rf"},
                    {**ENV, "HEAD_SHA": "zz"}, {**ENV, "HEAD_REPO": "evil/platform"}):
            self.assertFalse(self.decide(env=env)[0], env)
        self.assertFalse(self.decide(pulls=[dict(PR, user={"login": "joungGo"})])[0])
        self.assertFalse(self.decide(pulls=[dict(PR, head={"ref": BRANCH, "sha": "b" * 40})])[0])
        self.assertFalse(self.decide(pulls=[])[0])


if __name__ == "__main__":
    unittest.main()
