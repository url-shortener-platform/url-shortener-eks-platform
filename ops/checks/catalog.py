"""카탈로그(ops/catalog.yaml) 읽기, 경로 판정, 엄격 JSON Schema 생성·검사. 표준 라이브러리만 쓴다.

CI에서는 같은 파일을 PyYAML로도 읽어 결과가 같은지 대조한다(test_catalog.py). 거절 이유는 설계 G5 형식
{rule, field, reason, allowed}로 돌려준다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "ops" / "catalog.yaml"
SUPPORTED_VERSION = 1

Finding = Dict[str, Any]


def finding(rule: str, field: str, reason: str, allowed: Any = None) -> Finding:
    return {"rule": rule, "field": field, "reason": reason, "allowed": allowed}


# ---- 기계가 읽는 거절 이유(GitHub Actions annotation) ----
# 에이전트(hermes-pr, checks:read)가 check run annotation API로 읽어 고쳐 다시 낸다(설계 G5).
# 제목은 고정 "ops-finding"/"ops-cost", 본문은 JSON 한 줄. PR이 넣은 키 이름이 본문에 들어가므로 workflow 명령 규칙대로 이스케이프한다.
ANNOTATION_TITLES = ("ops-finding", "ops-cost")


def _escape_data(s: str) -> str:
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def annotation(level: str, title: str, payload: Dict[str, Any]) -> str:
    if level not in ("error", "warning", "notice") or title not in ANNOTATION_TITLES:
        raise ValueError("annotation 형식 오류")
    return f"::{level} title={title}::" + _escape_data(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def emit_findings(check: str, findings: List[Finding]) -> None:
    for f in findings[:40]:  # GitHub는 job당 annotation 50개까지 보관
        print(annotation("error", "ops-finding", dict(f, check=check)), flush=True)


# ---- 작은 YAML 읽기기: 들여쓰기 매핑, "- " 목록, [a, b] 목록, 따옴표 문자열, 정수·실수·참거짓·null, 주석 ----

def _scalar(v: str) -> Any:
    v = v.strip()
    if v == "" or v in ("null", "~"):
        return None
    if v[0] in "'\"" and v[-1] == v[0] and len(v) >= 2:
        return v[1:-1]
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        items = [x.strip() for x in inner.split(",")] if inner else []
        for x in items:  # YAML에서 따옴표 없는 [ ] { }는 흐름 문법이라 값이 아님(PyYAML과 같게 거절)
            if x and x[0] not in "'\"" and any(ch in x for ch in "[]{}"):
                raise ValueError(f"따옴표 없는 괄호가 든 목록 값: {x}")
        return [_scalar(x) for x in items]
    if v in ("true", "false"):
        return v == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def _strip_comment(line: str) -> str:
    out, q = [], None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "'\"" and (i == 0 or line[i - 1] in " [,:-"):
            q = ch
        elif ch == "#" and (i == 0 or line[i - 1] == " "):
            break
        out.append(ch)
    return "".join(out).rstrip()


def parse_yaml(text: str) -> Any:
    lines: List[Tuple[int, str]] = []
    for raw in text.splitlines():
        s = _strip_comment(raw)
        if s.strip():
            lines.append((len(s) - len(s.lstrip(" ")), s.strip()))

    def block(i: int, ind: int) -> Tuple[Any, int]:
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            out_l: List[Any] = []
            while i < len(lines) and lines[i][0] == ind and (lines[i][1].startswith("- ") or lines[i][1] == "-"):
                item = lines[i][1][2:].strip()
                if not item:
                    v, i = block(i + 1, lines[i + 1][0])
                    out_l.append(v)
                else:
                    out_l.append(_scalar(item))
                    i += 1
            return out_l, i
        out_m: Dict[str, Any] = {}
        while i < len(lines) and lines[i][0] == ind:
            body = lines[i][1]
            m = re.match(r"^('[^']*'|\"[^\"]*\"|[^:]+?):(\s+(.*))?$", body)
            if not m:
                raise ValueError(f"카탈로그 형식 오류: {body}")
            key = _scalar(m.group(1))
            rest = (m.group(3) or "").strip()
            i += 1
            if rest:
                out_m[key] = _scalar(rest)
            elif i < len(lines) and lines[i][0] > ind:
                out_m[key], i = block(i, lines[i][0])
            else:
                out_m[key] = None
        return out_m, i

    if not lines:
        return {}
    v, i = block(0, lines[0][0])
    if i != len(lines):
        raise ValueError(f"카탈로그 형식 오류(들여쓰기): {lines[i][1]}")
    return v


def load(path: Path = CATALOG) -> Dict[str, Any]:
    cat = parse_yaml(path.read_text(encoding="utf-8"))
    if cat.get("version") != SUPPORTED_VERSION:
        raise ValueError(f"카탈로그 version {cat.get('version')}은 지원하지 않음(지원 {SUPPORTED_VERSION})")
    return cat


# ---- 경로 판정(** 지원) ----

def glob_match(path: str, pattern: str) -> bool:
    rx = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            rx += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            rx += ".*"
            i += 2
        elif pattern[i] == "*":
            rx += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            rx += "[^/]"
            i += 1
        else:
            rx += re.escape(pattern[i])
            i += 1
    return re.fullmatch(rx, path) is not None


def any_match(path: str, patterns: List[str]) -> bool:
    return any(glob_match(path, p) for p in patterns or [])


# ---- 엄격 JSON Schema ----

def schema_for(cat: Dict[str, Any], surface: str) -> Dict[str, Any]:
    keys = cat["surfaces"][surface]["keys"]
    props = {}
    for k, spec in keys.items():
        p: Dict[str, Any] = {"type": spec["type"], "description": spec.get("description", "")}
        for f in ("enum", "minimum", "maximum"):
            if f in spec:
                p[f] = spec[f]
        if spec.get("records") == "dns":  # 레코드 묶음(이름 → 종류·값·TTL). 규칙은 카탈로그에서 그대로 넘긴다
            p["maxProperties"] = spec["max_items"]
            p["x-ops-records"] = {f: spec[f] for f in DNS_RULE_FIELDS}
        props[k] = p
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
            "additionalProperties": False, "required": sorted(keys), "properties": props}


def _type_ok(v: Any, t: str) -> bool:
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "object":
        return isinstance(v, dict)
    return False


def validate(schema: Dict[str, Any], data: Any, rule: str = "V3") -> List[Finding]:
    """schema_for가 만드는 부분집합(type·enum·minimum·maximum·required·additionalProperties false)만 검사."""
    if not isinstance(data, dict):
        return [finding(rule, "(파일)", "최상위가 객체가 아님", "JSON 객체")]
    out = []
    props = schema["properties"]
    for k in sorted(set(data) - set(props)):
        out.append(finding(rule, k, "카탈로그에 없는 키", sorted(props)))
    for k in schema["required"]:
        if k not in data:
            out.append(finding(rule, k, "필수 키가 없음", None))
    for k, p in props.items():
        if k not in data:
            continue
        v = data[k]
        if not _type_ok(v, p["type"]):
            out.append(finding(rule, k, f"형식이 {p['type']}가 아님", p["type"]))
            continue
        if "enum" in p and v not in p["enum"]:
            out.append(finding(rule, k, "허용 목록 밖의 값", p["enum"]))
        if "minimum" in p and v < p["minimum"]:
            out.append(finding(rule, k, f"{p['minimum']}보다 작음", {"minimum": p["minimum"], "maximum": p.get("maximum")}))
        if "maximum" in p and v > p["maximum"]:
            out.append(finding(rule, k, f"{p['maximum']}보다 큼", {"minimum": p.get("minimum"), "maximum": p["maximum"]}))
        if "maxProperties" in p and len(v) > p["maxProperties"]:
            out.append(finding(rule, k, f"항목이 {p['maxProperties']}개를 넘음", {"max_items": p["maxProperties"]}))
        if "x-ops-records" in p:
            out += dns_record_errors(k, v, p["x-ops-records"], rule)
    return out


# ---- DNS 레코드 규칙(설계 결정 2·T3). terraform/modules/dns_values의 변수 검증과 같은 규칙이다 ----
# 이름은 하위 존 안의 상대 이름만, 종류는 A(NLB alias 별칭)·CNAME·TXT만, NS·SOA·IP·비밀값 패턴은 거절.
DNS_RULE_FIELDS = ("record_types", "alias_targets", "cname_suffix", "ttl_min", "ttl_max")
DNS_LABEL = r"_?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DNS_NAME_RE = re.compile(rf"{DNS_LABEL}(?:\.{DNS_LABEL})*")
DNS_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
IPV4_RE = re.compile(r"(?:^|[^0-9])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?:[^0-9]|$)")
SECRET_RE = re.compile(r"(?:AKIA|ASIA)[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abposr]-|sk-[A-Za-z0-9_-]{20,}|-----BEGIN")
DNS_RECORD_FIELDS = ("type", "value", "ttl")


def dns_record_errors(key: str, records: Dict[str, Any], rules: Dict[str, Any], rule: str = "V3") -> List[Finding]:
    out: List[Finding] = []
    for name in sorted(records):
        rec, field = records[name], f"{key}.{name}"
        if not isinstance(name, str) or len(name) > 100 or not DNS_NAME_RE.fullmatch(name):
            out.append(finding(rule, field, "하위 존 안의 상대 이름이 아님(소문자·숫자·하이픈, 점으로 구분)", "예: status"))
            continue
        if not isinstance(rec, dict):
            out.append(finding(rule, field, "레코드가 객체가 아님", list(DNS_RECORD_FIELDS)))
            continue
        extra = sorted(set(rec) - set(DNS_RECORD_FIELDS))
        if extra or "type" not in rec or "value" not in rec:
            out.append(finding(rule, field, "type·value(·ttl) 외 필드가 있거나 필수 필드가 없음", list(DNS_RECORD_FIELDS)))
            continue
        typ, val, ttl = rec["type"], rec["value"], rec.get("ttl", 300)
        if typ not in rules["record_types"]:
            out.append(finding(rule, field, f"허용하지 않는 레코드 종류 {typ}(NS·SOA 등 금지)", rules["record_types"]))
            continue
        if not isinstance(val, str) or not val:
            out.append(finding(rule, field, "value가 빈 값이거나 문자열이 아님", None))
            continue
        if "_" in name and typ != "TXT":
            out.append(finding(rule, field, "밑줄(_) 이름은 TXT만", None))
        if IPV4_RE.search(val):
            out.append(finding(rule, field, "IP 주소는 넣을 수 없음(A는 별칭만)", None))
        elif SECRET_RE.search(val):
            out.append(finding(rule, field, "비밀값 형식의 값은 넣을 수 없음", None))
        elif typ == "A" and val not in rules["alias_targets"]:
            out.append(finding(rule, field, "A 레코드 값은 정해진 NLB 별칭만", rules["alias_targets"]))
        elif typ == "CNAME" and not (DNS_HOST_RE.fullmatch(val) and val.endswith(rules["cname_suffix"])):
            out.append(finding(rule, field, f"CNAME 대상은 {rules['cname_suffix']}로 끝나는 호스트 이름만", None))
        elif typ == "TXT" and not (len(val) <= 255 and re.fullmatch(r"[ -~]+", val)):
            out.append(finding(rule, field, "TXT 값은 255자 이하의 출력 가능한 ASCII만", None))
        if not (isinstance(ttl, int) and not isinstance(ttl, bool) and rules["ttl_min"] <= ttl <= rules["ttl_max"]):
            out.append(finding(rule, field, f"ttl은 {rules['ttl_min']}~{rules['ttl_max']} 정수", {"minimum": rules["ttl_min"], "maximum": rules["ttl_max"]}))
    return out


def grow_only(cat: Dict[str, Any], surface: str, base: Optional[Dict], head: Dict) -> List[Finding]:
    out = []
    if not isinstance(base, dict) or not isinstance(head, dict):
        return out
    for k, spec in cat["surfaces"][surface]["keys"].items():
        if spec.get("grow_only") and k in base and k in head and _type_ok(head[k], "number") and \
                _type_ok(base[k], "number") and head[k] < base[k]:
            out.append(finding("V4", k, f"줄이기 금지(지금 {base[k]} → {head[k]})", {"minimum": base[k]}))
    return out


def _grown(base: Any, head: Any, key: str) -> bool:
    return isinstance(base, dict) and isinstance(head, dict) and _type_ok(base.get(key), "number") and \
        _type_ok(head.get(key), "number") and head[key] > base[key]


def max_step(cat: Dict[str, Any], surface: str, base: Optional[Dict], head: Dict) -> List[Finding]:
    """한 PR에서 늘릴 수 있는 양(카탈로그 max_step)."""
    return [finding("V4", k, f"한 번에 {spec['max_step']}까지만 늘림(지금 {base[k]} → {head[k]})", {"maximum": base[k] + spec["max_step"]})
            for k, spec in cat["surfaces"][surface]["keys"].items()
            if spec.get("max_step") and _grown(base, head, k) and head[k] - base[k] > spec["max_step"]]


def interval(cat: Dict[str, Any], surface: str, base: Optional[Dict], head: Dict,
             read_before: Optional[Callable[[str, int], Optional[str]]]) -> List[Finding]:
    """min_interval_hours 안에 이미 늘린 값을 또 늘리면 거절(V7). read_before(파일, 시간)은 그 시간 전 base 브랜치의 내용(없었으면 None).
    읽지 못하면 통과가 아니라 거절이다."""
    out = []
    for k, spec in cat["surfaces"][surface]["keys"].items():
        hours = spec.get("min_interval_hours")
        if not hours or not _grown(base, head, k):
            continue
        try:
            text = read_before(surface, hours)
            old = None if text is None else json.loads(text)[k]
            if text is not None and not _type_ok(old, "number"):
                raise ValueError("숫자가 아님")
        except Exception as e:   # 네트워크·형식 어느 쪽이든 확인하지 못한 것
            out.append(finding("V7", k, f"{hours}시간 전 값을 확인하지 못함({type(e).__name__}). 검사를 다시 돌린다", None))
            continue
        if old is not None and old < base[k]:
            out.append(finding("V7", k, f"{hours}시간 안에 이미 늘림({old} → {base[k]}). {hours}시간이 지난 뒤 검사를 다시 돌린다", {"maximum": base[k]}))
    return out


def parse_surface(cat: Dict[str, Any], surface: str, text: str) -> Tuple[Optional[Any], List[Finding]]:
    fmt = cat["surfaces"][surface].get("format")
    try:
        if fmt == "json":
            return json.loads(text), []
        return parse_yaml(text), []
    except (ValueError, json.JSONDecodeError) as e:
        return None, [finding("V2", "(파일)", f"{fmt} 형식 오류: {str(e)[:120]}", fmt)]


def write_schemas(cat: Dict[str, Any], out_dir: Path) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for surface in cat["surfaces"]:
        p = out_dir / (surface.replace("/", "__") + ".schema.json")
        p.write_text(json.dumps(schema_for(cat, surface), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths.append(p)
    return paths
