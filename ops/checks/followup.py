#!/usr/bin/env python3
"""후속 작업 대기(ops-agent 6단계-1 C1·C2). .github/workflows/followup.yml의 wait job이 부른다. 표준 라이브러리만 쓴다.

이번 main push에 새로 들어온 후속 요청서(ops/requests/op-<8자리>.json)를 찾고, 요청서의 앞 작업(after)이 가리키는 값 파일을
같은 커밋에서 바꿨으면 그 커밋의 apply 워크플로 run이 끝나기를 60초마다 본다(최대 330번 = 5시간 30분, job 한도 6시간 안).
apply가 없는 앞 작업(loki-volume)은 기다리지 않고 바로 ready다. 끝나면 phase=ready, 못 보면 phase=waiting으로 출력한다. 알림은 다음 job이 ops-gate App으로 ops-exec follow-notify에 보낸다.
여기서는 실행 여부를 판단하지 않는다: ops-exec가 요청서 확인 코드·main·기한·DNS 반영 기록을 플랫폼 API로 다시 본다.
읽기만 한다(GITHUB_TOKEN actions·contents 읽기).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog as c  # noqa: E402

REQUEST_RE = re.compile(r"^ops/requests/(op-[0-9a-f]{8})\.json$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# None: 기다릴 apply 워크플로가 없음(loki-volume은 Argo CD가 반영하고, 정말 커졌는지는 ops-exec disk-grow가 최대 15분 본다)
APPLY_WORKFLOWS = {"dns-apply": ".github/workflows/apply.yml", "loki-volume": None}
POLL_S, POLL_MAX = 60, 330

Get = Callable[[str], Any]


def added_requests(compare: Dict[str, Any]) -> List[Tuple[str, str]]:
    """compare 결과에서 새로 추가된 요청서 (요청 번호, 경로)."""
    out = []
    for f in (compare or {}).get("files") or []:
        m = REQUEST_RE.match(f.get("filename", ""))
        if m and f.get("status") == "added":
            out.append((m.group(1), f["filename"]))
    return out


def apply_run(get: Get, repo: str, workflow: str, sha: str) -> Optional[Dict[str, Any]]:
    """같은 커밋(push)으로 시작한 apply 워크플로 run. 없으면 None."""
    name = workflow.rsplit("/", 1)[-1]
    d = get(f"/repos/{repo}/actions/workflows/{name}/runs?head_sha={sha}&event=push&per_page=10") or {}
    runs = [r for r in d.get("workflow_runs") or [] if r.get("head_sha") == sha and r.get("path") == workflow]
    return min(runs, key=lambda r: r.get("id", 0)) if runs else None


def decide(get: Get, repo: str, sha: str, before: str, cat: Dict[str, Any], read_request: Callable[[str], Optional[str]],
           sleep: Callable[[float], None] = time.sleep, poll_max: int = POLL_MAX) -> Dict[str, str]:
    """출력값 {request_id, apply_run, phase}. 알릴 것이 없으면 빈 dict."""
    if not SHA_RE.match(sha) or not SHA_RE.match(before) or set(before) == {"0"}:
        print("새 브랜치·강제 push 등 비교할 앞 커밋이 없음 → 후속 알림 없음")
        return {}
    compare = get(f"/repos/{repo}/compare/{before}...{sha}") or {}
    reqs = added_requests(compare)
    if len(reqs) != 1:
        print(f"새 후속 요청서 {len(reqs)}개 → 알림 없음(PR당 하나, 값 검사 V6)")
        return {}
    rid, path = reqs[0]
    try:
        spec = json.loads(read_request(path) or "")
    except ValueError:
        spec = None
    after = (cat.get("followups") or {}).get("after") or {}
    if not isinstance(spec, dict) or spec.get("request_id") != rid or spec.get("after") not in after:
        print(f"{rid}: 요청서 형식이 맞지 않음 → 알림 없음")
        return {}
    surface = after[spec["after"]]
    changed = {f.get("filename") for f in compare.get("files") or []}
    workflow = APPLY_WORKFLOWS.get(spec["after"])
    if surface in changed and spec["after"] in APPLY_WORKFLOWS and workflow is None:
        print(f"{rid}: {surface}는 기다릴 apply가 없음 → 바로 ready")
        return {"request_id": rid, "apply_run": "0", "phase": "ready"}
    if surface not in changed or not workflow:
        print(f"{rid}: 같은 커밋에서 {surface}가 바뀌지 않음 → 대기 넘김(ops-exec가 기한 뒤 만료 알림)")
        return {"request_id": rid, "apply_run": "0", "phase": "waiting"}
    run: Optional[Dict[str, Any]] = None
    for i in range(poll_max):
        run = apply_run(get, repo, workflow, sha)
        if run and run.get("status") == "completed":
            print(f"{rid}: apply run {run['id']} 끝남({run.get('conclusion')}) → ready")
            return {"request_id": rid, "apply_run": str(run["id"]), "phase": "ready"}
        if i + 1 < poll_max:
            sleep(POLL_S)
    print(f"{rid}: {poll_max}분 안에 apply run이 끝나지 않음 → 대기 넘김")
    return {"request_id": rid, "apply_run": str((run or {}).get("id") or 0), "phase": "waiting"}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["wait"])
    ap.add_argument("--sha", required=True)
    ap.add_argument("--before", required=True)
    a = ap.parse_args(argv)
    import gh
    repo = os.environ["GITHUB_REPOSITORY"]
    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        print("::error::다시 실행은 받지 않는다(후속 알림은 push 한 번에 한 번)")
        return 1
    out = decide(gh.get, repo, a.sha, a.before, c.load(), lambda p: gh.file_at(repo, p, a.sha))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            for k, v in out.items():
                fh.write(f"{k}={v}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
