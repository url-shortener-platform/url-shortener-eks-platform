#!/usr/bin/env python3
"""빠른 실패 점검(설계 G4): 형식·만료·버전·인프라 가동·시계.

추가 질문 전, PR 검사, 화면 승인 클릭 앞뒤, 실행·회수 cron의 첫 단계가 같이 쓴다.
  --mode pr     PR 검사: 카탈로그 형식·버전, 값 파일 형식, 만료값. 인프라 가동·시계는 "건너뜀"으로 표시(PR은 인프라가 꺼져도 검사한다)
  --mode apply  실행 직전: 위에 더해 인프라 가동과 AWS 시각 차이(60초 넘으면 멈춤)를 본다. 3단계 실행 경로에서 연결한다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog as c  # noqa: E402

Row = Tuple[str, str, str]  # (결과 통과·실패·건너뜀, 항목, 설명)
MAX_SKEW_SECONDS = 60


def check_catalog(root: Path) -> List[Row]:
    try:
        cat = c.load(root / "ops" / "catalog.yaml")
    except (ValueError, OSError) as e:
        return [("실패", "카탈로그", str(e)[:160])]
    rows: List[Row] = [("통과", "카탈로그 버전", f"version {cat['version']}")]
    for surface, spec in cat["surfaces"].items():
        for k, ks in spec["keys"].items():
            if ks.get("type") not in ("string", "integer", "number", "boolean", "object") or \
                    (ks.get("type") == "object") != (ks.get("records") == "dns"):
                rows.append(("실패", f"{surface}:{k}", f"지원하지 않는 형식 {ks.get('type')}"))
        p = root / surface
        if p.exists():
            data, errs = c.parse_surface(cat, surface, p.read_text(encoding="utf-8"))
            errs = errs or c.validate(c.schema_for(cat, surface), data)
            rows.append(("통과" if not errs else "실패", surface,
                         "형식·스키마 일치" if not errs else "; ".join(f"{e['field']}: {e['reason']}" for e in errs)))
    return rows


def check_expiry(values: Dict[str, Any], keys: Dict[str, Any], now: dt.datetime) -> List[Row]:
    """카탈로그에서 expires: true인 키는 미래 시각이고 max_hours 안이어야 한다(T2 접근 규칙 등에서 쓴다)."""
    rows: List[Row] = []
    for k, spec in keys.items():
        if not spec.get("expires") or k not in values:
            continue
        try:
            t = dt.datetime.fromisoformat(str(values[k]).replace("Z", "+00:00"))
        except ValueError:
            rows.append(("실패", k, "만료 시각 형식 오류(ISO 8601)"))
            continue
        if t.tzinfo is None:
            rows.append(("실패", k, "만료 시각에 시간대가 없음"))
        elif t <= now:
            rows.append(("실패", k, "이미 지난 만료 시각"))
        elif spec.get("max_hours") and (t - now).total_seconds() > float(spec["max_hours"]) * 3600:
            rows.append(("실패", k, f"만료가 {spec['max_hours']}시간을 넘음"))
        else:
            rows.append(("통과", k, "만료 시각 범위 안"))
    return rows


def check_clock(remote_now: Optional[Callable[[], dt.datetime]], now: dt.datetime) -> Row:
    if remote_now is None:
        return ("건너뜀", "시계", "PR 검사에서는 보지 않음(실행 직전에 AWS 시각과 비교)")
    skew = abs((remote_now() - now).total_seconds())
    return ("통과" if skew <= MAX_SKEW_SECONDS else "실패", "시계", f"AWS 시각과 {skew:.0f}초 차이(한도 {MAX_SKEW_SECONDS}초)")


def run(mode: str, root: Path, now: Optional[dt.datetime] = None) -> List[Row]:
    now = now or dt.datetime.now(dt.timezone.utc)
    rows = check_catalog(root)
    if any(r[0] == "실패" and r[1] == "카탈로그" for r in rows):
        return rows
    cat = c.load(root / "ops" / "catalog.yaml")
    for surface, spec in cat["surfaces"].items():
        p = root / surface
        if p.exists():
            data, errs = c.parse_surface(cat, surface, p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                rows += check_expiry(data, spec["keys"], now)
    if mode == "pr":
        rows.append(("건너뜀", "인프라 가동", "PR 검사는 인프라가 꺼져도 한다(비용 검사는 HCL만 읽음)"))
        rows.append(check_clock(None, now))
    else:
        rows.append(("실패", "인프라 가동·시계", "실행 직전 점검은 3단계 실행 경로에서 연결한다(지금은 실행 경로 없음)"))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="빠른 실패 점검(G4)")
    ap.add_argument("--mode", choices=["pr", "apply"], default="pr")
    ap.add_argument("--root", type=Path, default=c.ROOT)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    rows = run(a.mode, a.root)
    if a.json:
        print(json.dumps([{"result": r, "item": i, "detail": d} for r, i, d in rows], ensure_ascii=False))
    else:
        print("## preflight(" + a.mode + ")\n")
        for r, i, d in rows:
            print(f"- {r} · {i}: {d}")
    return 1 if any(r == "실패" for r, _, _ in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
