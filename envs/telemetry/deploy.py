import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from sregym.service.helm import Helm
from sregym.service.kubectl import KubeCtl

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from envs.helm_cache import resolve_chart  # noqa: E402

PROFILE_DIR = Path(__file__).resolve().parent
NAMESPACE = "observe-agent"
APP_INVENTORY_NAME = "namespaces.json"
APP_ALERTS_NAME = "values-prometheus-alerts.yaml"
COLLECTOR_VALUES_FILE = PROFILE_DIR / "values-collector.yaml"
LOG_AGENT_VALUES_FILE = PROFILE_DIR / "values-log-agent.yaml"
EMAIL_VALUES_FILE = PROFILE_DIR / "values-prometheus-email.local.yaml"
PROMETHEUS_VALUES_FILE = PROFILE_DIR / "values-prometheus.yaml"
INFRASTRUCTURE_VALUES_FILE = PROFILE_DIR / "values-prometheus-infrastructure.yaml"
BLACKBOX_VALUES_FILE = PROFILE_DIR / "values-blackbox-exporter.yaml"
APPLICATION_VALUES_FILE = PROFILE_DIR / "values-prometheus-application.yaml"
INFRASTRUCTURE_RBAC_FILE = PROFILE_DIR / "manifests" / "prometheus-infrastructure-rbac.yaml"
SMTP_SECRET_NAME = "alertmanager-smtp"
SMTP_PASSWORD_KEY = "smtp-password"

REQUIRED_INFRASTRUCTURE_METRICS = (
    "container_cpu_usage_seconds_total",
    "container_cpu_cfs_throttled_periods_total",
    "container_cpu_cfs_periods_total",
    "container_memory_working_set_bytes",
    "container_spec_memory_limit_bytes",
    "container_network_receive_errors_total",
    "container_network_transmit_errors_total",
    "container_network_receive_packets_dropped_total",
    "container_network_transmit_packets_dropped_total",
    "container_file_descriptors",
    "kube_node_status_condition",
    "coredns_dns_responses_total",
    "coredns_dns_request_duration_seconds_bucket",
    "apiserver_request_total",
    "probe_success",
)
REQUIRED_INFRASTRUCTURE_PROBE_JOBS = (
    "coredns-service-probe-a",
    "coredns-service-probe-a-dr",
    "coredns-service-probe-b",
    "coredns-service-probe-b-dr",
)
INFRASTRUCTURE_METRIC_TIMEOUT_SECONDS = 120
INFRASTRUCTURE_METRIC_POLL_SECONDS = 5

REQUIRED_APPLICATION_METRICS = (
    "traces_span_metrics_calls_total",
    "traces_span_metrics_duration_milliseconds_bucket",
    "app_checkout_attempts_total",
    "app_checkout_success_total",
    "app_empty_cart_checkout_total",
    "app_payment_attempts_total",
    "app_payment_failures_total",
    "kafka_brokers",
    "kafka_consumergroup_lag",
    "kafka_server_brokertopicmetrics_failedproducerequests_total",
    "kafka_server_brokertopicmetrics_totalproducerequests_total",
    "kafka_server_brokertopicmetrics_failedfetchrequests_total",
    "kafka_server_brokertopicmetrics_totalfetchrequests_total",
    "redis_up",
    "redis_memory_used_bytes",
    "redis_memory_max_bytes",
    "redis_evicted_keys_total",
    "redis_rejected_connections_total",
    "redis_blocked_clients",
)
REQUIRED_APPLICATION_JOBS = (
    "astronomy-shop-otel",
    "kafka-exporter-a",
    "kafka-exporter-b",
    "kafka-jmx-a",
    "kafka-jmx-b",
    "valkey-a",
    "valkey-b",
)
FORBIDDEN_APPLICATION_LABELS = frozenset(
    {
        "userId",
        "user_id",
        "orderId",
        "order_id",
        "productId",
        "product_id",
        "traceId",
        "trace_id",
    }
)
APPLICATION_METRIC_TIMEOUT_SECONDS = 180
APPLICATION_METRIC_POLL_SECONDS = 5


