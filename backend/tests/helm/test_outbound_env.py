"""Every backend workload gets the same outbound address policy."""

from __future__ import annotations

from typing import Any, Iterator

import pytest
import yaml

from tests.helm.chart_helpers import (
    CHART_DIR,
    helm_template,
    load_values,
    resolve_values_path,
)

BACKEND = sorted(
    f"templates/{path.name}"
    for path in (CHART_DIR / "templates").glob("*.yaml")
    if "preloop.extraEnv" in path.read_text()
)


def _backend_env(rendered: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield the variables of each container that runs the backend."""
    for doc in yaml.safe_load_all(rendered):
        if not doc or doc.get("kind") not in {"Deployment", "Job", "CronJob"}:
            continue
        spec = doc["spec"]
        if doc["kind"] == "CronJob":
            spec = spec["jobTemplate"]["spec"]
        container = spec["template"]["spec"]["containers"][0]
        yield (
            doc["metadata"]["name"],
            {e["name"]: e.get("value") for e in container.get("env") or []},
        )


def test_default_keeps_private_servers_working() -> None:
    """Off by default: nothing is rendered."""
    values = load_values()
    assert resolve_values_path(values, "outbound.blockPrivateTargets") is False
    assert resolve_values_path(values, "outbound.allowedCidrs") == ""
    assert "OUTBOUND_" not in helm_template("templates/api-deployment.yaml")


@pytest.mark.parametrize("template", BACKEND)
def test_every_backend_template_includes_the_policy(template: str) -> None:
    """A process without it would contact what the API refuses."""
    source = (CHART_DIR / template).read_text()
    assert source.count('include "preloop.outboundEnv"') == source.count(
        'include "preloop.extraEnv"'
    )


@pytest.mark.parametrize(
    "template",
    [
        "templates/api-deployment.yaml",
        "templates/gateway-deployment.yaml",
        "templates/spacesync-worker-deployment.yaml",
        "templates/spacesync-scheduler-deployment.yaml",
    ],
)
def test_policy_is_rendered(template: str) -> None:
    """Both variables reach the process."""
    rendered = helm_template(
        template,
        [
            "outbound.blockPrivateTargets=true",
            r"outbound.allowedCidrs=10.20.0.0/16\,192.168.5.10/32",
        ],
    )
    found = list(_backend_env(rendered))
    assert found
    for name, env in found:
        assert env["OUTBOUND_BLOCK_PRIVATE_TARGETS"] == "true", name
        assert env["OUTBOUND_ALLOWED_CIDRS"] == "10.20.0.0/16,192.168.5.10/32", name
