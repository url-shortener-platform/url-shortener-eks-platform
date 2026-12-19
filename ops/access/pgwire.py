"""PostgreSQL 최소 클라이언트(표준 라이브러리만, ops-agent 6단계-2e).

DB 전용 Lambda가 관리 계정(ops_access_admin, IAM 로그인)으로 RDS 기본·복제본에 붙을 때 쓴다. 외부 드라이버를 넣지 않는 까닭:
쓰는 범위가 작고(TLS, 평문 비밀번호 인증, 단순 질의), 경계 코드에 공급망 의존을 늘리지 않으려고(12-19 결정 2A).

다루는 것만 다룬다. 나머지는 모두 거절한다(fail-closed).
- TLS 필수. 서버가 TLS를 거절하면 끊는다. 인증서는 주어진 CA 묶음으로만 믿고(시스템 신뢰 저장소 안 씀), 이름을 검사한다(verify-full).
  X.509 엄격 검사(VERIFY_X509_STRICT)를 버전과 무관하게 켠다: Lambda의 python3.13은 기본으로 켜므로 시험(3.9·3.12)도 같게.
- host와 hostaddr를 나눌 수 있다(libpq와 같은 뜻): TCP 연결은 hostaddr로, 인증서 이름 검사는 host로 한다.
- 인증은 평문 비밀번호 요청(AuthenticationCleartextPassword)만 받는다. RDS IAM 토큰이 이 길로 가고, TLS 안에서만 보낸다.
  MD5·SCRAM·GSS 등 다른 방식을 서버가 요구하면 비밀을 보내지 않고 끊는다.
- 질의는 단순 질의(Query) 한 번에 한 문장. 결과가 두 문장 이상이면 오류로 본다. 서버가 이미 실행한 뒤 세는 것이라
  막는 장치가 아니라 탐지다(입력은 ident()·literal()로만 들어가므로 여러 문장이 될 길이 없다).
- 시간 초과·끊김·프로토콜 오류가 나면 연결을 버린다(닫고, 뒤 질의는 거절). 앞 질의의 남은 응답을 다음 질의가 읽지 않게.
  서버 오류(PgError)는 응답을 끝(ReadyForQuery)까지 읽은 뒤라 연결을 계속 쓸 수 있다.
- 연결 시간 제한(timeout)과 읽기 시간 제한(read_timeout)을 나눈다. 읽기 제한은 서버 statement_timeout보다 길게 준다.
- 결과 값은 글자(text 형식) 그대로 돌려준다. NULL은 None.

Python 3.9 호환(시험은 Mac 기본 python3).
"""
import re
import socket
import ssl
import struct
from typing import Dict, List, Optional, Sequence, Tuple

PROTOCOL_3_0 = 196608
SSL_REQUEST_CODE = 80877103
MAX_MESSAGE = 1 << 24  # 받은 메시지 하나의 상한(바이트). 넘으면 끊는다.
AUTH_OK, AUTH_CLEARTEXT = 0, 3
SAFE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}\Z")


class ProtocolError(Exception):
    """서버가 예상 밖으로 답했거나 지원하지 않는 것을 요구함. 연결은 버린다."""


class PgError(Exception):
    """서버가 ErrorResponse를 보냄. code는 SQLSTATE(예: 42501 권한 없음)."""

    def __init__(self, fields: Dict[str, str]):
        self.fields = fields
        self.code = fields.get("C", "")
        super().__init__(f"{fields.get('S', 'ERROR')} {self.code}: {fields.get('M', '')}")


class Result:
    def __init__(self, columns: List[str], rows: List[Tuple[Optional[str], ...]], tag: str):
        self.columns, self.rows, self.tag = columns, rows, tag

    def scalar(self) -> Optional[str]:
        if len(self.rows) != 1 or len(self.rows[0]) != 1:
            raise ProtocolError(f"한 칸 결과가 아님({len(self.rows)}행)")
        return self.rows[0][0]


def tls_context(cafile: str) -> ssl.SSLContext:
    """주어진 CA 묶음만 믿는다(cafile을 주면 시스템 기본 인증서는 읽지 않는다). TLS 1.2 이상, 이름 검사."""
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=cafile)
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_flags |= ssl.VERIFY_X509_STRICT  # 3.13 기본과 같게(3.9~3.12에서도)
    ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)  # 3.13 기본. 묶음에는 뿌리 인증서만 있어 뜻이 같다
    return ctx