def _write_values(values: dict[str, Any], prefix: str) -> Path:
    """Write one rendered values document to a temp file helm can read."""
    handle, path = tempfile.mkstemp(prefix=prefix, suffix=".yaml")
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        yaml.safe_dump(values, out, sort_keys=False)
    return Path(path)


def _deep_merge(base: Any, overlay: Any) -> Any:
    """Merge overlay onto base: maps merge recursively, lists concatenate, scalars are overridden.

    List concatenation is what lets an application's pack ADD alerting-rule groups without Helm
    dropping the base rules (Helm replaces list values), and the only lists the documents carry are
    the rule groups.
    """
    if isinstance(base, dict) and isinstance(overlay, dict):
        merged = dict(base)
        for key, value in overlay.items():
            merged[key] = _deep_merge(base[key], value) if key in base else value
        return merged
    if isinstance(base, list) and isinstance(overlay, list):
        return base + overlay
    return overlay


def is_astronomy_app(app: str) -> bool:
    """Astronomy Shop, whether named ``as`` on the CLI or by its chart id in an episode."""
    name = app.strip().lower()
    return name in {"as", "astronomy-shop"} or name.startswith("otel-demo") or name.startswith("astronomy")


def _layer_enabled(name: str, *, default: bool) -> bool:
    """An explicit ``0``/``false``/``no`` is off and ``1``/``true``/``yes`` is on. Unset uses ``default``."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes"}


def infrastructure_enabled(app: str = "") -> bool:
    """Whether the infrastructure layer is on.

    Astronomy Shop defaults it on. Every other application defaults it off: those rules need
    cAdvisor, CoreDNS, the API server and the DNS prober, which Online Boutique and Train Ticket
    do not scrape. Their own alert packs still merge from ``values-prometheus-alerts.yaml``.
    """
    return _layer_enabled("MARATHON_ALERT_INFRASTRUCTURE", default=is_astronomy_app(app))


def application_enabled(app: str = "") -> bool:
    """Whether the application layer is on. Same default as ``infrastructure_enabled``."""
    return _layer_enabled("MARATHON_ALERT_APPLICATION", default=is_astronomy_app(app))


def astronomy_alert_layers() -> tuple[bool, bool]:
    """Astronomy Shop's infrastructure layer, then its application layer.

    With neither ``MARATHON_ALERT_*`` variable set, both are on. ``0`` turns one layer off.
    """
    return infrastructure_enabled("astronomy-shop"), application_enabled("astronomy-shop")


def selected_alert_layers(app: str = "") -> tuple[Path, ...]:
    """The optional rule layers this deploy turns on, in the order they merge.

    Each layer's deploy fails preflight when its metric sources are absent.
    """
    selected = []
    if infrastructure_enabled(app):
        selected.append(INFRASTRUCTURE_VALUES_FILE)
    if application_enabled(app):
        selected.append(APPLICATION_VALUES_FILE)
    return tuple(selected)


def _merge_scrape_configs(base: str, overlay: str) -> str:
    """Append a layer's scrape jobs to the pack's, refusing to redefine one the pack already has.

    ``extraScrapeConfigs`` is one string to the chart, so a layer that repeated the pack's
    ``kube-state-metrics`` job would replace its namespace keep and ``marathon-`` drops.
    A layer adds jobs; it never rewrites the pack's.
    """
    jobs: dict[str, dict[str, object]] = {}
    for raw, owner in ((base, "the pack"), (overlay, "a layer")):
        for job in yaml.safe_load(raw) or []:
            name = job.get("job_name")
            if not isinstance(name, str) or not name:
                raise ValueError(f"every scrape config in {owner} must have a non-empty job_name")
            if name in jobs:
                raise ValueError(f"a layer may not redefine the pack's scrape job {name!r}")
            jobs[name] = job
    return yaml.safe_dump(list(jobs.values()), sort_keys=False)


def app_alert_overlays(envs_root: Path = PROFILE_DIR.parent) -> tuple[Path, ...]:
    """Each admitted application's alert pack, beside its namespace inventory."""
    return tuple(sorted((envs_root / "apps").glob(f"*/{APP_ALERTS_NAME}")))


