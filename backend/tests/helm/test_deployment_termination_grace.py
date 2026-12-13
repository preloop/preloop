"""Guards on the termination grace period of the streaming deployments.

The gateway proxies streaming LLM responses that routinely run for minutes.
Rollouts use surge-first RollingUpdate plus a preStop sleep, so endpoint
drain is fine — but ``terminationGracePeriodSeconds`` used to be the k8s
default of 30, so kubelet SIGKILLed the pod ~20s after preStop while uvicorn
was still draining in-flight streams. Agents saw the socket die mid-response
("other side closed" / undici "terminated") and their flow executions failed
during every deploy window.

The grace period must therefore cover at least as long as the proxies in
front of the gateway are willing to keep a stream open
(``gateway.proxy.readTimeout``), plus the preStop sleep. The api deployment
serves MCP sessions and long-polls with the same 10s preStop, so it gets the
same treatment.

These tests exist so a future edit that drops either value back to the
30s default fails CI instead of shipping.
"""

from __future__ import annotations

from typing import Dict, List

import pytest
import yaml

from tests.helm.chart_helpers import helm_template, load_values, resolve_values_path

# Deployments that hold long-lived streaming/long-poll connections, with the
# dotted values path each one's grace period must come from.
STREAMING_DEPLOYMENTS = [
    pytest.param("templates/gateway-deployment.yaml", "gateway", id="gateway"),
    pytest.param("templates/api-deployment.yaml", "api", id="api"),
]

# A drain window at or below this cannot cover even the minimum streaming
# window the proxy guards (test_gateway_proxy_timeouts.py) insist on.
MIN_STREAMING_TIMEOUT_SECONDS = 300


def _proxy_read_timeout(values: Dict) -> int:
    """Seconds the proxies in front of the gateway allow between reads."""
    read_timeout = resolve_values_path(values, "gateway.proxy.readTimeout")
    assert read_timeout is not None, "gateway.proxy.readTimeout missing"
    return int(read_timeout)


@pytest.mark.parametrize("template,component", STREAMING_DEPLOYMENTS)
def test_values_declare_a_stream_covering_grace_period(
    template: str, component: str
) -> None:
    """values.yaml must pin a grace period long enough for a full stream."""
    values = load_values()
    grace = resolve_values_path(values, f"{component}.terminationGracePeriodSeconds")

    assert grace is not None, (
        f"{component}.terminationGracePeriodSeconds is not set; the pod falls "
        "back to the k8s default of 30s and kubelet SIGKILLs in-flight "
        "streams ~20s after preStop"
    )
    assert int(grace) >= _proxy_read_timeout(values), (
        f"{component}.terminationGracePeriodSeconds={grace} is shorter than "
        "the stream window the proxies allow (gateway.proxy.readTimeout)"
    )


def _rendered_pod_spec(
    template: str,
    overrides: List[str] | None = None,
    *,
    kube_version: str | None = None,
) -> Dict:
    """Render a deployment template and return its pod spec."""
    rendered = yaml.safe_load(
        helm_template(template, overrides, kube_version=kube_version)
    )
    return rendered["spec"]["template"]["spec"]


@pytest.mark.parametrize("template,component", STREAMING_DEPLOYMENTS)
def test_helm_render_sets_the_grace_period(template: str, component: str) -> None:
    """The rendered pod spec must carry the values.yaml grace period."""
    values = load_values()
    expected = resolve_values_path(values, f"{component}.terminationGracePeriodSeconds")
    assert expected is not None

    pod_spec = _rendered_pod_spec(template)
    assert pod_spec.get("terminationGracePeriodSeconds") == int(expected), (
        f"{template} does not wire {component}.terminationGracePeriodSeconds "
        "into the pod spec, so the k8s default of 30s applies"
    )


@pytest.mark.parametrize("template,component", STREAMING_DEPLOYMENTS)
def test_helm_render_grace_period_stays_overridable(
    template: str, component: str
) -> None:
    """Operators can extend the drain window beyond the request minimum."""
    pod_spec = _rendered_pod_spec(
        template, [f"{component}.terminationGracePeriodSeconds=9000"]
    )
    assert pod_spec.get("terminationGracePeriodSeconds") == 9000


@pytest.mark.parametrize("template,component", STREAMING_DEPLOYMENTS)
def test_grace_period_outlives_the_prestop_sleep(template: str, component: str) -> None:
    """The preStop sleep spends grace budget; the drain window is the rest."""
    pod_spec = _rendered_pod_spec(template)
    container = pod_spec["containers"][0]

    prestop = container["lifecycle"]["preStop"]["exec"]["command"]
    sleep_seconds = int(prestop[-1])
    grace = pod_spec.get("terminationGracePeriodSeconds") or 30

    assert grace - sleep_seconds >= MIN_STREAMING_TIMEOUT_SECONDS, (
        f"{template}: after the {sleep_seconds}s preStop sleep, the remaining "
        f"drain window ({grace - sleep_seconds}s) is shorter than the minimum "
        "streaming window the proxy guards insist on"
    )


