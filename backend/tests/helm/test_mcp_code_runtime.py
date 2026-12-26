"""Deployment contracts for the built-in Code Mode sandbox."""

import pytest
import yaml

from tests.helm.chart_helpers import REPO_ROOT, helm_template


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ([], "local"),
        (["mcpCode.runtime=off"], "off"),
        (["mcpCode.runtime=false"], "off"),
        (["mcpCode.runtime=docker"], "docker"),
    ],
)
def test_chart_code_runtime(overrides: list[str], expected: str) -> None:
    for component in ("api", "spacesync-worker", "spacesync-scheduler"):
        template = f"templates/{component}-deployment.yaml"
        docs = list(yaml.safe_load_all(helm_template(template, overrides)))
        assert docs
        for doc in docs:
            container = doc["spec"]["template"]["spec"]["containers"][0]
            assert [
                entry["value"]
                for entry in container["env"]
                if entry["name"] == "PRELOOP_CODE_RUNTIME"
            ] == [expected]


@pytest.mark.parametrize(
    "filename", ["docker-compose.yml", "docker-compose.release.yaml"]
)
def test_compose_code_runtime(filename: str) -> None:
    services = yaml.safe_load((REPO_ROOT / filename).read_text())["services"]
    roles = ["api", "scheduler", "worker"]
    if filename == "docker-compose.release.yaml":
        roles.append("flow-worker")
    for role in roles:
        env = services[role]["environment"]
        assert env["PRELOOP_CODE_RUNTIME"] == "${PRELOOP_CODE_RUNTIME:-local}"
        for option in ("READS", "WRITES", "POLICY", "FLOWS"):
            # Preserve the distinction between absent and empty policy.
            assert env[f"PRELOOP_CODE_{option}"] is None