@cache
def enabled_rule_ids(app: str) -> tuple[str, ...]:
    """Rule names this application's deploy actually loads.

    The names follow ``selected_alert_layers`` for ``app``, so the layers that deploy turns on are
    included. A layer the operator turned off is absent.
    """
    values = prometheus_values(app_alert_overlays(), selected_alert_layers(app))
    groups = values["serverFiles"]["alerting_rules.yml"]["groups"]
    return tuple(sorted({rule["alert"] for group in groups for rule in group["rules"]}))


def pack_rule_ids() -> tuple[str, ...]:
    """The alert rule names the tracked pack defines with every admitted application's pack.

    The same rendering this module sends to Helm, minus the opt-in layers, which depend on the
    deploying host's environment rather than on a release. Cached: the tracked files do not change
    under a running process, and a release renderer and a stub Prometheus both read this.
    """
    values = prometheus_values(app_alert_overlays())
    groups = values["serverFiles"]["alerting_rules.yml"]["groups"]
    return tuple(sorted({rule["alert"] for group in groups for rule in group["rules"]}))


def prometheus_values(overlays: tuple[Path, ...] = (), layers: tuple[Path, ...] = ()) -> dict[str, Any]:
    """The tracked Prometheus pack with each application's pack, then each enabled layer, merged in.

    The pack scopes kube-state-metrics with two strings that name the core namespaces: the
    watched-namespace list and the scrape job's keep regex. Both stay byte-identical for the core
    app — an application's namespaces (``namespaces.json`` beside its pack) are appended, never
    rendered over them — so admitting an application cannot change what the frozen Astronomy pack
    scrapes. The application's rule groups are concatenated after the pack's own.

    A layer (`selected_alert_layers`) merges the same way, except that its scrape jobs are
    appended by name and may not redefine the pack's.
    """
    values = yaml.safe_load(PROMETHEUS_VALUES_FILE.read_text(encoding="utf-8"))
    for overlay in overlays:
        namespaces = json.loads((overlay.parent / APP_INVENTORY_NAME).read_text())["namespaces"]
        ksm = values["kube-state-metrics"]
        ksm["namespaces"] = ",".join([ksm["namespaces"], *namespaces])
        scrape = yaml.safe_load(values["extraScrapeConfigs"])
        keep = next(
            rule
            for job in scrape
            if job["job_name"] == "kube-state-metrics"
            for rule in job["metric_relabel_configs"]
            if rule["action"] == "keep"
        )
        keep["regex"] = "|".join([keep["regex"], *namespaces])
        values["extraScrapeConfigs"] = yaml.safe_dump(scrape, sort_keys=False)
        values = _deep_merge(values, yaml.safe_load(overlay.read_text(encoding="utf-8")))
    for layer in layers:
        addition = yaml.safe_load(layer.read_text(encoding="utf-8"))
        scrape = _merge_scrape_configs(values["extraScrapeConfigs"], addition.get("extraScrapeConfigs", ""))
        values = _deep_merge(values, addition)
        values["extraScrapeConfigs"] = scrape
    return values


@dataclass(frozen=True)
class ChartRelease:
    name: str
    chart: str
    version: str
    values: str


REPOSITORIES = {
    "prometheus-community": "https://prometheus-community.github.io/helm-charts",
    "grafana": "https://grafana.github.io/helm-charts",
    "jaegertracing": "https://jaegertracing.github.io/helm-charts",
    "open-telemetry": "https://open-telemetry.github.io/opentelemetry-helm-charts",
}

