"""ops-agent 6단계-3d 정적 시험: EKS 접근 RBAC·StorageClass·Loki·Alloy·I7·I8 규칙·terraform 접근 경계.

클러스터·AWS에 붙지 않는다. PyYAML만 쓴다(ops/checks/requirements.lock).
promtool 시험은 OPS_PROMTOOL(고정 Prometheus 3.11.2의 promtool 경로)이 있을 때만 돈다. 건너뛴 검사는 검증 완료가 아니다.

돌리기: python3 -m unittest discover -s cluster-addons/tests -v
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
ADDONS = REPO / "cluster-addons"
TF = REPO / "terraform"
PLATFORM_GIT = "https://github.com/url-shortener-platform/url-shortener-eks-platform.git"

READ_GROUP = "ops-agent-read"
LOKI_SIZE = "ops/surface/prod/owned/loki.json"
ACT_GROUP = "ops-exec-act"
CLUSTER_ID = "urlshortener"

# IP 차단 자리(7단계 T3): 20개 × 80·443
BLOCK_NAMES = [f"block-{i:02d}-{p}" for i in range(1, 21) for p in ("web", "websecure")]

# 서비스 프록시로 열어 둘 서비스:포트(네임스페이스별). 이 밖은 모두 거부여야 한다.
PROXY_NAMES = {
    "monitoring": {
        "kube-prometheus-stack-prometheus:9090",
        "kube-prometheus-stack-alertmanager:9093",
        "loki-gateway:80",
    },
}
WRITE_VERBS = {"create", "update", "patch", "delete", "deletecollection", "escalate", "bind", "impersonate",
               "approve", "sign", "*"}
NEVER_RESOURCES = {"secrets", "configmaps", "serviceaccounts", "serviceaccounts/token", "pods/exec", "pods/attach",
                   "pods/portforward", "pods/ephemeralcontainers", "nodes/proxy", "pods/proxy", "*",
                   "roles", "rolebindings", "clusterroles", "clusterrolebindings",
                   "certificatesigningrequests", "tokenreviews", "subjectaccessreviews"}


def load_all(path):
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def load(path):
    return yaml.safe_load(path.read_text())


# ── RBAC ────────────────────────────────────────────────────────────────

class Rbac:
    """rbac.yaml 하나에서 그룹별 실효 권한을 계산한다(RBAC 평가 규칙 그대로: 규칙 합집합, 거부 없음)."""

    def __init__(self, docs):
        self.docs = docs
        self.roles = {}       # (kind, ns, name) -> rules
        self.bindings = []    # (kind, ns, roleRef, subjects)
        for d in docs:
            k, md = d["kind"], d["metadata"]
            if k in ("Role", "ClusterRole"):
                self.roles[(k, md.get("namespace"), md["name"])] = d.get("rules", [])
            elif k in ("RoleBinding", "ClusterRoleBinding"):
                self.bindings.append((k, md.get("namespace"), d["roleRef"], d.get("subjects", [])))

    def rules_for(self, group, ns):
        """group이 ns(None = 클러스터 범위 요청)에서 가지는 규칙."""
        out = []
        for kind, bns, ref, subjects in self.bindings:
            if not any(s.get("kind") == "Group" and s.get("name") == group for s in subjects):
                continue
            role_ns = None if ref["kind"] == "ClusterRole" else bns
            rules = self.roles.get((ref["kind"], role_ns, ref["name"]), [])
            if kind == "ClusterRoleBinding" or bns == ns:
                out.extend(rules)
        return out

    def allowed(self, group, verb, resource, ns=None, name=None, api_group=""):
        for r in self.rules_for(group, ns):
            if api_group not in r.get("apiGroups", []) and "*" not in r.get("apiGroups", []):
                continue
            if resource not in r.get("resources", []) and "*" not in r.get("resources", []):
                continue
            if verb not in r.get("verbs", []) and "*" not in r.get("verbs", []):
                continue
            names = r.get("resourceNames")
            if names and name not in names:
                continue
            return True
        return False


class OpsAccessRbacTest(unittest.TestCase):
    def setUp(self):
        self.docs = load_all(ADDONS / "ops-access/manifests/rbac.yaml")
        self.rbac = Rbac(self.docs)

    def test_only_rbac_objects_labelled_and_no_aggregation(self):
        kinds = {d["kind"] for d in self.docs}
        self.assertEqual(kinds, {"ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding"})
        for d in self.docs:
            labels = d["metadata"].get("labels", {})
            self.assertEqual(labels.get("app.kubernetes.io/part-of"), "ops-agent", d["metadata"]["name"])
            self.assertFalse(any(k.startswith("rbac.authorization.k8s.io/aggregate-to") for k in labels),
                             "우리 규칙이 기본 view/edit/admin으로 흘러가면 안 된다")
            self.assertNotIn("aggregationRule", d, "집계 ClusterRole이면 다른 규칙이 끌려 들어온다")

    def test_no_secret_configmap_or_escalation_resource_anywhere(self):
        for (kind, ns, name), rules in self.rbac.roles.items():
            for r in rules:
                for field in ("apiGroups", "resources", "verbs"):
                    self.assertNotIn("*", r.get(field, []), f"{kind}/{name} {field}에 와일드카드")
                bad = NEVER_RESOURCES.intersection(r.get("resources", []))
                self.assertFalse(bad, f"{kind}/{name}에 금지 자원 {bad}")
                self.assertNotIn("nonResourceURLs", r)

    def test_bindings_only_bind_our_roles_to_our_two_groups(self):
        for kind, ns, ref, subjects in self.bindings_list():
            self.assertTrue(subjects, "빈 subjects")
            for s in subjects:
                self.assertEqual(s.get("kind"), "Group", "ServiceAccount·User 주체 없음(접근 항목 그룹만)")
                self.assertIn(s["name"], {READ_GROUP, ACT_GROUP})
                self.assertFalse(s["name"].startswith("system:"))
            role_ns = None if ref["kind"] == "ClusterRole" else ns
            self.assertIn((ref["kind"], role_ns, ref["name"]), self.rbac.roles,
                          f"{kind}가 이 파일 밖의 역할({ref['name']}, 예: view·edit·cluster-admin)을 묶는다")
        # 조치 그룹은 클러스터 범위로 묶이지 않는다
        for kind, ns, ref, subjects in self.bindings_list():
            if any(s["name"] == ACT_GROUP for s in subjects):
                self.assertEqual((kind, ns, ref["kind"], ref["name"]), ("RoleBinding", "url-shortener", "Role", ACT_GROUP))

    def bindings_list(self):
        return self.rbac.bindings

    def test_write_verbs_only_patch_on_url_shortener_api(self):
        writes = []
        for (kind, ns, name), rules in self.rbac.roles.items():
            for r in rules:
                w = WRITE_VERBS.intersection(r.get("verbs", []))
                if w:
                    writes.append((kind, ns, name, sorted(w), r))
        self.assertEqual(len(writes), 3, writes)
        kind, ns, name, verbs, rule = writes[0]
        self.assertEqual((kind, ns, name, verbs), ("Role", "url-shortener", ACT_GROUP, ["patch"]))
        self.assertEqual(rule, {"apiGroups": ["apps"], "resources": ["deployments"],
                                "resourceNames": ["url-shortener-api"], "verbs": ["get", "patch"]})
        # IP 차단(7단계 T3): 만들기(내용은 act-block-only.yaml이 좁힘)와 정해진 이름 40개의 읽기·지우기. 고치기·목록은 없다
        block = {"apiGroups": ["traefik.io"], "resources": ["ingressroutes"]}
        self.assertEqual(self.rbac.roles[("Role", "url-shortener", ACT_GROUP)],
                         [rule, {**block, "verbs": ["create"]}, {**block, "resourceNames": BLOCK_NAMES, "verbs": ["get", "delete"]}],
                         "조치 Role은 이 셋뿐")

    def test_service_proxy_get_only_and_names_fixed(self):
        seen = {}
        for (kind, ns, name), rules in self.rbac.roles.items():
            for r in rules:
                if "services/proxy" in r.get("resources", []):
                    self.assertEqual(kind, "Role", "프록시는 네임스페이스 Role로만")
                    self.assertEqual(r["resources"], ["services/proxy"], "프록시 규칙에 다른 자원을 섞지 않는다")
                    self.assertEqual(r["verbs"], ["get"], "프록시는 get만(POST=create는 silence 생성)")
                    self.assertTrue(r.get("resourceNames"), "프록시는 resourceNames 필수")
                    seen.setdefault(ns, set()).update(r["resourceNames"])
        self.assertEqual(seen, PROXY_NAMES)

    def test_named_rules_do_not_use_list_or_watch(self):
        # list·watch·create는 resourceNames로 좁혀지지 않는다
        for (kind, ns, name), rules in self.rbac.roles.items():
            for r in rules:
                if r.get("resourceNames"):
                    ok = {"get", "delete"} if r["resources"] == ["ingressroutes"] else {"get", "patch"}
                    self.assertTrue(set(r["verbs"]) <= ok, (name, r))

    def test_effective_permissions_matrix(self):
        a = self.rbac.allowed
        mon = "monitoring"
        # 읽기 그룹: 관측 세 곳 프록시 GET만
        for svc in PROXY_NAMES[mon]:
            self.assertTrue(a(READ_GROUP, "get", "services/proxy", mon, svc), svc)
            self.assertFalse(a(READ_GROUP, "create", "services/proxy", mon, svc), "silence POST는 거부")
            self.assertFalse(a(READ_GROUP, "delete", "services/proxy", mon, svc), "silence DELETE는 거부")
        self.assertFalse(a(READ_GROUP, "get", "services/proxy", "url-shortener", "url-shortener-svc:80"), "앱은 확인 파드 지표로 본다")
        for bad in ("kube-prometheus-stack-alertmanager:http-web", "kube-prometheus-stack-alertmanager:8080",
                    "kube-prometheus-stack-grafana:80", "kube-prometheus-stack-operator:443", "loki:9095",
                    "loki:3100", "loki:http-metrics", "loki-gateway:http-metrics"):
            self.assertFalse(a(READ_GROUP, "get", "services/proxy", mon, bad), bad)
        self.assertFalse(a(READ_GROUP, "get", "services/proxy", "kube-system", "loki:3100"))
        self.assertFalse(a(READ_GROUP, "get", "services/proxy", "argocd", "argocd-server:80"))
        for ns in (None, "monitoring", "url-shortener", "argocd", "kube-system"):
            for res in ("secrets", "configmaps"):
                for verb in ("get", "list", "watch"):
                    self.assertFalse(a(READ_GROUP, verb, res, ns, "x"), (ns, res, verb))
                    self.assertFalse(a(ACT_GROUP, verb, res, ns, "x"), (ns, res, verb))
        self.assertTrue(a(READ_GROUP, "get", "pods", "url-shortener", "p"))
        for ns in ("url-shortener", "monitoring", "kube-system"):
            self.assertTrue(a(READ_GROUP, "get", "pods/log", ns, "p"), ns)
        for ns in (None, "argocd", "default", "karpenter"):
            self.assertFalse(a(READ_GROUP, "get", "pods/log", ns, "p"), f"{ns} 로그는 읽지 않는다")
        self.assertFalse(a(READ_GROUP, "patch", "deployments", "url-shortener", "url-shortener-api", "apps"))
        self.assertTrue(a(READ_GROUP, "get", "applications", "argocd", "url-shortener", "argoproj.io"))
        self.assertFalse(a(READ_GROUP, "get", "applications", "argocd", "kube-prometheus-stack", "argoproj.io"))
        self.assertFalse(a(READ_GROUP, "patch", "applications", "argocd", "url-shortener", "argoproj.io"))
        # 볼륨은 Argo CD만 키운다(I7·C3). 두 그룹 모두 PVC를 바꾸지 못하고, 읽기 그룹은 읽기만
        self.assertTrue(a(READ_GROUP, "get", "persistentvolumeclaims", mon, "storage-loki-0"))
        for g in (READ_GROUP, ACT_GROUP):
            for verb in ("patch", "update", "delete", "create"):
                self.assertFalse(a(g, verb, "persistentvolumeclaims", mon, "storage-loki-0"), (g, verb))
        # 조치 그룹: url-shortener-api get·patch 하나
        self.assertTrue(a(ACT_GROUP, "patch", "deployments", "url-shortener", "url-shortener-api", "apps"))
        self.assertTrue(a(ACT_GROUP, "get", "deployments", "url-shortener", "url-shortener-api", "apps"))
        for verb in ("delete", "update", "create", "list", "watch"):
            self.assertFalse(a(ACT_GROUP, verb, "deployments", "url-shortener", "url-shortener-api", "apps"), verb)
        self.assertFalse(a(ACT_GROUP, "patch", "deployments/scale", "url-shortener", "url-shortener-api", "apps"))
        self.assertFalse(a(ACT_GROUP, "patch", "deployments", "url-shortener", "url-shortener-redis", "apps"))
        self.assertFalse(a(ACT_GROUP, "patch", "deployments", "monitoring", "url-shortener-api", "apps"))
        self.assertFalse(a(ACT_GROUP, "get", "pods", "url-shortener", "p"))
        self.assertFalse(a(ACT_GROUP, "get", "services/proxy", "monitoring", "loki-gateway:80"))

    def test_application_points_at_manifests_on_main(self):
        app = load(ADDONS / "ops-access/application.yaml")
        self.assertEqual(app["metadata"], {"name": "ops-access", "namespace": "argocd"})
        src = app["spec"]["source"]
        self.assertEqual((src["repoURL"], src["targetRevision"], src["path"]),
                         (PLATFORM_GIT, "main", "cluster-addons/ops-access/manifests"))
        self.assertEqual(sorted(p.name for p in (ADDONS / "ops-access/manifests").iterdir()),
                         ["act-block-only.yaml", "act-restart-only.yaml", "rbac.yaml"])

    def test_cluster_role_has_no_pods_log(self):
        rules = self.rbac.roles[("ClusterRole", None, READ_GROUP)]
        self.assertFalse(any("pods/log" in r.get("resources", []) for r in rules), "로그는 네임스페이스 Role로만")


class ActRestartOnlyPolicyTest(unittest.TestCase):
    """조치 그룹의 Deployment patch를 재시작 표시로 좁히는 ValidatingAdmissionPolicy의 모양(식의 실제 평가는 세션 1 실물)."""

    def setUp(self):
        docs = load_all(ADDONS / "ops-access/manifests/act-restart-only.yaml")
        self.assertEqual([d["kind"] for d in docs], ["ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"])
        self.policy, self.binding = docs
        self.exprs = " ".join(v["expression"] for v in self.policy["spec"]["validations"])

    def test_scope_is_act_group_updates_of_deployments(self):
        spec = self.policy["spec"]
        self.assertEqual(spec["failurePolicy"], "Fail", "식 오류도 거부")
        self.assertEqual(spec["matchConstraints"]["resourceRules"],
                         [{"apiGroups": ["apps"], "apiVersions": ["*"], "operations": ["UPDATE"], "resources": ["deployments"]}])
        self.assertNotIn("namespaceSelector", spec["matchConstraints"], "어느 네임스페이스든 이 그룹이면 건다")
        self.assertEqual(spec["matchConditions"], [{"name": "ops-exec-act-group",
                                                    "expression": f"'{ACT_GROUP}' in request.userInfo.groups"}])
        self.assertEqual(self.binding["spec"], {"policyName": self.policy["metadata"]["name"], "validationActions": ["Deny"]})
        self.assertNotIn("matchResources", self.binding["spec"])

    def test_validations_pin_everything_but_restart_annotations(self):
        for needle in ("object.spec.template.spec == oldObject.spec.template.spec",
                       "object.spec.replicas == oldObject.spec.replicas",
                       "object.spec.selector == oldObject.spec.selector",
                       "object.spec.strategy == oldObject.spec.strategy",
                       "object.spec.?paused", "object.spec.template.metadata.?labels",
                       "object.metadata.?labels", "object.metadata.?annotations", "object.metadata.?finalizers",
                       "'kubectl.kubernetes.io/restartedAt' in variables.newAnn",
                       "variables.oldAnn.all(k, k in variables.newAnn)"):
            self.assertIn(needle, self.exprs)
        allowed = re.findall(r"k in \[([^\]]*)\]", self.exprs)
        self.assertEqual(allowed, ["'kubectl.kubernetes.io/restartedAt', 'ops-exec/request-id'"],
                         "바꿀 수 있는 주석은 이 둘뿐(ops-exec rolling-restart.yml)")


# ── 저장·Loki·Alloy ────────────────────────────────────────────────────

class StorageLokiAlloyTest(unittest.TestCase):
    def test_storage_class(self):
        docs = load_all(ADDONS / "storage/manifests/ops-gp3-expand.yaml")
        self.assertEqual(len(docs), 1)
        sc = docs[0]
        self.assertEqual((sc["kind"], sc["metadata"]["name"]), ("StorageClass", "ops-gp3-expand"))
        self.assertEqual(sc["provisioner"], "ebs.csi.aws.com")
        self.assertEqual(sc["parameters"]["type"], "gp3")
        self.assertEqual(sc["parameters"]["encrypted"], "true")
        self.assertIs(sc["allowVolumeExpansion"], True)
        self.assertEqual(sc["volumeBindingMode"], "WaitForFirstConsumer")
        self.assertEqual(sc["reclaimPolicy"], "Delete")
        self.assertEqual(sc["metadata"]["annotations"]["storageclass.kubernetes.io/is-default-class"], "false")
        app = load(ADDONS / "storage/application.yaml")
        self.assertEqual(app["spec"]["source"]["path"], "cluster-addons/storage/manifests")

    def chart_app(self, folder, chart, version, extra_values=()):
        app = load(ADDONS / folder / "application.yaml")
        self.assertEqual(app["metadata"], {"name": folder, "namespace": "argocd"}, "앱 이름 = 릴리스 이름")
        chart_src, values_src = app["spec"]["sources"]
        self.assertEqual((chart_src["repoURL"], chart_src["chart"], chart_src["targetRevision"]),
                         ("https://grafana.github.io/helm-charts", chart, version), "lab과 같은 차트 버전")
        self.assertEqual(chart_src["helm"]["valueFiles"], [f"$values/cluster-addons/{folder}/values.yaml", *extra_values])
        self.assertEqual(values_src, {"repoURL": PLATFORM_GIT, "targetRevision": "main", "ref": "values"})
        self.assertEqual(app["spec"]["destination"]["namespace"], "monitoring")
        return load(ADDONS / folder / "values.yaml")

    def test_loki_values(self):
        v = self.chart_app("loki", "loki", "7.7.0", [f"$values/{LOKI_SIZE}"])
        self.assertEqual(v["deploymentMode"], "SingleBinary")
        p = v["singleBinary"]["persistence"]
        self.assertEqual((p["size"], p["storageClass"], p["whenDeleted"]), ("10Gi", "ops-gp3-expand", "Delete"))
        self.assertEqual(v["singleBinary"]["replicas"], 1)
        self.assertEqual(v["loki"]["limits_config"]["retention_period"], "168h", "보관 7일")
        self.assertIs(v["loki"]["compactor"]["retention_enabled"], True, "compactor 없이는 보관 기간이 지워지지 않는다")
        self.assertEqual(v["loki"]["compactor"]["delete_request_store"], "filesystem")
        g = v["gateway"]
        self.assertIs(g["enabled"], True, "읽기 그룹은 읽기 전용 gateway(loki-gateway:80)로만 Loki에 닿는다")
        self.assertNotIn("basicAuth", g)
        self.assertIs(v["loki"]["analytics"]["reporting_enabled"], False)

    def test_loki_app_cannot_recreate_the_volume(self):
        """Replace·Force는 PVC를 지우고 다시 만들 수 있다 → 로그가 모두 사라진다. 앱에도 PVC에도 없어야 한다."""
        app = load(ADDONS / "loki/application.yaml")["spec"]
        self.assertEqual(app["syncPolicy"]["syncOptions"], ["CreateNamespace=true"])
        self.assertIs(app["syncPolicy"]["retry"]["refresh"], True, "없으면 막힌 뒤 고친 커밋을 병합해도 옛 커밋을 재시도한다")
        self.assertNotIn("ignoreDifferences", app)
        size = json.loads((REPO / LOKI_SIZE).read_text())
        self.assertEqual((list(size), type(size["loki_volume_gib"])), (["loki_volume_gib"], int), "범위는 ops/checks가 본다")
        pvc, = load(ADDONS / "loki/values.yaml")["extraObjects"]
        self.assertEqual(pvc["metadata"]["annotations"], {"argocd.argoproj.io/sync-options": "Prune=false"})

    @unittest.skipUnless(os.environ.get("OPS_LOKI_CHART"), "OPS_LOKI_CHART(고정 차트 경로)가 없어 건너뜀 — 검증 완료 아님")
    def test_size_value_changes_one_line_of_the_render(self):
        def render(*args):
            return subprocess.run(["helm", "template", "loki", os.environ["OPS_LOKI_CHART"], "-n", "monitoring",
                                   "-f", str(ADDONS / "loki/values.yaml"), *args], capture_output=True, text=True)
        with tempfile.TemporaryDirectory() as d:
            out = {}
            for gib in (10, 20, 50):
                f = Path(d) / f"{gib}.json"
                f.write_text(json.dumps({"loki_volume_gib": gib}))
                p = render("-f", str(f))
                self.assertEqual(p.returncode, 0, p.stderr)
                out[gib] = p.stdout
        a, b = out[10].splitlines(), out[20].splitlines()
        self.assertEqual(len(a), len(b))
        self.assertEqual([(x.strip(), y.strip()) for x, y in zip(a, b) if x != y], [("storage: '10Gi'", "storage: '20Gi'")])
        docs = [x for x in yaml.safe_load_all(out[50]) if x]
        pvc, = [x for x in docs if x["kind"] == "PersistentVolumeClaim"]
        sts, = [x for x in docs if x["kind"] == "StatefulSet"]
        tmpl, = sts["spec"]["volumeClaimTemplates"]
        self.assertEqual(pvc["metadata"]["name"], f"{tmpl['metadata']['name']}-{sts['metadata']['name']}-0", "StatefulSet이 찾는 이름")
        self.assertEqual((pvc["metadata"]["namespace"], sts["metadata"]["namespace"]), ("monitoring", "monitoring"))
        self.assertEqual(sts["spec"]["replicas"], 1, "PVC를 하나만 적었다")
        self.assertEqual(pvc["spec"].pop("resources"), {"requests": {"storage": "50Gi"}})
        self.assertEqual(tmpl["spec"].pop("resources"), {"requests": {"storage": "10Gi"}}, "템플릿은 처음 값 그대로")
        self.assertEqual(pvc["spec"], tmpl["spec"], "크기 말고는 StatefulSet이 만들 PVC와 같다")
        missing = render()
        self.assertNotEqual(missing.returncode, 0, "값 파일이 없으면 렌더가 멈춘다(0Gi PVC를 만들지 않음)")
        self.assertIn("loki_volume_gib", missing.stderr)

    def test_loki_gateway_allows_only_query_gets(self):
        conf = load(ADDONS / "loki/values.yaml")["gateway"]["nginxConfig"]["file"]
        self.assertNotIn("{{", conf, "차트 기본 nginx 파일(include)을 쓰지 않는다")
        self.assertEqual(re.findall(r"listen\s+([^;]+);", conf), ["8080"])
        self.assertEqual(re.findall(r"^\s*server\s+([^;{]+);", conf, re.M), ["loki.monitoring.svc.cluster.local:3100"])
        blocks = []
        for m in re.finditer(r"location\s+(?:(=|~)\s+)?(\S+)\s*\{", conf):
            depth, i = 1, m.end()
            while depth:
                depth += {"{": 1, "}": -1}.get(conf[i], 0)
                i += 1
            blocks.append((m.group(1), m.group(2), conf[m.end():i - 1]))
        locs = {path: body for _, path, body in blocks}
        self.assertEqual(set(locs), {"/", "/loki/api/v1/query", "/loki/api/v1/query_range", "/loki/api/v1/labels",
                                     "^/loki/api/v1/label/([A-Za-z_][A-Za-z0-9_]*)/values$", "/loki/api/v1/series"})
        self.assertEqual(len(blocks), 7, "위 여섯 + 나머지 403")
        catch_all = [body for op, path, body in blocks if path == "/" and not op]
        self.assertEqual([b.strip() for b in catch_all], ["return 403;"])
        passes = re.findall(r"proxy_pass\s+([^;]+);", conf)
        self.assertEqual(len(passes), 5)
        for _, path, body in blocks:
            if "proxy_pass" in body or path == "/" and "200" in body:
                self.assertIn("limit_except GET { deny all; }", body, path)
        for pp in passes:
            self.assertTrue(pp.startswith("http://loki_read/loki/api/v1/"), pp)
            self.assertNotIn("$request_uri", pp)
            self.assertNotIn("$uri", pp)
        for bad in ("ingester", "flush", "push", "delete", "tail", "config", "compactor", "rules", "otlp"):
            self.assertNotIn(bad, conf.replace("error_log", ""), bad)

    def test_alloy_values_narrow_rbac(self):
        v = self.chart_app("alloy", "alloy", "1.16.0")
        rbac = v["rbac"]
        self.assertEqual(rbac["namespaces"], ["url-shortener", "traefik"], "클러스터 범위 ClusterRole을 만들지 않는다")
        self.assertEqual(rbac["clusterRules"], [])
        self.assertEqual(rbac["rules"], [{"apiGroups": [""], "resources": ["pods", "pods/log"],
                                          "verbs": ["get", "list", "watch"]}])
        content = v["alloy"]["configMap"]["content"]
        self.assertIn('names = ["url-shortener", "traefik"]', content)
        self.assertIn('url = "http://loki.monitoring.svc.cluster.local:3100/loki/api/v1/push"', content)
        self.assertNotIn("local.file_match", content, "노드 디렉터리 읽기 없음")
        self.assertEqual(v["controller"]["type"], "deployment")


# ── I7·I8 규칙과 클러스터 이름표 ───────────────────────────────────────

RULES = ADDONS / "ops-rules/manifests/ops-eks-rules.yaml"


class OpsRulesTest(unittest.TestCase):
    def setUp(self):
        self.doc = load(RULES)
        self.rules = {r["alert"]: r for g in self.doc["spec"]["groups"] for r in g["rules"]}

    def test_every_rule_has_label_prometheus_selects(self):
        """values의 ruleSelector: {}는 차트가 release=<Argo 앱 이름>으로 바꾼다. 라벨이 없으면 규칙을 조용히 읽지 않는다(12-23 실측)."""
        release = load(ADDONS / "prometheus/application.yaml")["metadata"]["name"]
        found = [d for p in sorted(ADDONS.glob("*/manifests/*.yaml")) for d in load_all(p) if d["kind"] == "PrometheusRule"]
        self.assertEqual({d["metadata"]["name"] for d in found}, {"ops-eks-alerts", "ops-probe"})
        for d in found:
            self.assertEqual(d["metadata"]["labels"].get("release"), release, d["metadata"]["name"])

    def test_rule_shape(self):
        self.assertEqual((self.doc["kind"], self.doc["metadata"]["namespace"]), ("PrometheusRule", "monitoring"))
        self.assertEqual(set(self.rules), {"OpsVolumeUsageHigh", "OpsApiMemoryHigh", "OpsApiDown", "OpsBlockExpireStalled"})
        i7, i8 = self.rules["OpsVolumeUsageHigh"], self.rules["OpsApiMemoryHigh"]
        self.assertEqual(i7["for"], "5m")
        self.assertRegex(i7["expr"], r">\s*0\.85\s*$")
        self.assertIn('persistentvolumeclaim=~"storage-loki-[0-9]+"', i7["expr"])
        self.assertNotIn("prometheus", i7["expr"], "Prometheus PVC는 I7 대상이 아니다")
        self.assertEqual(i8["for"], "3m")
        self.assertRegex(i8["expr"], r">\s*0\.9\s*$")
        self.assertEqual(i8["labels"]["target"], "api", "대응표 인자(rolling-restart target=api)")

    def test_api_down_rule_targets_the_real_deployment(self):
        """이름이 어긋나면 늘 0으로 보여 거짓 호출이 난다. Argo 앱 이름(=Helm release)·차트 이름 꼴과 대조한다."""
        down = self.rules["OpsApiDown"]
        app = load(REPO / "url-shortener/k8s/argocd/application.yaml")
        release, ns = app["metadata"]["name"], app["spec"]["destination"]["namespace"]
        self.assertNotIn("releaseName", app["spec"]["source"]["helm"])
        chart = (REPO / "url-shortener/url-shortener-chart/templates/deployment.yaml").read_text()
        self.assertIn("  name: {{ .Release.Name }}-api\n", chart)
        self.assertIn(f'{{namespace="{ns}", deployment="{release}-api"}}', down["expr"])
        self.assertEqual((down["labels"]["namespace"], down["labels"]["workload"]), (ns, f"{release}-api"))
        self.assertIn("or vector(0)", down["expr"], "지표가 없을 때도 울려야 한다")
        self.assertEqual((down["for"], down["labels"]["severity"]), ("3m", "critical"))

    def test_cluster_labels_match_prod_values_and_external_labels(self):
        prod = load(REPO / "url-shortener/url-shortener-chart/values.prod.yaml")["monitoring"]["aiOps"]
        ext = load(ADDONS / "ops-rules/prometheus-values.yaml")["prometheus"]["prometheusSpec"]["externalLabels"]
        self.assertEqual(prod["clusterId"], CLUSTER_ID)
        self.assertEqual(ext, {"cluster_id": CLUSTER_ID})
        for name, r in self.rules.items():
            self.assertEqual(r["labels"]["cluster_id"], CLUSTER_ID, name)
            self.assertEqual(r["labels"]["environment"], prod["environment"], name)
            self.assertEqual(r["labels"]["ai_ops"], "enabled", name)

    def test_prometheus_app_reads_external_labels_after_generated_values(self):
        app = load(ADDONS / "prometheus/application.yaml")
        files = app["spec"]["sources"][0]["helm"]["valueFiles"]
        self.assertEqual(files, ["$values/cluster-addons/prometheus/values.yaml",
                                 "$values/cluster-addons/ops-rules/prometheus-values.yaml"])

    def test_rules_app(self):
        app = load(ADDONS / "ops-rules/application.yaml")
        self.assertEqual(app["spec"]["source"]["path"], "cluster-addons/ops-rules/manifests")
        self.assertEqual([p.name for p in (ADDONS / "ops-rules/manifests").iterdir()], ["ops-eks-rules.yaml"])

    @unittest.skipUnless(os.environ.get("OPS_PROMTOOL"), "OPS_PROMTOOL(promtool 경로)이 없어 건너뜀 — 검증 완료 아님")
    def test_promtool_check_and_unit_tests(self):
        promtool = os.environ["OPS_PROMTOOL"]
        with tempfile.TemporaryDirectory() as d:
            rules = Path(d) / "ops-eks-rules.yaml"
            rules.write_text(yaml.safe_dump({"groups": self.doc["spec"]["groups"]}, allow_unicode=True, sort_keys=False))
            shutil.copy(Path(__file__).with_name("ops-eks-rules.test.yaml"), d)
            for args in (["check", "rules", str(rules)], ["test", "rules", str(Path(d) / "ops-eks-rules.test.yaml")]):
                p = subprocess.run([promtool, *args], capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


# ── 복구 확인용 합성 요청(ops-probe) ────────────────────────────────────

CHART = REPO / "url-shortener/url-shortener-chart"


def render_app(*extra):
    p = subprocess.run(["helm", "template", "url-shortener", str(CHART), "-n", "url-shortener", "-f", str(CHART / "values.prod.yaml"), *extra],
                       capture_output=True, text=True, check=True)
    return [d for d in yaml.safe_load_all(p.stdout) if d]


def render_app_network_policy():
    docs = render_app()
    pols = [d for d in docs if d["kind"] == "NetworkPolicy"]
    assert len(pols) == 1, pols
    return pols[0], docs


class OpsProbeTest(unittest.TestCase):
    NAME = {"app.kubernetes.io/name": "ops-probe"}

    def setUp(self):
        docs = load_all(ADDONS / "ops-probe/manifests/ops-probe.yaml")
        self.by = {d["kind"]: d for d in docs}
        self.assertEqual(sorted(d["kind"] for d in docs),
                         ["ConfigMap", "Deployment", "NetworkPolicy", "PodDisruptionBudget", "PrometheusRule", "Service", "ServiceMonitor"])
        self.assertEqual({d["metadata"]["namespace"] for d in docs}, {"monitoring"})
        self.pod = self.by["Deployment"]["spec"]["template"]["spec"]
        self.box = self.pod["containers"][0]
        self.end = self.by["ServiceMonitor"]["spec"]["endpoints"][0]

    def test_application(self):
        app = load(ADDONS / "ops-probe/application.yaml")
        src = app["spec"]["source"]
        self.assertEqual((src["repoURL"], src["targetRevision"], src["path"]), (PLATFORM_GIT, "main", "cluster-addons/ops-probe/manifests"))
        self.assertEqual([p.name for p in (ADDONS / "ops-probe/manifests").iterdir()], ["ops-probe.yaml"])

    def test_pod_has_no_token_no_root_and_pinned_image(self):
        self.assertEqual(len(self.pod["containers"]), 1)
        self.assertIs(self.pod["automountServiceAccountToken"], False)
        self.assertIs(self.pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(self.box["securityContext"], {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                       "capabilities": {"drop": ["ALL"]}})
        self.assertRegex(self.box["image"], r"^quay\.io/prometheus/blackbox-exporter@sha256:[0-9a-f]{64}$")
        self.assertEqual(self.by["Deployment"]["spec"]["replicas"], 2)
        self.assertEqual(self.by["PodDisruptionBudget"]["spec"]["minAvailable"], 1)

    def test_only_prometheus_in_only_api_and_dns_out(self):
        """exporter는 부르는 쪽이 준 주소로 요청을 보낸다. 출처나 목적지가 넓어지면 클러스터 안을 훑는 통로가 된다."""
        spec = self.by["NetworkPolicy"]["spec"]
        self.assertEqual((spec["podSelector"], spec["policyTypes"]), ({"matchLabels": self.NAME}, ["Ingress", "Egress"]))
        self.assertEqual(spec["ingress"], [{"from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}}}],
                                            "ports": [{"protocol": "TCP", "port": 9115}]}])
        ns = lambda n: {"matchLabels": {"kubernetes.io/metadata.name": n}}  # noqa: E731
        self.assertEqual(spec["egress"], [
            {"to": [{"namespaceSelector": ns("kube-system"), "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
             "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]},
            {"to": [{"namespaceSelector": ns("url-shortener"), "podSelector": {"matchLabels": {"app": "url-shortener-api"}}}],
             "ports": [{"protocol": "TCP", "port": 8000}]}])

    def test_selectors_and_config_line_up(self):
        for got in (self.by["Deployment"]["spec"]["selector"]["matchLabels"], self.by["Service"]["spec"]["selector"],
                    self.by["PodDisruptionBudget"]["spec"]["selector"]["matchLabels"], self.by["ServiceMonitor"]["spec"]["selector"]["matchLabels"]):
            self.assertEqual(got, self.NAME)
        self.assertLessEqual(self.NAME.items(), self.by["Deployment"]["spec"]["template"]["metadata"]["labels"].items())
        self.assertLessEqual(self.NAME.items(), self.by["Service"]["metadata"]["labels"].items())
        self.assertEqual(self.by["Service"]["metadata"]["name"], "ops-probe", "지표 이름표 job이 이 이름이다(ops-exec opsverify.py)")
        self.assertNotIn("jobLabel", self.by["ServiceMonitor"]["spec"])
        port = self.by["Service"]["spec"]["ports"][0]
        self.assertEqual((port["name"], port["targetPort"], self.end["port"]), ("http", "http", "http"))
        self.assertEqual(self.box["ports"], [{"name": "http", "containerPort": 9115}])
        cm = self.by["ConfigMap"]
        self.assertIs(cm["immutable"], True)
        self.assertEqual(self.pod["volumes"][0]["configMap"]["name"], cm["metadata"]["name"])
        mount = self.box["volumeMounts"][0]["mountPath"]
        self.assertEqual(self.box["args"], [f"--config.file={mount}/{list(cm['data'])[0]}"])

    def test_probe_matches_lab_check_and_stays_under_alert_gates(self):
        mods = yaml.safe_load(self.by["ConfigMap"]["data"]["config.yml"])["modules"]
        self.assertEqual(self.end["params"]["module"], list(mods))
        mod = mods["api_get"]
        self.assertEqual((mod["timeout"], mod["http"]["method"], mod["http"]["follow_redirects"]), ("2s", "GET", False))
        self.assertEqual(set(mod["http"]) & {"valid_status_codes", "tls_config", "headers", "body"}, set(), "기본값(2xx)만 성공")
        self.assertEqual(self.end["params"]["target"], ["http://url-shortener-svc.url-shortener.svc.cluster.local/items?limit=1"])
        self.assertEqual((self.end["interval"], self.end["scrapeTimeout"]), ("4s", "3s"), "ops-exec가 4분에 파드당 60번을 센다")
        rps = load(CHART / "values.prod.yaml")["monitoring"]["syntheticRps"]
        self.assertEqual(self.by["Deployment"]["spec"]["replicas"] / 4, rps, "앱 알람의 최소 트래픽 조건에 더하는 값")
        self.assertIn("probe_success", self.end["metricRelabelings"][0]["regex"].split("|"))

    @unittest.skipUnless(shutil.which("helm") or os.environ.get("CI"), "helm이 없어 건너뜀 — 검증 완료 아님")
    def test_app_opens_exactly_one_more_source(self):
        pol, docs = render_app_network_policy()
        self.assertEqual(pol["spec"]["podSelector"], {"matchLabels": {"app": "url-shortener-api"}})
        got = []
        for rule in pol["spec"]["ingress"]:
            self.assertEqual((len(rule["from"]), rule["ports"]), (1, [{"protocol": "TCP", "port": 8000}]))
            src = rule["from"][0]
            self.assertLessEqual(set(src), {"namespaceSelector", "podSelector"}, "주소 대역으로 열지 않는다")
            got.append((src.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name"),
                        src["podSelector"]["matchLabels"].get("app") or src["podSelector"]["matchLabels"]["app.kubernetes.io/name"]))
        self.assertEqual(sorted(got, key=str), sorted([(None, "url-shortener-smoke-test"), ("traefik", "traefik"),
                                                       ("monitoring", "prometheus"), ("monitoring", "ops-probe")], key=str))
        svc = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "url-shortener-svc")
        self.assertEqual((svc["spec"]["selector"], svc["spec"]["ports"][0]["port"], svc["spec"]["ports"][0]["targetPort"]),
                         ({"app": "url-shortener-api"}, 80, 8000), "나가는 정책의 라벨·포트와 같아야 ClusterIP로 닿는다")

    @unittest.skipUnless(shutil.which("helm") or os.environ.get("CI"), "helm이 없어 건너뜀 — 검증 완료 아님")
    def test_alert_gates_still_mean_one_user_request_per_second(self):
        def gates(*extra):
            rule = next(d for d in render_app(*extra) if d["kind"] == "PrometheusRule")
            return {r["alert"]: re.search(r">\s*([0-9.]+)\s*$", r["expr"]).group(1)
                    for g in rule["spec"]["groups"] for r in g["rules"] if r["alert"] != "Watchdog"}
        by_part = {"DBQueryLatencyHigh": "1", "APIRequestLatencyHigh": "1"}   # 작업·경로별 조건이라 그대로
        total = ("HighErrorRate", "CacheHitRateLow", "CacheOperationErrorHigh")
        self.assertEqual(gates(), dict(by_part, **{a: "1.5" for a in total}))
        self.assertEqual(gates("--set", "monitoring.syntheticRps=0"), dict(by_part, **{a: "1" for a in total}), "합성 요청이 없는 lab은 그대로")

    def test_failing_probe_is_noticed_but_does_not_wake_anyone(self):
        rules = [r for g in self.by["PrometheusRule"]["spec"]["groups"] for r in g["rules"]]
        self.assertEqual([r["alert"] for r in rules], ["OpsProbeFailing"])
        self.assertNotIn("ai_ops", rules[0]["labels"], "이 이름표가 있으면 20분 뒤 휴대폰이 울린다")
        self.assertEqual((rules[0]["labels"]["severity"], rules[0]["labels"]["cluster_id"]), ("warning", CLUSTER_ID))
        self.assertIn("or vector(0)", rules[0]["expr"], "기록이 없을 때도 알린다")
        self.assertEqual(rules[0]["expr"].count('probe_success{job="ops-probe", namespace="monitoring"}'), 2)

    @unittest.skipUnless(os.environ.get("OPS_PROMTOOL"), "OPS_PROMTOOL(promtool 경로)이 없어 건너뜀 — 검증 완료 아님")
    def test_promtool_probe_rule(self):
        with tempfile.TemporaryDirectory() as d:
            rules = Path(d) / "ops-probe-rules.yaml"
            rules.write_text(yaml.safe_dump({"groups": self.by["PrometheusRule"]["spec"]["groups"]}, allow_unicode=True, sort_keys=False))
            shutil.copy(Path(__file__).with_name("ops-probe-rules.test.yaml"), d)
            for args in (["check", "rules", str(rules)], ["test", "rules", str(Path(d) / "ops-probe-rules.test.yaml")]):
                p = subprocess.run([os.environ["OPS_PROMTOOL"], *args], capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    @unittest.skipUnless(os.environ.get("OPS_BLACKBOX"), "OPS_BLACKBOX(exporter 경로)가 없어 건너뜀 — 검증 완료 아님")
    def test_exporter_accepts_config(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.yml"
            cfg.write_text(self.by["ConfigMap"]["data"]["config.yml"])
            p = subprocess.run([os.environ["OPS_BLACKBOX"], "--config.check", f"--config.file={cfg}"], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


# ── terraform 접근 경계(텍스트) ─────────────────────────────────────────

def tf_text():
    return {p.name: p.read_text() for p in sorted(TF.glob("*.tf"))}


class TerraformAccessBoundaryTest(unittest.TestCase):
    """terraform test(가짜 provider)가 못 보는 '다른 파일에 붙은 것'을 본다."""

    def test_no_access_policy_association_for_ops_principals(self):
        files = tf_text()
        assoc = [(f, m) for f, t in files.items() for m in re.findall(r'resource\s+"aws_eks_access_policy_association"\s+"(\w+)"', t)]
        self.assertEqual(assoc, [("project_operator.tf", "project_operator")], "관리 접근 정책 연결은 작업자 하나뿐")
        self.assertEqual(files["main.tf"].count("policy_associations"), 1, "EKS 모듈 접근 항목의 관리 정책은 admin 하나뿐")
        self.assertNotIn("policy_associations", files["eks_access.tf"])
        self.assertNotIn("aws_eks_access_policy_association", files["eks_access.tf"].split("locals {", 1)[1])

    def test_only_describe_policy_targets_ops_roles(self):
        """EKS 접근 역할에 붙는 IAM 정책 자원은 조치·검증 역할의 이 클러스터 DescribeCluster 하나뿐(6-3g). Hermes 역할은 0개."""
        pat = re.compile(r'resource\s+"(aws_iam_role_policy|aws_iam_role_policy_attachment|aws_iam_policy_attachment)"\s+"(\w+)"\s*\{(.*?)\n\}', re.S)
        hits = [(f, kind, name, body) for f, t in tf_text().items() for kind, name, body in pat.findall(t)
                if any(n in body for n in ("aws_iam_role.eks_ops", "ops-hermes-eks-read", "ops-exec-eks-act", "ops-exec-eks-verify"))]
        self.assertEqual([h[:3] for h in hits], [("eks_access.tf", "aws_iam_role_policy", "eks_ops_describe")])
        body = hits[0][3]
        self.assertIn("for_each = local.ops_exec_prod_workflows\n", body)
        self.assertEqual(re.findall(r'Action\s*=\s*(.*)', body), ['"eks:DescribeCluster"'])
        self.assertEqual(re.findall(r'Resource\s*=\s*(.*)', body), ["module.eks.cluster_arn"])
        workflows = tf_text()["eks_access.tf"].split("ops_exec_prod_workflows = {", 1)[1].split("}", 1)[0]
        self.assertEqual(dict(re.findall(r'"([^"]+)"\s*=\s*"([^"]+)"', workflows)),
                         {"ops-exec-eks-act": ".github/workflows/ops-run-prod-act.yml",
                          "ops-exec-eks-verify": ".github/workflows/ops-run-prod-read.yml"}, "역할마다 다른 워크플로 파일")

    def test_access_entry_replaced_with_role(self):
        t = tf_text()["eks_access.tf"]
        entry = t[t.index('resource "aws_eks_access_entry" "eks_ops"'):]
        self.assertIn("replace_triggered_by = [aws_iam_role.eks_ops[each.key].unique_id]", entry,
                      "같은 이름으로 역할을 다시 만들면 접근 항목도 바꿔 만든다")

    def test_terraform_groups_match_rbac_subjects(self):
        t = tf_text()["eks_access.tf"]
        tf_groups = set(re.findall(r'eks_ops_(?:read|act)_group\s*=\s*"([^"]+)"', t))
        rbac_groups = {s["name"] for d in load_all(ADDONS / "ops-access/manifests/rbac.yaml")
                       if d["kind"].endswith("Binding") for s in d["subjects"]}
        self.assertEqual(tf_groups, rbac_groups)
        self.assertEqual(tf_groups, {READ_GROUP, ACT_GROUP})

    def test_node_sg_rules_have_no_cidr(self):
        main = tf_text()["main.tf"]
        block = main[main.index("node_security_group_additional_rules = {"):]
        block = block[:block.index("\n  }\n}")]
        self.assertNotIn("cidr", block)
        self.assertNotIn("0.0.0.0/0", block)
        self.assertEqual(sorted(int(x) for x in re.findall(r"from_port\s*=\s*(\d+)", block)), [8000, 8080, 9090, 9093])


class RdsApplyImmediatelyTest(unittest.TestCase):
    """RDS 변경을 바로 적용하는 스위치(T1, 6단계-3h 결정 6). 평소에는 꺼져 있고 사용자 터미널의 환경 변수로만 켠다."""

    def test_default_false_and_wired_to_both_databases(self):
        var = re.search(r'variable "rds_apply_immediately" \{(.*?)\n\}', tf_text()["variables.tf"], re.S).group(1)
        self.assertRegex(var, r"type\s*=\s*bool")
        self.assertRegex(var, r"default\s*=\s*false")
        self.assertRegex(var, r"nullable\s*=\s*false", "null이 들어와 뜻이 흐려지지 않게 한다")
        blocks = dict(re.findall(r'^module "(rds|rds_replica)" \{(.*?)^\}', tf_text()["rds.tf"], re.S | re.M))
        self.assertEqual(sorted(blocks), ["rds", "rds_replica"])
        for name, body in blocks.items():
            self.assertEqual(re.findall(r"^\s*apply_immediately\s*=\s*(.+)$", body, re.M), ["var.rds_apply_immediately"], name)

    def test_not_turned_on_in_files(self):
        """저장소 값 파일로는 켤 수 없다(켜 둔 채 남지 않게). AI 값 PR의 카탈로그에도 없다."""
        for p in [*TF.glob("*.tfvars*"), TF / "surface.auto.tfvars.json", REPO / "ops/catalog.yaml"]:
            if p.name != "terraform.tfvars":   # 사용자 로컬 파일(gitignore)은 읽지 않는다
                self.assertNotIn("rds_apply_immediately", p.read_text(), p.name)


if __name__ == "__main__":
    unittest.main()
