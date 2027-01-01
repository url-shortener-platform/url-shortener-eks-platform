"""IP 차단(ops-agent 7단계 T3)의 클러스터 쪽 시험: 입구 검사의 모양, 고정 부품, 자동 해제 작업의 판정.

입구 검사 식의 실제 평가는 API 서버에서 본다(lab 실물). 여기서는 고정해야 할 값이 빠지지 않았는지 본다. 비밀값·클러스터 접속 없음.
"""
import contextlib
import datetime as dt
import io
import re
import types
import unittest
import urllib.error
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
ADDONS = REPO / "cluster-addons"
NAMES = [f"block-{i:02d}-{p}" for i in range(1, 21) for p in ("web", "websecure")]
NOW = dt.datetime(2027, 1, 1, 6, 0, tzinfo=dt.timezone.utc)


def load_all(path):
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.policy, self.binding, self.allow, self.allow_binding, self.parts, self.parts_binding = load_all(ADDONS / "ops-access/manifests/act-block-only.yaml")
        self.exprs = " ".join(v["expression"] for d in (self.policy, self.allow) for v in d["spec"]["validations"])

    def test_scope_and_fail_closed(self):
        spec = self.policy["spec"]
        self.assertEqual(spec["failurePolicy"], "Fail")
        self.assertEqual(spec["matchConstraints"], {"resourceRules": [
            {"apiGroups": ["traefik.io"], "apiVersions": ["*"], "operations": ["CREATE", "UPDATE"], "resources": ["*"]}]})
        self.assertEqual(spec["matchConditions"], [{"name": "ops-exec-act-group",
                                                    "expression": "'ops-exec-act' in request.userInfo.groups"}])
        self.assertEqual(self.binding["spec"], {
            "policyName": self.policy["metadata"]["name"], "validationActions": ["Deny"]})

    def test_missing_allowlist_blocks_only_block_routes(self):
        """매개변수가 없으면 그룹 조건보다 먼저 거부된다. 넓게 걸면 Argo CD도 Traefik 자원을 못 만든다(2027-01-01 lab 실측)."""
        self.assertNotIn("paramKind", self.policy["spec"])
        self.assertNotIn("params.", " ".join(v["expression"] for v in self.policy["spec"]["validations"]))
        spec = self.allow["spec"]
        self.assertEqual(spec["failurePolicy"], "Fail")
        self.assertEqual(spec["matchConditions"], self.policy["spec"]["matchConditions"])
        self.assertEqual(spec["matchConstraints"]["objectSelector"], {"matchLabels": {"ops-exec/block": "true"}})
        self.assertIn("orValue({}) == {'ops-exec/block': 'true'}", self.exprs, "라벨을 강제해야 대조를 빼고 지나가지 못한다")
        self.assertEqual(self.allow_binding["spec"], {
            "policyName": self.allow["metadata"]["name"], "validationActions": ["Deny"],
            "paramRef": {"name": "url-shortener-ipallowlist", "namespace": "url-shortener", "parameterNotFoundAction": "Deny"}})

    def test_param_is_the_live_allowlist(self):
        mw, = load_all(REPO / "url-shortener/k8s/traefik/middleware-ipallowlist.yaml")
        ref = self.allow_binding["spec"]["paramRef"]
        self.assertEqual((mw["metadata"]["name"], mw["metadata"]["namespace"]), (ref["name"], ref["namespace"]))
        self.assertEqual(self.allow["spec"]["paramKind"], {"apiVersion": mw["apiVersion"], "kind": mw["kind"]})
        self.assertTrue(mw["spec"]["ipAllowList"]["sourceRange"])

    def test_no_block_without_the_deny_part(self):
        """ops-block이 안 깔렸거나 값이 다르면 차단 만들기를 거부한다: 막지 못했는데 성공으로 보고하지 않게."""
        mw = next(d for d in load_all(ADDONS / "ops-block/manifests/ops-block.yaml") if d["metadata"]["name"] == "ops-block-deny")
        spec = self.parts["spec"]
        for k in ("failurePolicy", "paramKind", "matchConstraints", "matchConditions"):
            self.assertEqual(spec[k], self.allow["spec"][k], k)
        self.assertEqual([v["expression"] for v in spec["validations"]], [f"params.spec == {mw['spec']}"])
        self.assertEqual(self.parts_binding["spec"], {
            "policyName": self.parts["metadata"]["name"], "validationActions": ["Deny"],
            "paramRef": {"name": "ops-block-deny", "namespace": mw["metadata"]["namespace"], "parameterNotFoundAction": "Deny"}})

    def test_policy_applies_before_the_permission(self):
        for d in (self.policy, self.binding, self.allow, self.allow_binding, self.parts, self.parts_binding):
            self.assertEqual(d["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"], "-1")

    def test_host_is_the_api_host(self):
        for f in ("ingress.yaml", "ingress-http-redirect.yaml"):
            ing, = load_all(REPO / "url-shortener/k8s/traefik" / f)
            self.assertIn(f"== '{ing['spec']['rules'][0]['host']}'", self.exprs)

    def test_everything_is_pinned(self):
        for needle in ("^block-(0[1-9]|1[0-9]|20)-(web|websecure)$", "^([1-9]|[1-5][0-9]|60)$", "== 100000",
                       "[{'name': 'ops-block-deny'}]", "== 'ops-block-sink'", "ingressClassName == 'traefik'",
                       "prefixLength() == 32", "family() == 4", "metadata.?finalizers", "metadata.?ownerReferences",
                       "metadata.?labels", "params.spec.ipAllowList.sourceRange", "'10.0.0.0/8'", "'100.64.0.0/10'"):
            self.assertIn(needle, self.exprs)