def test_api_liveness_failure_recovers_without_full_rollout_drain() -> None:
    """A failed replica must restart promptly while deployments drain streams."""
    spec = _rendered_pod_spec("templates/api-deployment.yaml", kube_version="1.28.0")
    container = spec["containers"][0]
    grace = container["livenessProbe"].get("terminationGracePeriodSeconds")
    assert grace is not None
    prestop = int(container["lifecycle"]["preStop"]["exec"]["command"][-1])
    assert prestop < grace <= 60
    assert spec["terminationGracePeriodSeconds"] >= MIN_STREAMING_TIMEOUT_SECONDS
    assert "terminationGracePeriodSeconds" not in container["readinessProbe"]


def test_api_liveness_recovery_grace_is_overridable() -> None:
    """Operators can tune recovery independently of deployment streaming grace."""
    spec = _rendered_pod_spec(
        "templates/api-deployment.yaml",
        ["api.livenessTerminationGracePeriodSeconds=45"],
        kube_version="1.28.0",
    )
    assert spec["containers"][0]["livenessProbe"]["terminationGracePeriodSeconds"] == 45
    assert (
        spec["terminationGracePeriodSeconds"]
        == load_values()["api"]["terminationGracePeriodSeconds"]
    )


@pytest.mark.parametrize(
    "version,supported",
    [("1.19.0", False), ("1.27.0", False), ("1.28.0", True), ("1.30.12", True)],
)
def test_api_probe_grace_respects_supported_kubernetes_versions(
    version: str, supported: bool
) -> None:
    rendered = yaml.safe_load(
        helm_template("templates/api-deployment.yaml", kube_version=version)
    )
    spec = rendered["spec"]["template"]["spec"]
    probe = spec["containers"][0]["livenessProbe"]
    assert ("terminationGracePeriodSeconds" in probe) is supported
    assert (
        spec["terminationGracePeriodSeconds"]
        == load_values()["api"]["terminationGracePeriodSeconds"]
    )


def test_api_liveness_grace_defaults_when_old_release_has_no_value() -> None:
    """Reuse-values upgrades must recover even without the new chart default."""
    spec = _rendered_pod_spec(
        "templates/api-deployment.yaml",
        ["api.livenessTerminationGracePeriodSeconds=null"],
        kube_version="1.28.0",
    )
    assert spec["containers"][0]["livenessProbe"]["terminationGracePeriodSeconds"] == 60
    assert (
        spec["terminationGracePeriodSeconds"]
        == load_values()["api"]["terminationGracePeriodSeconds"]
    )


@pytest.mark.parametrize("template,component", STREAMING_DEPLOYMENTS)
def test_helm_render_short_grace_is_raised_to_request_minimum(
    template: str, component: str
) -> None:
    """An old or short override must not truncate configured model requests."""
    pod_spec = _rendered_pod_spec(
        template,
        [
            f"{component}.terminationGracePeriodSeconds=900",
            "runnerModels.totalSeconds=7200",
        ],
    )
    assert pod_spec["terminationGracePeriodSeconds"] == 7230


@pytest.mark.parametrize("template,component", STREAMING_DEPLOYMENTS)
@pytest.mark.parametrize("timeout", ["readTimeout", "sendTimeout"])
def test_proxy_override_extends_stream_drain(
    template: str, component: str, timeout: str
) -> None:
    """An extended ingress timeout must survive a rollout after preStop."""
    spec = _rendered_pod_spec(
        template,
        [
            f"gateway.proxy.{timeout}=7800",
            f"{component}.terminationGracePeriodSeconds=900",
        ],
    )
    sleep = int(spec["containers"][0]["lifecycle"]["preStop"]["exec"]["command"][-1])
    assert spec["terminationGracePeriodSeconds"] - sleep >= 7800


@pytest.mark.parametrize("template,component", STREAMING_DEPLOYMENTS)
def test_rollout_waits_for_a_healthy_replacement(template: str, component: str) -> None:
    """Drain a single replica only after a replacement passes readiness."""
    deployment = yaml.safe_load(
        helm_template(template, ["replicaCount=1", "api.replicaCount=1"])
    )
    spec = deployment["spec"]
    assert spec["strategy"]["type"] == "RollingUpdate"
    assert spec["strategy"]["rollingUpdate"]["maxUnavailable"] == 0
    assert spec["strategy"]["rollingUpdate"]["maxSurge"] >= 1
    container = spec["template"]["spec"]["containers"][0]
    assert container["readinessProbe"]["httpGet"]["path"] == "/api/v1/health"
    # Allow endpoint withdrawal to reach ingress and service proxies before
    # SIGTERM closes the listener.
    assert container["lifecycle"]["preStop"]["exec"]["command"] == ["sleep", "10"]
