"""Check the model gateway settings passed to Compose agent launchers."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "filename", ["docker-compose.yml", "docker-compose.release.yaml"]
)
def test_compose_model_gateway(filename: str) -> None:
    """protects=agent access to the published gateway and operator overrides
    fails_when=a launcher omits the setting or targets the API port
    no_claim=container networking or gateway availability
    """
    services = yaml.safe_load((ROOT / filename).read_text())["services"]
    assert "8000:8000" in services["api"]["ports"]
    assert "8001:8000" in services["gateway"]["ports"]

    launchers = ["api", "worker", "chat-worker"]
    if filename == "docker-compose.release.yaml":
        launchers.append("flow-worker")
    for launcher in launchers:
        env = services[launcher]["environment"]
        assert env.get("PRELOOP_MODEL_GATEWAY_URL") == (
            "${PRELOOP_MODEL_GATEWAY_URL:-http://host.docker.internal:8001/openai/v1}"
        ), launcher
        assert env.get("PRELOOP_EXECUTION_GATEWAY_URL") == (
            "${PRELOOP_EXECUTION_GATEWAY_URL:-}"
        ), launcher
