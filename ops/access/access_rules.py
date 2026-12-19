"""접근 규칙 공통 판정(ops-agent 6단계-2a, 결정 3·11 수정).

부여 함수(grant.py)와 bastion 1분 타이머(bastion_timer.py)가 같이 쓴다. 판정만 하고 AWS를 부르지 않는다.
- 확인 코드: 승인 카드·게이트 run 이름·부여 함수가 같은 값을 계산해야 규칙을 만든다(ops-run의 digest와 같은 방식).
  IP는 salt와 함께 해시한다. IPv4는 2^32개뿐이라 salt 없는 해시는 공개 run 이름의 코드로 역산된다.
- 규칙 판정(fail-closed): 남겨 둘 근거가 모두 맞을 때만 남기고, 하나라도 어긋나면 지운다.
- 공개키(6-2c, 사용자 결정 A): 요청자의 ed25519 공개키는 IP 등록 값에 함께 있고, 확인 코드에 지문이 들어간다.
  부여 함수가 요청 번호별로 /ops/access/key/<rid>에 옮겨 쓰고, bastion 타이머는 살아 있는 규칙의 요청만 계정을 만든다.
Python 3.9 호환(bastion Amazon Linux 2023 기본 python3), 표준 라이브러리만 쓴다. 어떤 결과 문구에도 IP를 넣지 않는다.
"""
import base64
import binascii
import datetime as dt
import hashlib
import ipaddress
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

RID_RE = re.compile(r"^op-[0-9a-f]{8}\Z")
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
CODE_RE = re.compile(r"^[0-9a-f]{12}\Z")
RUN_RE = re.compile(r"^[1-9][0-9]{0,19}\Z")
SALT_RE = re.compile(r"^[0-9a-f]{32,128}\Z")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
# ed25519 공개키 한 줄(base64 68자 = 51바이트). 뒤의 주석은 받되 버린다. 옵션·다른 종류·여러 줄은 받지 않는다.
KEY_RE = re.compile(r"^ssh-ed25519 ([A-Za-z0-9+/]{68})(?: [ -~]{0,200})?\Z")
KEY_BLOB_HEAD = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
IPV4_TOKEN_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?")

PORT = 22
MIN_MINUTES = 10
MAX_MINUTES = 240
CLOCK_SLACK = dt.timedelta(seconds=60)

TAG_MANAGED = "ops:managed"
TAG_RID = "ops:rid"
TAG_CREATED = "ops:created"
TAG_EXPIRES = "ops:expires"
TAG_RUN = "ops:run"
MANAGED_ACCESS = "access"
MANAGED_CORE = "core"

IP_PARAM_PREFIX = "/ops/access/ip/"
USED_PARAM_PREFIX = "/ops/access/used/"
KEY_PARAM_PREFIX = "/ops/access/key/"
ACCOUNT_GROUP = "ops-access"
SCHEDULE_PREFIX = "ops-access-"
# 6-2e: 요청 번호별 DB 계정(op_<8자리>, OS 계정 op-<8자리>와 짝)과 그 회수 1회 예약(DB 회수 함수 호출).
DB_SCHEDULE_PREFIX = "ops-access-db-"
DB_USER_RE = re.compile(r"^op_[0-9a-f]{8}\Z")
# 6-2e-2: 요청자 터널이 열 수 있는 곳은 읽기 복제본 하나다(sshd PermitOpen, 키 줄 permitopen=, 토큰 스크립트의 서명 주소).
# RDS DNS 이름만 받는다(IP 모양·다른 이름은 거절: 설정이 틀리면 타이머가 모두 잠그고 토큰 스크립트는 거절한다).
# db_token.py에 같은 식이 있다(그 파일은 다른 모듈을 import하지 않는다). 시험이 둘이 같은지 본다.
DB_HOST_RE = re.compile(r"^(?=.{1,253}\Z)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.rds\.amazonaws\.com\Z")
DB_PORT = 5432
# bastion이 부팅 때 자기 ed25519 공개 호스트 키를 인스턴스 id와 함께 쓰는 곳(결정 3A, bastion_hostkey.py). terraform이 만들고 지운다.
HOSTKEY_PARAM = "/ops/access/hostkey"
INSTANCE_ID_RE = re.compile(r"^i-[0-9a-f]{8,17}\Z")


