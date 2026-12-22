"""Tests for the demo.sh app manifests and `apply --lang/--all` (task DE4).

`render` runs offline. The apply tests run demo.sh against a fake `kubectl`
on PATH (a shell script that answers the read calls and records the writes),
so no cluster is touched. Standard library unittest; needs bash.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEMO = HERE / "demo.sh"
LANGS = ("go", "python", "node", "dotnet")
APPS = ("worker", "api", "backend")
BUDGET = {"go": ("5m", "32Mi", "64Mi"), "python": ("15m", "96Mi", "192Mi"),
          "node": ("10m", "64Mi", "192Mi"), "dotnet": ("20m", "128Mi", "256Mi")}  # DE7
BACKING = ("demo-postgres", "demo-redis", "demo-kafka", "demo-rabbitmq", "demo-mongo")  # MQ-D25 item 9
UID = {"go": "65534", "python": "65532", "node": "1000", "dotnet": "1654"}
HEX48 = re.compile(r"(?<![0-9a-f])[0-9a-f]{48}(?![0-9a-f])")


def run_demo(*args: str, env: dict | None = None, path_prefix: str | None = None) -> subprocess.CompletedProcess:
    """demo.sh with a clean environment; an env value of None removes the variable."""
    strip = ("RUN", "LANGS", "TAG", "REGISTRY", "DEMO_", "KUBE_CONTEXT", "NAMESPACE")
    full = {k: v for k, v in os.environ.items() if not k.startswith(strip)}
    full.update({"RUN": "r1", "TAG": "abc1234"})
    if path_prefix:
        full["PATH"] = f"{path_prefix}{os.pathsep}{full.get('PATH', '')}"
    for key, value in (env or {}).items():
        if value is None:
            full.pop(key, None)
        else:
            full[key] = value
    return subprocess.run(["bash", str(DEMO), *args], capture_output=True, text=True, env=full, timeout=120)


def executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def documents(text: str) -> dict[tuple[str, str], str]:
    """(kind, name) -> document text, for the rendered multi-document YAML."""
    docs = {}
    for doc in text.split("\n---\n"):
        kind = re.search(r"^kind: (\S+)$", doc, re.M)
        name = re.search(r"^  name: (\S+)$", doc, re.M)
        if kind and name:
            docs[(kind.group(1), name.group(1))] = doc
    return docs


def env_of(doc: str) -> dict[str, str]:
    return dict(re.findall(r'- name: (\S+)\n\s+value: "([^"]*)"', doc))


class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_demo("render")
        cls.docs = documents(cls.result.stdout)

    def test_render_succeeds_offline(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)

    def test_twelve_deployments_and_eight_services(self):
        for lang in LANGS:
            for app in APPS:
                self.assertIn(("Deployment", f"demo-{lang}-{app}"), self.docs)
            self.assertIn(("Service", f"demo-{lang}-api"), self.docs)
            self.assertIn(("Service", f"demo-{lang}-backend"), self.docs)
            self.assertNotIn(("Service", f"demo-{lang}-worker"), self.docs)

    def test_de_d2_env(self):
        for lang in LANGS:
            for app in APPS:
                env = env_of(self.docs[("Deployment", f"demo-{lang}-{app}")])
                with self.subTest(lang=lang, app=app):
                    self.assertEqual(env["OTEL_SERVICE_NAME"], f"demo-{lang}-{app}")
                    self.assertEqual(env["OTEL_RESOURCE_ATTRIBUTES"],
                                     "deployment.environment.name=dev,otel_libs.run=r1")
                    self.assertEqual(env["OTEL_EXPORTER_OTLP_ENDPOINT"],
                                     "http://otel-agent-collector.opentelemetry.svc.cluster.local:4317")
                    self.assertEqual(env["OTEL_EXPORTER_OTLP_PROTOCOL"], "grpc")
                    self.assertEqual(env["OTEL_METRIC_EXPORT_INTERVAL"], "10000")
                    grpc_key = "OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_ENABLE_GRPC_INSTRUMENTATION"
                    if (lang, app) == ("dotnet", "backend"):
                        self.assertEqual(env[grpc_key], "true")
                    else:
                        self.assertNotIn(grpc_key, env)

    def test_wiring(self):
        for lang in LANGS:
            worker = env_of(self.docs[("Deployment", f"demo-{lang}-worker")])
            api = env_of(self.docs[("Deployment", f"demo-{lang}-api")])
            backend = env_of(self.docs[("Deployment", f"demo-{lang}-backend")])
            self.assertEqual(worker["DEMO_API_URL"], f"http://demo-{lang}-api:8080")
            self.assertEqual(api["DEMO_BACKEND_ADDR"], f"demo-{lang}-backend:50051")
            self.assertEqual(api["DEMO_HTTP_PORT"], "8080")
            self.assertEqual(backend["DEMO_GRPC_PORT"], "50051")
            for e in (worker, api):
                self.assertEqual(e["DEMO_REDIS_ADDR"], "demo-redis:6379")
                self.assertEqual(e["DEMO_REDIS_PASSWORD_FILE"], "/run/secrets/demo-redis/password")
                self.assertNotIn("DEMO_PG_PASSWORD_FILE", e)
            self.assertEqual(backend["DEMO_PG_HOST"], "demo-postgres")
            self.assertEqual(backend["DEMO_PG_DB"], f"demo_{lang}")
            self.assertEqual(backend["DEMO_PG_USER"], f"demo_{lang}")
            self.assertEqual(backend["DEMO_PG_PASSWORD_FILE"], "/run/secrets/demo-postgres/password")
            self.assertNotIn("DEMO_REDIS_PASSWORD_FILE", backend)

    def test_passwords_are_files_with_least_privilege(self):
        for lang in LANGS:
            for app in APPS:
                doc = self.docs[("Deployment", f"demo-{lang}-{app}")]
                with self.subTest(lang=lang, app=app):
                    self.assertNotIn("secretKeyRef", doc)
                    self.assertNotIn("envFrom", doc)
                    self.assertIn("defaultMode: 0440", doc)
                    if app == "backend":
                        self.assertIn(f"- {{key: demo_{lang}, path: password}}", doc)
                        self.assertNotIn("demo-redis-auth", doc)
                    else:
                        self.assertIn("secretName: demo-redis-auth", doc)
                        self.assertNotIn("demo-postgres-auth", doc)
                        self.assertNotIn("redis.conf", doc)

    def test_labels_hardening_budget(self):
        for lang in LANGS:
            cpu, mem, limit = BUDGET[lang]
            for app in APPS:
                doc = self.docs[("Deployment", f"demo-{lang}-{app}")]
                with self.subTest(lang=lang, app=app):
                    self.assertEqual(doc.count("app.kubernetes.io/component: demo"), 2)
                    self.assertEqual(doc.count(f"otel-libs/lang: {lang}"), 2)
                    self.assertEqual(doc.count('otel-libs/run: "r1"'), 2)
                    self.assertIn(f"image: harbor.staffops.space/development/otel-libs-demo-{lang}-{app}:abc1234", doc)
                    self.assertIn(f"requests: {{cpu: {cpu}, memory: {mem}}}", doc)
                    self.assertIn(f"limits: {{memory: {limit}}}", doc)
                    self.assertNotRegex(doc, r"limits: \{[^}]*cpu")
                    for line in ("automountServiceAccountToken: false", "runAsNonRoot: true",
                                 f"runAsUser: {UID[lang]}", f"fsGroup: {UID[lang]}",
                                 "type: RuntimeDefault", "allowPrivilegeEscalation: false",
                                 "readOnlyRootFilesystem: true", 'drop: ["ALL"]'):
                        self.assertIn(line, doc)

    def test_probes(self):
        for lang in LANGS:
            api = self.docs[("Deployment", f"demo-{lang}-api")]
            backend = self.docs[("Deployment", f"demo-{lang}-backend")]
            worker = self.docs[("Deployment", f"demo-{lang}-worker")]
            self.assertEqual(api.count("httpGet: {path: /health, port: 8080}"), 2)
            self.assertIn("livenessProbe:\n            tcpSocket: {port: 8080}", api)
            self.assertEqual(backend.count("grpc: {port: 50051}"), 2)
            self.assertIn("livenessProbe:\n            tcpSocket: {port: 50051}", backend)
            self.assertNotIn("Probe", worker)

    def test_service_app_protocols(self):
        self.assertIn("appProtocol: tcp", self.docs[("Service", "demo-postgres")])
        self.assertIn("appProtocol: tcp", self.docs[("Service", "demo-redis")])
        for lang in LANGS:
            self.assertIn("appProtocol: http", self.docs[("Service", f"demo-{lang}-api")])
            self.assertIn("appProtocol: grpc", self.docs[("Service", f"demo-{lang}-backend")])

    def test_no_secret_value(self):
        self.assertIsNone(HEX48.search(self.result.stdout))
        self.assertIn("<generated>", self.result.stdout)

    def test_langs_subset(self):
        result = run_demo("render", env={"LANGS": "go"})
        docs = documents(result.stdout)
        self.assertIn(("Deployment", "demo-go-api"), docs)
        self.assertNotIn(("Deployment", "demo-python-api"), docs)
        self.assertIn(("Deployment", "demo-postgres"), docs)


def quantity(text: str) -> int:
    """'25m' -> 25 (millicores), '192Mi' -> 192 (MiB)."""
    return int(text.rstrip("mMi"))


class RenderBacking(unittest.TestCase):
    """Task MX18 (messaging MQ-D25 items 2 and 9, MongoDB MG-D10)."""

    @classmethod
    def setUpClass(cls):
        cls.result = run_demo("render")
        cls.docs = documents(cls.result.stdout)

    def test_five_backing_services_with_the_demo_labels(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)
        for name in BACKING:
            for kind in ("Deployment", "Service"):
                doc = self.docs[(kind, name)]
                with self.subTest(kind=kind, name=name):
                    # delete --all selects app.kubernetes.io/part-of=otel-libs,component=demo.
                    self.assertIn("app.kubernetes.io/part-of: otel-libs", doc)
                    self.assertIn("app.kubernetes.io/component: demo", doc)
                    self.assertIn('otel-libs/run: "r1"', doc)
                    self.assertNotIn("otel-libs/lang", doc)
            deploy = self.docs[("Deployment", name)]
            with self.subTest(name=name):
                self.assertIn("strategy:\n    type: Recreate", deploy)
                self.assertIn("emptyDir: {sizeLimit:", deploy)
                self.assertNotIn("persistentVolumeClaim", deploy)
                self.assertRegex(deploy, r"image: docker\.io/\S+@sha256:[0-9a-f]{64}\n")
                self.assertNotIn("secretKeyRef", deploy)
                self.assertNotRegex(deploy, r"limits: \{[^}]*cpu")
                for line in ("automountServiceAccountToken: false", "runAsNonRoot: true",
                             "type: RuntimeDefault", "allowPrivilegeEscalation: false", 'drop: ["ALL"]'):
                    self.assertIn(line, deploy)

    def test_budget_sum_matches_the_manifests(self):
        """run_cpu / run_memory / run_pods sum the rendered backing requests (225 m, 1152 Mi, 5 pods)."""
        cpu = mem = 0
        for name in BACKING:
            for c, m in re.findall(r"requests: \{cpu: (\d+m), memory: (\d+Mi)\}", self.docs[("Deployment", name)]):
                cpu += quantity(c)
                mem += quantity(m)
        self.assertEqual((cpu, mem), (225, 1152))
        text = DEMO.read_text()
        self.assertIn("run_pods=5\n", text)

    def test_kafka(self):
        doc = self.docs[("Deployment", "demo-kafka")]
        env = dict(re.findall(r'- \{name: (\S+), value: "?([^"}]*)"?\}', doc))
        self.assertIn("apache/kafka:4.4.0@sha256:", doc)
        self.assertEqual(env["KAFKA_PROCESS_ROLES"], "broker,controller")
        self.assertEqual(env["KAFKA_LISTENERS"], "PLAINTEXT://:9092,CONTROLLER://:9093")
        self.assertEqual(env["KAFKA_ADVERTISED_LISTENERS"], "PLAINTEXT://demo-kafka:9092")
        self.assertEqual(env["KAFKA_AUTO_CREATE_TOPICS_ENABLE"], "false")
        self.assertEqual(env["KAFKA_HEAP_OPTS"], "-Xmx384m -Xms384m")
        self.assertIn("KAFKA_LOG_RETENTION_HOURS", env)
        self.assertIn("KAFKA_LOG_RETENTION_BYTES", env)
        self.assertNotIn("SASL", doc)
        self.assertIn("requests: {cpu: 100m, memory: 640Mi}", doc)
        self.assertIn("limits: {memory: 1024Mi}", doc)
        self.assertIn("enableServiceLinks: false", doc)
        svc = self.docs[("Service", "demo-kafka")]
        self.assertIn("port: 9092", svc)
        self.assertNotIn("clusterIP: None", svc)

    def test_apps_get_the_broker_settings(self):
        """MX19: api and worker get Kafka and RabbitMQ (password as a file, the `password` key only),
        the backend the MongoDB URI; no app reads a service-link name (enableServiceLinks is off)."""
        for lang in ("go", "python", "node", "dotnet"):
            for app in ("api", "worker"):
                doc = self.docs[("Deployment", f"demo-{lang}-{app}")]
                self.assertIn("- name: DEMO_KAFKA_BOOTSTRAP\n              value: \"demo-kafka:9092\"", doc)
                self.assertIn("- name: DEMO_RABBITMQ_PASSWORD_FILE\n              value: \"/run/secrets/demo-rabbitmq/password\"", doc)
                self.assertIn("secretName: demo-rabbitmq-auth", doc)
                self.assertNotIn("rabbitmq.conf", doc)
                self.assertIn("enableServiceLinks: false", doc)
            backend = self.docs[("Deployment", f"demo-{lang}-backend")]
            self.assertIn("mongodb://demo-mongo:27017/?replicaSet=demo", backend)
            self.assertNotIn("demo-rabbitmq-auth", backend)

    def test_rabbitmq_password_is_a_file(self):
        doc = self.docs[("Deployment", "demo-rabbitmq")]
        self.assertIn("rabbitmq:4.4.1-alpine@sha256:", doc)
        self.assertNotIn("RABBITMQ_DEFAULT_PASS", doc)
        self.assertNotIn("secretKeyRef", doc)
        # The only env entry is the Erlang busy-wait setting (MX18 measurement), never a credential.
        self.assertIn('env:\n            # Erlang schedulers', doc)
        self.assertIn('RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS, value: "+sbwt none +sbwtdcpu none +sbwtdio none"', doc)
        self.assertIn("periodSeconds: 30", doc)
        self.assertIn("secretName: demo-rabbitmq-auth\n            defaultMode: 0440", doc)
        self.assertIn("- {key: rabbitmq.conf, path: 20-demo.conf}", doc)
        self.assertNotIn("key: password", doc)  # the app key is for MX19
        self.assertIn("mountPath: /etc/rabbitmq/conf.d/20-demo.conf, subPath: 20-demo.conf, readOnly: true", doc)
        self.assertIn('readinessProbe:\n            exec:\n              command: ["rabbitmq-diagnostics", "-q", "ping"]', doc)
        self.assertIn("livenessProbe:\n            tcpSocket: {port: 5672}", doc)
        self.assertIn("requests: {cpu: 50m, memory: 192Mi}", doc)
        self.assertIn("appProtocol: amqp", self.docs[("Service", "demo-rabbitmq")])
        secret = self.docs[("Secret", "demo-rabbitmq-auth")]
        self.assertIn('  password: "<generated>"', secret)
        self.assertIn("    default_user = demo\n    default_pass = <generated>\n", secret)

    def test_mongo(self):
        doc = self.docs[("Deployment", "demo-mongo")]
        self.assertIn("mongo:8.0.40@sha256:", doc)
        self.assertEqual(doc.count("image: docker.io/library/mongo:8.0.40@"), 2)  # mongod and rs-init
        self.assertIn('command: ["mongod"]', doc)
        for arg in ("--replSet=demo", "--port=27017", "--bind_ip_all", "--wiredTigerCacheSizeGB=0.25"):
            self.assertIn(f"- {arg}\n", doc)
        self.assertEqual(doc.count("- {name: HOME, value: /tmp}"), 2)
        self.assertEqual(doc.count("readOnlyRootFilesystem: true"), 2)
        self.assertIn('command: ["mongosh", "--quiet", "--eval", "quit(db.hello().isWritablePrimary ? 0 : 1)"]', doc)
        self.assertIn("periodSeconds: 30\n            timeoutSeconds: 5", doc)
        self.assertIn("livenessProbe:\n            tcpSocket: {port: 27017}", doc)
        self.assertIn("requests: {cpu: 25m, memory: 192Mi}\n            limits: {memory: 512Mi}", doc)
        self.assertIn("requests: {cpu: 5m, memory: 32Mi}\n            limits: {memory: 384Mi}", doc)
        self.assertNotIn("postStart", doc)
        svc = self.docs[("Service", "demo-mongo")]
        self.assertIn("clusterIP: None\n  publishNotReadyAddresses: true", svc)
        self.assertIn("port: 27017", svc)

    def rs_init(self) -> str:
        doc = self.docs[("Deployment", "demo-mongo")]
        block = doc[doc.index("- name: rs-init"):]
        block = block[block.index("- |\n") + 4:block.index("          env:")]
        return "\n".join(line[14:] for line in block.splitlines())

    def test_rs_init_loop(self):
        script = self.rs_init()
        self.assertIn('rs.initiate({_id: "demo", members: [{_id: 0, host: "demo-mongo:27017"}]})', script)
        self.assertIn("try { rs.status() } catch (e)", script)  # idempotent: initiate only without a config
        self.assertIn("if (e.code === 94) { try { rs.initiate(", script)  # NotYetInitialized only
        self.assertIn("catch (i) { if (i.code !== 23) throw i }", script)  # AlreadyInitialized: retried
        self.assertIn("else { throw e }", script)  # any other error fails the attempt
        self.assertIn("isWritablePrimary", script)
        self.assertIn("+ 120 ))", script)
        self.assertIn("exit 1", script)
        self.assertIn('while :; do sleep 3600 & pid=$!; wait "$pid"; done', script)
        checked = subprocess.run(["sh", "-n"], input=script, capture_output=True, text=True, timeout=30)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_rs_init_force_reconfigures_a_member_left_out_of_its_config(self):
        """Corrected 2026-12-21 (MG-D10): after a node reboot the kept config no longer
        matches this member (InvalidReplicaSetConfig, 93) and rs.initiate only answers
        "already initialized"; rs-init force-reconfigures the one-member set instead."""
        script = self.rs_init()
        js = script[script.index("js='") + 4:]
        js = js[:js.index("'\n")]
        self.assertNotIn("'", js)  # the single-quoted shell word stays one word
        branch = js[js.index("else if (e.code === 93) {"):js.index("else { throw e }")]
        self.assertIn("const c = rs.conf();", branch)  # the stored _id and settings are kept
        self.assertIn('c.members = [{_id: 0, host: "demo-mongo:27017"}];', branch)
        self.assertIn("rs.reconfig(c, {force: true})", branch)  # mongosh bumps the version
        self.assertNotIn("rs.initiate", branch)
        self.assertLess(js.index("rs.reconfig"), js.index("quit(db.hello().isWritablePrimary ? 0 : 1)"))
        self.assertNotIn("@REPLSET@", script)

    def test_rs_init_runs_against_a_fake_mongosh(self):
        """The loop exits 1 when the member never becomes primary, and sleeps once it is."""
        script = self.rs_init().replace("+ 120 ))", "+ 2 ))").replace("sleep 3\n", "sleep 0\n")
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "mongosh"
            for code, want in (("1", 1), ("0", None)):
                with self.subTest(mongosh_exit=code):
                    executable(fake, f"#!/bin/sh\necho hello-from-mongosh\nexit {code}\n")
                    env = {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}", "HOME": tmp}
                    proc = subprocess.Popen(["sh", "-c", script], env=env, stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, text=True)
                    try:
                        out, err = proc.communicate(timeout=8)
                        self.assertEqual(proc.returncode, want, err)
                        self.assertIn("not a writable primary after 120 s: hello-from-mongosh", err)
                    except subprocess.TimeoutExpired:
                        self.assertIsNone(want)  # primary: it sleeps
                        proc.terminate()
                        out, _ = proc.communicate(timeout=5)
                        self.assertIn("is a writable primary", out)
                        self.assertEqual(proc.returncode, 0)  # TERM trap: a clean exit


SENTINEL = """#!/usr/bin/env bash
printf '%s\n' "$*" >> "$(dirname "$0")/called"
exit 97
"""


class Usage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        for tool in ("kubectl", "docker", "openssl"):
            executable(self.dir / tool, SENTINEL)

    def tearDown(self):
        self.tmp.cleanup()

    def assert_untouched(self):
        self.assertFalse((self.dir / "called").exists(),
                         (self.dir / "called").read_text() if (self.dir / "called").exists() else "")

    def test_refusals_before_any_cluster_call(self):
        for args, env in [(("render",), {"LANGS": "go rust"}), (("render",), {"LANGS": " "}),
                          (("render",), {"TAG": "bad tag"}), (("render",), {"TAG": "latest"}),
                          (("render",), {"DEMO_WATCH_SECONDS": "x"}),
                          (("apply", "--lang", "rust"), {}), (("apply", "--bogus"), {}),
                          (("apply", "--lang"), {}), (("delete",), {}), (("delete", "--lang", "rust"), {}),
                          (("bogus",), {})]:
            with self.subTest(args=args, env=env):
                result = run_demo(*args, env=env, path_prefix=str(self.dir))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assert_untouched()

    def test_other_target_refused(self):
        for env in ({"KUBE_CONTEXT": "prod"}, {"NAMESPACE": "default"}):
            with self.subTest(env=env):
                result = run_demo("apply", "--all", env=env, path_prefix=str(self.dir))
                self.assertEqual(result.returncode, 2)
                self.assertIn("refusing target", result.stderr)
                self.assert_untouched()

    def test_render_calls_nothing(self):
        result = run_demo("render", path_prefix=str(self.dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_untouched()

    def test_default_tag_without_git_is_refused(self):
        executable(self.dir / "git", "#!/usr/bin/env bash\nexit 128\n")
        result = run_demo("render", env={"TAG": None}, path_prefix=str(self.dir))
        self.assertEqual(result.returncode, 2)
        self.assertIn("set TAG explicitly", result.stderr)
        self.assertNotIn("latest", result.stdout)


FAKE_KUBECTL = r"""#!/usr/bin/env bash
# Fake kubectl for test_demo_apps.py: answers reads from state files in
# $FAKE_DIR, records every call, refuses selectors it does not expect.
d="$FAKE_DIR"
printf '%s\n' "$*" >> "$d/calls.log"
args=" $* "
case "$args" in
  *" get namespace "*) echo namespace/dev-otel-libs ;;
  *" get deployments -l app.kubernetes.io/part-of=otel-libs,app.kubernetes.io/component=demo,!otel-libs/lang "*)
    cat "$d/backing.txt" ;;
  *" get deployments -l app.kubernetes.io/part-of=otel-libs,app.kubernetes.io/component=demo,otel-libs/lang in ("*" jsonpath="*)
    cat "$d/app_state.txt" 2>/dev/null ;;  # DEMO_RESTORE=1 checks: "<name> <replicas> <image>"
  *" get deployments -l app.kubernetes.io/part-of=otel-libs,app.kubernetes.io/component=demo,otel-libs/lang in ("*)
    cat "$d/app_deploys.txt" 2>/dev/null ;;  # demo.sh scale (DE13)
  *" get secret "*)
    # A Secret named in secrets_missing.txt is absent.
    for s in $(cat "$d/secrets_missing.txt" 2>/dev/null); do
      case "$args" in *" $s "*) exit 1 ;; esac
    done
    echo secret/a ;;
  *" get pods -l app.kubernetes.io/name=demo-postgres "*) printf '0 ' ;;
  *" exec "*) echo 4 ;;
  *" get nodes "*) cat "$d/nodes.json" ;;
  *" get pods --all-namespaces --field-selector status.phase!=Succeeded"*)
    # Once the backing services exist, their requests count on the node.
    if [ -e "$d/created.yaml" ]; then
      echo '{"items": [{"spec": {"nodeName": "k8s01", "containers": [{"resources": {"requests": {"cpu": "225m", "memory": "1152Mi"}}}]}}]}'
    else
      echo '{"items": []}'
    fi ;;
  *" get events "*) [ ! -e "$d/events_fail" ] || exit 1; cat "$d/events.json" ;;
  *" get pods --all-namespaces --field-selector status.phase=Pending"*) cat "$d/pending.json" ;;
  *" apply "*) cat > "$d/applied.yaml" ;;
  *" create "*) cat > "$d/created.yaml" ;;
  *" rollout status "*) exit 0 ;;
  *" scale "*) echo scaled ;;
  *" delete "*) echo deleted ;;
  *" get pods -l app.kubernetes.io/part-of=otel-libs,app.kubernetes.io/component=demo,otel-libs/lang="*" -o name "*)
    cat "$d/lang_pods.txt" 2>/dev/null ;;
  *" wait --for=delete pods "*) echo waited ;;
  *" get pods -l "*) echo "NAME READY" ;;
  *) echo "fake kubectl: unexpected: $*" >&2; exit 9 ;;
