"""접근 규칙 공통 판정 시험(네트워크 없음, ops-agent 6단계-2a)."""
import base64
import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import access_rules as ar  # noqa: E402

NOW = dt.datetime(2026, 12, 18, 6, 0, 0, tzinfo=dt.timezone.utc)
IP = "8.8.8.8/32"


def rule(**kw):
    created = kw.pop("created", NOW - dt.timedelta(minutes=10))
    expires = kw.pop("expires", NOW + dt.timedelta(minutes=50))
    tags = kw.pop("tags", None)
    r = {"SecurityGroupRuleId": "sgr-1", "GroupId": "sg-1", "IsEgress": False, "IpProtocol": "tcp",
         "FromPort": 22, "ToPort": 22, "CidrIpv4": IP,
         "Tags": [{"Key": k, "Value": v} for k, v in (tags if tags is not None else
                  ar.access_tags("op-0123abcd", created, expires, "12345")).items()]}
    r.update(kw)
    return r


class CidrTest(unittest.TestCase):
    def test_public_slash32_only(self):
        self.assertEqual(ar.public_cidr(IP), IP)
        for bad in ["10.0.0.1/32", "192.168.1.1/32", "100.64.0.1/32", "127.0.0.1/32", "169.254.169.254/32",
                    "192.0.2.1/32", "0.0.0.0/32", "255.255.255.255/32", "224.0.0.1/32", "8.8.8.0/24",
                    "8.8.8.8", " 8.8.8.8/32", "8.8.8.08/32", "8.8.8.8/032", "::1/128", "", None, 5]:
            self.assertIsNone(ar.public_cidr(bad), bad)

    def test_mask_ips(self):
        self.assertEqual(ar.mask_ips('peer: 8.8.8.8/32, TCP 22 (8.8.8.8)'), "peer: <ip>, TCP 22 (<ip>)")


KEY = "ssh-ed25519 " + base64.b64encode(ar.KEY_BLOB_HEAD + bytes(range(32))).decode()


class TrailingNewlineTest(unittest.TestCase):
    def test_formats_reject_trailing_newline(self):
        for rx, good in [(ar.RID_RE, "op-0123abcd"), (ar.ALIAS_RE, "jh-home"), (ar.CODE_RE, "0123456789ab"),
                         (ar.RUN_RE, "987"), (ar.SALT_RE, "a" * 32), (ar.TIME_RE, "2026-12-18T06:00:00Z")]:
            self.assertTrue(rx.match(good))
            self.assertIsNone(rx.match(good + "\n"), rx.pattern)


class KeyTest(unittest.TestCase):
    def test_accepts_one_ed25519_line_and_drops_comment(self):
        self.assertEqual(ar.ssh_key(KEY), KEY)
        self.assertEqual(ar.ssh_key(KEY + " jh@laptop (work)"), KEY)
        self.assertRegex(ar.key_fp(KEY), r"^SHA256:[A-Za-z0-9+/]{43}$")

    def test_rejects_other_shapes(self):
        body = KEY.split()[1]
        wrong_type = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25518" + ar.KEY_BLOB_HEAD[15:] + bytes(32)).decode()
        for bad in [None, 5, "", "ssh-rsa " + body, 'command="sh" ' + KEY, "restrict " + KEY, KEY + "\n" + KEY,
                    "\n" + KEY, " " + KEY, KEY[:-1], KEY + "=", "ssh-ed25519 " + wrong_type, "ssh-ed25519  " + body,
                    KEY + " " + "x" * 201, KEY + " \x07", KEY + "\n"]:
            self.assertIsNone(ar.ssh_key(bad), repr(bad)[:60])


class CodeTest(unittest.TestCase):
    def test_code_changes_with_every_field_and_salt(self):
        h, fp = ar.ip_hash("a" * 32, IP), ar.key_fp(KEY)
        base = ar.confirm_code("op-0123abcd", "jh-home", 60, "2026-12-18T06:30:00Z", h, 3, fp)
        self.assertRegex(base, r"^[0-9a-f]{12}$")
        self.assertEqual(base, ar.confirm_code("op-0123abcd", "jh-home", 60, "2026-12-18T06:30:00Z", h, 3, fp))
        variants = [("op-0123abce", "jh-home", 60, "2026-12-18T06:30:00Z", h, 3, fp),
                    ("op-0123abcd", "jh-work", 60, "2026-12-18T06:30:00Z", h, 3, fp),
                    ("op-0123abcd", "jh-home", 61, "2026-12-18T06:30:00Z", h, 3, fp),
                    ("op-0123abcd", "jh-home", 60, "2026-12-18T06:31:00Z", h, 3, fp),
                    ("op-0123abcd", "jh-home", 60, "2026-12-18T06:30:00Z", ar.ip_hash("b" * 32, IP), 3, fp),
                    ("op-0123abcd", "jh-home", 60, "2026-12-18T06:30:00Z", h, 4, fp),
                    ("op-0123abcd", "jh-home", 60, "2026-12-18T06:30:00Z", h, 3, "SHA256:other")]
        for v in variants:
            self.assertNotEqual(base, ar.confirm_code(*v), v)

    def test_parse_utc(self):
        self.assertEqual(ar.parse_utc("2026-12-18T06:00:00Z"), NOW)
        for bad in ["2026-12-18T06:00:00", "2026-12-18 06:00:00Z", "2026-12-18T06:00:00+00:00", "2026-13-01T00:00:00Z", None, 1]:
            self.assertIsNone(ar.parse_utc(bad), bad)