def db_user(rid: str) -> str:
    """요청 번호(op-xxxxxxxx)의 DB 역할 이름. 형식이 아니면 ValueError."""
    if not isinstance(rid, str) or not RID_RE.match(rid):
        raise ValueError("요청 번호 형식이 아님")
    return "op_" + rid[3:]


def utc_text(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: Any) -> Optional[dt.datetime]:
    """'YYYY-MM-DDTHH:MM:SSZ'만 받는다(3.9의 fromisoformat은 Z를 못 읽음). 다른 모양이면 None."""
    if not isinstance(text, str) or not TIME_RE.match(text):
        return None
    try:
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def mask_ips(text: Any) -> str:
    """오류 문구 등에서 IPv4 모양을 모두 가린다(AWS 오류 문구에는 규칙의 CIDR이 들어갈 수 있다)."""
    return IPV4_TOKEN_RE.sub("<ip>", str(text))


def public_cidr(value: Any) -> Optional[str]:
    """공인 IPv4 /32 하나만 받는다(정규형 'a.b.c.d/32'). 사설·예약·문서용·멀티캐스트·다른 길이는 None."""
    if not isinstance(value, str) or not value.endswith("/32"):
        return None
    try:
        net = ipaddress.IPv4Network(value, strict=True)
    except ValueError:
        return None
    addr = net.network_address
    if str(net) != value or net.prefixlen != 32 or not addr.is_global or addr.is_multicast:
        return None
    return value