class PartsTest(unittest.TestCase):
    def setUp(self):
        self.docs = {(d["kind"], d["metadata"]["name"]): d for d in load_all(ADDONS / "ops-block/manifests/ops-block.yaml")}

    def test_deny_middleware_is_never_empty(self):
        """빈 목록이면 Traefik이 차단 경로를 빼 버려 그냥 통과한다(2027-01-01 lab 실측)."""
        mw = self.docs[("Middleware", "ops-block-deny")]
        self.assertEqual(mw["metadata"]["namespace"], "url-shortener")
        self.assertEqual(mw["spec"], {"ipAllowList": {"sourceRange": ["192.0.2.1/32"]}})

    def test_sink_reaches_no_pod(self):
        self.assertEqual(self.docs[("Service", "ops-block-sink")]["spec"], {"ports": [{"port": 80}]})

    def test_expire_role_is_list_and_named_delete(self):
        group = {"apiGroups": ["traefik.io"], "resources": ["ingressroutes"]}
        self.assertEqual(self.docs[("Role", "ops-block-expire")]["rules"],
                         [{**group, "verbs": ["list"]}, {**group, "resourceNames": NAMES, "verbs": ["delete"]}])
        self.assertEqual(self.docs[("RoleBinding", "ops-block-expire")]["subjects"],
                         [{"kind": "ServiceAccount", "name": "ops-block-expire", "namespace": "ops-block"}])

    def test_cronjob_every_five_minutes_and_locked_down(self):
        spec = self.docs[("CronJob", "ops-block-expire")]["spec"]
        self.assertEqual((spec["schedule"], spec["concurrencyPolicy"]), ("*/5 * * * *", "Forbid"))
        self.assertLess(spec["startingDeadlineSeconds"], 300)
        self.assertNotIn("suspend", spec)
        pod = spec["jobTemplate"]["spec"]["template"]["spec"]
        c, = pod["containers"]
        self.assertRegex(c["image"], r"@sha256:[0-9a-f]{64}$")
        self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertEqual(c["securityContext"]["capabilities"], {"drop": ["ALL"]})
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)

    def test_application(self):
        app = yaml.safe_load((ADDONS / "ops-block/application.yaml").read_text())
        self.assertEqual(app["metadata"], {"name": "ops-block", "namespace": "argocd"})
        self.assertEqual(app["spec"]["source"]["path"], "cluster-addons/ops-block/manifests")


