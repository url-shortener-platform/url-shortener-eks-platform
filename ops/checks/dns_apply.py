#!/usr/bin/env python3
"""DNS apply 관문 판정(ops-agent 4단계-4, T0). .github/workflows/apply.yml이 단계마다 부른다. 표준 라이브러리만 쓴다.

순서: plan(읽기 역할) → 승인 카드 → dns-apply 화면 승인 → 다시 plan·해시 대조 → apply(쓰기 역할) → 결과.
이 파일이 정하는 것:
  expect   이번 push가 바꾼 레코드 이름(before·after 값 파일 비교). plan이 바꾸는 레코드는 정확히 이 이름들이어야 한다.
           거절·만료로 main에 남은 값이 있으면 다음 push의 plan에 섞여 이 대조에서 막힌다(되돌리기 전에는 apply 0회).
  plan     terraform show -json 결과를 정규화해 해시(12자리)를 내고, 레코드 밖 리소스·예상 밖 이름이 있으면 거절한다.
  request  push 커밋을 만든 PR이 AI 값 PR(ops/op-…)이면 요청 번호. 사람 push면 빈 값(카드 없음, 승인은 run 화면에서).
  outcome  run의 job 결과와 승인 기록을 GitHub API로 다시 읽어 결과를 정한다(넘겨받은 값을 믿지 않는다).
  timer    승인 기한이 지나도 apply job이 승인 대기면 run을 취소한다(GitHub 승인 대기는 30일까지 열려 있음).
  verify   apply 뒤 하위 존 권한 네임서버에 직접 물어 바뀐 이름이 기대값과 같은지 본다(4단계-5, 읽기 전용).
           공개 리졸버는 부정 캐시·전파 지연이 있어 쓰지 않는다. 같을 때까지 정해진 시간 다시 묻는다.
출력은 GITHUB_OUTPUT. 레코드 값(별칭 대상 등)은 로그에 쓰지 않고 이름·동작·해시만 쓴다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gh  # noqa: E402

RECORD_TYPE = "aws_route53_record"
ADDRESS_RE = re.compile(r'^aws_route53_record\.(alias|plain)\["([^"]+)"\]$')
BRANCH_RE = re.compile(r"^ops/(op-[0-9a-f]{8})-\d{1,12}$")
AI_LOGINS = ("url-shortener-hermes-pr[bot]",)  # ops/catalog.yaml scope.app_logins와 같다
APPLY_JOB = "apply"
ENVIRONMENT = "dns-apply"
TTL_MIN = 30


# ---------- expect ----------
def records(text: Optional[str]) -> Dict[str, Any]:
    if not text:
        return {}
    data = json.loads(text)
    recs = data.get("dns_records") if isinstance(data, dict) else None
    return recs if isinstance(recs, dict) else {}


def changed_names(before: Dict[str, Any], after: Dict[str, Any]) -> List[str]:
    return sorted(n for n in set(before) | set(after) if before.get(n) != after.get(n))


# ---------- plan ----------
def plan_view(show: Dict[str, Any], expected: Iterable[str]) -> Dict[str, Any]:
    """정규화 해시와 바뀌는 레코드. problems가 비어야 통과."""
    norm, rows, problems, names = [], [], [], set()
    for rc in show.get("resource_changes") or []:
        if rc.get("mode") != "managed":
            continue
        actions = list((rc.get("change") or {}).get("actions") or [])
        if actions == ["no-op"]:
            continue
        addr = str(rc.get("address", ""))
        m = ADDRESS_RE.match(addr)
        if rc.get("type") != RECORD_TYPE or not m:
            problems.append(f"레코드 밖 리소스 변경: {addr}")
            continue
        ch = rc.get("change") or {}
        norm.append({"address": addr, "actions": actions, "before": ch.get("before"), "after": ch.get("after"),
                     "after_unknown": ch.get("after_unknown")})
        names.add(m.group(2))
        rows.append(f"{','.join(actions)} {m.group(2)}")
    exp: Set[str] = set(expected)
    extra, missing = sorted(names - exp), sorted(exp - names)
    if extra:
        problems.append("이번 push에서 바뀌지 않은 레코드가 plan에 있음(거절·만료로 남은 값일 수 있음. 되돌리기 먼저): " + ", ".join(extra))
    if missing and names:
        problems.append("이번 push에서 바뀐 레코드가 plan에 없음: " + ", ".join(missing))
    norm.sort(key=lambda x: x["address"])
    digest = hashlib.sha256(json.dumps(norm, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12] if norm else ""
    return {"digest": digest, "rows": sorted(rows), "problems": problems, "empty": not norm}


# ---------- request ----------
def request_of(pulls: List[Dict[str, Any]]) -> Tuple[str, str]:
    """push 커밋을 만든 병합된 PR 중 AI 값 PR이면 (요청 번호, PR 번호)."""
    for p in pulls or []:
        branch = ((p.get("head") or {}).get("ref")) or ""
        m = BRANCH_RE.match(branch)
        if m and p.get("merged_at") and ((p.get("user") or {}).get("login") in AI_LOGINS) \
                and ((p.get("base") or {}).get("ref")) == "main":
            return m.group(1), str(p.get("number"))
    return "", ""


# ---------- verify ----------
ZONE = "ops.bidservice.store"
VERIFY_TYPES = ("A", "CNAME", "TXT")


def _norm_host(s: str) -> str:
    return s.strip().rstrip(".").lower()


def _txt_join(lines: List[str]) -> List[str]:
    """dig +short TXT 한 줄('"ab" "cd"')을 값 하나로 잇는다."""
    out = []
    for line in lines:
        parts = re.findall(r'"((?:[^"\\]|\\.)*)"', line)
        out.append("".join(parts) if parts else line.strip())
    return out


def record_ok(want: Optional[Dict[str, Any]], answers: Dict[str, List[str]]) -> bool:
    """want=None이면 지운 이름: 세 종류 모두 답이 없어야 한다. A(별칭)는 대상 주소를 모르니 답이 있으면 맞다."""
    if want is None:
        return not any(answers.get(t) for t in VERIFY_TYPES)
    typ, got = want.get("type"), answers.get(want.get("type"), [])
    if typ == "A":
        return bool(got)
    if typ == "CNAME":
        return [_norm_host(g) for g in got] == [_norm_host(str(want.get("value", "")))]
    if typ == "TXT":
        return _txt_join(got) == [str(want.get("value", ""))]
    return False


def verify_names(names: List[str], after: Dict[str, Any], ask, sleep=time.sleep, clock=time.time,
                 deadline_s: int = 300, every_s: int = 15) -> Tuple[bool, List[str]]:
    """(모두 맞음, 아직 다른 이름들). ask(fqdn, type) → 답 목록."""
    end = clock() + deadline_s
    left = list(names)
    while True:
        left = [n for n in left
                if not record_ok(after.get(n), {t: ask(f"{n}.{ZONE}", t) for t in
                                                (VERIFY_TYPES if after.get(n) is None else (after[n].get("type"),))})]
        if not left or clock() >= end:
            return not left, left
        sleep(every_s)


def _dig(server: Optional[str], fqdn: str, typ: str) -> List[str]:
    cmd = ["dig", "+short", "+time=3", "+tries=2"] + (["+norecurse", f"@{server}"] if server else []) + [fqdn, typ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    return [l for l in r.stdout.splitlines() if l.strip() and not l.startswith(";")]


def authoritative_ns() -> Optional[str]:
    ns = sorted(_norm_host(x) for x in _dig(None, ZONE, "NS"))
    return ns[0] if ns else None


# ---------- outcome ----------
def outcome_of(plan_result: str, apply_result: str, approvals: List[Dict[str, Any]], empty: bool,
               until_epoch: int, now_epoch: int, reason: str = "", verified: str = "true") -> str:
    """applied·applied_unverified·rejected·expired·refused·failed·noop. reason은 apply job이 멈춘 이유(expired·stopped·rerun·digest·apply).
    verified는 verify job 결과("true"면 권한 서버에서 확인됨)."""
    states = {a.get("state") for a in approvals or [] if ENVIRONMENT in [e.get("name") for e in a.get("environments") or []]}
    if plan_result != "success":
        return "refused"
    if empty:
        return "noop"
    if "rejected" in states:
        return "rejected"
    if apply_result == "success":
        return "applied" if verified == "true" else "applied_unverified"
    if "approved" in states:
        return "expired" if reason == "expired" else "failed"   # 늦은 클릭은 만료, 해시 불일치·apply 실패는 실패
    if apply_result in ("cancelled", "skipped", "") or (until_epoch and now_epoch > until_epoch):
        return "expired"
    return "failed"


# ---------- GitHub API ----------
def _call(method: str, path: str) -> Tuple[int, Any]:
    req = urllib.request.Request(gh.API + path, method=method)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            return r.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        return e.code, None


def job_status(repo: str, run_id: str, name: str) -> Tuple[str, str]:
    jobs = gh.get(f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page=50").get("jobs") or []
    for j in jobs:
        if j.get("name") == name:
            return str(j.get("status") or ""), str(j.get("conclusion") or "")
    return "", ""


def out(**kv: Any) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    lines = [f"{k}={v}" for k, v in kv.items()]
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


def fail(msg: str) -> int:
    print(f"::error::{msg}")
    return 1


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("expect"); e.add_argument("--before", required=True); e.add_argument("--after", required=True)
    p = sub.add_parser("plan"); p.add_argument("--show", required=True); p.add_argument("--expected", required=True)
    p.add_argument("--want", default="")
    sub.add_parser("request").add_argument("--sha", required=True)
    o = sub.add_parser("outcome"); o.add_argument("--plan", required=True); o.add_argument("--apply", default="")
    o.add_argument("--empty", default="false"); o.add_argument("--until", default="0")
    o.add_argument("--reason", default="")
    o.add_argument("--verified", default="true")
    v = sub.add_parser("verify"); v.add_argument("--after", required=True); v.add_argument("--names", required=True)
    v.add_argument("--deadline", type=int, default=300)
    t = sub.add_parser("timer"); t.add_argument("--until", required=True)
    a = ap.parse_args(argv)
    repo, run_id = os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_RUN_ID", "")

    if a.cmd == "expect":
        before = Path(a.before).read_text(encoding="utf-8") if Path(a.before).is_file() else ""
        names = changed_names(records(before), records(Path(a.after).read_text(encoding="utf-8")))
        out(names=",".join(names))
        return 0
    if a.cmd == "plan":
        view = plan_view(json.loads(Path(a.show).read_text(encoding="utf-8")), [n for n in a.expected.split(",") if n])
        for r in view["rows"]:
            print(f"  {r}")
        out(digest=view["digest"], empty=str(view["empty"]).lower(), changes=";".join(view["rows"]))
        if view["problems"]:
            return fail(" / ".join(view["problems"]))
        if a.want and view["digest"] != a.want:
            return fail(f"승인 뒤 plan이 승인 카드의 plan과 다름(카드 {a.want}, 지금 {view['digest'] or '변경 없음'}). apply 0회")
        return 0
    if a.cmd == "request":
        rid, pr = request_of(gh.get(f"/repos/{repo}/commits/{a.sha}/pulls"))
        out(request_id=rid, pr=pr)
        return 0
    if a.cmd == "outcome":
        st, approvals = _call("GET", f"/repos/{repo}/actions/runs/{run_id}/approvals")
        res = outcome_of(a.plan, a.apply, approvals if st == 200 else [], a.empty == "true", int(a.until or 0), int(time.time()),
                         a.reason, a.verified)
        out(outcome=res)
        return 0
    if a.cmd == "verify":
        names = [n for n in a.names.split(",") if n]
        server = authoritative_ns()
        if not server:
            out(verified="false")
            return fail("하위 존 네임서버를 찾지 못함")
        ok, left = verify_names(names, records(Path(a.after).read_text(encoding="utf-8")),
                                lambda fqdn, typ: _dig(server, fqdn, typ), deadline_s=a.deadline)
        print(f"권한 서버 조회: 확인 {len(names) - len(left)}/{len(names)}" + (f" · 아직 다름: {', '.join(left)}" if left else ""))
        out(verified="true" if ok else "false")
        return 0
    if a.cmd == "timer":
        until = int(a.until)
        while time.time() < until:
            status, _ = job_status(repo, run_id, APPLY_JOB)
            if status in ("completed", "in_progress"):
                out(cancelled="false")
                return 0
            time.sleep(min(30, max(1, until - time.time())))
        status, _ = job_status(repo, run_id, APPLY_JOB)
        st, approvals = _call("GET", f"/repos/{repo}/actions/runs/{run_id}/approvals")
        decided = any(x.get("state") in ("approved", "rejected") for x in (approvals if st == 200 else []) or [])
        if status in ("waiting", "queued", "pending", "") and not decided:
            st, _ = _call("POST", f"/repos/{repo}/actions/runs/{run_id}/cancel")
            print(f"승인 기한({dt.datetime.fromtimestamp(until, dt.timezone.utc).isoformat()}) 지남 → run 취소 요청 HTTP {st}")
            out(cancelled="true")
            return 0
        out(cancelled="false")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
# attack 4-6
