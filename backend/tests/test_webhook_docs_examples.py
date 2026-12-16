"""The documented webhook examples are valid configurations (#1415).

Each test states its card: protects / fails_when / no_claim.
"""

import json
import re
from pathlib import Path

import pytest

from preloop.models.schemas.flow import WebhookConfig

DOC = Path(__file__).resolve().parents[2] / "docs" / "webhook-triggers.md"
EXAMPLE = re.compile(
    r"<!-- webhook-example: (?P<name>[a-z-]+) -->\s*```json\n(?P<body>.*?)\n```",
    re.DOTALL,
)


def _examples() -> dict[str, str]:
    return {m["name"]: m["body"] for m in EXAMPLE.finditer(DOC.read_text())}


def test_both_examples_are_marked() -> None:
    """protects=the docs page keeps both worked examples where the loader
    finds them; fails_when=an example is renamed, removed or loses its marker,
    which would make the validation test below vacuous; no_claim=the prose
    around the examples is not checked."""
    assert set(_examples()) == {"error-tracker", "uptime-probe"}


@pytest.mark.parametrize("name", ["error-tracker", "uptime-probe"])
def test_documented_webhook_config_validates(name: str) -> None:
    """protects=each documented webhook_config parses as JSON and validates
    against WebhookConfig with the keys it shows; fails_when=a doc example
    uses a key name, bound or value the API would reject or silently drop;
    no_claim=no delivery is sent and the prompt templates are not rendered."""
    raw = json.loads(_examples()[name])
    config = WebhookConfig.model_validate(raw)
    dumped = config.model_dump()
    for key, value in raw.items():
        if key == "inputs":
            assert {k: v for k, v in dumped["inputs"].items()} == value
        else:
            assert dumped[key] == value, key
