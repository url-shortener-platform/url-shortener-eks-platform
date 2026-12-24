"""PG 최소 클라이언트 시험(가짜 소켓, 네트워크 없음, ops-agent 6단계-2e).
TLS 인증서 검사(verify-full)와 실물 서버 응답은 db_rehearsal.sh(로컬 PG17 컨테이너)에서 본다."""
import socket
import ssl
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pgwire as pw  # noqa: E402


def msg(kind: bytes, body: bytes = b"") -> bytes:
    return kind + struct.pack("!i", len(body) + 4) + body


def auth(code: int, extra: bytes = b"") -> bytes:
    return msg(b"R", struct.pack("!i", code) + extra)


def ready(status: bytes = b"I") -> bytes:
    return msg(b"Z", status)


def error(code: str = "42501", text: str = "permission denied") -> bytes:
    return msg(b"E", b"SERROR\0C" + code.encode() + b"\0M" + text.encode() + b"\0\0")


def row_desc(*names: str) -> bytes:
    body = struct.pack("!h", len(names))
    for n in names:
        body += n.encode() + b"\0" + b"\0" * 18
    return msg(b"T", body)


def data_row(*values) -> bytes:
    body = struct.pack("!h", len(values))
    for v in values:
        if v is None:
            body += struct.pack("!i", -1)
        else:
            b = v.encode()
            body += struct.pack("!i", len(b)) + b
    return msg(b"D", body)


def complete(tag: str) -> bytes:
    return msg(b"C", tag.encode() + b"\0")


class FakeSock:
    def __init__(self, incoming: bytes, timeout_when_empty: bool = False):
        self.incoming = bytearray(incoming)
        self.sent = bytearray()
        self.closed = False
        self.timeout = None
        self.timeout_when_empty = timeout_when_empty

    def settimeout(self, value) -> None:
        self.timeout = value

    def recv(self, n: int) -> bytes:
        if not self.incoming and self.timeout_when_empty:
            raise socket.timeout("timed out")
        out = bytes(self.incoming[:n])
        del self.incoming[:n]
        return out

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def close(self) -> None:
        self.closed = True


def started(extra: bytes = b"") -> pw.Connection:
    """인증까지 끝난 연결(이후 받을 바이트는 extra)."""
    conn = pw.Connection(FakeSock(auth(3) + auth(0) + msg(b"S", b"server_version\x0017.9\0") + msg(b"K", b"\0" * 8) +
                                  ready() + extra))
    conn._startup("ops_access_admin", "urldb", "token-abc", "ops-access")
    conn._sock.sent.clear()
    return conn


class StartupTest(unittest.TestCase):
    def test_cleartext_password_is_sent_once_then_ready(self):
        sock = FakeSock(auth(3) + auth(0) + msg(b"S", b"server_version\x0017.9\0") + ready())
        conn = pw.Connection(sock)
        conn._startup("ops_access_admin", "urldb", "token-abc", "ops-access")
        sent = bytes(sock.sent)
        (n, proto) = struct.unpack("!ii", sent[:8])
        self.assertEqual(proto, pw.PROTOCOL_3_0)
        self.assertIn(b"user\0ops_access_admin\0database\0urldb\0", sent[8:n])
        self.assertEqual(sent[n:], msg(b"p", b"token-abc\0"))
        self.assertEqual(conn.params["server_version"], "17.9")

    def test_other_auth_methods_never_get_the_secret(self):
        for code in (5, 10, 7, 2, 99):  # MD5, SASL(SCRAM), GSS, Kerberos, 모르는 값
            sock = FakeSock(auth(code, b"salt") + ready())
            with self.assertRaises(pw.ProtocolError, msg=code):
                pw.Connection(sock)._startup("u", "d", "token-abc", "a")
            self.assertNotIn(b"token-abc", bytes(sock.sent), code)

    def test_second_password_request_is_refused(self):
        sock = FakeSock(auth(3) + auth(3) + auth(0) + ready())
        with self.assertRaises(pw.ProtocolError):
            pw.Connection(sock)._startup("u", "d", "token-abc", "a")
        self.assertEqual(bytes(sock.sent).count(b"token-abc"), 1)

    def test_ready_without_auth_ok_is_refused(self):
        with self.assertRaises(pw.ProtocolError):
            pw.Connection(FakeSock(auth(3) + ready()))._startup("u", "d", "p", "a")

    def test_login_error_raises_pg_error(self):
        with self.assertRaises(pw.PgError) as cm:
            pw.Connection(FakeSock(auth(3) + error("28000", "PAM authentication failed")))._startup("u", "d", "p", "a")
        self.assertEqual(cm.exception.code, "28000")

    def test_bad_lengths_and_closed_socket(self):
        with self.assertRaises(pw.ProtocolError):
            pw.Connection(FakeSock(b"R" + struct.pack("!i", 2)))._startup("u", "d", "p", "a")
        with self.assertRaises(pw.ProtocolError):
            pw.Connection(FakeSock(b"R" + struct.pack("!i", pw.MAX_MESSAGE + 1)))._startup("u", "d", "p", "a")
        with self.assertRaises(ConnectionError):
            pw.Connection(FakeSock(auth(3)))._startup("u", "d", "p", "a")


