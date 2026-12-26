"""GitHub REST 읽기 도우미(표준 라이브러리). 워크플로의 GITHUB_TOKEN으로 PR 정보·파일 목록·파일 내용만 읽는다."""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")


def get(path: str) -> Any:
    req = urllib.request.Request(API + path)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def pr(repo: str, number: int) -> Dict[str, Any]:
    return get(f"/repos/{repo}/pulls/{number}")


def pr_files(repo: str, number: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    page = 1
    while True:
        batch = get(f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}")
        out += batch
        if len(batch) < 100 or page >= 30:  # GitHub는 PR 파일을 최대 3,000개까지 준다
            return out
        page += 1


def contains(repo: str, branch: str, sha: str) -> bool:
    """branch가 sha 커밋을 포함하는지(sha가 branch의 조상이거나 같음). compare base...head에서 head=branch가 앞서거나 같으면 참."""
    if not (len(sha) == 40 and all(ch in "0123456789abcdef" for ch in sha)):
        return False
    try:
        d = get(f"/repos/{repo}/compare/{sha}...{urllib.parse.quote(branch)}")
    except urllib.error.HTTPError:
        return False
    return isinstance(d, dict) and d.get("status") in ("ahead", "identical")


def tip_before(repo: str, branch: str, hours: float, base_sha: str, now: Optional[dt.datetime] = None) -> str:
    """hours시간 전 branch의 끝 커밋. GitHub가 서버에서 적는 브랜치 활동 기록(push·병합 시각)으로 찾는다.
    커밋 날짜는 쓰지 않는다: 며칠 전에 만든 커밋을 오늘 병합하면 옛날 일로 보인다. 확실하지 않으면 예외."""
    cut = (now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(hours=hours)
    acts = get(f"/repos/{repo}/activity?ref={urllib.parse.quote('refs/heads/' + branch, safe='')}&direction=desc&per_page=100")
    if not any(a["after"] == base_sha for a in acts):   # 방금 병합한 것이 아직 기록에 없으면 "그동안 변화 없음"으로 잘못 읽는다
        raise ValueError("활동 기록에 base 커밋이 없음")
    recent = [a for a in acts if dt.datetime.fromisoformat(a["timestamp"].replace("Z", "+00:00")) >= cut]
    if not recent:
        return base_sha
    sha = recent[-1]["before"]
    if len(recent) == len(acts) or set(sha) == {"0"}:
        raise ValueError(f"활동 기록이 {hours}시간 전까지 닿지 않음")
    return sha


def file_at(repo: str, path: str, ref: str, limit: int = 200_000) -> Optional[str]:
    """ref 시점의 파일 내용. 없으면 None. 큰 파일은 거절한다(값 파일만 읽음)."""
    try:
        d = get(f"/repos/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref)}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if not isinstance(d, dict) or d.get("type") != "file" or int(d.get("size", 0)) > limit:
        raise ValueError(f"{path}: 값 파일이 아니거나 너무 큼")
    return base64.b64decode(d.get("content", "")).decode("utf-8")
