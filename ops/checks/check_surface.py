#!/usr/bin/env python3
"""ops-check 값 검사: PR이 바꾼 값 파일을 카탈로그의 엄격 스키마·늘리기만 규칙으로 검사하고, base 작업 폴더에 얹는다.

pull_request에서 base.sha 쪽 코드로 돌고, PR에서는 카탈로그에 있는 값 파일의 내용만 API로 받는다(코드 실행 없음).
얹은 뒤 워크플로가 같은 폴더에서 terraform plan(값 검증 모듈)과 비용 검사를 돌린다.
규칙 V1 카탈로그 밖 값 파일, V2 형식, V3 스키마, V4 늘리기만·한 번에 늘리는 양, V6 후속 요청서(ops/requests/op-<8자리>.json).
V6(ops-agent 6단계-1 C1·C2): 요청서는 새로 추가만(지우기는 취소로 허용, 바꾸기·이름 변경 금지), PR당 하나, 키는 정해진 6개만,
  request_id는 파일 이름과 같고, after·playbook은 카탈로그 followups 안, until_hours는 1~max_hours,
  after가 가리키는 값 파일이 같은 PR에서 바뀌어야 한다. 실행해도 되는지는 ops-exec가 병합 뒤 다시 판정한다.
  dev 맞추기 PR은 V6만 보지 않는다: main에 쌓인 요청서가 한꺼번에 들어오는데, 내용은 이미 main 검토를 거쳤고
  후속 작업은 main push에서만 시작한다. ops-scope S7 조건이 모두 확인된 PR만이고(verified_sync), V1~V4는 그대로 본다.
V7(6단계-3h, I7·C3): 카탈로그 min_interval_hours 안에 이미 늘린 값은 또 늘리지 않는다. 그 시간 전 값을 읽지 못해도 거절한다.
  V7과 한 번에 늘리는 양도 dev 맞추기 PR에서는 보지 않는다(main에서 이미 본 증설 여러 번이 한꺼번에 들어온다).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog as c  # noqa: E402
import scope as sc  # noqa: E402

DATA_PATTERNS = ["ops/surface/**", "ops/requests/**", "terraform/surface.auto.tfvars.json", "terraform/*/surface.auto.tfvars.json"]
REQUEST_RE = re.compile(r"^ops/requests/(op-[0-9a-f]{8})\.json$")
REQUEST_KEYS = {"version", "request_id", "after", "playbook", "args", "until_hours"}
ARG_TEXT_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def followup_errors(cat: Dict[str, Any], f: Dict[str, Any], read_head: Callable[[str], Optional[str]],
                    changed: List[str]) -> List[Dict[str, Any]]:
    """후속 요청서 한 파일의 형식 검사(V6). 지우기는 후속 작업 취소라 허용한다."""
    name, status = f.get("filename", ""), f.get("status", "")
    rules = cat.get("followups") or {}
    m = REQUEST_RE.match(name)
    if not m:
        return [c.finding("V6", name, "요청서 이름은 ops/requests/op-<요청 번호 8자리>.json", None)]
    if status == "removed":
        return []
    if status != "added":
        return [c.finding("V6", name, "요청서는 새로 추가만(바꾸기·이름 변경 금지)", None)]
    text = read_head(name)
    try:
        data = json.loads(text) if text is not None else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return [c.finding("V2", name, "요청서가 JSON 객체가 아님", None)]
    out: List[Dict[str, Any]] = []
    if set(data) != REQUEST_KEYS:
        out.append(c.finding("V6", f"{name}:keys", "요청서 키는 정해진 6개만", sorted(REQUEST_KEYS)))
    if data.get("version") != 1 or isinstance(data.get("version"), bool):
        out.append(c.finding("V6", f"{name}:version", "version은 1", [1]))
    if data.get("request_id") != m.group(1):
        out.append(c.finding("V6", f"{name}:request_id", "request_id가 파일 이름과 다름", [m.group(1)]))
    after = rules.get("after") or {}
    if data.get("after") not in after:
        out.append(c.finding("V6", f"{name}:after", "카탈로그에 없는 앞 작업", sorted(after)))
    elif after[data["after"]] not in changed:
        out.append(c.finding("V6", f"{name}:after", "앞 작업의 값 파일이 같은 PR에서 바뀌지 않음", [after[data["after"]]]))
    allowed = (rules.get("playbooks") or {}).get(data.get("after")) or []   # 앞 작업과 짝이 맞아야 한다(ops-exec도 같은 짝만 받음)
    if data.get("playbook") not in allowed:
        out.append(c.finding("V6", f"{name}:playbook", "이 앞 작업 뒤에 부를 수 없는 playbook", allowed))
    args = data.get("args")
    if not isinstance(args, dict) or len(args) > 8 or not all(
            isinstance(k, str) and isinstance(v, str) and ARG_TEXT_RE.match(k) and ARG_TEXT_RE.match(v) for k, v in args.items()):
        out.append(c.finding("V6", f"{name}:args", "args는 짧은 문자열 이름·값 8개 이하", None))
    hours, top = data.get("until_hours"), int(rules.get("max_hours") or 24)
    if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= top:
        out.append(c.finding("V6", f"{name}:until_hours", f"until_hours는 1~{top}", [1, top]))
    return out


def verified_sync(cat: Dict[str, Any], pr: Dict[str, Any], head_sha: str, on_main: Callable[[str], bool]) -> bool:
    """main 커밋을 그대로 dev에 넣는 맞추기 PR로 확인됐는가. 하나라도 확인하지 못하면 False(V6을 그대로 본다).
    조건은 ops-scope와 같은 판정(scope.judge의 S1·S2·S7)을 쓴다. head_sha는 이 검사가 붙는 커밋으로,
    그 사이 PR head가 바뀌었으면 확인하지 못한 것으로 본다."""
    head = pr.get("head") or {}
    if not (head.get("ref") or "").startswith("sync/") or head.get("sha") != head_sha:
        return False
    kind, out = sc.judge(cat, pr, [], on_main=on_main(head_sha))
    return kind == "app" and not out


def monthly_costs(cat: Dict[str, Any], name: str, base: Any, head: Any) -> List[str]:
    """단가표(ops/cost/unit-prices.yaml)가 있는 키의 월 비용 증가. 승인자가 보는 요약에만 쓴다."""
    keys = {k: s["price"] for k, s in cat["surfaces"][name]["keys"].items() if s.get("price")}
    if not keys or not isinstance(base, dict) or not isinstance(head, dict):
        return []
    prices = c.parse_yaml((c.ROOT / "ops/cost/unit-prices.yaml").read_text(encoding="utf-8"))["prices"]
    return [f"`{k}` {base[k]} → {head[k]}: 월 {(head[k] - base[k]) * prices[p]:+.2f} USD" for k, p in keys.items()
            if all(isinstance(d.get(k), int) for d in (base, head)) and base[k] != head[k]]


def evaluate(cat: Dict[str, Any], files: List[Dict[str, Any]], read_head: Callable[[str], Optional[str]],
             read_base: Callable[[str], Optional[str]], sync: bool = False,
             read_before: Optional[Callable[[str, int], Optional[str]]] = None) -> Dict[str, Any]:
    """sync: verified_sync로 확인된 맞추기 PR이면 참. V6·V7·한 번에 늘리는 양만 빼고 나머지 규칙은 같다.
    read_before(파일, 시간): 그 시간 전 base 브랜치의 파일 내용."""
    findings: List[Dict[str, Any]] = []
    overlay: Dict[str, str] = {}
    skipped: List[str] = []
    costs: List[str] = []
    roots = set()
    changed = [f.get("filename", "") for f in files if f.get("status") in ("added", "modified")]
    requests = [f for f in files if c.any_match(f.get("filename", ""), ["ops/requests/**"]) and f.get("status") != "removed"]
    if len(requests) > 1 and not sync:
        findings.append(c.finding("V6", "ops/requests", "후속 요청서는 PR당 하나", None))
    for f in files:
        name, status = f.get("filename", ""), f.get("status", "")
        if name in cat["surfaces"]:
            if status in ("removed", "renamed"):
                findings.append(c.finding("V1", name, "값 파일 삭제·이름 변경 금지", None))
                continue
            text = read_head(name)
            if text is None:
                findings.append(c.finding("V1", name, "PR에서 값 파일을 읽지 못함", None))
                continue
            data, errs = c.parse_surface(cat, name, text)
            if errs:
                findings += [dict(e, field=f"{name}:{e['field']}") for e in errs]
                continue
            errs = c.validate(c.schema_for(cat, name), data)
            base_text = read_base(name)
            base_data = c.parse_surface(cat, name, base_text)[0] if base_text is not None else None
            errs += c.grow_only(cat, name, base_data, data)
            if not sync:
                errs += c.max_step(cat, name, base_data, data) + c.interval(cat, name, base_data, data, read_before)
            costs += monthly_costs(cat, name, base_data, data)
            findings += [dict(e, field=f"{name}:{e['field']}") for e in errs]
            overlay[name] = text
            if cat["surfaces"][name].get("root"):
                roots.add(cat["surfaces"][name]["root"])
        elif c.any_match(name, ["ops/requests/**"]):
            findings += [e for e in followup_errors(cat, f, read_head, changed) if not (sync and e["rule"] == "V6")]
        elif c.any_match(name, DATA_PATTERNS):
            findings.append(c.finding("V1", name, "카탈로그에 없는 값 파일", sorted(cat["surfaces"])))
        else:
            skipped.append(name)
    return {"findings": findings, "overlay": overlay, "roots": sorted(roots), "skipped": skipped, "costs": costs,
            "synced_requests": len(requests) if sync else 0}


def summary(res: Dict[str, Any]) -> str:
    lines = ["## ops-check · 값 검사", ""]
    if res["overlay"]:
        lines.append("검사한 값 파일: " + ", ".join(f"`{p}`" for p in res["overlay"]))
    if res["costs"]:
        lines.append("월 비용(단가표): " + ", ".join(res["costs"]))
    if res["skipped"]:
        lines.append(f"값 파일이 아닌 변경 {len(res['skipped'])}개: 값 검사 대상 아님(코드는 CODEOWNERS 승인·C03이 다룸)")
    if res["synced_requests"]:
        lines.append(f"dev 맞추기 PR(S7 확인): main에 이미 있는 후속 요청서 {res['synced_requests']}개는 V6을 보지 않음")
    if not res["findings"]:
        lines.append("거절 0건")
    else:
        lines += ["", f"거절 {len(res['findings'])}건", "", "| 규칙 | 대상 | 이유 | 허용 |", "|---|---|---|---|"]
        lines += [f"| {f['rule']} | `{f['field']}` | {f['reason']} | {json.dumps(f['allowed'], ensure_ascii=False) if f['allowed'] is not None else ''} |"
                  for f in res["findings"]]
    return "\n".join(lines) + "\n"


def main() -> int:
    import gh
    repo = os.environ["GITHUB_REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    head_sha = os.environ["HEAD_SHA"]
    work = Path(os.environ.get("BASE_TREE", c.ROOT))
    cat = c.load()

    def read_base(p: str) -> Optional[str]:
        fp = work / p
        return fp.read_text(encoding="utf-8") if fp.is_file() else None

    def read_before(p: str, hours: int) -> Optional[str]:
        base = info["base"]
        return gh.file_at(repo, p, gh.tip_before(repo, base["ref"], hours, base["sha"]))

    info = gh.pr(repo, number)
    sync = verified_sync(cat, info, head_sha, lambda sha: gh.contains(repo, "main", sha))
    res = evaluate(cat, gh.pr_files(repo, number), lambda p: gh.file_at(repo, p, head_sha), read_base, sync, read_before)
    for p, text in res["overlay"].items():  # base 코드 위에 PR의 값 파일만 얹는다
        (work / p).parent.mkdir(parents=True, exist_ok=True)
        (work / p).write_text(text, encoding="utf-8")
    text = summary(res)
    print(text)
    c.emit_findings("ops-check/values", res["findings"])
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"roots={json.dumps(res['roots'])}\nchanged={'true' if res['overlay'] else 'false'}\n")
    if os.environ.get("OPS_RESULT_FILE"):
        Path(os.environ["OPS_RESULT_FILE"]).write_text(
            json.dumps({"check": "ops-check/values", "findings": res["findings"], "files": sorted(res["overlay"])},
                       ensure_ascii=False), "utf-8")
    return 1 if res["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
