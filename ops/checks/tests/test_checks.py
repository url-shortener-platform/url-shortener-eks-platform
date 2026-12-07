"""ops-scope·ops-check·preflight·비용 판정 시험. 네트워크 없이 돈다.

완료 증명(2단계 계획 3): 경로 위반 PR 4건 실패, 나쁜 tfvars 3건 실패, 비용 +$5 통과·+$20 승인 필요·+$292 거절.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import catalog as c  # noqa: E402
import check_surface as cs  # noqa: E402
import cost_guard as cg  # noqa: E402
import preflight as pf  # noqa: E402
import scope as sc  # noqa: E402

CAT = c.load()
TF = "terraform/surface.auto.tfvars.json"
APP = "url-shortener-hermes-pr[bot]"
REPO = {"full_name": "url-shortener-platform/url-shortener-eks-platform"}


def pr(login=APP, base="main", head="ops/req-1", head_repo=REPO, sha="0" * 40):
    return {"user": {"login": login}, "base": {"ref": base, "repo": REPO},
            "head": {"ref": head, "repo": head_repo, "sha": sha}}


def files(*names, status="modified"):
    return [{"filename": n, "status": status} for n in names]


class CatalogTest(unittest.TestCase):
    def test_catalog_matches_pyyaml_when_available(self):
        try:
            import yaml  # CI에서는 해시 고정한 PyYAML로 대조한다
        except ImportError:
            self.skipTest("PyYAML 없음(로컬)")
        self.assertEqual(c.parse_yaml(c.CATALOG.read_text(encoding="utf-8")),
                         yaml.safe_load(c.CATALOG.read_text(encoding="utf-8")))

    def test_catalog_matches_terraform_module_rules(self):
        tf = (c.ROOT / "terraform/modules/surface/variables.tf").read_text(encoding="utf-8")
        keys = CAT["surfaces"][TF]["keys"]
        for cls in keys["rds_instance_class"]["enum"]:
            self.assertIn(f'"{cls}"', tf, "카탈로그 허용 목록과 Terraform 검증이 같아야 함")
        self.assertIn(f">= {keys['rds_allocated_storage']['minimum']}", tf)
        self.assertIn(f"<= {keys['rds_allocated_storage']['maximum']}", tf)

    def test_current_surface_file_is_valid(self):
        data = json.loads((c.ROOT / TF).read_text(encoding="utf-8"))
        self.assertEqual(c.validate(c.schema_for(CAT, TF), data), [])

    def test_unquoted_brackets_rejected_like_pyyaml(self):
        with self.assertRaises(ValueError):
            c.parse_yaml("a: [x[bot]]\n")
        self.assertEqual(c.parse_yaml("a: ['x[bot]']\n"), {"a": ["x[bot]"]})

    def test_grow_only_keys_are_not_reversible(self):
        for surface, spec in CAT["surfaces"].items():
            for k, ks in spec["keys"].items():
                if ks.get("grow_only"):
                    self.assertIs(ks.get("reversible"), False, f"{surface}:{k}")
                    self.assertEqual(spec.get("approval"), "owner", "되돌릴 수 없는 값은 승인 필요 파일에만")

    def test_annotation_is_one_escaped_line(self):
        line = c.annotation("error", "ops-finding", {"rule": "V3", "field": "a\n::warning::x%", "reason": "r"})
        self.assertTrue(line.startswith("::error title=ops-finding::"))
        self.assertNotIn("\n", line)
        self.assertIn("x%25", line)  # %는 이스케이프, 줄바꿈은 JSON이 \\n으로 바꿔 한 줄 유지
        with self.assertRaises(ValueError):
            c.annotation("debug", "ops-finding", {})

    def test_glob(self):
        self.assertTrue(c.glob_match(".github/workflows/x.yml", ".github/**"))
        self.assertTrue(c.glob_match("cluster-addons/x/rbac-read.yaml", "**/rbac*.yaml"))
        self.assertFalse(c.glob_match("terraform/dns/a.tf", "terraform/dns/surface.auto.tfvars.json"))


class ScopeTest(unittest.TestCase):
    def rules(self, p, f):
        kind, out = sc.judge(CAT, p, f)
        return kind, {x["rule"] for x in out}

    def test_app_value_pr_passes(self):
        self.assertEqual(self.rules(pr(), files(TF)), ("app", set()))

    def test_four_path_violations_fail(self):
        cases = [
            (pr(), files(".github/workflows/ops-check.yml"), "S4"),       # 검사 workflow 수정
            (pr(), files("terraform/rds.tf"), "S3"),                      # main에 코드
            (pr(), files("ops/catalog.yaml"), "S4"),                      # 카탈로그 수정
            (pr(base="feature-x"), files(TF), "S2"),                      # 허용되지 않은 base
        ]
        for p, f, rule in cases:
            with self.subTest(f=f[0]["filename"], base=p["base"]["ref"]):
                kind, rules = self.rules(p, f)
                self.assertEqual(kind, "app")
                self.assertIn(rule, rules)

    def test_mixed_delete_promote_and_fork(self):
        self.assertIn("S3", self.rules(pr(), files(TF, "url-shortener/app/main.py"))[1])
        self.assertIn("S5", self.rules(pr(), files(TF, status="removed"))[1])
        self.assertIn("S6", self.rules(pr(head="promote/abc"), files(TF))[1])   # 이름 형식이 틀린 승격 PR
        self.assertIn("S1", self.rules(pr(head_repo={"full_name": "evil/fork"}), files(TF))[1])

    def test_dev_allows_app_code_but_not_checks(self):
        self.assertEqual(self.rules(pr(base="dev"), files("url-shortener/app/main.py"))[1], set())
        self.assertIn("S4", self.rules(pr(base="dev"), files("terraform/modules/surface/variables.tf"))[1])

    def test_promotion_pr_from_dev_commit(self):
        """S6(2단계-8-3): dev에 있는 커밋을 main으로 올리는 승격 PR만 통과한다."""
        sha = "221fa01" + "a" * 33
        ok = pr(head="promote/op-0123abcd-221fa01", sha=sha)
        app = files("url-shortener/app/main.py", "url-shortener/url-shortener-chart/values.yaml", TF)
        self.assertEqual(sc.judge(CAT, ok, app, on_dev=True), ("app", []))
        cases = [
            (ok, app, False, "S6", "head.sha"),                                            # dev에 없는 커밋
            (ok, app, None, "S6", "head.sha"),                                             # dev 확인 못 함
            (pr(head="promote/op-0123abcd-221fa01", sha="b" * 40), app, True, "S6", "head"),  # 이름과 head 커밋이 다름
            (pr(base="dev", head="promote/op-0123abcd-221fa01", sha=sha), app, True, "S6", "base"),
            (ok, files(".github/workflows/ci-cd.yml"), True, "S4", ".github/workflows/ci-cd.yml"),
            (ok, files("ops/checks/scope.py"), True, "S4", "ops/checks/scope.py"),
            (ok, files("docs/x.md"), True, "S3", "docs/x.md"),                             # dev·main 허용 밖
            (ok, files(TF, status="removed"), True, "S5", TF),                             # 값 파일 삭제는 그대로 금지
        ]
        for p, f, on_dev, rule, field in cases:
            with self.subTest(head=p["head"]["ref"], base=p["base"]["ref"], f=f[0]["filename"], on_dev=on_dev):
                _, out = sc.judge(CAT, p, f, on_dev=on_dev)
                self.assertIn((rule, field), {(x["rule"], x["field"]) for x in out})
        # 앱 코드 파일 삭제는 승격에서 허용(값 파일이 아님)
        self.assertEqual(sc.judge(CAT, ok, files("url-shortener/app/old.py", status="removed"), on_dev=True), ("app", []))
        # 승격 이름이 아닌 AI PR이 main에 앱 코드를 넣으면 그대로 S3
        self.assertIn("S3", self.rules(pr(), files("url-shortener/app/main.py"))[1])

    def test_dev_sync_pr_from_main_commit(self):
        """S7(2단계-8-3): main에 있는 커밋을 그대로 dev에 맞추는 PR만 통과한다. 경로는 보지 않는다(이미 main 검토를 거침)."""
        sha = "0eb439d" + "c" * 33
        ok = pr(base="dev", head="sync/op-0123abcd-0eb439d", sha=sha)
        f = files(".github/workflows/ops-notify.yml", "ops/checks/scope.py", TF)
        self.assertEqual(sc.judge(CAT, ok, f, on_main=True), ("app", []))
        cases = [
            (ok, False, "head.sha"), (ok, None, "head.sha"),
            (pr(base="main", head="sync/op-0123abcd-0eb439d", sha=sha), True, "base"),
            (pr(base="dev", head="sync/op-0123abcd-0eb439d", sha="d" * 40), True, "head"),
            (pr(base="dev", head="sync/x", sha=sha), True, "head"),
        ]
        for p, on_main, field in cases:
            with self.subTest(head=p["head"]["ref"], base=p["base"]["ref"], on_main=on_main):
                _, out = sc.judge(CAT, p, f, on_main=on_main)
                self.assertIn(("S7", field), {(x["rule"], x["field"]) for x in out})

    def test_human_pr_is_not_scoped(self):
        self.assertEqual(self.rules(pr(login="joungGo"), files(".github/workflows/x.yml")), ("human", set()))


class ValuesTest(unittest.TestCase):
    BASE = json.dumps({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 40})

    def run_eval(self, head_text, extra_files=()):
        f = files(TF, *extra_files)
        return cs.evaluate(CAT, f, lambda p: head_text, lambda p: self.BASE if p == TF else None)

    def test_good_value(self):
        res = self.run_eval(json.dumps({"rds_instance_class": "db.t3.small", "rds_allocated_storage": 60}))
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["roots"], ["terraform"])

    def test_three_bad_tfvars_fail(self):
        bad = [
            ({"rds_instance_class": "db.r5.4xlarge", "rds_allocated_storage": 40}, "허용 목록"),   # 목록 밖 종류
            ({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 20}, "줄이기 금지"),   # 40→20 축소
            ({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 40, "publicly_accessible": True}, "카탈로그에 없는 키"),
        ]
        for data, reason in bad:
            with self.subTest(reason=reason):
                res = self.run_eval(json.dumps(data))
                self.assertTrue(any(reason in f["reason"] for f in res["findings"]), res["findings"])

    def test_type_range_and_format(self):
        self.assertTrue(self.run_eval(json.dumps({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": "60"}))["findings"])
        self.assertTrue(self.run_eval(json.dumps({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 500}))["findings"])
        self.assertEqual(self.run_eval("{not json")["findings"][0]["rule"], "V2")

    def test_unknown_value_files_and_requests(self):
        res = self.run_eval(self.BASE, extra_files=["ops/surface/prod/open/x.yaml", "ops/requests/r1.json", "README.md"])
        rules = {f["rule"] for f in res["findings"]}
        self.assertEqual(rules, {"V1", "V6"})
        self.assertEqual(res["skipped"], ["README.md"])


DNS = "terraform/dns/surface.auto.tfvars.json"


class DnsValuesTest(unittest.TestCase):
    """DNS 레코드 값(설계 결정 2·T3): 하위 존 안의 A 별칭·CNAME·TXT만, NS·SOA·IP·존 밖 이름·비밀값은 거절."""

    def run_eval(self, records, base=None):
        head = json.dumps({"dns_records": records})
        return cs.evaluate(CAT, files(DNS), lambda p: head,
                           lambda p: json.dumps({"dns_records": base or {}}) if p == DNS else None)

    def test_good_records_pass_and_use_dns_root(self):
        res = self.run_eval({
            "status": {"type": "A", "value": "traefik-nlb"},
            "docs": {"type": "CNAME", "value": "api.bidservice.store", "ttl": 600},
            "_acme-challenge.status": {"type": "TXT", "value": "token-abc_123"},
        })
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["roots"], ["dns"])

    def test_bad_records_fail(self):
        bad = {
            "NS 위임": ({"sub": {"type": "NS", "value": "ns-1.awsdns-01.org"}}, "허용하지 않는 레코드 종류"),
            "SOA": ({"x": {"type": "SOA", "value": "ns-1.awsdns-01.org"}}, "허용하지 않는 레코드 종류"),
            "IP 직접": ({"status": {"type": "A", "value": "203.0.113.10"}}, "IP 주소"),
            "TXT 안 IP": ({"t": {"type": "TXT", "value": "allow 10.0.0.1"}}, "IP 주소"),
            "존 밖 이름": ({"api.bidservice.store.": {"type": "A", "value": "traefik-nlb"}}, "상대 이름"),
            "대문자 이름": ({"Status": {"type": "A", "value": "traefik-nlb"}}, "상대 이름"),
            "비밀값": ({"v": {"type": "TXT", "value": "AKIAABCDEFGHIJKLMNOP"}}, "비밀값"),
            "모르는 별칭": ({"status": {"type": "A", "value": "some-other-lb"}}, "NLB 별칭"),
            "외부 CNAME": ({"docs": {"type": "CNAME", "value": "evil.example.com"}}, "CNAME 대상"),
            "밑줄 A": ({"_x": {"type": "A", "value": "traefik-nlb"}}, "밑줄"),
            "ttl 범위": ({"status": {"type": "A", "value": "traefik-nlb", "ttl": 5}}, "ttl"),
            "모르는 필드": ({"status": {"type": "A", "value": "traefik-nlb", "weight": 10}}, "필드"),
        }
        for label, (records, reason) in bad.items():
            with self.subTest(label=label):
                res = self.run_eval(records)
                self.assertTrue(any(reason in f["reason"] for f in res["findings"]), res["findings"])
                self.assertTrue(all(f["field"].startswith(DNS + ":dns_records") for f in res["findings"]))

    def test_too_many_and_wrong_shape(self):
        many = {f"r{i}": {"type": "A", "value": "traefik-nlb"} for i in range(21)}
        self.assertTrue(any("20개" in f["reason"] for f in self.run_eval(many)["findings"]))
        res = cs.evaluate(CAT, files(DNS), lambda p: json.dumps({"dns_records": []}), lambda p: None)
        self.assertTrue(any("object" in f["reason"] for f in res["findings"]))

    def test_current_dns_file_is_valid(self):
        data = json.loads((c.ROOT / DNS).read_text(encoding="utf-8"))
        self.assertEqual(c.validate(c.schema_for(CAT, DNS), data), [])

    def test_catalog_matches_terraform_dns_rules(self):
        tf = (c.ROOT / "terraform/modules/dns_values/variables.tf").read_text(encoding="utf-8")
        spec = CAT["surfaces"][DNS]["keys"]["dns_records"]
        self.assertIn(f"length(var.dns_records) <= {spec['max_items']}", tf)
        self.assertIn("contains([" + ", ".join(f'"{x}"' for x in spec["record_types"]) + "], r.type)", tf)
        self.assertIn("contains([" + ", ".join(f'"{x}"' for x in spec["alias_targets"]) + "], r.value)", tf)
        self.assertIn(f'endswith(r.value, "{spec["cname_suffix"]}")', tf)
        self.assertIn(f"r.ttl >= {spec['ttl_min']} && r.ttl <= {spec['ttl_max']}", tf)
        for rx in (c.IPV4_RE, c.SECRET_RE):  # 같은 정규식(HCL 문자열은 역슬래시를 두 번 적고, 묶음은 (?: 대신 ( 를 씀)
            self.assertIn(rx.pattern.replace("(?:", "(").replace("\\", "\\\\"), tf)

    def test_dns_files_are_scoped(self):
        self.assertEqual(ScopeTest().rules(pr(), files(DNS)), ("app", set()))
        self.assertIn("S3", ScopeTest().rules(pr(), files("terraform/dns/main.tf"))[1])
        self.assertIn("S4", ScopeTest().rules(pr(), files("terraform/modules/dns_values/variables.tf"))[1])


ALERTS = "url-shortener/url-shortener-chart/ops-alerts.json"
ALERT_TPL = "url-shortener/url-shortener-chart/templates/prometheusrule.yaml"


class AlertValuesTest(unittest.TestCase):
    """앱 알람 기준값(설계 P4, 2단계-8-4): 기준값·지속 시간만 범위 안에서 바꾸고, 규칙 식·끄기·새 키는 거절."""

    def current(self):
        return json.loads((c.ROOT / ALERTS).read_text(encoding="utf-8"))

    def run_eval(self, data):
        return cs.evaluate(CAT, files(ALERTS), lambda p: json.dumps(data),
                           lambda p: json.dumps(self.current()) if p == ALERTS else None)

    def test_current_file_is_valid_and_needs_owner(self):
        self.assertEqual(c.validate(c.schema_for(CAT, ALERTS), self.current()), [])
        self.assertEqual(CAT["surfaces"][ALERTS]["approval"], "owner")

    def test_good_change_passes_without_terraform(self):
        res = self.run_eval(dict(self.current(), high_error_rate_ratio=0.03, api_p95_for="5m"))
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["roots"], [])

    def test_bad_changes_fail(self):
        cur = self.current()
        drop = dict(cur)
        del drop["db_p99_for"]
        bad = {
            "기준 너무 느슨": (dict(cur, high_error_rate_ratio=0.5), "보다 큼"),
            "기준 너무 빡빡": (dict(cur, api_p95_seconds=0.1), "보다 작음"),
            "지속 시간 목록 밖": (dict(cur, high_error_rate_for="30s"), "허용 목록"),
            "숫자를 문자열로": (dict(cur, db_p99_seconds="0.5"), "형식"),
            "규칙 끄기 키": (dict(cur, enabled=False), "카탈로그에 없는 키"),
            "Watchdog 키": (dict(cur, watchdog_enabled=False), "카탈로그에 없는 키"),
            "키 삭제": (drop, "필수 키"),
        }
        for label, (data, reason) in bad.items():
            with self.subTest(label=label):
                res = self.run_eval(data)
                self.assertTrue(any(reason in f["reason"] for f in res["findings"]), res["findings"])

    def test_template_reads_every_catalog_key(self):
        keys = set(CAT["surfaces"][ALERTS]["keys"])
        self.assertEqual(set(self.current()), keys)
        tpl = (c.ROOT / ALERT_TPL).read_text(encoding="utf-8")
        for k in sorted(keys):
            with self.subTest(key=k):
                self.assertIn("{{ $a.%s }}" % k, tpl)   # 템플릿이 값을 쓴다
                self.assertIn('"%s"' % k, tpl)         # 없으면 렌더 실패(fail) 목록에 있다

    def test_alert_values_are_scoped_to_main(self):
        self.assertEqual(ScopeTest().rules(pr(), files(ALERTS)), ("app", set()))
        self.assertIn("S3", ScopeTest().rules(pr(), files(ALERTS, ALERT_TPL))[1])   # main에서 규칙 식은 못 바꿈


class PreflightTest(unittest.TestCase):
    def test_repo_preflight_pr_mode_passes(self):
        rows = pf.run("pr", c.ROOT)
        self.assertFalse([r for r in rows if r[0] == "실패"], rows)
        self.assertTrue(any(r[0] == "건너뜀" and r[1] == "시계" for r in rows))

    def test_apply_mode_is_not_wired_yet(self):
        self.assertTrue(any(r[0] == "실패" for r in pf.run("apply", c.ROOT)))

    def test_expiry(self):
        now = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)
        keys = {"expires_at": {"expires": True, "max_hours": 24}}
        res = lambda v: pf.check_expiry({"expires_at": v}, keys, now)[0][0]  # noqa: E731
        self.assertEqual(res("2026-12-03T14:00:00Z"), "통과")
        self.assertEqual(res("2026-12-03T11:00:00Z"), "실패")
        self.assertEqual(res("2026-12-05T12:00:00Z"), "실패")
        self.assertEqual(res("2026-12-03T14:00:00"), "실패")

    def test_clock(self):
        now = dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc)
        self.assertEqual(pf.check_clock(lambda: now + dt.timedelta(seconds=30), now)[0], "통과")
        self.assertEqual(pf.check_clock(lambda: now + dt.timedelta(seconds=90), now)[0], "실패")


class CostTest(unittest.TestCase):
    def test_three_bands(self):
        base = {"totalMonthlyCost": "100.00"}
        for head, level in [("105.00", "pass"), ("120.00", "approve"), ("392.00", "reject")]:
            with self.subTest(head=head):
                self.assertEqual(cg.judge(CAT, base, {"totalMonthlyCost": head})["level"], level)

    def test_other_json_shapes(self):
        self.assertEqual(cg.monthly({"summary": {"totalMonthlyCost": "7.5"}}), 7.5)
        with self.assertRaises(ValueError):
            cg.monthly({})


if __name__ == "__main__":
    unittest.main()