RELEASES = (
    ChartRelease("loki", "grafana/loki", "7.1.0", "values-loki.yaml"),
    ChartRelease("jaeger", "jaegertracing/jaeger", "3.4.1", "values-jaeger.yaml"),
    ChartRelease("otel-agent", "open-telemetry/opentelemetry-collector", "0.165.0", "values-collector.yaml"),
    ChartRelease("otel-agent-logs", "open-telemetry/opentelemetry-collector", "0.165.0", "values-log-agent.yaml"),
    ChartRelease(
        "dns-prober", "prometheus-community/prometheus-blackbox-exporter", "11.18.0", "values-blackbox-exporter.yaml"
    ),
    ChartRelease("agent-prometheus", "prometheus-community/prometheus", "29.19.0", "values-prometheus.yaml"),
)


def selected_releases(app: str = "") -> tuple[ChartRelease, ...]:
    """Every release, except that the DNS prober deploys only with the infrastructure layer."""
    return tuple(release for release in RELEASES if release.name != "dns-prober" or infrastructure_enabled(app))


def release_values(
    release: ChartRelease, email_values_file: Path = EMAIL_VALUES_FILE, app: str = ""
) -> tuple[Path, ...]:
    """Return the values each release deploys.

    The two collectors and Prometheus deploy renderings of their tracked files: the collectors with
    every application namespace admitted, Prometheus with every application's alert pack merged in
    (Python, not a second ``--values``, because Helm replaces list values and would drop the base
    rule groups). Loki and Jaeger deploy their tracked files as they are. Prometheus also takes the
    email overlay when it is configured; that one is map-only, so Helm layers it safely.
    """
    if release.name == "otel-agent":
        return (_write_values(collector_values(app_namespaces()), "values-collector-"),)
    if release.name == "otel-agent-logs":
        return (_write_values(log_agent_values(app_namespaces()), "values-log-agent-"),)
    if release.name == "agent-prometheus":
        values = (
            _write_values(prometheus_values(app_alert_overlays(), selected_alert_layers(app)), "values-prometheus-"),
        )
        return (*values, email_values_file) if email_values_file.is_file() else values
    return (PROFILE_DIR / release.values,)


def ensure_email_secret() -> None:
    """Require the SMTP password Secret before enabling the local email overlay."""
    secret = json.loads(
        subprocess.check_output(
            [
                "kubectl",
                "get",
                "secret",
                SMTP_SECRET_NAME,
                "--namespace",
                NAMESPACE,
                "--output",
                "json",
            ],
            text=True,
        )
    )
    if not secret.get("data", {}).get(SMTP_PASSWORD_KEY):
        raise RuntimeError(f"Secret {NAMESPACE}/{SMTP_SECRET_NAME} is missing key {SMTP_PASSWORD_KEY}")


def helm_rollback_flag() -> str:
    version = subprocess.check_output(["helm", "version", "--template", "{{.Version}}"], text=True).strip()
    major = int(version.removeprefix("v").split(".", 1)[0])
    return "--rollback-on-failure" if major >= 4 else "--atomic"


def upgrade_release(release: ChartRelease, rollback_flag: str, app: str = "") -> None:
    values_args = [argument for path in release_values(release, app=app) for argument in ("--values", str(path))]
    subprocess.run(
        [
            "helm",
            "upgrade",
            "--install",
            release.name,
            resolve_chart(release.chart, release.version),
            "--namespace",
            NAMESPACE,
            "--create-namespace",
            "--version",
            release.version,
            *values_args,
            rollback_flag,
            "--wait",
            "--timeout",
            "10m",
        ],
        check=True,
    )


