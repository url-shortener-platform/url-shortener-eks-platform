#!/usr/bin/env python3
"""ops-notify 판정(ops-agent 설계 G5, 2단계-5). AI App이 연 값·승격 PR의 필수 검사가 모두 끝났는지 보고, 끝났으면 판정을 낸다.

workflow_run(main의 workflow 파일)으로 돌며 PR 코드는 받지 않는다. 읽는 것은 PR 정보와 check run 결과뿐이다.
출력(GITHUB_OUTPUT): ready=true|false, request_id, pr, sha, overall(passed|failed|cancelled).
ready=true일 때만 workflow가 ops-gate App으로 ops-exec의 ops-notify를 부른다. 같은 커밋에 여러 번 나와도 ops-exec가 한 번만 알린다.

환경: GITHUB_TOKEN(checks·pull-requests 읽기), GITHUB_REPOSITORY, HEAD_BRANCH, HEAD_SHA, HEAD_REPO(워크플로 run의 head 저장소).
"""
from __future__ import annotations

import os
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog as c  # noqa: E402
import gh  # noqa: E402

REQUIRED = ("ops-scope", "ops-check", "C03 Main PR Gate")  # dev·main 룰셋의 필수 검사와 같다
BRANCH_RE = re.compile(r"^ops/(op-[0-9a-f]{8})-\d{1,12}$")         # 값·되돌리기 PR(자동 병합 판정도 이 형식만 본다)
PROMOTE_RE = re.compile(r"^(?:promote|sync)/(op-[0-9a-f]{8})-[0-9a-f]{7}$")  # 승격·dev 맞추기 PR(2단계-8-3). 알림만, 자동 병합 대상 아님
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
OK_CONCLUSIONS = ("success", "neutral", "skipped")


def latest_runs(check_runs: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """이름마다 가장 최근 run. 같은 커밋에 run이 여럿이면(PR 이벤트가 겹쳐 concurrency가 하나를 취소) 취소되지 않은 것을 먼저 본다."""
    runs: Dict[str, Dict[str, Any]] = {}
    key = lambda r: (r.get("conclusion") != "cancelled", r.get("id", 0))  # noqa: E731
    for r in check_runs:
        if r.get("name") not in runs or key(r) > key(runs[r["name"]]):
            runs[r["name"]] = r
    return runs


def judge(check_runs: List[Dict[str, Any]]) -> Optional[str]:
    """필수 검사가 모두 끝났으면 passed|failed|cancelled, 아니면 None(기다림)."""
    runs = latest_runs(check_runs)
    req = [runs.get(n) for n in REQUIRED]
    if any(r is None or r.get("status") != "completed" for r in req):
        return None
    concl = [r.get("conclusion") for r in req]
    if all(x in OK_CONCLUSIONS for x in concl):
        return "passed"
    if any(x == "cancelled" for x in concl) and not any(x in ("failure", "timed_out", "action_required") for x in concl):
        return "cancelled"
    return "failed"


def decide(env: Dict[str, str], repo: str, get=gh.get, app_logins: Optional[List[str]] = None) -> Tuple[bool, Dict[str, str], str]:
    """(ready, 출력, 이유)."""
    branch, sha, head_repo = env.get("HEAD_BRANCH", ""), env.get("HEAD_SHA", ""), env.get("HEAD_REPO", "")
    m = BRANCH_RE.match(branch) or PROMOTE_RE.match(branch)
    if not m or not SHA_RE.match(sha):
        return False, {}, "AI 값 PR 브랜치·커밋 형식이 아님"
    if head_repo != repo:
        return False, {}, "다른 저장소(fork)의 run"
    owner = repo.split("/")[0]
    pulls = get(f"/repos/{repo}/pulls?state=open&head={urllib.parse.quote(owner + ':' + branch)}&per_page=5")
    pr = next((p for p in pulls or [] if (p.get("head") or {}).get("ref") == branch), None)
    if not pr:
        return False, {}, "열린 PR 없음"
    if (pr.get("user") or {}).get("login") not in (app_logins or []):
        return False, {}, "AI App이 연 PR이 아님"
    if (pr.get("head") or {}).get("sha") != sha:
        return False, {}, "PR head가 더 새 커밋으로 바뀜(그 커밋의 run이 알린다)"
    runs = (get(f"/repos/{repo}/commits/{sha}/check-runs?per_page=100") or {}).get("check_runs") or []
    overall = judge(runs)
    if overall is None:
        return False, {}, "필수 검사가 아직 끝나지 않음"
    return True, {"request_id": m.group(1), "pr": str(pr["number"]), "sha": sha, "overall": overall}, f"판정 {overall}"


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    ready, out, why = decide(dict(os.environ), repo, app_logins=(c.load().get("scope") or {}).get("app_logins") or [])
    print(f"ops-notify: {why}" + (f" · {out['request_id']} PR #{out['pr']}" if ready else ""))
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as fh:
        fh.write(f"ready={'true' if ready else 'false'}\n")
        for k, v in out.items():
            fh.write(f"{k}={v}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