esac
"""

FAKE_DOCKER = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_DIR/docker.log"
[ "$1 $2 $3" = "buildx imagetools inspect" ] || exit 9
grep -qxF "$4" "$FAKE_DIR/images.txt"
"""

# openssl rand -hex 24 without an openssl binary (the slim test image has none).
FAKE_OPENSSL = r"""#!/usr/bin/env bash
[ "$*" = "rand -hex 24" ] || exit 9
od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; echo
"""

FAKE_GIT = r"""#!/usr/bin/env bash
case " $* " in
  *" rev-parse --show-toplevel "*) echo /fake-root ;;
  *" log -1 --format=%h "*) echo f00d123 ;;
  *) exit 9 ;;
esac
"""


def node(cpu: str, mem: str) -> dict:
    return {"items": [{"metadata": {"name": "k8s01"}, "spec": {},
                       "status": {"allocatable": {"cpu": cpu, "memory": mem, "pods": "110"},
                                  "conditions": [{"type": "Ready", "status": "True"}]}}]}


class FakeCluster(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        executable(self.dir / "kubectl", FAKE_KUBECTL)
        executable(self.dir / "docker", FAKE_DOCKER)
        executable(self.dir / "git", FAKE_GIT)
        executable(self.dir / "openssl", FAKE_OPENSSL)
        self.write("nodes.json", node("8", "32Gi"))
        self.write("events.json", {"items": []})
        self.write("pending.json", {"items": []})
        (self.dir / "backing.txt").write_text("".join(f"{name}=r1\n" for name in BACKING))
        (self.dir / "images.txt").write_text("")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name: str, data: dict) -> None:
        (self.dir / name).write_text(json.dumps(data))

    def demo(self, *args: str, **env) -> subprocess.CompletedProcess:
        full = {"FAKE_DIR": str(self.dir), "DEMO_WATCH_SECONDS": "0", **env}
        return run_demo(*args, env=full, path_prefix=str(self.dir))

    def apply(self, *args: str, **env) -> subprocess.CompletedProcess:
        return self.demo("apply", *args, **env)

    def calls(self) -> list[str]:
        path = self.dir / "calls.log"
        return path.read_text().splitlines() if path.exists() else []


