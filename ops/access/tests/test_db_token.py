"""요청 계정 로그인 셸(토큰 스크립트) 시험(가짜 aws CLI·가짜 syslog, 네트워크 없음, ops-agent 6단계-2e-2)."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import access_rules as ar  # noqa: E402
import bastion_timer as bt  # noqa: E402
import db_token as tk  # noqa: E402

HOST = "replica.test.ap-northeast-2.rds.amazonaws.com"
TOKEN = (f"{HOST}:5432/?Action=connect&DBUser=op_0123abcd&X-Amz-Algorithm=AWS4-HMAC-SHA256"
         "&X-Amz-Credential=ASIAEXAMPLE%2F20261219%2Fap-northeast-2%2Frds-db%2Faws4_request&X-Amz-Date=20261219T000000Z"
         "&X-Amz-Expires=900&X-Amz-SignedHeaders=host&X-Amz-Security-Token=SESSION&X-Amz-Signature=" + "ab" * 32)
FORCED_ARGS = ["-c", "ops-access-token"]


def done(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class TokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = os.path.join(self.tmp.name, "config.json")
        self.write_config({"region": "ap-northeast-2", "group_id": "sg-b", "core_sources": [], "db_replica_host": HOST})
        self.calls, self.logs = [], []
        self.result = done(out=TOKEN + "\n")

    def write_config(self, cfg):
        with open(self.config, "w") as f:
            f.write(json.dumps(cfg) if isinstance(cfg, dict) else cfg)

    def run_aws(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def main(self, args=FORCED_ARGS, env=None, user="op-0123abcd"):
        out, err = io.StringIO(), io.StringIO()
        rc = tk.main(args, {} if env is None else env, user, self.run_aws, out, err,
                     lambda level, msg: self.logs.append(msg), self.config)
        return rc, out.getvalue(), err.getvalue()

    def assert_no_secret_in_logs(self):
        for msg in self.logs:
            self.assertNotIn("X-Amz", msg)
            self.assertNotIn("SESSION", msg)

    def test_prints_only_own_token_for_the_forced_command(self):
        rc, out, err = self.main(env={"SSH_CONNECTION": "8.8.8.8 5 10.0.0.1 22", "LANG": "x", "AWS_PROFILE": "evil"})
        self.assertEqual(rc, 0)
        self.assertEqual(out, TOKEN + "\n")  # stdout에는 토큰 한 줄만(PGPASSWORD="$(ssh …)"로 받을 수 있게)
        self.assertIn("op_0123abcd", err)
        cmd, kw = self.calls[0]
        self.assertEqual(cmd, ["/usr/bin/aws", "--no-cli-pager", "--region", "ap-northeast-2", "rds", "generate-db-auth-token",
                               "--hostname", HOST, "--port", "5432", "--username", "op_0123abcd"])
        # 요청자 환경(LANG·AWS_PROFILE 등)은 하나도 넘기지 않는다. 자격은 인스턴스 역할에서만.
        self.assertEqual(kw["env"], tk.AWS_ENV)
        self.assertNotIn("AWS_PROFILE", kw["env"])
        self.assertEqual(kw["env"]["AWS_CONFIG_FILE"], "/dev/null")
        self.assertIs(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(self.logs, ["issued account=op-0123abcd db_user=op_0123abcd"])  # IP·토큰 없음
        self.assert_no_secret_in_logs()

    def test_refuses_commands_scp_and_sftp(self):
        for original in ["psql -h primary", "scp -t /tmp", "/usr/libexec/openssh/sftp-server", "sh"]:
            self.calls.clear()
            self.logs.clear()
            rc, out, err = self.main(env={"SSH_ORIGINAL_COMMAND": original})
            self.assertEqual((rc, out), (1, ""), original)
            self.assertEqual(self.calls, [])
            self.assertIn("명령을 받지 않습니다", err)
            self.assertEqual(self.logs, ["refused account=op-0123abcd reason=command"])  # 요청자 명령 내용은 남기지 않음

    def test_refuses_anything_but_the_forced_form(self):
        for args in [[], ["-c"], ["-c", "sh"], ["-c", "ops-access-token", "x"], ["-l"], ["ops-access-token"]]:
            self.calls.clear()
            rc, out, _ = self.main(args=args)
            self.assertEqual((rc, out, self.calls), (1, "", []), args)
        self.assertTrue(all(m.endswith("reason=argv") for m in self.logs))

    def test_db_user_comes_only_from_the_account_name(self):
        for user in ["root", "ec2-user", "op-0123ABCD", "op-0123abcd ", "op_0123abcd", None]:
            self.calls.clear()
            self.logs.clear()
            rc, out, _ = self.main(user=user, env={"USER": "op-0123abcd", "LOGNAME": "op-0123abcd"})
            self.assertEqual((rc, out, self.calls), (1, "", []), user)
            self.assertEqual(self.logs, ["refused account=? reason=user"])

    def test_refuses_without_a_valid_config(self):
        for cfg in ["{", {"region": "ap-northeast-2"}, {"region": "ap-northeast-2", "db_replica_host": "169.254.169.254"},
                    {"region": "ap-northeast-2", "db_replica_host": "evil.example.com"},
                    {"region": "us-east-1; x", "db_replica_host": HOST}]:
            self.write_config(cfg)
            self.calls.clear()
            rc, out, err = self.main()
            self.assertEqual((rc, out, self.calls), (1, "", []), cfg)
            self.assertIn("(config)", err)
        os.remove(self.config)
        self.assertEqual(self.main()[0], 1)

    def test_aws_failure_shows_only_a_code_and_logs_masked_detail(self):
        self.result = done(rc=255, err="Unable to locate credentials from 169.254.169.254\nline2")
        rc, out, err = self.main()
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("(aws)", err)
        self.assertNotIn("credentials", err)
        self.assertEqual(self.logs, ["refused account=op-0123abcd reason=aws detail=rc=255 Unable to locate credentials from <ip> line2"])
        self.result = subprocess.TimeoutExpired(["aws"], 25)
        self.logs.clear()
        self.assertEqual(self.main()[0], 1)
        self.assertEqual(self.logs, ["refused account=op-0123abcd reason=aws detail=TimeoutExpired"])

    def test_refuses_output_that_is_not_this_users_replica_token(self):
        for bad in [TOKEN.replace("op_0123abcd", "op_0123abcde"), TOKEN.replace("op_0123abcd", "op_ffffffff"),
                    TOKEN.replace(HOST, "primary.test.ap-northeast-2.rds.amazonaws.com"), TOKEN.replace("X-Amz-Signature", "X"),
                    TOKEN + " extra", "", "x" * 5000]:
            self.result = done(out=bad)
            self.logs.clear()
            rc, out, err = self.main()
            self.assertEqual((rc, out), (1, ""), bad[:40])
            self.assertIn("(token)", err)
            self.assert_no_secret_in_logs()

    def test_constants_match_the_timer_and_rules(self):
        self.assertEqual(tk.FORCED, bt.FORCED_COMMAND)
        self.assertEqual(tk.DB_HOST_RE.pattern, ar.DB_HOST_RE.pattern)
        self.assertEqual(tk.RID_RE.pattern, ar.RID_RE.pattern)
        self.assertEqual(tk.PORT, ar.DB_PORT)
        self.assertEqual(os.path.basename(bt.TOKEN_SHELL), "db_token.py")
        src = (Path(__file__).resolve().parent.parent / "db_token.py").read_text(encoding="utf-8")
        self.assertTrue(src.startswith("#!/usr/bin/python3 -I\n"))  # 요청자 환경의 PYTHON* 변수·사용자 site를 무시
        # 요청자 권한으로 도는 코드: 같은 디렉터리의 다른 모듈을 import하지 않는다
        self.assertNotIn("import access_rules", src)
        self.assertNotIn("sys.path.insert", src)

    def test_db_host_pattern(self):
        for ok in [HOST, "urlshortener-replica.abc123xyz.ap-northeast-2.rds.amazonaws.com"]:
            self.assertTrue(ar.DB_HOST_RE.match(ok), ok)
        for bad in ["169.254.169.254", "localhost", "x.rds.amazonaws.com.evil.com", "-x.rds.amazonaws.com", "X.rds.amazonaws.com",
                    "a..rds.amazonaws.com", "a.rds.amazonaws.com\n", "a" * 250 + ".rds.amazonaws.com", 'a.rds.amazonaws.com"']:
            self.assertFalse(ar.DB_HOST_RE.match(bad), bad)


if __name__ == "__main__":
    unittest.main()
