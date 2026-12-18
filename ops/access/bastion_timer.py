"""bastion 1분 타이머(ops-agent 6단계-2a, 결정 3 수정: 회수는 fail-closed).

bastion에서 root로 1분마다 돈다(systemd timer, 6-2b). 하는 일:
1. 자기 SG의 ingress 규칙을 읽어, 남겨 둘 근거가 모두 맞는 규칙만 남기고 나머지를 지운다(access_rules.rule_problems).
   부여 함수를 거치지 않은 규칙(태그 없음·/32 아님·22 아님)도 여기서 지운다. IAM은 규칙 내용을 묶지 못한다(12-18 문서 확인).
2. 요청 번호 이름 계정(op-xxxxxxxx) 중 살아 있는 접근 규칙이 없거나 만료가 지난 계정은 세션을 끊고 잠근다.
   규칙을 지워도 열린 SSH 연결은 시간 초과(기본 5일)까지 남기 때문이다(연결 추적 문서, 12-18 확인).
3. AWS 조회·판정이 어떤 이유로든 실패하면(설정 파일 오류 포함) 마지막 성공 조회(STALE_AFTER 안)의 만료로 계정을 판정하고,
   그보다 오래됐거나 없으면 모든 요청 계정을 잠근다.
4. 살아 있는 규칙이 있는데 계정이 없는 요청 번호는 부여 함수가 쓴 /ops/access/key/<rid>를 읽어 계정을 만든다(6-2c, 결정 A).
   키 기록의 요청 번호·만료가 규칙 태그와 같을 때만 만든다. 이번 회차 조회가 실패했으면 만들지 않는다.
   잠긴 계정은 다시 열지 않는다(다시 요청). 계정은 ops-access 그룹·셸 없음이고, 키 줄은 restrict,port-forwarding이다.
핵심 인프라 고정 규칙(ops:managed=core)은 설정 파일 core_sources의 SG를 출처로 참조할 때만 남긴다(기본 없음).
규칙 회수의 주 경로는 부여 때 만든 AWS 1회 예약이다. 이 타이머와 ops-exec ops-sweep은 서로 기대지 않는 다른 경로다.
bastion 역할은 자기 SG 규칙의 조회·삭제와 요청 번호별 공개키 읽기만 갖는다. 출력(journald)에 IP를 넣지 않는다. Python 3.9 호환, 표준 라이브러리만.
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import access_rules as ar  # noqa: E402

STALE_AFTER = dt.timedelta(minutes=5)
HANDLED_ERRORS = 3
REVOKE_BUDGET = 30.0  # 초. systemd TimeoutStartSec=50 안에서 조회(최악 약 31초)와 겹쳐도 끝나게
MAX_CREATES = 3  # 한 회차에 만드는 계정 수. 나머지는 다음 회차
# 계정 하나 만드는 최악 비용: 키 조회(연결 3초·읽기 5초 × 2회 = 16초) + useradd(timeout 10초) = 26초.
# 시작 뒤 20초가 지났으면 새로 만들지 않는다(20 + 26 = 46 < TimeoutStartSec 50). 넘으면 비상 유닛이 살아 있는 계정까지 잠근다.
CREATE_START_LIMIT = 20.0
MIN_LEFT_TO_CREATE = dt.timedelta(minutes=2)  # 만료가 이보다 가까우면 만들지 않는다(만든 직후 잠김)
KEYS_DIR = "/etc/ssh/authorized_keys"


def run_once(aws: Any, local: Any, group_id: str, now: dt.datetime, state_path: str,
             core_sources: Sequence[str] = (), clock: Callable[[], float] = time.monotonic,
             revoke_budget: float = REVOKE_BUDGET, create_limit: float = CREATE_START_LIMIT) -> Dict[str, Any]:
    """조회·판정 → 계정 잠금·세션 끊기 → 규칙 삭제 순서. 잠금을 먼저 해서, 규칙 삭제가 느려 시간 제한(systemd)에
    걸려도 만료 계정의 세션은 이미 끊겨 있게 한다(규칙 삭제는 1회 예약·ops-sweep도 한다).
    규칙 삭제는 시작부터 revoke_budget초까지만 하고 남은 것은 다음 회차로 미룬다(시간 제한으로 실패해 비상 잠금이
    살아 있는 승인 계정까지 잠그지 않게)."""
    started = clock()
    now = now.astimezone(dt.timezone.utc).replace(microsecond=0)
    report: Dict[str, Any] = {"at": ar.utc_text(now), "revoked": [], "revoke_errors": [], "locked": [], "lock_errors": []}
    revoke: List[Tuple[str, List[str]]] = []
    try:
        rules = aws.list_rules(group_id)
        keep, revoke = ar.decide(rules, now, core_sources)
        live = ar.live_grants(keep)
    except Exception as e:  # noqa: BLE001 - 조회·판정의 어떤 예외도 계정 잠금을 건너뛰게 두지 않는다(fail-closed)
        report["lookup_error"] = _err(e)
        stored = _stored_live(state_path, now)
        report["using"] = "stored" if stored is not None else "none(모든 요청 계정 잠금)"
        live = stored or {}
        revoke = []
    else:
        _store_live(state_path, now, live)
        report["live"] = sorted(live)
    accounts_ok = True
    try:
        accounts = local.list_accounts()
    except Exception as e:  # noqa: BLE001
        report["lock_errors"].append({"account": "*", "error": _err(e)})
        accounts, accounts_ok = [], False
    for name in ar.accounts_to_lock(accounts, live, now):
        try:
            if local.lock(name):
                report["locked"].append(name)
        except Exception as e:  # noqa: BLE001
            report["lock_errors"].append({"account": name, "error": _err(e)})
    for i, (rule_id, reasons) in enumerate(revoke):
        if clock() - started > revoke_budget:
            report["revoke_deferred"] = [r for r, _ in revoke[i:]]
            break
        try:
            aws.revoke(group_id, rule_id)
            report["revoked"].append({"rule_id": rule_id, "reasons": reasons})
        except Exception as e:  # noqa: BLE001
            report["revoke_errors"].append({"rule_id": rule_id, "reasons": reasons, "error": _err(e)})
    if "lookup_error" not in report and accounts_ok:
        _create_accounts(aws, local, live, set(accounts), report, lambda: clock() - started > create_limit, now)
    return report


def key_problem(body: Any, rid: str, expires: str) -> Optional[str]:
    """부여 함수가 쓴 키 기록이 이 요청 번호·규칙 만료와 맞는지. 맞으면 None."""
    try:
        rec = json.loads(body)
    except (TypeError, ValueError):
        return "키 기록이 JSON이 아님"
    if not isinstance(rec, dict) or rec.get("rid") != rid:
        return "키 기록의 요청 번호가 다름"
    if rec.get("expires") != expires:
        return "키 기록의 만료가 규칙 태그와 다름"
    if ar.ssh_key(rec.get("key")) != rec.get("key"):
        return "키 기록의 공개키 형식이 아님"
    return None


def _create_accounts(aws: Any, local: Any, live: Dict[str, str], existing: Any, report: Dict[str, Any],
                     over_budget: Callable[[], bool], now: dt.datetime) -> None:
    report["created"], report["create_errors"] = [], []
    todo = [rid for rid in sorted(live) if rid not in existing
            and (ar.parse_utc(live[rid]) or now) - now >= MIN_LEFT_TO_CREATE]
    for n, rid in enumerate(todo):
        if n >= MAX_CREATES or over_budget():
            report["create_deferred"] = todo[n:]
            break
        try:
            body = aws.get_key(rid)
            problem = key_problem(body, rid, live[rid])
            if problem:
                raise ValueError(problem)
            local.create(rid, json.loads(body)["key"], live[rid])
            report["created"].append(rid)
        except Exception as e:  # noqa: BLE001 - 못 만들면 들어갈 수 없을 뿐이다(fail-closed)
            report["create_errors"].append({"account": rid, "error": _err(e)})


def _err(e: BaseException) -> str:
    return ar.mask_ips(f"{type(e).__name__}: {e}")[:300]


def _stored_live(path: str, now: dt.datetime) -> Optional[Dict[str, str]]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        at = ar.parse_utc(data.get("at"))
        live = data.get("live")
        if at is None or not isinstance(live, dict) or now - at > STALE_AFTER or at > now + ar.CLOCK_SLACK:
            return None
        return {str(k): str(v) for k, v in live.items() if ar.RID_RE.match(str(k))}
    except (OSError, ValueError, AttributeError):
        return None


def _store_live(path: str, now: dt.datetime, live: Dict[str, str]) -> None:
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"at": ar.utc_text(now), "live": live}, f)
        os.replace(tmp, path)
    except OSError:
        pass  # 저장 실패는 다음 조회 실패 때 "근거 없음 → 모두 잠금"으로 이어진다(fail-closed)


Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _run(cmd: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=40, check=False)


class AwsCli:
    """bastion의 aws CLI(Amazon Linux 2023 기본)로 자기 SG 규칙을 읽고 지운다. 자격은 인스턴스 역할."""

    def __init__(self, region: str, run: Runner = _run):
        self.region, self.run = region, run

    def _call(self, args: List[str], connect: int = 5, read: int = 10) -> str:
        # 호출 하나의 시간을 묶는다(기본 연결 5초·읽기 10초, 재시도 횟수는 systemd 유닛의 AWS_MAX_ATTEMPTS=2).
        p = self.run(["aws", "--no-cli-pager", "--cli-connect-timeout", str(connect), "--cli-read-timeout", str(read),
                      "--region", self.region, "--output", "json"] + args)
        if p.returncode != 0:
            raise RuntimeError(f"aws {' '.join(args[:2])} 실패({p.returncode}): {ar.mask_ips(p.stderr.strip())[:200]}")
        return p.stdout

    def list_rules(self, group_id: str) -> List[Dict[str, Any]]:
        out = json.loads(self._call(["ec2", "describe-security-group-rules", "--filters", f"Name=group-id,Values={group_id}"]))
        rules = out.get("SecurityGroupRules")
        if not isinstance(rules, list):
            raise RuntimeError("규칙 목록 형식이 아님")
        return [r for r in rules if isinstance(r, dict) and r.get("GroupId") == group_id]

    def get_key(self, rid: str) -> str:
        if not ar.RID_RE.match(rid):
            raise ValueError("요청 번호 형식이 아님")
        out = json.loads(self._call(["ssm", "get-parameter", "--name", ar.KEY_PARAM_PREFIX + rid], connect=3, read=5))
        value = (out.get("Parameter") or {}).get("Value")
        if not isinstance(value, str):
            raise RuntimeError("키 기록 형식이 아님")
        return value

    def revoke(self, group_id: str, rule_id: str) -> None:
        try:
            self._call(["ec2", "revoke-security-group-ingress", "--group-id", group_id, "--security-group-rule-ids", rule_id])
        except RuntimeError as e:
            if "InvalidSecurityGroupRuleId.NotFound" not in str(e):
                raise


class LocalAccounts:
    """요청 번호 이름 계정을 만들고(키 파일 → useradd), 잠근다(키 파일 삭제 → 만료일 1 → 프로세스 끊기, root)."""

    def __init__(self, run: Runner = _run, passwd: str = "/etc/passwd", shadow: str = "/etc/shadow", keys_dir: str = KEYS_DIR):
        self.run, self.passwd, self.shadow, self.keys_dir = run, passwd, shadow, keys_dir

    def create(self, name: str, key: str, expires: str) -> None:
        """키 파일(root 소유 0644)을 먼저 쓰고 계정을 만든다. useradd가 실패하면 키 파일을 지운다.
        계정 만료일은 규칙 만료 다음 날(UTC)이다: 타이머가 멈췄을 때의 마지막 뒷받침이고, 실제 잠금은 타이머가 만료 1분 안에 한다."""
        exp = ar.parse_utc(expires)
        if not ar.RID_RE.match(name) or ar.ssh_key(key) != key or exp is None:
            raise ValueError("계정 이름·공개키·만료 형식이 아님")
        path = os.path.join(self.keys_dir, name)
        tmp = path + ".tmp"
        # expiry-time: sshd가 이 시각 뒤에는 키를 받지 않는다(타이머가 멈췄을 때의 뒷받침). 시스템 시간대 기준이라
        # cloud-init이 bastion 시간대를 UTC로 둔다(OpenSSH 8.7, Z 접미사는 쓰지 않음).
        with open(tmp, "w", encoding="ascii") as f:
            f.write(f'restrict,port-forwarding,expiry-time="{exp.strftime("%Y%m%d%H%M%S")}" {key}\n')
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        day = (exp + dt.timedelta(days=1)).date().isoformat()
        p = self.run(["timeout", "10", "useradd", "--no-create-home", "--no-user-group", "--gid", ar.ACCOUNT_GROUP, "--shell", "/usr/sbin/nologin",
                      "--expiredate", day, "--comment", "ops access", name])
        if p.returncode != 0:
            try:
                os.remove(path)
            except OSError:
                pass
            raise RuntimeError(f"useradd 실패({p.returncode}): {p.stderr.strip()[:200]}")

    def list_accounts(self) -> List[str]:
        with open(self.passwd, encoding="utf-8") as f:
            names = [line.split(":", 1)[0] for line in f if ":" in line]
        return [n for n in names if ar.RID_RE.match(n)]

    def _fully_locked(self, name: str) -> bool:
        """비밀번호 칸이 '!'로 시작하고 계정 만료일이 1 이하(usermod --expiredate 1)일 때만 잠김으로 본다.
        useradd 기본값 '!!'는 비밀번호만 없는 상태다. sshd(UsePAM yes)의 공개키 로그인을 막는 것은 만료일이다."""
        with open(self.shadow, encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split(":")
                if parts[0] == name:
                    exp = parts[7] if len(parts) > 7 else ""
                    return parts[1].startswith("!") and exp.isdigit() and int(exp) <= 1
        return False

    def lock(self, name: str) -> bool:
        """잠그고(만료일 1) 그 계정의 프로세스(SSH 세션)를 모두 끊는다. 상태가 바뀌었으면 True.
        잠금이 실패해도(passwd 잠금 경합 등) 세션은 끊는다. shadow를 못 읽으면 안 잠긴 것으로 보고 잠근다."""
        if not ar.RID_RE.match(name):
            raise ValueError("요청 번호 이름 계정이 아님")
        changed, errors = False, []
        try:
            os.remove(os.path.join(self.keys_dir, name))
            changed = True
        except FileNotFoundError:
            pass
        except OSError as e:
            errors.append(f"키 파일 삭제 실패: {type(e).__name__}")
        try:
            locked = self._fully_locked(name)
        except (OSError, ValueError):
            locked = False
        if not locked:
            try:
                p = self.run(["usermod", "--lock", "--expiredate", "1", name])
                if p.returncode == 0:
                    changed = True
                else:
                    errors.append(f"usermod 실패({p.returncode}): {p.stderr.strip()[:200]}")
            except Exception as e:  # noqa: BLE001
                errors.append(f"usermod 실패: {type(e).__name__}")
        try:
            k = self.run(["pkill", "-KILL", "-u", name])  # 0: 끊음, 1: 프로세스 없음
            if k.returncode == 0:
                changed = True
            elif k.returncode != 1:
                errors.append(f"pkill 실패({k.returncode}): {k.stderr.strip()[:200]}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"pkill 실패: {type(e).__name__}")
        if errors:
            raise RuntimeError("; ".join(errors))
        return changed


class _BrokenConfig:
    def __init__(self, err: BaseException):
        self.err = err

    def list_rules(self, group_id: str) -> List[Dict[str, Any]]:
        raise RuntimeError(f"설정 파일 오류: {type(self.err).__name__}")


def load(config_path: str) -> Tuple[Any, str, List[str]]:
    """(AWS 조회기, SG id, core 허용 SG 목록). 설정이 깨졌으면 조회가 늘 실패하는 조회기를 돌려
    run_once가 저장된 상태나 '모두 잠금'으로 가게 한다(설정 오류로 아무것도 안 하는 fail-open을 막음)."""
    try:
        with open(config_path, encoding="utf-8") as f:
            cfg = json.load(f)
        region, group_id = cfg["region"], cfg["group_id"]
        core = cfg.get("core_sources", [])
        if not (isinstance(region, str) and region and isinstance(group_id, str) and group_id.startswith("sg-")
                and isinstance(core, list) and all(isinstance(x, str) and x.startswith("sg-") for x in core)):
            raise ValueError("region·group_id·core_sources 형식")
        return AwsCli(region), group_id, core
    except Exception as e:  # noqa: BLE001
        return _BrokenConfig(e), "", []


def main(argv: Optional[Sequence[str]] = None) -> int:  # pragma: no cover - bastion 실물에서만
    ap = argparse.ArgumentParser(description="bastion 접근 규칙·계정 1분 회수")
    ap.add_argument("--config", default="/etc/ops-access/config.json")
    ap.add_argument("--state", default="/var/lib/ops-access/state.json")
    a = ap.parse_args(argv)
    aws, group_id, core = load(a.config)
    report = run_once(aws, LocalAccounts(), group_id, dt.datetime.now(dt.timezone.utc), a.state, core)
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    # 잠금 자체가 실패했으면(passwd 읽기·usermod·pkill) 1: OnFailure의 비상 잠금(모든 요청 계정)이 돈다.
    # 조회·규칙 삭제 오류는 3(systemd SuccessExitStatus=3: 잠금 판정은 했고 규칙은 1회 예약·ops-sweep도 지운다).
    # 잡지 못한 예외(1)·시간 제한·import 실패도 실패로 끝나 비상 잠금이 돈다.
    if report["lock_errors"]:
        return 1
    return HANDLED_ERRORS if report.get("lookup_error") or report["revoke_errors"] or report.get("create_errors") else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