class ExpireTest(unittest.TestCase):
    def setUp(self):
        docs = load_all(ADDONS / "ops-block/manifests/ops-block.yaml")
        code, = [d["data"]["expire.py"] for d in docs if d["kind"] == "ConfigMap"]
        self.m = types.ModuleType("expire")
        exec(compile(code, "expire.py", "exec"), self.m.__dict__)

    def item(self, name="block-01-web", ago=0, minutes="10"):
        ann = {"ops-exec/request-id": "op-0123abcd"}
        if minutes is not None:
            ann["ops-exec/minutes"] = minutes
        made = (NOW - dt.timedelta(seconds=ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"metadata": {"name": name, "uid": "u-" + name, "creationTimestamp": made, "annotations": ann},
                "spec": {"routes": [{"match": "ClientIP(`198.51.100.7/32`)"}]}}

    def run_main(self, items, codes=None):
        gone = []

        def api(method, path, body=None):
            if method == "GET":
                return NOW, {"items": items}
            name = path.rsplit("/", 1)[1]
            e = (codes or {}).get(name)
            if isinstance(e, int):
                raise urllib.error.HTTPError(path, e, "", {}, None)
            if e:
                raise e
            gone.append((name, body["preconditions"]["uid"]))
            return NOW, {}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = self.m.main(api)
        return rc, gone, buf.getvalue()

    def test_boundary(self):
        self.assertFalse(self.m.expired(self.item(ago=599), NOW))
        self.assertTrue(self.m.expired(self.item(ago=600), NOW))
        self.assertFalse(self.m.expired(self.item(ago=3599, minutes="60"), NOW))

    def test_bad_minutes_are_released_at_once(self):
        for bad in (None, "", "0", "61", "600", "-1", "1e3", " 5", "x"):
            self.assertTrue(self.m.expired(self.item(minutes=bad), NOW), bad)

    def test_never_touches_other_routes(self):
        for name in ("api", "block-00-web", "block-21-web", "block-1-web", "block-01-web-x", "x-block-01-web"):
            self.assertFalse(self.m.expired(self.item(name=name, ago=99999, minutes=None), NOW), name)

    def test_deletes_only_expired_with_uid_and_prints_no_ip(self):
        rc, gone, text = self.run_main([self.item(ago=700), self.item("block-02-web", ago=60), self.item("api", ago=9999)])
        self.assertEqual((rc, gone), (0, [("block-01-web", "u-block-01-web")]))
        self.assertIn("op-0123abcd", text)
        self.assertIsNone(re.search(r"\d+\.\d+\.\d+\.\d+", text))

    def test_one_failure_does_not_stop_the_rest_and_fails_the_job(self):
        items = [self.item(f"block-0{i}-web", ago=700) for i in (1, 2, 3)]
        rc, gone, _ = self.run_main(items, {"block-01-web": 403, "block-02-web": TimeoutError()})
        self.assertEqual((rc, [g[0] for g in gone]), (1, ["block-03-web"]))

    def test_already_gone_or_replaced_is_fine(self):
        rc, _, _ = self.run_main([self.item(ago=700), self.item("block-02-web", ago=700)], {"block-01-web": 404, "block-02-web": 409})
        self.assertEqual(rc, 0)


class TraefikValuesTest(unittest.TestCase):
    def setUp(self):
        app = yaml.safe_load((ADDONS / "traefik/application.yaml").read_text())
        self.v = yaml.safe_load(app["spec"]["source"]["helm"]["values"])

    def test_access_log_is_json_without_headers(self):
        self.assertEqual(self.v["accessLog"], {"enabled": True, "format": "json"})

    def test_block_router_hash_is_dropped_from_metrics(self):
        rules = self.v["metrics"]["prometheus"]["serviceMonitor"]["metricRelabelings"]
        self.assertEqual([(r["sourceLabels"], r["targetLabel"]) for r in rules], [(["router"], "router"), (["exported_service"], "exported_service")])
        for r in rules:
            rx, rep = re.compile(r["regex"]), r["replacement"].replace("${1}", r"\1").replace("${2}", r"\2")
            self.assertEqual(rx.fullmatch("url-shortener-block-01-websecure-091d46938c12f692a6da@kubernetescrd").expand(rep),
                             "url-shortener-block-01-websecure@kubernetescrd")
            self.assertIsNone(rx.fullmatch("url-shortener-url-shortener-traefik-ingress-api-bidservice-store@kubernetes"))


if __name__ == "__main__":
    unittest.main()