def app_namespaces(envs_root: Path = PROFILE_DIR.parent) -> tuple[str, ...]:
    """Every application namespace the telemetry stack serves, across all deployed apps.

    The Astronomy Shop site inventory comes first; each other application declares its
    namespaces in ``envs/apps/<app>/namespaces.json`` as ``{"namespaces": [...]}``. The collector
    filter, the per-namespace ``k8s_attributes`` processors, the log agent's file paths, and the
    per-namespace RBAC are all rendered from this one union, so adding an application never means
    editing the telemetry values by hand.
    """
    raw = json.loads((envs_root / "apps" / "astronomy-shop" / "sites.json").read_text())
    namespaces = [namespace for site in raw["sites"] for namespace in (site["active_namespace"], site["dr_namespace"])]
    inventories = [
        json.loads(path.read_text())["namespaces"]
        for path in sorted((envs_root / "apps").glob(f"*/{APP_INVENTORY_NAME}"))
    ]
    # Keep primary namespaces first so adding sites preserves the existing processor order.
    for inventory in inventories:
        namespaces.extend(inventory[:1])
    for inventory in inventories:
        namespaces.extend(inventory[1:])
    for path in sorted((envs_root / "apps").glob("*/mirage-*.json")):
        profile = json.loads(path.read_text()).get("Deployment Profile", {})
        namespaces.extend(profile.get("sites", {}).values())
    return tuple(dict.fromkeys(namespaces))


def _namespace_predicate(namespaces: tuple[str, ...]) -> str:
    """The OTTL condition dropping everything outside the application namespaces."""
    return " and ".join(f'resource.attributes["k8s.namespace.name"] != "{namespace}"' for namespace in namespaces)


def _k8s_attributes_processor(namespace: str) -> dict[str, Any]:
    return {
        "auth_type": "serviceAccount",
        "passthrough": False,
        "filter": {"namespace": namespace},
        "extract": {"metadata": ["k8s.node.name", "k8s.pod.name"]},
        "pod_association": [
            {"sources": [{"from": "connection"}]},
            {"sources": [{"from": "resource_attribute", "name": "k8s.pod.uid"}]},
        ],
    }


def collector_values(namespaces: tuple[str, ...]) -> dict[str, Any]:
    """The collector values with every namespace-derived section rendered from the inventory.

    The tracked ``values-collector.yaml`` is the core-inventory rendering of this function — a
    unit test pins that equality — and what deploys is always the rendering, so a second
    application extends the filter, the per-namespace processors, and the three pipelines without
    the tracked file being edited by hand.
    """
    values = yaml.safe_load(COLLECTOR_VALUES_FILE.read_text(encoding="utf-8"))
    config = values["config"]
    predicate = _namespace_predicate(namespaces)
    site_filter = config["processors"]["filter/site-apps"]
    site_filter["traces"]["span"] = [predicate]
    site_filter["metrics"]["metric"] = [predicate]
    site_filter["logs"]["log_record"] = [predicate]
    for name in [name for name in config["processors"] if name.startswith("k8s_attributes/")]:
        del config["processors"][name]
    for namespace in namespaces:
        config["processors"][f"k8s_attributes/{namespace}"] = _k8s_attributes_processor(namespace)
    for pipeline in config["service"]["pipelines"].values():
        kept = [name for name in pipeline["processors"] if not name.startswith("k8s_attributes/")]
        at_batch = kept.index("batch")
        pipeline["processors"] = [
            *kept[:at_batch],
            *(f"k8s_attributes/{namespace}" for namespace in namespaces),
            *kept[at_batch:],
        ]
    return values


def log_agent_values(namespaces: tuple[str, ...]) -> dict[str, Any]:
    """The log-agent values with the file paths and the namespace filter rendered per app."""
    values = yaml.safe_load(LOG_AGENT_VALUES_FILE.read_text(encoding="utf-8"))
    config = values["config"]
    config["receivers"]["filelog"]["include"] = [f"/var/log/pods/{namespace}_*/*/*.log" for namespace in namespaces]
    config["processors"]["filter/site-apps"]["logs"]["log_record"] = [_namespace_predicate(namespaces)]
    return values


def collector_rbac(namespace: str) -> list[dict[str, object]]:
    """Namespace-scoped pod/RS read access for the central OTLP collector ServiceAccount."""
    metadata = {"name": "otel-agent-collector", "namespace": namespace}
    return [
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": metadata,
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["pods"],
                    "verbs": ["get", "list", "watch"],
                },
                {
                    "apiGroups": ["apps"],
                    "resources": ["replicasets"],
                    "verbs": ["get", "list", "watch"],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": metadata,
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": "otel-agent-collector",
            },
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": "otel-agent-collector",
                    "namespace": NAMESPACE,
                }
            ],
        },
    ]