class QueryTest(unittest.TestCase):
    def test_rows_nulls_and_tag(self):
        conn = started(row_desc("rolname", "valid") + data_row("op_0123abcd", None) + data_row("op_ffffffff", "t") +
                       msg(b"N", b"SNOTICE\0Mhi\0\0") + complete("SELECT 2") + ready())
        res = conn.query("SELECT 1")
        self.assertEqual(res.columns, ["rolname", "valid"])
        self.assertEqual(res.rows, [("op_0123abcd", None), ("op_ffffffff", "t")])
        self.assertEqual(res.tag, "SELECT 2")
        self.assertEqual(bytes(conn._sock.sent), msg(b"Q", b"SELECT 1\0"))
        self.assertEqual(pw.column(res, "valid"), [None, "t"])
        self.assertEqual(pw.rows_as_dicts(res)[0], {"rolname": "op_0123abcd", "valid": None})

    def test_scalar(self):
        conn = started(row_desc("n") + data_row("3") + complete("SELECT 1") + ready())
        self.assertEqual(conn.query("SELECT 3").scalar(), "3")
        conn = started(complete("SELECT 0") + ready())
        with self.assertRaises(pw.ProtocolError):
            conn.query("SELECT 1 WHERE false").scalar()

    def test_error_is_raised_after_ready_and_connection_stays_usable(self):
        conn = started(error("42501") + ready(b"I") + complete("SET") + ready())
        with self.assertRaises(pw.PgError) as cm:
            conn.query("GRANT x TO y")
        self.assertEqual(cm.exception.code, "42501")
        self.assertEqual(conn.query("SET a = 1").tag, "SET")

    def test_multiple_statements_are_refused(self):
        conn = started(complete("CREATE ROLE") + complete("GRANT ROLE") + ready())
        with self.assertRaises(pw.ProtocolError):
            conn.query("CREATE ROLE a; GRANT b TO a")

    def test_timeout_discards_connection_so_next_query_cannot_read_stale_reply(self):
        conn = started()
        conn._sock.timeout_when_empty = True
        with self.assertRaises(socket.timeout):
            conn.query("SELECT pg_sleep(30)")
        self.assertTrue(conn.broken)
        self.assertTrue(conn._sock.closed)
        # 늦게 온 앞 질의의 응답이 있어도 다음 질의는 읽지 않고 거절한다
        conn._sock.incoming += row_desc("x") + data_row("stale") + complete("SELECT 1") + ready()
        sent = len(conn._sock.sent)
        with self.assertRaises(pw.ProtocolError):
            conn.query("SELECT 1")
        self.assertEqual(len(conn._sock.sent), sent)  # 보내지도 않음

    def test_protocol_error_and_cut_connection_discard_it(self):
        for extra in (complete("SELECT 1") + complete("SELECT 1") + ready(), msg(b"C", b"SELECT")[:3]):
            conn = started(extra)
            with self.assertRaises((pw.ProtocolError, ConnectionError)):
                conn.query("SELECT 1")
            self.assertTrue(conn.broken)
            with self.assertRaises(pw.ProtocolError):
                conn.query("SELECT 1")

    def test_server_error_keeps_connection(self):
        conn = started(msg(b"E", b"SERROR\0C42501\0Mno\0\0") + ready(b"I"))
        with self.assertRaises(pw.PgError):
            conn.query("SELECT 1")
        self.assertFalse(conn.broken)

    def test_transaction_status_is_kept(self):
        conn = started(complete("BEGIN") + ready(b"T"))
        conn.query("BEGIN")
        self.assertEqual(conn.tx_status, b"T")

    def test_unexpected_message_and_bad_row(self):
        with self.assertRaises(pw.ProtocolError):
            started(msg(b"G", b"\0\0\0") + ready()).query("COPY x FROM STDIN")
        with self.assertRaises(pw.ProtocolError):
            started(msg(b"D", struct.pack("!hi", 1, 50) + b"short") + ready()).query("SELECT 1")

    def test_nul_in_query_is_refused_before_sending(self):
        conn = started()
        with self.assertRaises(ValueError):
            conn.query("SELECT 1\0; DROP ROLE x")
        self.assertEqual(bytes(conn._sock.sent), b"")

    def test_close_sends_terminate(self):
        conn = started()
        conn.close()
        self.assertEqual(bytes(conn._sock.sent), msg(b"X"))
        self.assertTrue(conn._sock.closed)


