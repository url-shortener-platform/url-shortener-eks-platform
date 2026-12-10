"""ops-automerge 판정 시험(네트워크 없음). 조건 하나라도 어긋나면 병합 대상이 0건이어야 한다."""
from __future__ import annotations

import base64
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import automerge_gate as ag  # noqa: E402
import catalog as c  # noqa: E402
import ruleset_compare as rc  # noqa: E402

REPO = "org/platform"
BOT = "url-shortener-hermes-pr[bot]"
SHA = "b" * 40
BRANCH = "ops/op-1234abcd-1796351617"
OPEN_FILE = "ops/surface/prod/open/app.json"
OWNED_FILE = "terraform/surface.auto.tfvars.json"
CODEOWNERS = (c.ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")


def run(i, name, concl):
    return {"id": i, "name": name, "status": "completed", "conclusion": concl}


ALL_OK = [run(1, "ops-scope", "success"), run(2, "ops-check", "success"), run(3, "C03 Main PR Gate", "success"),
          run(4, ag.COST_RUN, "skipped")]

RULES_OK = [
    {"type": "pull_request", "parameters": {"require_code_owner_review": True, "dismiss_stale_reviews_on_push": True,
                                            "required_approving_review_count": 0}},
    {"type": "required_status_checks", "parameters": {"required_status_checks": [
        {"context": n, "integration_id": 15368} for n in ("ops-scope", "ops-check", "C03 Main PR Gate")]}},
    {"type": "update", "parameters": {"update_allows_fetch_and_merge": False}},
]


def pr(number=70, base="lock-test", login=BOT, branch=BRANCH, sha=SHA, repo=REPO):
    return {"number": number, "state": "open", "draft": False, "user": {"login": login},
            "base": {"ref": base}, "head": {"ref": branch, "sha": sha, "repo": {"full_name": repo}}}


class Fake:
    def __init__(self, pulls, files=(OPEN_FILE,), runs=ALL_OK, rules=RULES_OK, codeowners=CODEOWNERS, errors=(),
                 cost_annotations=(), behind=0, approval="success"):
        self.pulls, self.files, self.runs, self.rules = list(pulls), list(files), runs, rules
        self.approval = approval
        self.codeowners, self.errors, self.cost = codeowners, list(errors), list(cost_annotations)
        self.behind = behind

    def get(self, path):
        if path.startswith(f"/repos/{REPO}/rules/branches/"):
            return self.rules
        if path.startswith(f"/repos/{REPO}/pulls?"):
            return self.pulls
        if path.startswith(f"/repos/{REPO}/pulls/") and "/files?" in path:
            return [{"filename": f} for f in self.files] if "page=1" in path else []
        if path == f"/repos/{REPO}/commits/{SHA}/check-runs?per_page=100":
            return {"check_runs": self.runs}
        if path == f"/repos/{REPO}/commits/{SHA}/status":
            return {"statuses": [{"context": "ops-approval", "state": self.approval}] if self.approval else []}
        if path.startswith(f"/repos/{REPO}/check-runs/") and path.endswith("/annotations?per_page=50"):
            return self.cost
        if path.startswith(f"/repos/{REPO}/contents/.github%2FCODEOWNERS") or path.startswith(f"/repos/{REPO}/contents/.github/CODEOWNERS"):
            return {"content": base64.b64encode(self.codeowners.encode()).decode()}
        if path.startswith(f"/repos/{REPO}/codeowners/errors"):
            return {"errors": self.errors}
        if path.startswith(f"/repos/{REPO}/compare/") and path.endswith(f"...{SHA}"):
            return {"behind_by": self.behind} if self.behind is not None else {}
        raise AssertionError(path)


def go(fake, mode="lock-test", event="workflow_run"):
    env = {"OPS_AUTOMERGE": mode, "EVENT_NAME": event, "HEAD_BRANCH": BRANCH, "HEAD_SHA": SHA, "HEAD_REPO": REPO}
    return ag.run(env, REPO, get=fake.get, app_logins=[BOT])


class AutomergeGateTest(unittest.TestCase):
    def test_open_file_pr_with_both_devices_merges(self):
        merges, log, broken = go(Fake([pr()]))
        self.assertEqual(merges, [{"pr": 70, "sha": SHA, "base": "lock-test", "action": "merge"}], log)
        self.assertEqual(broken, [])

    def test_mode_limits_branches(self):
        self.assertEqual(go(Fake([pr()]), mode="off")[0], [])
        self.assertEqual(go(Fake([pr(base="main")]), mode="lock-test")[0], [], "lock-test 모드는 main을 병합하지 않는다")
        self.assertEqual(len(go(Fake([pr(base="main")]), mode="on")[0]), 1)
        self.assertEqual(go(Fake([pr()]), mode="yes")[0], [], "모르는 값은 끔으로 본다")

    def test_owned_or_mixed_files_need_human(self):
        for files in ((OWNED_FILE,), (OPEN_FILE, OWNED_FILE), (OPEN_FILE, ".github/workflows/x.yml")):
            merges, log, _ = go(Fake([pr()], files=files))
            self.assertEqual(merges, [], files)
            self.assertIn("담당자 있는 파일", log[-1])

    def test_not_ai_pr_or_stale_head(self):
        self.assertEqual(go(Fake([pr(login="someone")]))[0], [])
        self.assertEqual(go(Fake([pr(sha="c" * 40)]))[0], [], "PR head가 바뀌면 그 커밋의 run이 판정한다")
        self.assertEqual(go(Fake([pr(repo="fork/platform")]))[0], [])

    def test_checks_and_cost(self):
        bad = [run(1, "ops-scope", "success"), run(2, "ops-check", "failure"), run(3, "C03 Main PR Gate", "success")]
        self.assertEqual(go(Fake([pr()], runs=bad))[0], [])
        cost_run = ALL_OK[:3] + [run(9, ag.COST_RUN, "success")]
        ann = [{"title": "ops-cost", "message": json.dumps({"level": "approve"})}]
        merges, log, _ = go(Fake([pr()], runs=cost_run, cost_annotations=ann))
        self.assertEqual(merges, [])
        self.assertIn("비용 등급 approve", log[-1])
        self.assertEqual(go(Fake([pr()], runs=cost_run, cost_annotations=[]))[0], [], "등급을 못 읽으면 병합 안 함")
        ok = [{"title": "ops-cost", "message": json.dumps({"level": "pass"})}]
        self.assertEqual(len(go(Fake([pr()], runs=cost_run, cost_annotations=ok))[0]), 1)

    def test_ops_approval_status_required(self):
        for state in ("pending", "failure", "error", None):
            merges, log, _ = go(Fake([pr()], approval=state))
            self.assertEqual(merges, [], state)
            self.assertIn(f"ops-approval {state or '없음'}", log[-1])
        self.assertEqual(len(go(Fake([pr()], approval="success"))[0]), 1)

    def test_missing_device_blocks_and_marks_broken(self):
        for drop in ("pull_request", "required_status_checks", "update"):
            rules = [r for r in RULES_OK if r["type"] != drop]
            merges, log, broken = go(Fake([pr()], rules=rules))
            self.assertEqual((merges, broken), ([], ["lock-test"]), drop)
        unpinned = [RULES_OK[0], {"type": "required_status_checks", "parameters": {"required_status_checks": [
            {"context": n} for n in ("ops-scope", "ops-check", "C03 Main PR Gate")]}}, RULES_OK[2]]
        self.assertEqual(go(Fake([pr()], rules=unpinned))[2], ["lock-test"], "출처를 고정하지 않은 검사는 장치로 치지 않는다")
        no_dismiss = [{"type": "pull_request", "parameters": {"require_code_owner_review": True}}] + RULES_OK[1:]
        self.assertEqual(go(Fake([pr()], rules=no_dismiss))[2], ["lock-test"])

    def test_codeowners_errors_or_unknown_pattern(self):
        self.assertEqual(go(Fake([pr()], errors=[{"line": 1}]))[0], [])
        self.assertEqual(go(Fake([pr()], codeowners="* @org/ops-admins\n/ops/**/open/\n"))[0], [], "모르는 모양은 병합 안 함")

    def test_codeowners_last_match_wins(self):
        rules = ag.codeowners_rules(CODEOWNERS)
        self.assertEqual(ag.owners_for(OPEN_FILE, rules), [])
        self.assertEqual(ag.owners_for("ops/requests/x.json", rules), [])
        self.assertTrue(ag.owners_for(OWNED_FILE, rules), "값 파일은 담당자 있음(2단계-7부터 승인자 팀 공동)")
        self.assertEqual(ag.owners_for("ops/surface/prod/owned/x.yaml", rules), ["@url-shortener-platform/ops-admins"])

    def test_behind_pr_is_updated_not_merged(self):
        merges, log, broken = go(Fake([pr()], behind=2))
        self.assertEqual(merges, [{"pr": 70, "sha": SHA, "base": "lock-test", "action": "update"}], log)
        self.assertIn("뒤처짐", log[-1])
        self.assertEqual(go(Fake([pr()], behind=None))[0], [], "비교 결과를 못 읽으면 아무것도 안 함")
        self.assertEqual(go(Fake([pr()], files=(OWNED_FILE,), behind=2))[0], [], "승인 필요 PR은 갱신도 안 함")
        bad = [run(1, "ops-scope", "success"), run(2, "ops-check", "failure"), run(3, "C03 Main PR Gate", "success")]
        self.assertEqual(go(Fake([pr()], runs=bad, behind=2))[0], [], "검사 실패 PR은 갱신도 안 함")
        rules = [r for r in RULES_OK if r["type"] != "update"]
        self.assertEqual(go(Fake([pr()], rules=rules, behind=2))[0], [], "장치가 빠지면 갱신도 안 함")

    def test_schedule_scans_open_ai_prs(self):
        human = pr(number=71, branch="feature/x")
        merges, log, _ = go(Fake([pr(), human]), event="schedule")
        self.assertEqual([m["pr"] for m in merges], [70])

    def test_open_surface_is_codeowner_free_and_valid(self):
        cat = c.load()
        self.assertEqual(cat["surfaces"][OPEN_FILE]["approval"], "none")
        owner = [s for s, spec in cat["surfaces"].items() if spec.get("approval") != "none"]
        self.assertIn(OWNED_FILE, owner)
        self.assertEqual(ag.owned_files(list(cat["surfaces"]), CODEOWNERS), owner,
                         "카탈로그 approval과 CODEOWNERS 담당자가 맞아야 한다(owner 값 파일은 담당자 있음, none은 없음)")
        data = json.loads((c.ROOT / OPEN_FILE).read_text(encoding="utf-8"))
        self.assertEqual(c.validate(c.schema_for(cat, OPEN_FILE), data), [])

    def test_codeowners_404_falls_through(self):
        def get(path):
            raise urllib.error.HTTPError(path, 404, "nf", None, None)
        self.assertIsNone(ag.read_codeowners_with(get, REPO)("main"))

    def test_ruleset_files_have_both_devices(self):
        for b in ("lock-test", "main"):
            rules = []
            for name in (f"ops-main.{b}.json", f"ops-lock.{b}.json"):
                rs = json.loads((c.ROOT / "ops" / "rulesets" / name).read_text(encoding="utf-8"))
                self.assertEqual(rs["conditions"]["ref_name"]["include"], [f"refs/heads/{b}"])
                rules += rs["rules"]
            self.assertEqual(ag.device_gaps(rules), [], b)
            main_rs = json.loads((c.ROOT / "ops" / "rulesets" / f"ops-main.{b}.json").read_text(encoding="utf-8"))
            self.assertEqual(main_rs["bypass_actors"], [], "ops-main은 우회 없음")
            lock = json.loads((c.ROOT / "ops" / "rulesets" / f"ops-lock.{b}.json").read_text(encoding="utf-8"))
            self.assertTrue(all(a["bypass_mode"] == "pull_request" for a in lock["bypass_actors"]), "우회는 PR에서만")

    def test_approver_team_owns_only_value_files(self):
        """2단계-7: 승인자 팀은 값 파일만 공동 담당. 코드·workflow·CODEOWNERS는 관리자 팀만."""
        admins, approvers = "@url-shortener-platform/ops-admins", "@url-shortener-platform/ops-approvers"
        rules = ag.codeowners_rules(CODEOWNERS)
        with_approvers = [pat for pat, who in rules if approvers in who]
        self.assertEqual(with_approvers, ["/" + OWNED_FILE])
        self.assertEqual(ag.owners_for(OWNED_FILE, rules), [admins, approvers])
        for f in (".github/CODEOWNERS", ".github/workflows/ops-automerge.yml", "ops/checks/automerge_gate.py",
                  "ops/rulesets/ops-lock.main.json", "ops/catalog.yaml"):
            self.assertEqual(ag.owners_for(f, rules), [admins], f)
        self.assertEqual(ag.owned_files([OWNED_FILE, OPEN_FILE], CODEOWNERS), [OWNED_FILE], "값 파일은 자동 병합 안 함")

    def test_lock_bypass_is_admin_merge_app_and_approver_team(self):
        for b in ("lock-test", "main"):
            lock = json.loads((c.ROOT / "ops" / "rulesets" / f"ops-lock.{b}.json").read_text(encoding="utf-8"))
            got = sorted((a["actor_type"], a["actor_id"]) for a in lock["bypass_actors"])
            self.assertEqual(got, [("Integration", 6041217), ("RepositoryRole", 5), ("Team", 20987998)], b)

    def test_main_and_lock_test_rulesets_differ_only_in_branch(self):
        for kind in rc.KINDS:
            m = json.loads((rc.RULESETS / f"{kind}.main.json").read_text(encoding="utf-8"))
            t = json.loads((rc.RULESETS / f"{kind}.lock-test.json").read_text(encoding="utf-8"))
            t["conditions"]["ref_name"]["include"] = ["refs/heads/main"]
            self.assertEqual(rc.diff(m, t), [], kind)

    def test_ruleset_compare_ignores_bypass_order_but_not_content(self):
        ref = json.loads((rc.RULESETS / "ops-lock.main.json").read_text(encoding="utf-8"))
        api = json.loads(json.dumps(ref))
        api["id"], api["name"] = 1, "다른 이름"
        api["bypass_actors"].reverse()
        self.assertEqual(rc.diff(ref, api), [])
        api["bypass_actors"][0]["bypass_mode"] = "always"
        self.assertEqual(len(rc.diff(ref, api)), 1)
        api = json.loads(json.dumps(ref))
        api["id"], api["rules"] = 1, []
        listing = [{"id": 1}]

        def get(path):
            return listing if path.endswith("/rulesets?per_page=100") else api
        self.assertTrue(rc.compare_branch("main", REPO, get), "규칙이 빠진 룰셋은 같지 않음")


if __name__ == "__main__":
    unittest.main()