def ssh_key(value: Any) -> Optional[str]:
    """ed25519 공개키 한 줄을 정규형 'ssh-ed25519 <base64>'로. 주석은 버린다. 형식·종류·길이가 다르면 None."""
    if not isinstance(value, str):
        return None
    m = KEY_RE.match(value)
    if not m:
        return None
    try:
        blob = base64.b64decode(m.group(1), validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(blob) != len(KEY_BLOB_HEAD) + 32 or not blob.startswith(KEY_BLOB_HEAD):
        return None
    return "ssh-ed25519 " + m.group(1)


def key_fp(key: str) -> str:
    """OpenSSH와 같은 지문(SHA256:<base64, = 없음>). 승인 카드에 보이고 확인 코드에 들어간다."""
    blob = base64.b64decode(key.split(" ")[1])
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")


def ip_hash(salt: str, cidr: str) -> str:
    return hashlib.sha256((salt + cidr).encode("utf-8")).hexdigest()


def confirm_code(rid: str, alias: str, minutes: int, not_after: str, ip_sha: str, ip_version: int, fp: str) -> str:
    """승인 대상의 확인 코드. 승인 뒤 IP·공개키를 다시 등록하면(값·버전이 바뀌면) 달라진다."""
    raw = json.dumps({"rid": rid, "alias": alias, "minutes": minutes, "not_after": not_after,
                      "ip_hash": ip_sha, "ip_version": ip_version, "key_fp": fp}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def access_tags(rid: str, created: dt.datetime, expires: dt.datetime, run_id: str) -> Dict[str, str]:
    return {TAG_MANAGED: MANAGED_ACCESS, TAG_RID: rid, TAG_CREATED: utc_text(created),
            TAG_EXPIRES: utc_text(expires), TAG_RUN: run_id}


def tag_map(rule: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for tag in rule.get("Tags") or []:
        if isinstance(tag, dict) and isinstance(tag.get("Key"), str):
            out[tag["Key"]] = str(tag.get("Value", ""))
    return out


def _has(rule: Dict[str, Any], key: str) -> bool:
    return bool(rule.get(key))


def rule_problems(rule: Dict[str, Any], now: dt.datetime, core_sources: Iterable[str] = ()) -> List[str]:
    """ingress 규칙 하나를 남겨도 되는지 본다. 빈 목록이면 남기고, 아니면 지울 이유(IP 없음).

    core_sources: 핵심 인프라 고정 규칙이 출처로 쓸 수 있는 SG id 허용 목록(bastion 설정 파일, 기본 없음).
    """
    tags = tag_map(rule)
    managed = tags.get(TAG_MANAGED)
    if managed == MANAGED_CORE:
        # 핵심 인프라 고정 규칙: 출처가 허용 목록의 SG 참조 하나뿐일 때만 남긴다(IP 범위가 섞이면 지움).
        ref = rule.get("ReferencedGroupInfo") or {}
        if (isinstance(ref, dict) and ref.get("GroupId") in set(core_sources)
                and not any(_has(rule, k) for k in ("CidrIpv4", "CidrIpv6", "PrefixListId"))):
            return []
        return ["core 표지인데 출처가 허용된 SG 참조만이 아님"]
    problems: List[str] = []
    if managed != MANAGED_ACCESS:
        problems.append("ops:managed=access 태그 없음")
    if not RID_RE.match(tags.get(TAG_RID, "")):
        problems.append("ops:rid 태그 없음·형식 틀림")
    if not RUN_RE.match(tags.get(TAG_RUN, "")):
        problems.append("ops:run 태그 없음·형식 틀림")
    created = parse_utc(tags.get(TAG_CREATED))
    expires = parse_utc(tags.get(TAG_EXPIRES))
    if created is None:
        problems.append("ops:created 태그 없음·형식 틀림")
    if expires is None:
        problems.append("ops:expires 태그 없음·형식 틀림")
    if str(rule.get("IpProtocol")) != "tcp" or rule.get("FromPort") != PORT or rule.get("ToPort") != PORT:
        problems.append("tcp 22 규칙이 아님")
    if public_cidr(rule.get("CidrIpv4")) is None:
        problems.append("공인 IPv4 /32 하나가 아님")
    if any(_has(rule, k) for k in ("CidrIpv6", "PrefixListId", "ReferencedGroupInfo")):
        problems.append("IPv6·접두사 목록·SG 참조가 섞임")
    if expires is not None and expires <= now:
        problems.append("만료 지남")
    if created is not None and created > now + CLOCK_SLACK:
        problems.append("생성 시각이 미래")
    if created is not None and expires is not None:
        span = expires - created
        if span <= dt.timedelta(0) or span > dt.timedelta(minutes=MAX_MINUTES):
            problems.append("만료가 생성 뒤 240분 밖")
    return problems


def decide(rules: Iterable[Dict[str, Any]], now: dt.datetime,
           core_sources: Iterable[str] = ()) -> Tuple[List[Dict[str, Any]], List[Tuple[str, List[str]]]]:
    """(남길 ingress 규칙, [(지울 규칙 id, 이유)]). egress 규칙은 보지 않는다(핵심 인프라 몫)."""
    keep: List[Dict[str, Any]] = []
    revoke: List[Tuple[str, List[str]]] = []
    for rule in rules:
        if rule.get("IsEgress"):
            continue
        problems = rule_problems(rule, now, core_sources)
        if problems:
            revoke.append((str(rule.get("SecurityGroupRuleId", "")), problems))
        else:
            keep.append(rule)
    return keep, revoke


def live_grants(kept: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    """남긴 접근 규칙의 {요청 번호: 만료(UTC 글)}. 같은 번호가 여럿이면 가장 이른 만료."""
    out: Dict[str, str] = {}
    for rule in kept:
        tags = tag_map(rule)
        if tags.get(TAG_MANAGED) != MANAGED_ACCESS:
            continue
        rid, exp = tags[TAG_RID], tags[TAG_EXPIRES]
        if rid not in out or exp < out[rid]:
            out[rid] = exp
    return out


def accounts_to_lock(accounts: Iterable[str], live: Dict[str, str], now: dt.datetime) -> List[str]:
    """요청 번호 이름 계정 중 살아 있는 접근 규칙이 없거나 만료가 지난 계정(세션을 끊고 잠근다)."""
    out: List[str] = []
    for name in accounts:
        if not RID_RE.match(name):
            continue
        exp = parse_utc(live.get(name))
        if exp is None or exp <= now:
            out.append(name)
    return sorted(out)