class QuotingTest(unittest.TestCase):
    def test_ident(self):
        self.assertEqual(pw.ident("op_0123abcd"), "op_0123abcd")
        for bad in ("Op_1", "op-1", 'op_1"; drop', "", "a" * 64, None, "op_1 ", "1abc"):
            with self.assertRaises(ValueError, msg=bad):
                pw.ident(bad)

    def test_literal(self):
        self.assertEqual(pw.literal("2026-12-18 07:00:00+00"), "'2026-12-18 07:00:00+00'")
        self.assertEqual(pw.literal("it's"), "'it''s'")
        for bad in ("a\\'b", "a\0b", None):
            with self.assertRaises(ValueError):
                pw.literal(bad)


class OpenTest(unittest.TestCase):
    def test_server_refusing_tls_gets_no_startup(self):
        raw = FakeSock(b"N")
        with mock.patch.object(socket, "create_connection", return_value=raw) as cc:
            with self.assertRaises(pw.ProtocolError):
                pw.Connection.open("db.example", 5432, "u", "d", "token-abc", "/nonexistent.pem", hostaddr="127.0.0.1")
        cc.assert_called_once_with(("127.0.0.1", 5432), timeout=10.0)
        self.assertEqual(bytes(raw.sent), struct.pack("!ii", 8, pw.SSL_REQUEST_CODE))
        self.assertTrue(raw.closed)

    def test_tls_wraps_with_host_name_not_hostaddr_and_reads_one_byte(self):
        raw = FakeSock(b"S" + b"plaintext-injected")
        ctx = mock.Mock()
        ctx.wrap_socket.return_value = FakeSock(auth(3) + auth(0) + ready())
        with mock.patch.object(socket, "create_connection", return_value=raw):
            conn = pw.Connection.open("db.example", 5432, "u", "d", "token-abc", "unused", hostaddr="127.0.0.1",
                                      context=ctx)
        ctx.wrap_socket.assert_called_once_with(raw, server_hostname="db.example")
        self.assertEqual(bytes(raw.incoming), b"plaintext-injected")  # 1바이트만 읽고 나머지는 TLS에 맡김
        self.assertNotIn(b"token-abc", bytes(raw.sent))
        self.assertEqual(ctx.wrap_socket.return_value.timeout, 10.0)  # 읽기 제한을 따로 안 주면 연결 제한과 같다
        conn.close()

    def test_read_timeout_is_set_after_startup(self):
        raw = FakeSock(b"S")
        ctx = mock.Mock()
        ctx.wrap_socket.return_value = FakeSock(auth(3) + auth(0) + ready())
        with mock.patch.object(socket, "create_connection", return_value=raw) as cc:
            conn = pw.Connection.open("db.example", 5432, "u", "d", "token-abc", "unused", context=ctx, timeout=5.0,
                                      read_timeout=30.0)
        cc.assert_called_once_with(("db.example", 5432), timeout=5.0)
        self.assertEqual(ctx.wrap_socket.return_value.timeout, 30.0)
        conn.close()

    def test_tls_context_trusts_only_given_bundle_and_checks_names(self):
        with mock.patch.object(ssl, "create_default_context") as cdc:
            ctx = pw.tls_context("/bundle.pem")
        cdc.assert_called_once_with(ssl.Purpose.SERVER_AUTH, cafile="/bundle.pem")
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_tls_context_is_strict_on_every_python(self):
        real = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        real.verify_flags &= ~ssl.VERIFY_X509_STRICT  # 3.13 기본값이 켜 있어도 함수가 다시 켜는지 보려고 끈다
        with mock.patch.object(ssl, "create_default_context", return_value=real):
            ctx = pw.tls_context("/bundle.pem")
        self.assertTrue(ctx.verify_flags & ssl.VERIFY_X509_STRICT)

    def test_empty_password_is_refused_before_connecting(self):
        with mock.patch.object(socket, "create_connection") as cc:
            with self.assertRaises(ValueError):
                pw.Connection.open("db.example", 5432, "u", "d", "", "x")
        cc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