class Apply(FakeCluster):
    def test_all_fits_and_applies_with_the_backing_run(self):
        result = self.apply("--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        # 3 pods per language: 4 x 3 = 12; Σ cpu 3*(5+15+10+20); Σ memory 3*(32+96+64+128).
        self.assertIn("run 150m 960Mi 12 pods", result.stdout)
        applied = (self.dir / "applied.yaml").read_text()
        self.assertEqual(applied.count("kind: Deployment"), 12)
        self.assertEqual(applied.count("kind: Service"), 8)
        self.assertNotIn("name: demo-postgres", applied)
        # The apps take .spec.replicas back from a `scale` (kubectl field manager).
        self.assertTrue(any("--server-side --force-conflicts --field-manager=otel-libs-demo" in c for c in self.calls()))
        self.assertFalse(any(" create " in f" {c} " for c in self.calls()))  # backing reused, no Secret written
        self.assertIn("run=r1 langs=go python node dotnet", result.stdout)
        self.assertFalse((self.dir / "docker.log").exists())  # explicit TAG: no image look-up

    def test_one_language(self):
        result = self.apply("--lang", "dotnet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("run 60m 384Mi 3 pods", result.stdout)
        applied = (self.dir / "applied.yaml").read_text()
        self.assertEqual(applied.count("kind: Deployment"), 3)
        self.assertIn("demo-dotnet-backend", applied)
        self.assertNotIn("demo-go-", applied)

    def preflights(self) -> list[str]:
        return [c for c in self.calls() if c.startswith("--context k8s01 get nodes")]

    def test_all_does_not_fit_asks_the_owner(self):
        # MQ-D25 item 9 (r4.3, MEDIUM-1): no rotation hint for --all.
        self.write("nodes.json", node("350m", "32Gi"))  # 150m + 250m reserve > 350m
        result = self.apply("--all")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Languages are not rotated for the combined window; ask the owner (MQ-D25 item 9)", result.stderr)
        self.assertNotIn("Rotate", result.stderr)
        self.assertNotIn("DE-O8", result.stderr)
        self.assertNotIn("backing services were created", result.stderr)
        self.assertEqual(len(self.preflights()), 1)
        self.assertFalse((self.dir / "applied.yaml").exists())
        self.assertFalse((self.dir / "created.yaml").exists())

    def test_all_without_backing_one_preflight_for_everything(self):
        (self.dir / "backing.txt").write_text("")
        result = self.apply("--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        # Five backing services (225m, 1152Mi, 5 pods) + the apps (150m, 960Mi, 12 pods).
        self.assertIn("run 375m 2112Mi 17 pods", result.stdout)
        self.assertIn("one call) for the five backing services and the apps of: go python node dotnet", result.stdout)
        self.assertEqual(len(self.preflights()), 1)
        self.assertIn("kind: Secret", (self.dir / "created.yaml").read_text())
        rollout = [c for c in self.calls() if " rollout status " in f" {c} " and "demo-postgres" in c]
        self.assertEqual(len(rollout), 1)
        for name in BACKING:
            self.assertIn(f"deployment/{name}", rollout[0])

    def test_all_without_backing_does_not_fit_creates_nothing(self):
        # 375m + 250m reserve > 600m; the apps alone (150m) would fit: the backing
        # services are counted in the same call.
        (self.dir / "backing.txt").write_text("")
        self.write("nodes.json", node("600m", "32Gi"))
        result = self.apply("--all")
        self.assertEqual(result.returncode, 1)
        self.assertIn("run 375m 2112Mi 17 pods", result.stdout)
        self.assertIn("the five backing services and the apps of: go python node dotnet do not fit together", result.stderr)
        self.assertIn("Languages are not rotated for the combined window; ask the owner (MQ-D25 item 9)", result.stderr)
        self.assertEqual(len(self.preflights()), 1)
        self.assertFalse((self.dir / "created.yaml").exists())
        self.assertFalse((self.dir / "applied.yaml").exists())
        self.assertFalse(any(" delete " in f" {c} " for c in self.calls()))

    def test_all_reused_backing_counts_only_the_apps(self):
        result = self.apply("--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("run 150m 960Mi 12 pods", result.stdout)
        self.assertNotIn("five backing services and", result.stdout)
        self.assertEqual(len(self.preflights()), 1)

    def test_backing_created_writes_the_rabbitmq_secret(self):
        (self.dir / "backing.txt").write_text("")
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("run 225m 1152Mi 5 pods", result.stdout)
        created = (self.dir / "created.yaml").read_text()
        secrets = documents(created)
        self.assertEqual({name for kind, name in secrets if kind == "Secret"},
                         {"demo-postgres-auth", "demo-postgres-initdb", "demo-redis-auth", "demo-rabbitmq-auth"})
        rabbit = secrets[("Secret", "demo-rabbitmq-auth")]
        pw = re.search(r'^  password: "([0-9a-f]{48})"$', rabbit, re.M)
        self.assertIsNotNone(pw)
        self.assertIn(f"    default_pass = {pw.group(1)}\n", rabbit)
        self.assertIn("    default_user = demo\n", rabbit)
        self.assertNotIn(pw.group(1), result.stdout + result.stderr)
        self.assertNotIn(pw.group(1), "\n".join(self.calls()))  # never in a kubectl argv
        applied = documents((self.dir / "applied.yaml").read_text())
        for name in BACKING:
            self.assertIn(("Deployment", name), applied)
            self.assertIn(("Service", name), applied)
        # The stale Secrets of a crashed apply go first, the RabbitMQ one included.
        delete = [c for c in self.calls() if " delete secret " in f" {c} "]
        self.assertEqual(len(delete), 1)
        self.assertIn("demo-rabbitmq-auth", delete[0])

    def test_one_language_does_not_fit(self):
        self.write("nodes.json", node("250m", "32Gi"))  # 15m + 250m reserve > 250m
        result = self.apply("--lang", "go")
        self.assertEqual(result.returncode, 1)
        self.assertIn("pre-flight failed for go", result.stderr)
        self.assertFalse((self.dir / "applied.yaml").exists())

    def test_backing_created_but_apps_do_not_fit(self):
        # No backing services: apply --lang creates them (225m fit in 230m), then
        # the apps (15m) do not fit in the 5m left — the message says what was created.
        (self.dir / "backing.txt").write_text("")
        self.write("nodes.json", node("480m", "32Gi"))  # 230m free, then 5m
        result = self.apply("--lang", "go")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue((self.dir / "created.yaml").exists())
        self.assertIn("backing services were created by this apply", result.stderr)
        self.assertIn("apps were not applied", result.stderr)
        self.assertNotIn("demo-go-", (self.dir / "applied.yaml").read_text())

    def test_failed_scheduling_scales_the_apps_down(self):
        self.write("events.json", {"items": [{
            "reason": "FailedScheduling", "message": "0/1 nodes are available: 1 Insufficient cpu.",
            "involvedObject": {"kind": "Pod", "namespace": "platform", "name": "p1"},
            "lastTimestamp": "2999-01-01T00:00:00Z"}]})
        self.write("pending.json", {"items": [{"metadata": {"namespace": "platform", "name": "p1"},
                                               "status": {"phase": "Pending"}}]})
        result = self.apply("--lang", "go")
        self.assertEqual(result.returncode, 1)
        scale = [c for c in self.calls() if " scale " in f" {c} "]
        self.assertEqual(len(scale), 1)
        self.assertIn("--replicas=0", scale[0])
        self.assertIn("otel-libs/run=r1,otel-libs/lang in (go)", scale[0])

    def test_blind_watch_fails_without_scaling(self):
        (self.dir / "events_fail").write_text("")
        result = self.apply("--lang", "go")
        self.assertEqual(result.returncode, 1)
        self.assertIn("blind for all 1 look-ups", result.stderr)
        self.assertFalse(any(" scale " in f" {c} " for c in self.calls()))

    def test_explicit_run_mismatch_refused(self):
        result = self.apply("--lang", "go", RUN="other")
        self.assertEqual(result.returncode, 1)
        self.assertIn("differs from the running backing services", result.stderr)

    def test_partial_backing_state_refused(self):
        # MQ-D25 item 9: PostgreSQL and Redis alone (the pre-MX18 state) are partial.
        for text, missing in (("demo-postgres=r1\n", "demo-redis demo-kafka demo-rabbitmq demo-mongo"),
                              ("demo-postgres=r1\ndemo-redis=r1\n", "demo-kafka demo-rabbitmq demo-mongo"),
                              ("".join(f"{n}=r1\n" for n in BACKING if n != "demo-mongo"), "demo-mongo")):
            for args in (("--lang", "go"), ("--all",), ()):
                with self.subTest(text=text, args=args):
                    (self.dir / "calls.log").unlink(missing_ok=True)
                    (self.dir / "backing.txt").write_text(text)
                    result = self.apply(*args)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("partial demo state", result.stderr)
                    self.assertIn(f"missing: {missing})", result.stderr)
                    self.assertFalse((self.dir / "applied.yaml").exists())
                    self.assertFalse((self.dir / "created.yaml").exists())
                    self.assertEqual(self.preflights(), [])

    def test_missing_rabbitmq_secret_is_partial(self):
        (self.dir / "secrets_missing.txt").write_text("demo-rabbitmq-auth\n")
        result = self.apply("--all")
        self.assertEqual(result.returncode, 1)
        self.assertIn("partial demo state", result.stderr)
        self.assertIn("missing: secret/demo-rabbitmq-auth)", result.stderr)
        looked = [c for c in self.calls() if " get secret " in f" {c} "]
        self.assertEqual(sorted(c.split()[c.split().index("secret") + 1] for c in looked),
                         ["demo-postgres-auth", "demo-postgres-initdb", "demo-rabbitmq-auth", "demo-redis-auth"])
        self.assertFalse((self.dir / "applied.yaml").exists())

    def test_backing_runs_disagree(self):
        (self.dir / "backing.txt").write_text("".join(f"{n}={'r2' if n == 'demo-kafka' else 'r1'}\n" for n in BACKING))
        result = self.apply("--lang", "go", RUN=None)
        self.assertEqual(result.returncode, 1)
        self.assertIn("disagree on the run", result.stderr)
        self.assertIn("demo-kafka=r2", result.stderr)
        self.assertFalse((self.dir / "applied.yaml").exists())

    def test_backing_lookup_excludes_apps(self):
        self.apply("--lang", "go")
        lookups = [c for c in self.calls() if "get deployments" in c]
        self.assertEqual(len(lookups), 1)
        self.assertIn(",!otel-libs/lang", lookups[0])


class DefaultTag(FakeCluster):
    def test_missing_images_refused_before_anything(self):
        result = self.apply("--lang", "go", TAG=None)
        self.assertEqual(result.returncode, 1)
        self.assertIn("image(s) not found", result.stderr)
        self.assertIn("otel-libs-demo-go-worker:f00d123", result.stderr)
        self.assertEqual(self.calls(), [])  # not even the backing services

    def test_present_images_use_the_derived_tag(self):
        (self.dir / "images.txt").write_text("".join(
            f"harbor.staffops.space/development/otel-libs-demo-go-{a}:f00d123\n" for a in APPS))
        result = self.apply("--lang", "go", TAG=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len((self.dir / "docker.log").read_text().splitlines()), 3)
        self.assertIn("otel-libs-demo-go-api:f00d123", (self.dir / "applied.yaml").read_text())


class Delete(FakeCluster):
    def test_delete_lang_scopes_to_the_language_and_waits_for_pods(self):
        (self.dir / "lang_pods.txt").write_text("pod/demo-go-api-x\n")
        result = self.demo("delete", "--lang", "go")
        self.assertEqual(result.returncode, 0, result.stderr)
        deletes = [c for c in self.calls() if c.startswith("--context k8s01 -n dev-otel-libs delete")]
        self.assertEqual(len(deletes), 1)
        self.assertIn("deployments,services -l", deletes[0])
        self.assertIn("app.kubernetes.io/component=demo,otel-libs/lang=go", deletes[0])
        self.assertNotIn("secrets", deletes[0])
        self.assertTrue(any("wait --for=delete pods" in c and "otel-libs/lang=go" in c for c in self.calls()))

    def test_delete_lang_without_pods_does_not_wait(self):
        result = self.demo("delete", "--lang", "node")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(" wait " in f" {c} " for c in self.calls()))

    def test_delete_all_includes_secrets_and_no_lang_filter(self):
        result = self.demo("delete", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        deletes = [c for c in self.calls() if " delete " in f" {c} "]
        self.assertEqual(len(deletes), 1)
        self.assertIn("deployments,services,secrets -l", deletes[0])
        self.assertNotIn("otel-libs/lang", deletes[0])


if __name__ == "__main__":
    unittest.main()


class ShutdownBudget(unittest.TestCase):
    """DE-D7 amendment 2026-12-01: in all four workers, drive grace (8 s) + the
    telemetry flush (5 s) stays below the app pods' terminationGracePeriodSeconds."""

    ROOT = HERE.parents[2]

    def pod_grace(self) -> int:
        text = (HERE / "demo.sh").read_text()
        app = text[text.index("app_labels '        ' \"$name\" \"$lang\")"):]
        return int(re.search(r"terminationGracePeriodSeconds: (\d+)", app).group(1))

    def grab(self, rel: str, pattern: str) -> float:
        m = re.search(pattern, (self.ROOT / rel).read_text())
        self.assertIsNotNone(m, f"{rel}: {pattern}")
        return float(m.group(1).replace("_", ""))

    def test_grace_plus_flush_below_the_pod_grace(self):
        grace = self.pod_grace()
        self.assertEqual(grace, 15)
        budgets = {
            "go": self.grab("go/demo/worker/worker.go", r"const driveGrace = (\d+) \* time\.Second")
            + self.grab("go/demo/internal/demokit/setup.go", r"const FlushTimeout = (\d+) \* time\.Second"),
            # Python and Node.js close their broker clients after the drive grace (MQ-D25 item 5,
            # MX19): their messaging close budget (and Node.js's bounded store close) counts too.
            "python": self.grab("python/demo/worker/worker.py", r"DRIVE_GRACE_SECONDS = ([\d.]+)")
            + self.grab("python/demo/common/demobrokers.py", r"BROKER_CLOSE_BUDGET_SECONDS = ([\d.]+)")
            + self.grab("python/demo/worker/worker.py", r"FLUSH_TIMEOUT_MS = ([\d_]+)") / 1000,
            "node": (self.grab("nodejs/demo/worker/service.js", r"const DRIVE_GRACE_MS = ([\d_]+);")
                     + self.grab("nodejs/demo/lib/shutdown-plan.js", r"const MESSAGING_CLOSE_BUDGET_MS = ([\d_]+);")
                     + self.grab("nodejs/demo/lib/shutdown-plan.js", r"const STORE_CLOSE_MS = ([\d_]+);")
                     + self.grab("nodejs/demo/worker/service.js", r"const FLUSH_TIMEOUT_MS = ([\d_]+);")) / 1000,
            "dotnet": self.grab("dotnet/demo/Worker/Driver.cs", r"DriveGrace = TimeSpan\.FromSeconds\((\d+)\)")
            + self.grab("dotnet/demo/Common/DemoHosting.cs", r"FlushTimeout = TimeSpan\.FromSeconds\((\d+)\)"),
        }
        self.assertLessEqual(self.grab("dotnet/demo/Worker/Driver.cs",
                                       r"HostShutdownTimeout = TimeSpan\.FromSeconds\((\d+)\)"), 10)
        self.assertIn("DemoHosting.FlushAtExit(host.Services);",
                      (self.ROOT / "dotnet/demo/Worker/Program.cs").read_text())
        for lang, total in budgets.items():
            self.assertLessEqual(total, grace, f"{lang}: shutdown budget {total} s exceeds the pod grace {grace} s")
        drive = {
            "go": self.grab("go/demo/worker/worker.go", r"const driveGrace = (\d+) \* time\.Second"),
            "python": self.grab("python/demo/worker/worker.py", r"DRIVE_GRACE_SECONDS = ([\d.]+)"),
            "node": self.grab("nodejs/demo/worker/service.js", r"const DRIVE_GRACE_MS = ([\d_]+);") / 1000,
            "dotnet": self.grab("dotnet/demo/Worker/Driver.cs", r"DriveGrace = TimeSpan\.FromSeconds\((\d+)\)"),
        }
        self.assertEqual(set(drive.values()), {8.0}, drive)
        caps = {
            "go": self.grab("go/demo/worker/worker.go", r"const maxInFlight = (\d+)"),
            "python": self.grab("python/demo/worker/worker.py", r"MAX_IN_FLIGHT = (\d+)"),
            "node": self.grab("nodejs/demo/worker/service.js", r"const MAX_IN_FLIGHT = (\d+);"),
            "dotnet": self.grab("dotnet/demo/Worker/Driver.cs", r"public const int MaxInFlight = (\d+);"),
        }
        self.assertEqual(set(caps.values()), {32.0}, caps)