def ident(name: str) -> str:
    """식별자(역할 이름 등). 소문자·숫자·밑줄만 받아 그대로 쓴다. 따옴표가 필요한 이름은 거절한다."""
    if not isinstance(name, str) or not SAFE_IDENT_RE.match(name):
        raise ValueError("식별자 형식이 아님")
    return name


def literal(value: str) -> str:
    """글자 상수. 작은따옴표만 겹친다. 역슬래시·NUL은 거절한다(standard_conforming_strings가 꺼진 서버에서도 안전하게)."""
    if not isinstance(value, str) or "\\" in value or "\0" in value:
        raise ValueError("상수에 쓸 수 없는 글자")
    return "'" + value.replace("'", "''") + "'"


def _cstring(data: bytes, pos: int) -> Tuple[str, int]:
    end = data.find(b"\0", pos)
    if end < 0:
        raise ProtocolError("문자열 끝이 없음")
    return data[pos:end].decode("utf-8", "replace"), end + 1


def _fields(data: bytes) -> Dict[str, str]:
    out: Dict[str, str] = {}
    pos = 0
    while pos < len(data) and data[pos:pos + 1] != b"\0":
        key = data[pos:pos + 1].decode("ascii", "replace")
        value, pos = _cstring(data, pos + 1)
        out[key] = value
    return out


def _row_description(data: bytes) -> List[str]:
    if len(data) < 2:
        raise ProtocolError("열 설명이 짧음")
    (count,) = struct.unpack("!h", data[:2])
    pos, names = 2, []
    for _ in range(count):
        name, pos = _cstring(data, pos)
        pos += 18  # 표 oid 4, 열 번호 2, 형식 oid 4, 길이 2, 수식어 4, 형식 코드 2
        if pos > len(data):
            raise ProtocolError("열 설명이 짧음")
        names.append(name)
    return names


def _data_row(data: bytes) -> Tuple[Optional[str], ...]:
    if len(data) < 2:
        raise ProtocolError("행이 짧음")
    (count,) = struct.unpack("!h", data[:2])
    pos, values = 2, []
    for _ in range(count):
        if pos + 4 > len(data):
            raise ProtocolError("행이 짧음")
        (n,) = struct.unpack("!i", data[pos:pos + 4])
        pos += 4
        if n == -1:
            values.append(None)
            continue
        if n < 0 or pos + n > len(data):
            raise ProtocolError("행 값 길이가 맞지 않음")
        values.append(data[pos:pos + n].decode("utf-8"))
        pos += n
    return tuple(values)