def apply_collector_rbac(namespaces: tuple[str, ...]) -> None:
    manifests = [resource for namespace in namespaces for resource in collector_rbac(namespace)]
    subprocess.run(
        ["kubectl", "apply", "--server-side", "--force-conflicts", "--filename", "-"],
        input=yaml.safe_dump_all(manifests, sort_keys=False),
        text=True,
        check=True,
    )


def apply_infrastructure_rbac() -> None:
    """Grant the Prometheus ServiceAccount only the discovery and metrics access it needs."""
    subprocess.run(
        ["kubectl", "apply", "--server-side", "--force-conflicts", "--filename", "-"],
        input=INFRASTRUCTURE_RBAC_FILE.read_text(encoding="utf-8"),
        text=True,
        check=True,
    )


def prometheus_query(query: str) -> list[dict[str, object]]:
    """Run an instant query through the in-cluster Prometheus Service proxy."""
    params = urllib.parse.urlencode({"query": query})
    path = f"/api/v1/namespaces/{NAMESPACE}/services/http:agent-prometheus-server:80/proxy/api/v1/query?{params}"
    response = json.loads(subprocess.check_output(["kubectl", "get", "--raw", path], text=True))
    if response.get("status") != "success":
        raise RuntimeError(f"Prometheus query failed: {response}")
    return response.get("data", {}).get("result", [])


def available_infrastructure_metrics() -> set[str]:
    """Return required metric names currently queryable through the Prometheus Service proxy."""
    matcher = "|".join(REQUIRED_INFRASTRUCTURE_METRICS)
    samples = prometheus_query(f'count by (__name__) ({{__name__=~"{matcher}"}})')
    return {sample["metric"]["__name__"] for sample in samples if sample.get("metric", {}).get("__name__")}


def healthy_infrastructure_probe_jobs() -> set[str]:
    """Return DNS probe jobs whose latest blackbox result is successful."""
    samples = prometheus_query('probe_success{job=~"coredns-service-probe-.*"} == 1')
    return {sample["metric"]["job"] for sample in samples if sample.get("metric", {}).get("job")}


def wait_for_infrastructure_metrics(
    timeout_seconds: int = INFRASTRUCTURE_METRIC_TIMEOUT_SECONDS,
    poll_seconds: int = INFRASTRUCTURE_METRIC_POLL_SECONDS,
) -> None:
    """Fail an infrastructure-enabled deploy if any required scrape signal stays absent."""
    deadline = time.monotonic() + timeout_seconds
    missing = set(REQUIRED_INFRASTRUCTURE_METRICS)
    unhealthy_probes = set(REQUIRED_INFRASTRUCTURE_PROBE_JOBS)
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            missing = set(REQUIRED_INFRASTRUCTURE_METRICS) - available_infrastructure_metrics()
            unhealthy_probes = set(REQUIRED_INFRASTRUCTURE_PROBE_JOBS) - healthy_infrastructure_probe_jobs()
            last_error = None
        except (json.JSONDecodeError, subprocess.CalledProcessError, RuntimeError) as error:
            last_error = error
        if not missing and not unhealthy_probes and last_error is None:
            print("Infrastructure metric preflight passed: " + ", ".join(REQUIRED_INFRASTRUCTURE_METRICS))
            return
        time.sleep(poll_seconds)

    detail = f"missing metrics: {', '.join(sorted(missing))}"
    if unhealthy_probes:
        detail += f"; missing or unhealthy probes: {', '.join(sorted(unhealthy_probes))}"
    if last_error is not None:
        detail += f"; last query error: {last_error}"
    raise RuntimeError(
        "MARATHON_ALERT_INFRASTRUCTURE=1 but the Prometheus infrastructure preflight failed after "
        f"{timeout_seconds}s ({detail}). Check Prometheus targets and infrastructure RBAC."
    )


