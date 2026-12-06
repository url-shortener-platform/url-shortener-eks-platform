#!/usr/bin/env python3
"""ops-scope: PR의 작성자·base·바뀐 경로를 카탈로그 범위와 대조한다(설계 G1).

pull_request에서 base.sha 쪽 코드로 돌고, PR 코드는 받지도 실행하지도 않는다(파일 목록만 API로 읽음).
규칙 S1 작성자, S2 base, S3 허용 경로, S4 금지 경로, S5 삭제·이름 변경, S6 운영 반영(승격) PR.
S6(2단계-8-3 G2): head가 promote/op-<요청번호 8자리>-<커밋 7자리>인 AI App PR은 dev에서 검증된 커밋을 main으로 올리는 승격 PR이다.
  base는 main, head 커밋은 이름의 7자리로 시작하고 dev 브랜치에 들어 있어야 한다(dev 밖 커밋을 main에 넣지 못하게).
  경로는 dev·main 허용 경로 안이어야 하고 금지 경로(S4)는 그대로 막는다. 삭제·이름 변경(S5)은 main 값 파일에만 적용한다.
S7(2단계-8-3 G2): head가 sync/op-<요청번호 8자리>-<커밋 7자리>인 AI App PR은 main을 dev에 맞추는 PR이다(승격 PR이 최신 main을
  포함하게). base는 dev, head 커밋은 이름의 7자리로 시작하고 main 브랜치에 들어 있어야 한다. 내용은 이미 main 검토를 거쳤으므로
  경로 규칙(S3·S4·S5)은 보지 않는다.
사람이 연 PR은 범위 검사를 하지 않고 통과시킨다(CODEOWNERS 승인으로 다룸, 결정 5 규칙 ①: 자동 병합은 AI App PR만).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog as c  # noqa: E402

Finding = Dict[str, Any]
PROMOTE_RE = re.compile(r"^promote/(op-[0-9a-f]{8})-([0-9a-f]{7})$")
SYNC_RE = re.compile(r"^sync/(op-[0-9a-f]{8})-([0-9a-f]{7})$")


def judge(cat: Dict[str, Any], pr: Dict[str, Any], files: List[Dict[str, Any]],
          on_dev: Optional[bool] = None, on_main: Optional[bool] = None) -> Tuple[str, List[Finding]]:
    """돌려줌: (종류, 거절 목록). 종류는 app(AI App PR)·human(사람 PR).
    on_dev: 승격 PR이면 head 커밋이 dev에 들어 있는지, on_main: 맞추기 PR이면 head 커밋이 main에 들어 있는지
    (main()이 GitHub compare로 확인해 넘긴다)."""
    sc = cat["scope"]
    login = ((pr.get("user") or {}).get("login") or "")
    base = ((pr.get("base") or {}).get("ref") or "")
    head = ((pr.get("head") or {}).get("ref") or "")
    head_repo = (((pr.get("head") or {}).get("repo") or {}).get("full_name") or "")
    base_repo = (((pr.get("base") or {}).get("repo") or {}).get("full_name") or "")
    if login not in (sc.get("app_logins") or []):
        return "human", []
    out: List[Finding] = []
    if head_repo != base_repo:
        out.append(c.finding("S1", "head.repo", "AI App PR은 같은 저장소 브랜치에서만 연다", base_repo))
    allowed = (sc.get("allowed") or {}).get(base)
    if allowed is None:
        out.append(c.finding("S2", "base", f"AI App이 PR을 낼 수 없는 base: {base}", sorted(sc["allowed"])))
        allowed = []
    if head.startswith("sync/"):
        m = SYNC_RE.match(head)
        sha = ((pr.get("head") or {}).get("sha") or "")
        if base != "dev":
            out.append(c.finding("S7", "base", "맞추기 PR의 base는 dev만", ["dev"]))
        if not m:
            out.append(c.finding("S7", "head", "맞추기 브랜치 이름은 sync/op-<요청번호 8자리>-<커밋 7자리>", None))
        elif not sha.startswith(m.group(2)):
            out.append(c.finding("S7", "head", "맞추기 브랜치 이름의 커밋과 PR head 커밋이 다름", None))
        if on_main is not True:
            out.append(c.finding("S7", "head.sha", "head 커밋이 main 브랜치에 없음(main에 있는 커밋만 dev에 맞춘다)", None))
        return "app", out
    promote = head.startswith("promote/")
    value_paths = (sc.get("allowed") or {}).get("main") or []
    if promote:
        m = PROMOTE_RE.match(head)
        sha = ((pr.get("head") or {}).get("sha") or "")
        if base != "main":
            out.append(c.finding("S6", "base", "승격 PR의 base는 main만", ["main"]))
        if not m:
            out.append(c.finding("S6", "head", "승격 브랜치 이름은 promote/op-<요청번호 8자리>-<커밋 7자리>", None))
        elif not sha.startswith(m.group(2)):
            out.append(c.finding("S6", "head", "승격 브랜치 이름의 커밋과 PR head 커밋이 다름(승격 뒤 커밋을 더 얹지 않는다)", None))
        if on_dev is not True:
            out.append(c.finding("S6", "head.sha", "head 커밋이 dev 브랜치에 없음(dev에서 검증된 커밋만 승격)", None))
        allowed = list((sc.get("allowed") or {}).get("dev") or []) + list(value_paths)
    for f in files:
        name = f.get("filename", "")
        status = f.get("status", "")
        if c.any_match(name, sc.get("forbidden") or []):
            out.append(c.finding("S4", name, "AI App이 바꿀 수 없는 경로", None))
            continue
        if not c.any_match(name, allowed):
            out.append(c.finding("S3", name, f"base {base}에서 허용되지 않은 경로", allowed))
        if status in ("removed", "renamed") and (not promote or c.any_match(name, value_paths)):
            out.append(c.finding("S5", name, f"값 파일 {('삭제' if status == 'removed' else '이름 변경')} 금지", None))
        prev = f.get("previous_filename")
        if prev and c.any_match(prev, sc.get("forbidden") or []):
            out.append(c.finding("S4", prev, "금지 경로에서 옮겨 온 파일", None))
    return "app", out


def summary(kind: str, out: List[Finding], pr: Dict[str, Any]) -> str:
    lines = ["## ops-scope", ""]
    who = (pr.get("user") or {}).get("login")
    if kind == "human":
        lines.append(f"사람이 연 PR(`{who}`): 범위 검사 대상 아님. 자동 병합 대상도 아니며 CODEOWNERS 승인이 필요하다.")
    elif not out and ((pr.get("head") or {}).get("ref") or "").startswith("sync/"):
        lines.append(f"AI App 맞추기 PR(`{who}`): main에 있는 커밋 `{pr['head']['sha'][:7]}`을 dev에 → 통과")
    elif not out and ((pr.get("head") or {}).get("ref") or "").startswith("promote/"):
        lines.append(f"AI App 승격 PR(`{who}`): dev에 있는 커밋 `{pr['head']['sha'][:7]}`을 main으로, 허용 경로만 → 통과")
    elif not out:
        lines.append(f"AI App PR(`{who}`): base `{pr['base']['ref']}`의 허용 경로만 바꿈 → 통과")
    else:
        lines += [f"AI App PR(`{who}`): 거절 {len(out)}건", "", "| 규칙 | 대상 | 이유 |", "|---|---|---|"]
        lines += [f"| {f['rule']} | `{f['field']}` | {f['reason']} |" for f in out]
    return "\n".join(lines) + "\n"


def main() -> int:
    import gh
    repo = os.environ["GITHUB_REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    cat = c.load()
    pr = gh.pr(repo, number)
    on_dev = on_main = None
    ref = (pr.get("head") or {}).get("ref") or ""
    if ref.startswith("promote/"):
        on_dev = gh.contains(repo, "dev", pr["head"]["sha"])
    if ref.startswith("sync/"):
        on_main = gh.contains(repo, "main", pr["head"]["sha"])
    kind, out = judge(cat, pr, gh.pr_files(repo, number), on_dev, on_main)
    text = summary(kind, out, pr)
    print(text)
    c.emit_findings("ops-scope", out)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)
    res = os.environ.get("OPS_RESULT_FILE")
    if res:
        Path(res).write_text(json.dumps({"check": "ops-scope", "kind": kind, "findings": out}, ensure_ascii=False), "utf-8")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main())