class Connection:
    """열린 연결 하나. open()으로 만든다. 한 번에 한 질의만, 스레드 공유 안 함."""

    def __init__(self, sock: socket.socket):
        self._sock = sock
        self.params: Dict[str, str] = {}
        self.tx_status = b"I"
        self.broken = False

    @classmethod
    def open(cls, host: str, port: int, user: str, database: str, password: str, cafile: str,
             timeout: float = 10.0, hostaddr: Optional[str] = None, application_name: str = "ops-access",
             context: Optional[ssl.SSLContext] = None, read_timeout: Optional[float] = None) -> "Connection":
        """timeout: 연결·TLS·인증까지. read_timeout: 그 뒤 질의 응답 기다림(없으면 timeout)."""
        for v in (user, database, password, application_name):
            if not isinstance(v, str) or "\0" in v or not v:
                raise ValueError("접속 값 형식이 아님")
        raw = socket.create_connection((hostaddr or host, port), timeout=timeout)
        try:
            raw.sendall(struct.pack("!ii", 8, SSL_REQUEST_CODE))
            # 정확히 1바이트만 읽는다. 뒤에 끼워 넣은 평문이 있어도 TLS 핸드셰이크가 실패하게(평문을 읽어 두지 않음).
            answer = raw.recv(1)
            if answer != b"S":
                raise ProtocolError("서버가 TLS를 받지 않음")
            sock = (context or tls_context(cafile)).wrap_socket(raw, server_hostname=host)
        except BaseException:
            raw.close()
            raise
        conn = cls(sock)
        try:
            conn._startup(user, database, password, application_name)
            sock.settimeout(read_timeout if read_timeout is not None else timeout)
        except BaseException:
            conn.close()
            raise
        return conn

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _recv_exact(self, n: int) -> bytes:
        chunks, left = [], n
        while left:
            chunk = self._sock.recv(min(left, 65536))
            if not chunk:
                raise ConnectionError("서버가 연결을 끊음")
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)

    def _read(self) -> Tuple[bytes, bytes]:
        head = self._recv_exact(5)
        (n,) = struct.unpack("!i", head[1:])
        if n < 4 or n > MAX_MESSAGE:
            raise ProtocolError("메시지 길이가 맞지 않음")
        return head[:1], self._recv_exact(n - 4)

    def _send(self, kind: bytes, body: bytes) -> None:
        self._sock.sendall(kind + struct.pack("!i", len(body) + 4) + body)

    def _startup(self, user: str, database: str, password: str, application_name: str) -> None:
        body = b"".join(k.encode() + b"\0" + v.encode() + b"\0" for k, v in
                        (("user", user), ("database", database), ("application_name", application_name),
                         ("client_encoding", "UTF8"))) + b"\0"
        self._sock.sendall(struct.pack("!ii", len(body) + 8, PROTOCOL_3_0) + body)
        sent = authed = False
        while True:
            kind, data = self._read()
            if kind == b"R":
                if len(data) < 4:
                    raise ProtocolError("인증 메시지가 짧음")
                (code,) = struct.unpack("!i", data[:4])
                if code == AUTH_OK:
                    authed = True
                elif code == AUTH_CLEARTEXT and not sent and not authed:
                    self._send(b"p", password.encode() + b"\0")
                    sent = True
                else:
                    raise ProtocolError(f"지원하지 않는 인증 요청({code})")
            elif kind == b"S":
                name, pos = _cstring(data, 0)
                self.params[name], _ = _cstring(data, pos)
            elif kind == b"E":
                raise PgError(_fields(data))
            elif kind in (b"K", b"N"):
                continue
            elif kind == b"Z":
                if not authed:
                    raise ProtocolError("인증 없이 준비됨")
                self.tx_status = data[:1]
                return
            else:
                raise ProtocolError(f"예상 밖 메시지({kind!r})")

    def query(self, sql: str) -> Result:
        """한 문장을 보내고 결과를 받는다. 서버 오류면 PgError(연결은 계속 쓸 수 있음).
        그 밖의 예외(시간 초과·끊김·프로토콜 오류)면 연결을 버리고, 뒤 질의는 ProtocolError로 거절한다."""
        if self.broken:
            raise ProtocolError("버린 연결(앞 질의에서 시간 초과·끊김·프로토콜 오류)")
        if not isinstance(sql, str) or "\0" in sql:
            raise ValueError("질의 형식이 아님")
        try:
            return self._query(sql)
        except PgError:
            raise
        except BaseException:
            self._discard()
            raise

    def _discard(self) -> None:
        self.broken = True
        try:
            self._sock.close()
        except Exception:  # noqa: BLE001
            pass

    def _query(self, sql: str) -> Result:
        self._send(b"Q", sql.encode() + b"\0")
        columns: List[str] = []
        rows: List[Tuple[Optional[str], ...]] = []
        tags: List[str] = []
        err: Optional[PgError] = None
        while True:
            kind, data = self._read()
            if kind == b"T":
                columns = _row_description(data)
            elif kind == b"D":
                rows.append(_data_row(data))
            elif kind == b"C":
                tags.append(_cstring(data, 0)[0])
            elif kind == b"I":
                tags.append("")
            elif kind == b"E":
                err = PgError(_fields(data))
            elif kind in (b"N", b"S", b"A"):
                continue
            elif kind == b"Z":
                self.tx_status = data[:1]
                break
            else:
                raise ProtocolError(f"예상 밖 메시지({kind!r})")
        if err is not None:
            raise err
        if len(tags) != 1:
            raise ProtocolError(f"한 질의에 한 문장만({len(tags)})")
        return Result(columns, rows, tags[0])

    def close(self) -> None:
        if self.broken:
            return
        self.broken = True
        try:
            self._send(b"X", b"")
        except Exception:  # noqa: BLE001 - 끊는 중 오류는 무시
            pass
        try:
            self._sock.close()
        except Exception:  # noqa: BLE001
            pass


def column(result: Result, name: str) -> List[Optional[str]]:
    i = result.columns.index(name)
    return [row[i] for row in result.rows]


def rows_as_dicts(result: Result, names: Sequence[str] = ()) -> List[Dict[str, Optional[str]]]:
    cols = list(names) or result.columns
    return [dict(zip(cols, row)) for row in result.rows]