def available_application_metrics() -> set[str]:
    """Return required Application metric names currently queryable from Prometheus."""
    matcher = "|".join(REQUIRED_APPLICATION_METRICS)
    samples = prometheus_query(f'count by (__name__) ({{__name__=~"{matcher}"}})')
    return {sample["metric"]["__name__"] for sample in samples if sample.get("metric", {}).get("__name__")}


def healthy_application_jobs() -> set[str]:
    """Return Application scrape jobs for which every configured target is healthy."""
    matcher = "|".join(REQUIRED_APPLICATION_JOBS)
    samples = prometheus_query(f'min by (job) (up{{job=~"{matcher}"}}) == 1')
    return {sample["metric"]["job"] for sample in samples if sample.get("metric", {}).get("job")}


def application_metric_label_names() -> set[str]:
    """Return labels attached to the required Application metric families."""
    matcher = "|".join(REQUIRED_APPLICATION_METRICS)
    samples = prometheus_query(f'{{__name__=~"{matcher}"}}')
    return {label for sample in samples for label in sample.get("metric", {}) if label != "__name__"}


def wait_for_application_metrics(
    timeout_seconds: int = APPLICATION_METRIC_TIMEOUT_SECONDS,
    poll_seconds: int = APPLICATION_METRIC_POLL_SECONDS,
) -> None:
    """Fail an Application-enabled deploy on missing metrics, targets, or forbidden labels."""
    deadline = time.monotonic() + timeout_seconds
    missing = set(REQUIRED_APPLICATION_METRICS)
    unhealthy_jobs = set(REQUIRED_APPLICATION_JOBS)
    forbidden_labels: set[str] = set()
    last_error: Exception | None = None
    while True:
        try:
            missing = set(REQUIRED_APPLICATION_METRICS) - available_application_metrics()
            unhealthy_jobs = set(REQUIRED_APPLICATION_JOBS) - healthy_application_jobs()
            forbidden_labels = FORBIDDEN_APPLICATION_LABELS & application_metric_label_names()
            last_error = None
        except (json.JSONDecodeError, subprocess.CalledProcessError, RuntimeError) as error:
            last_error = error
        if not missing and not unhealthy_jobs and not forbidden_labels and last_error is None:
            print("Application metric preflight passed: " + ", ".join(REQUIRED_APPLICATION_METRICS))
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(poll_seconds)

    detail = f"missing metrics: {', '.join(sorted(missing))}"
    if unhealthy_jobs:
        detail += f"; missing or unhealthy jobs: {', '.join(sorted(unhealthy_jobs))}"
    if forbidden_labels:
        detail += f"; forbidden high-cardinality labels: {', '.join(sorted(forbidden_labels))}"
    if last_error is not None:
        detail += f"; last query error: {last_error}"
    raise RuntimeError(
        "MARATHON_ALERT_APPLICATION=1 but the Prometheus application preflight failed after "
        f"{timeout_seconds}s ({detail}). Check application instrumentation and exporter targets."
    )


def deploy(app: str = "") -> None:
    kubectl = KubeCtl()
    namespaces = app_namespaces()
    for namespace in namespaces:
        kubectl.create_namespace_if_not_exist(namespace)
    kubectl.create_namespace_if_not_exist(NAMESPACE)
    apply_collector_rbac(namespaces)
    if infrastructure_enabled(app):
        apply_infrastructure_rbac()

    if EMAIL_VALUES_FILE.is_file():
        ensure_email_secret()

    for name, url in REPOSITORIES.items():
        Helm.add_repo(name, url)
    Helm.repo_update()

    rollback_flag = helm_rollback_flag()
    for release in selected_releases(app):
        upgrade_release(release, rollback_flag, app)

    kubectl.wait_for_ready(NAMESPACE)
    if infrastructure_enabled(app):
        wait_for_infrastructure_metrics()
    if application_enabled(app):
        wait_for_application_metrics()


if __name__ == "__main__":
    deploy(sys.argv[1] if len(sys.argv) > 1 else "")
