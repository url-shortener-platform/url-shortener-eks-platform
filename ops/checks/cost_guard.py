#!/usr/bin/env python3
"""ops-check 비용 검사(설계 G8): base와 PR 값의 월 비용을 비교해 통과·승인 필요·거절을 정한다.

입력은 Infracost가 만든 JSON 두 개(base, head)다. Infracost는 HCL만 읽으므로 인프라가 꺼져 있어도 된다.
PVC·Karpenter처럼 Infracost가 모르는 값은 ops/cost/unit-prices.yaml의 단가표를 쓴다. 지금 단가표 값은 Loki 볼륨 하나이고,
최대로 늘려도(+40GiB) approve_over 아래라 이 job을 돌리지 않고 값 검사 요약에만 적는다(test_loki_volume.py가 확인).
등급: 증가 ≤ approve_over 통과, approve_over 초과 승인 필요(ops-check는 통과, 자동 병합 불가 표시), reject_over 초과 거절.
30일 누적 상한은 요청 상태 Issue가 생기는 5단계에서 더한다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog as c  # noqa: E402


def monthly(infracost_json: Dict[str, Any]) -> float:
    """Infracost JSON의 월 총액(USD). 이름이 다른 판(classic breakdown, 새 scan)을 모두 받는다."""
    for k in ("totalMonthlyCost", "total_monthly_cost", "monthlyCost"):
        v = infracost_json.get(k)
        if v not in (None, ""):
            return float(v)
    summ = infracost_json.get("summary") or {}
    for k in ("totalMonthlyCost", "total_monthly_cost"):
        if summ.get(k) not in (None, ""):
            return float(summ[k])
    raise ValueError("Infracost JSON에서 월 총액을 찾지 못함")


def band(delta: float, cost: Dict[str, Any]) -> Tuple[str, str]:
    approve, reject = float(cost["approve_over_usd"]), float(cost["reject_over_usd"])
    if delta > reject:
        return "reject", f"월 +${delta:.2f}: ${reject:.0f} 초과라 거절"
    if delta > approve:
        return "approve", f"월 +${delta:.2f}: ${approve:.0f} 초과라 소유자 승인 필요(자동 병합 불가)"
    return "pass", f"월 {'+' if delta >= 0 else '-'}${abs(delta):.2f}: ${approve:.0f} 이하라 통과"


def judge(cat: Dict[str, Any], base: Dict[str, Any], head: Dict[str, Any], extra: float = 0.0) -> Dict[str, Any]:
    b, h = monthly(base), monthly(head)
    delta = h - b + extra
    level, reason = band(delta, cat["cost"])
    return {"base_usd": round(b, 2), "head_usd": round(h, 2), "extra_usd": round(extra, 2),
            "delta_usd": round(delta, 2), "level": level, "reason": reason}


def summary(res: Optional[Dict[str, Any]], note: str = "") -> str:
    lines = ["## ops-check · 비용", ""]
    if res is None:
        lines.append(note or "비용 검사 대상 값 파일 없음")
    else:
        mark = {"pass": "✅ 통과", "approve": "🟡 승인 필요", "reject": "❌ 거절"}[res["level"]]
        lines += [f"{mark} — {res['reason']}", "",
                  "| base 월 비용 | PR 월 비용 | 단가표 추가 | 증가 |", "|---|---|---|---|",
                  f"| ${res['base_usd']:.2f} | ${res['head_usd']:.2f} | ${res['extra_usd']:.2f} | ${res['delta_usd']:+.2f} |"]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="비용 검사(G8)")
    ap.add_argument("--base", type=Path, required=True)
    ap.add_argument("--head", type=Path, required=True)
    a = ap.parse_args()
    cat = c.load()
    res = judge(cat, json.loads(a.base.read_text()), json.loads(a.head.read_text()))
    text = summary(res)
    print(text)
    print(c.annotation("error" if res["level"] == "reject" else "notice", "ops-cost", dict(res, check="ops-check/cost")), flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"level={res['level']}\ndelta={res['delta_usd']}\n")
    if os.environ.get("OPS_RESULT_FILE"):
        Path(os.environ["OPS_RESULT_FILE"]).write_text(json.dumps(dict(res, check="ops-check/cost"), ensure_ascii=False), "utf-8")
    return 1 if res["level"] == "reject" else 0


if __name__ == "__main__":
    sys.exit(main())
