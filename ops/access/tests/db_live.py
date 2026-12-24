"""db_rehearsal.sh가 부르는 도우미(ops-agent 6단계-2e). 실제 DB 전용 함수 코드(db_access.py·pgwire.py)를
로컬 PG17 기본·복제본 컨테이너에 TLS verify-full·평문 비밀번호 인증(RDS IAM 토큰과 같은 길)으로 붙여 돌린다.
연결은 hostaddr=127.0.0.1(컨테이너 포트)로, 인증서 이름 검사는 pg-primary.test·pg-replica.test로 한다(libpq 형식과 같음).

환경 변수: OPSDB_CA(시험 CA), OPSDB_PRIMARY_PORT, OPSDB_REPLICA_PORT, OPSDB_ADMIN_PW(1회용), OPSDB_APP_PW(1회용).
출력은 JSON 한 줄. 비밀번호는 출력하지 않는다.
"""
import datetime as dt
import json
import os
import ssl
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db_access as d  # noqa: E402
import pgwire as pw  # noqa: E402

E = os.environ
CFG = {"primary_host": "pg-primary.test", "replica_host": "pg-replica.test", "primary_hostaddr": "127.0.0.1",
       "replica_hostaddr": "127.0.0.1", "primary_port": E.get("OPSDB_PRIMARY_PORT"), "replica_port": E.get("OPSDB_REPLICA_PORT"),
       "database": "app", "admin_user": "ops_access_admin", "region": "local", "ca_file": E.get("OPSDB_CA"), "timeout": 5.0}
d.LOG = lambda line: None  # 로그 줄은 시험 출력에 섞지 않는다


def sides() -> d.PgSides:
    return d.PgSides(CFG, lambda host, user: E["OPSDB_ADMIN_PW"])


def out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True))


def main(argv) -> int:
    cmd = argv[0]
    if cmd == "create":
        rid, minutes = argv[1], int(argv[2])
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        expires = d.ar.utc_text(now + dt.timedelta(minutes=minutes)) if minutes else argv[3]
        out(d.create({"rid": rid, "expires": expires}, sides(), now))
    elif cmd == "revoke":
        try:
            out(d.revoke({"rid": argv[1]}, sides()))
        except d.Incomplete as e:
            out({"outcome": "incomplete", "problems": str(e)})
    elif cmd == "sweep":
        out(d.sweep({}, sides()))
    elif cmd == "scalar":  # 관리 계정으로 한 칸 조회(권한 시험용)
        conn = sides().connect(argv[1])
        try:
            try:
                out({"value": conn.query(argv[2]).scalar()})
            except pw.PgError as e:
                out({"error": "pg:" + e.code, "message": str(e)[:200]})
        finally:
            conn.close()
    elif cmd == "connect":  # 연결 거절 시험: connect <쪽> <인증서 이름> <사용자> <비밀번호 변수> [CA 파일]
        side, name, user, pw_env = argv[1], argv[2], argv[3], argv[4]
        ca = argv[5] if len(argv) > 5 else CFG["ca_file"]
        try:
            conn = pw.Connection.open(name, int(CFG[side + "_port"]), user, "app", E[pw_env], ca, timeout=5.0,
                                      hostaddr="127.0.0.1")
            conn.close()
            out({"result": "connected"})
        except ssl.SSLCertVerificationError as e:
            out({"result": "cert_rejected", "detail": str(e.verify_message)})
        except pw.ProtocolError as e:
            out({"result": "protocol_refused", "detail": str(e)})
        except pw.PgError as e:
            out({"result": "pg_error", "detail": e.code})
    else:
        raise SystemExit("모르는 명령: " + cmd)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
