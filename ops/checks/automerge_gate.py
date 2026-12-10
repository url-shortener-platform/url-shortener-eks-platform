#!/usr/bin/env python3
"""ops-automerge 판정(ops-agent 설계 G3·결정 5, 2단계-6). 조건을 모두 갖춘 AI 값 PR만 병합 대상으로 낸다.

workflow_run(검사 workflow가 끝날 때)과 예약 실행(15분, 놓친 PR 다시 보기·장치 점검)에서 main의 이 파일로 돈다.
PR 코드는 받지 않고 PR 정보·파일 목록·check run·브랜치 규칙만 API로 읽는다. 병합은 workflow가 ops-merge 토큰으로 head SHA를 지정해 한다.

병합 대상(하나라도 어긋나면 병합 0회):
  1. OPS_AUTOMERGE가 대상 브랜치를 허용(off: 없음, lock-test: lock-test만, on: main·lock-test)
  2. AI App(hermes-pr)이 같은 저장소의 ops/op-… 브랜치로 연 열린 PR이고, 판정한 커밋이 PR의 최신 커밋
  3. 필수 검사(ops-scope·ops-check·C03 Main PR Gate) 모두 성공, 비용 등급이 통과(승인 필요·거절이 아님)
     본인 승인 검사 상태 ops-approval도 success(2단계-8-6. ops-exec가 ops-approval App으로 쓰고, 룰셋이 출처를 고정)
  4. 바뀐 파일이 모두 CODEOWNERS 담당자 없는 경로(대상 브랜치의 CODEOWNERS), CODEOWNERS 오류 0건
  5. 대상 브랜치 규칙에 두 장치가 모두 켜져 있음: 코드 소유자 승인·새 push에 승인 취소·필수 검사 출처 고정(ops-main),
     직접 push 차단(ops-lock). 장치가 빠졌으면 병합 0회이고 실행을 실패로 표시한다(사용자에게 알림).
  6. PR이 대상 브랜치 최신을 포함(뒤처지지 않음). 뒤처졌으면 병합 대신 갱신(update-branch, expected_head_sha 지정)만 한다.
     갱신 커밋에 검사가 다시 돌고, 그 검사가 끝나면 이 판정이 다시 돈다(필수 검사가 최신 base 기준이므로).
출력(GITHUB_OUTPUT): merges=<JSON [{pr, sha, base, action}]>(action: merge|update), count=<n>.
환경: GITHUB_TOKEN(읽기), GITHUB_REPOSITORY, OPS_AUTOMERGE, EVENT_NAME, HEAD_BRANCH·HEAD_SHA·HEAD_REPO(workflow_run일 때).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog as c  # noqa: E402
import gh  # noqa: E402
import notify_gate as ng  # noqa: E402

ACTIONS_APP_ID = 15368            # 필수 검사 출처(GitHub Actions)
COST_RUN = "비용 검사(Infracost)"  # ops-check의 비용 job. ops-cost annotation에 등급이 있다
APPROVAL_CONTEXT = "ops-approval"   # 본인 승인 필수 검사(커밋 상태, 2단계-8-6)
MODES = {"off": (), "lock-test": ("lock-test",), "on": ("main", "lock-test")}
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")

Get = Callable[[str], Any]


# ---------- CODEOWNERS ----------
def codeowners_rules(text: str) -> List[Tuple[str, List[str]]]:
    rules = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            parts = line.split()
            rules.append((parts[0], parts[1:]))
    return rules


def co_match(path: str, pattern: str) -> bool:
    """이 저장소 CODEOWNERS가 쓰는 모양만 판정한다: `*`, `/폴더/`, `/파일`. 다른 모양은 알 수 없어 예외(병합 안 함)."""
    if pattern == "*":
        return True
    if not pattern.startswith("/") or any(ch in pattern for ch in "*?[]!\\"):
        raise ValueError(f"판정하지 않는 CODEOWNERS 모양: {pattern}")
    p = pattern[1:]
    return path.startswith(p) if p.endswith("/") else path == p


def owners_for(path: str, rules: List[Tuple[str, List[str]]]) -> List[str]:
    owners: List[str] = []
    for pattern, who in rules:  # 마지막으로 맞는 줄이 이긴다
        if co_match(path, pattern):
            owners = who
    return owners


def owned_files(files: List[str], codeowners: str) -> List[str]:
    rules = codeowners_rules(codeowners)
    return [f for f in files if owners_for(f, rules)]


# ---------- 두 장치 ----------
def device_gaps(rules: List[Dict[str, Any]]) -> List[str]:
    """브랜치 규칙(GET /rules/branches/{b})에서 빠진 장치 목록. 비어 있으면 두 장치 모두 켜짐."""
    gaps = []
    prs = [r.get("parameters") or {} for r in rules if r.get("type") == "pull_request"]
    if not any(p.get("require_code_owner_review") for p in prs):
        gaps.append("코드 소유자 승인(ops-main)")
    if not any(p.get("dismiss_stale_reviews_on_push") for p in prs):
        gaps.append("새 push에 승인 취소(ops-main)")
    pinned = set()
    for r in rules:
        if r.get("type") == "required_status_checks":
            for chk in (r.get("parameters") or {}).get("required_status_checks") or []:
                if chk.get("integration_id") == ACTIONS_APP_ID:
                    pinned.add(chk.get("context"))
    missing = [n for n in ng.REQUIRED if n not in pinned]
    if missing:
        gaps.append("필수 검사 출처 고정(ops-main): " + ", ".join(missing))
    if not any(r.get("type") == "update" for r in rules):
        gaps.append("직접 push 차단(ops-lock)")
    return gaps


# ---------- 비용 등급 ----------
def cost_level(get: Get, repo: str, check_runs: List[Dict[str, Any]]) -> str:
    """비용 job이 없거나 건너뛰었으면 pass(terraform 값이 아님). 있으면 annotation의 level, 읽지 못하면 unknown."""
    run = ng.latest_runs(check_runs).get(COST_RUN)
    if not run or run.get("conclusion") == "skipped":
        return "pass"
    for a in get(f"/repos/{repo}/check-runs/{run['id']}/annotations?per_page=50") or []:
        if a.get("title") == "ops-cost":
            try:
                return str(json.loads(a.get("message") or "{}").get("level") or "unknown")
            except ValueError:
                return "unknown"
    return "unknown"


# ---------- PR 하나 ----------
def judge_pr(get: Get, repo: str, pr: Dict[str, Any], sha: str, app_logins: List[str], mode: str,
             read_codeowners: Callable[[str], Optional[str]]) -> Tuple[Optional[str], str]:
    """(할 일 merge|update|None, 이유)."""
    base = (pr.get("base") or {}).get("ref", "")
    head = pr.get("head") or {}
    if base not in MODES.get(mode, ()):
        return None, f"OPS_AUTOMERGE={mode}에서는 {base} 대상 병합 안 함"
    if pr.get("state") != "open" or pr.get("draft"):
        return None, "열린 PR이 아님"
    if (pr.get("user") or {}).get("login") not in app_logins:
        return None, "AI App이 연 PR이 아님(사람 PR은 CODEOWNERS 승인 뒤 사람이 병합)"
    if not ng.BRANCH_RE.match(head.get("ref", "")) or (head.get("repo") or {}).get("full_name") != repo:
        return None, "AI 값 PR 브랜치가 아님"
    if head.get("sha") != sha:
        return None, "PR head가 더 새 커밋으로 바뀜"
    runs = (get(f"/repos/{repo}/commits/{sha}/check-runs?per_page=100") or {}).get("check_runs") or []
    overall = ng.judge(runs)
    if overall != "passed":
        return None, f"필수 검사 {overall or '진행 중'}"
    approval = approval_state(get, repo, sha)
    if approval != "success":
        return None, f"{APPROVAL_CONTEXT} {approval or '없음'}"
    level = cost_level(get, repo, runs)
    if level != "pass":
        return None, f"비용 등급 {level}(통과가 아니면 사람 승인·병합)"
    files = gh_files(get, repo, int(pr["number"]))
    if not files:
        return None, "바뀐 파일 없음"
    text = read_codeowners(base)
    if text is None:
        return None, "CODEOWNERS를 읽지 못함"
    try:
        owned = owned_files(files, text)
    except ValueError as e:
        return None, str(e)
    if owned:
        return None, "담당자 있는 파일 포함(승인 필요): " + ", ".join(owned[:5])
    errs = (get(f"/repos/{repo}/codeowners/errors?ref={urllib.parse.quote(base)}") or {}).get("errors")
    if errs:
        return None, f"CODEOWNERS 오류 {len(errs)}건"
    cmp = get(f"/repos/{repo}/compare/{urllib.parse.quote(base)}...{sha}") or {}
    behind = cmp.get("behind_by")
    if not isinstance(behind, int):
        return None, "대상 브랜치와 비교하지 못함"
    if behind > 0:
        return "update", f"대상 브랜치보다 {behind}커밋 뒤처짐 → 갱신(검사가 다시 돈 뒤 병합 판정)"
    return "merge", "병합 대상"


def approval_state(get: Get, repo: str, sha: str) -> Optional[str]:
    """커밋의 ops-approval 최신 상태(success|pending|failure|error), 없으면 None."""
    for s in (get(f"/repos/{repo}/commits/{sha}/status") or {}).get("statuses") or []:
        if s.get("context") == APPROVAL_CONTEXT:
            return s.get("state")
    return None


def gh_files(get: Get, repo: str, number: int) -> List[str]:
    out: List[str] = []
    for page in range(1, 31):
        batch = get(f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}") or []
        out += [f.get("filename", "") for f in batch]
        if len(batch) < 100:
            break
    return out


def read_codeowners_with(get: Get, repo: str) -> Callable[[str], Optional[str]]:
    def read(ref: str) -> Optional[str]:
        for p in CODEOWNERS_PATHS:  # GitHub가 찾는 순서
            try:
                text = _file_via(get, repo, p, ref)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    continue
                return None
            except Exception:
                return None
            if text is not None:
                return text
        return None
    return read


def _file_via(get: Get, repo: str, path: str, ref: str) -> Optional[str]:
    import base64
    d = get(f"/repos/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref)}")
    if not d:
        return None
    return base64.b64decode(d.get("content", "")).decode("utf-8")


# ---------- 전체 ----------
def run(env: Dict[str, str], repo: str, get: Get = gh.get, app_logins: Optional[List[str]] = None) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """(병합·갱신 대상, 기록 줄, 장치가 빠진 브랜치)."""
    mode = env.get("OPS_AUTOMERGE", "off")
    if mode not in MODES:
        return [], [f"OPS_AUTOMERGE 값 {mode!r}을 모름 → 병합 안 함"], []
    bases = MODES[mode]
    if not bases:
        return [], ["OPS_AUTOMERGE=off → 병합 안 함"], []
    logins = app_logins or []
    log, merges, broken = [], [], []
    gaps_by_base = {}
    for b in bases:
        gaps_by_base[b] = device_gaps(get(f"/repos/{repo}/rules/branches/{urllib.parse.quote(b)}?per_page=100") or [])
        if gaps_by_base[b]:
            broken.append(b)
            log.append(f"{b}: 장치 빠짐 → 이 브랜치 병합 0회: " + "; ".join(gaps_by_base[b]))
    read_co = read_codeowners_with(get, repo)
    owner = repo.split("/")[0]
    if env.get("EVENT_NAME") == "workflow_run":
        branch, sha = env.get("HEAD_BRANCH", ""), env.get("HEAD_SHA", "")
        if not ng.BRANCH_RE.match(branch) or not ng.SHA_RE.match(sha) or env.get("HEAD_REPO") != repo:
            return [], log + ["AI 값 PR 브랜치·커밋이 아님"], broken
        pulls = get(f"/repos/{repo}/pulls?state=open&head={urllib.parse.quote(owner + ':' + branch)}&per_page=5") or []
        cands = [(p, sha) for p in pulls if (p.get("head") or {}).get("ref") == branch]
    else:  # 예약·수동: 열린 AI PR을 모두 다시 본다(놓친 workflow_run)
        pulls = []
        for b in bases:
            pulls += get(f"/repos/{repo}/pulls?state=open&base={urllib.parse.quote(b)}&per_page=50") or []
        cands = [(p, (p.get("head") or {}).get("sha", "")) for p in pulls if ng.BRANCH_RE.match((p.get("head") or {}).get("ref", ""))]
    for pr, sha in cands:
        base = (pr.get("base") or {}).get("ref", "")
        if base in broken:
            log.append(f"PR #{pr.get('number')}: {base} 장치 빠짐 → 병합 안 함")
            continue
        action, why = judge_pr(get, repo, pr, sha, logins, mode, read_co)
        log.append(f"PR #{pr.get('number')}({base}): {why}")
        if action:
            merges.append({"pr": int(pr["number"]), "sha": sha, "base": base, "action": action})
    return merges, log, broken


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    logins = (c.load().get("scope") or {}).get("app_logins") or []
    merges, log, broken = run(dict(os.environ), repo, app_logins=logins)
    for line in log:
        print("ops-automerge: " + line)
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as fh:
        fh.write(f"merges={json.dumps(merges)}\ncount={len(merges)}\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write("## ops-automerge\n\n" + "\n".join(f"- {x}" for x in log) + "\n")
    if broken:
        print("::error title=ops-automerge::장치가 빠진 브랜치 " + ", ".join(broken) + " — 자동 병합 0회. 사용자가 OPS_AUTOMERGE를 끄고 확인할 것")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
