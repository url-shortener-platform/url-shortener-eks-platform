#!/usr/bin/python3 -I
"""요청 계정(op-xxxxxxxx)의 로그인 셸: 그 요청자 자신의 RDS IAM 토큰(15분, 읽기 복제본) 하나만 출력한다(ops-agent 6-2e-2).

sshd는 강제 명령을 로그인 셸로 `<셸> -c <강제 명령>` 꼴로 실행한다. 그 꼴 하나만 받고, 요청자가 보낸 명령(SSH_ORIGINAL_COMMAND:
명령·scp·sftp)이 있으면 거절한다. DB 사용자는 실제 uid의 이름에서만 정한다. 토큰은 stdout에만 쓰고 로그에는 넣지 않는다.
자세한 까닭: ops/access/README.md "DB 토큰". Python 3.9, 표준 라이브러리만, 같은 디렉터리의 모듈을 import하지 않는다.
"""
import json
import os
import pwd
import re
import subprocess
import sys
import syslog
from typing import Any, Callable, Mapping, Optional, Sequence, TextIO, Tuple

CONFIG = "/etc/ops-access/config.json"
FORCED = "ops-access-token"  # bastion_timer.FORCED_COMMAND, sshd ForceCommand와 같아야 한다(시험이 대조)
AWS = "/usr/bin/aws"
PORT = 5432
TIMEOUT = 25  # 초. aws CLI 시작(약 1초) + IMDS 자격(아래 2초 × 3회)
RID_RE = re.compile(r"^op-[0-9a-f]{8}\Z")
# access_rules.DB_HOST_RE와 같은 식(시험이 대조).
DB_HOST_RE = re.compile(r"^(?=.{1,253}\Z)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.rds\.amazonaws\.com\Z")
REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]\Z")
IPV4_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
# aws CLI에 물려줄 환경은 이것뿐이다. 요청자가 넘길 수 있는 값(sshd AcceptEnv의 LANG·LC_* 등)은 하나도 넘기지 않는다.
# 자격은 인스턴스 역할(IMDSv2)에서만 온다: 설정·자격 파일을 읽지 않는다.
AWS_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/nonexistent",
    "LANG": "C.UTF-8",
    "AWS_CONFIG_FILE": "/dev/null",
    "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
    "AWS_METADATA_SERVICE_TIMEOUT": "2",
    "AWS_METADATA_SERVICE_NUM_ATTEMPTS": "3",
    "AWS_PAGER": "",
}

REFUSED_COMMAND = "이 계정은 명령을 받지 않습니다. 명령 없이 접속하면 DB 토큰 하나를 줍니다(터널은 ssh -N -L)."
FAILED = "DB 토큰을 만들지 못했습니다({code}). 운영자에게 요청 번호와 함께 알려 주세요."
ISSUED = "DB 토큰(15분, 사용자 {user}, 읽기 복제본 전용). 위 한 줄을 DB 비밀번호로 씁니다."

Runner = Callable[..., "subprocess.CompletedProcess[str]"]
Logger = Callable[[int, str], None]


def decide(args: Sequence[str], env: Mapping[str, str], user: Optional[str]) -> Tuple[Optional[str], str]:
    """(DB 사용자, "") 또는 (None, 거절 코드). args는 스크립트 이름 뒤의 인자."""
    if list(args) != ["-c", FORCED]:
        return None, "argv"
    if env.get("SSH_ORIGINAL_COMMAND"):
        return None, "command"
    if not isinstance(user, str) or not RID_RE.match(user):
        return None, "user"
    return "op_" + user[3:], ""


def read_config(path: str) -> Tuple[str, str]:
    """(지역, 읽기 복제본 주소). 형식이 아니면 ValueError."""
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    region, host = cfg.get("region"), cfg.get("db_replica_host")
    if not (isinstance(region, str) and REGION_RE.match(region) and isinstance(host, str) and DB_HOST_RE.match(host)):
        raise ValueError("설정 형식")
    return region, host


def token_ok(token: str, host: str, db_user: str) -> bool:
    """aws CLI 출력이 이 복제본·이 사용자의 토큰 한 줄인지."""
    return (len(token) < 4096 and token.startswith(f"{host}:{PORT}/?") and not any(c.isspace() for c in token)
            and "Action=connect" in token and f"DBUser={db_user}&" in token + "&" and "X-Amz-Signature=" in token)


def _uid_name() -> Optional[str]:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return None


def _syslog(level: int, msg: str) -> None:
    syslog.openlog("ops-access-token", 0, syslog.LOG_AUTHPRIV)
    syslog.syslog(level, msg)


def main(args: Optional[Sequence[str]] = None, env: Optional[Mapping[str, str]] = None, user: Optional[str] = None,
         run: Runner = subprocess.run, out: Optional[TextIO] = None, err: Optional[TextIO] = None,
         log: Logger = _syslog, config: str = CONFIG) -> int:
    args = sys.argv[1:] if args is None else args
    env = os.environ if env is None else env
    user = _uid_name() if user is None else user
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    who = user if isinstance(user, str) and RID_RE.match(user) else "?"

    def refuse(code: str, detail: str = "") -> int:
        log(syslog.LOG_WARNING, f"refused account={who} reason={code}" + (f" detail={detail}" if detail else ""))
        print(REFUSED_COMMAND if code == "command" else FAILED.format(code=code), file=err)
        return 1

    db_user, why = decide(args, env, user)
    if db_user is None:
        return refuse(why)
    try:
        region, host = read_config(config)
    except Exception:  # noqa: BLE001 - 설정이 없거나 틀리면 토큰을 만들지 않는다
        return refuse("config")
    cmd = [AWS, "--no-cli-pager", "--region", region, "rds", "generate-db-auth-token",
           "--hostname", host, "--port", str(PORT), "--username", db_user]
    try:
        p = run(cmd, env=dict(AWS_ENV), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT, check=False)
    except Exception as e:  # noqa: BLE001 - 시간 초과·실행 실패
        return refuse("aws", type(e).__name__)
    if p.returncode != 0:
        # 실패 때 aws CLI의 stderr에는 토큰이 없다. 실물 진단용으로 IPv4 모양을 가리고 한 줄 200자만 남긴다(화면에는 코드만).
        return refuse("aws", f"rc={p.returncode} " + IPV4_RE.sub("<ip>", " ".join((p.stderr or "").split()))[:200])
    token = (p.stdout or "").strip()
    if not token_ok(token, host, db_user):
        return refuse("token")
    print(token, file=out)
    out.flush()
    print(ISSUED.format(user=db_user), file=err)
    log(syslog.LOG_INFO, f"issued account={who} db_user={db_user}")
    return 0


if __name__ == "__main__":  # pragma: no cover - bastion 실물에서만
    sys.exit(main())