class RuleTest(unittest.TestCase):
    def test_valid_rule_kept(self):
        self.assertEqual(ar.rule_problems(rule(), NOW), [])

    def test_each_broken_condition_revokes(self):
        good = ar.access_tags("op-0123abcd", NOW - dt.timedelta(minutes=10), NOW + dt.timedelta(minutes=50), "12345")
        cases = {
            "tags 없음": rule(tags={}),
            "managed 다름": rule(tags=dict(good, **{"ops:managed": "manual"})),
            "rid 틀림": rule(tags=dict(good, **{"ops:rid": "op-XYZ"})),
            "run 틀림": rule(tags=dict(good, **{"ops:run": "abc"})),
            "created 틀림": rule(tags=dict(good, **{"ops:created": "어제"})),
            "expires 없음": rule(tags={k: v for k, v in good.items() if k != "ops:expires"}),
            "udp": rule(IpProtocol="udp"),
            "전체 포트": rule(IpProtocol="-1", FromPort=-1, ToPort=-1),
            "3389": rule(FromPort=3389, ToPort=3389),
            "포트 범위": rule(FromPort=22, ToPort=23),
            "/24": rule(CidrIpv4="8.8.8.0/24"),
            "0.0.0.0/0": rule(CidrIpv4="0.0.0.0/0"),
            "사설": rule(CidrIpv4="10.1.2.3/32"),
            "IPv6": rule(CidrIpv4=None, CidrIpv6="2001:db8::1/128"),
            "IPv6 섞임": rule(CidrIpv6="2001:db8::1/128"),
            "접두사 목록": rule(CidrIpv4=None, PrefixListId="pl-1"),
            "SG 참조": rule(CidrIpv4=None, ReferencedGroupInfo={"GroupId": "sg-2"}),
            "만료 지남": rule(expires=NOW),
            "생성 미래": rule(created=NOW + dt.timedelta(minutes=2), expires=NOW + dt.timedelta(minutes=30)),
            "240분 넘음": rule(created=NOW - dt.timedelta(minutes=1), expires=NOW + dt.timedelta(minutes=240)),
            "만료가 생성보다 앞": rule(created=NOW + dt.timedelta(seconds=30), expires=NOW + dt.timedelta(seconds=10)),
        }
        for name, r in cases.items():
            self.assertNotEqual(ar.rule_problems(r, NOW), [], name)

    def test_exactly_240_minutes_kept_and_slack_for_clock(self):
        self.assertEqual(ar.rule_problems(rule(created=NOW - dt.timedelta(minutes=1), expires=NOW + dt.timedelta(minutes=239)), NOW), [])
        self.assertEqual(ar.rule_problems(rule(created=NOW + dt.timedelta(seconds=30), expires=NOW + dt.timedelta(minutes=30)), NOW), [])

    def test_core_rule_only_with_allowed_group_reference(self):
        core = {"ops:managed": "core"}
        mon = rule(tags=core, CidrIpv4=None, IpProtocol="tcp", FromPort=9100, ToPort=9100, ReferencedGroupInfo={"GroupId": "sg-2"})
        self.assertEqual(ar.rule_problems(mon, NOW, ["sg-2"]), [])
        self.assertNotEqual(ar.rule_problems(mon, NOW), [])  # 허용 목록 없음(기본)
        self.assertNotEqual(ar.rule_problems(mon, NOW, ["sg-3"]), [])
        self.assertNotEqual(ar.rule_problems(rule(tags=core), NOW, ["sg-2"]), [])
        self.assertNotEqual(ar.rule_problems(rule(tags=core, ReferencedGroupInfo={"GroupId": "sg-2"}), NOW, ["sg-2"]), [])
        self.assertNotEqual(ar.rule_problems(rule(tags=core, CidrIpv4=None, ReferencedGroupInfo="sg-2"), NOW, ["sg-2"]), [])

    def test_problem_text_has_no_ip(self):
        for r in [rule(CidrIpv4="10.1.2.3/32"), rule(tags={"ops:managed": "core"})]:
            self.assertNotIn("10.1.2.3", " ".join(ar.rule_problems(r, NOW)))
            self.assertNotIn("8.8.8.8", " ".join(ar.rule_problems(r, NOW)))

    def test_decide_ignores_egress_and_splits(self):
        rules = [rule(), rule(SecurityGroupRuleId="sgr-2", FromPort=80, ToPort=80),
                 rule(SecurityGroupRuleId="sgr-3", IsEgress=True, IpProtocol="-1", CidrIpv4="0.0.0.0/0", Tags=[])]
        keep, revoke = ar.decide(rules, NOW)
        self.assertEqual([r["SecurityGroupRuleId"] for r in keep], ["sgr-1"])
        self.assertEqual([i for i, _ in revoke], ["sgr-2"])

    def test_live_grants_and_accounts(self):
        e1, e2 = NOW + dt.timedelta(minutes=50), NOW + dt.timedelta(minutes=20)
        kept = [rule(), rule(SecurityGroupRuleId="sgr-2", tags=ar.access_tags("op-0123abcd", NOW, e2, "1")),
                rule(SecurityGroupRuleId="sgr-3", tags=ar.access_tags("op-aaaabbbb", NOW, e1, "2"))]
        live = ar.live_grants(kept)
        self.assertEqual(live, {"op-0123abcd": ar.utc_text(e2), "op-aaaabbbb": ar.utc_text(e1)})
        accts = ["op-0123abcd", "op-aaaabbbb", "op-ccccdddd", "ec2-user", "ssm-user"]
        self.assertEqual(ar.accounts_to_lock(accts, live, NOW), ["op-ccccdddd"])
        self.assertEqual(ar.accounts_to_lock(accts, live, NOW + dt.timedelta(minutes=30)), ["op-0123abcd", "op-ccccdddd"])
        self.assertEqual(ar.accounts_to_lock(accts, {}, NOW), ["op-0123abcd", "op-aaaabbbb", "op-ccccdddd"])


if __name__ == "__main__":
    unittest.main()
