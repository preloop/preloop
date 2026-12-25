"""What an agent shows its user when a gateway call fails.

Each message says what happened and what to do, and carries nothing of the
gateway library's own output.
"""

from unittest.mock import MagicMock, patch

import pytest

from preloop.services.model_gateway_errors import (
    UNREACHABLE_PROVIDER_MESSAGE,
    extract_upstream_error_detail,
    provider_message_from_label,
    upstream_origin_message,
)
from preloop.services.openai_gateway import (
    OpenAIGatewayService,
    nearest_model_aliases,
)

_ALIASES = [
    "anthropic/claude-haiku-4-5",
    "anthropic/claude-sonnet-4-5",
    "openai/gpt-5.4",
    "openrouter/z-ai/glm-5",
]


@pytest.mark.parametrize(
    ("requested", "closest"),
    [
        ("claude-sonnet-4", "anthropic/claude-sonnet-4-5"),
        ("openai/gpt-5", "openai/gpt-5.4"),
        ("glm-5.1", "openrouter/z-ai/glm-5"),
    ],
)
def test_unknown_model_names_the_nearest_configured_ones(
    requested: str, closest: str
) -> None:
    nearest = nearest_model_aliases(requested, _ALIASES)
    assert nearest[0] == closest
    assert len(nearest) == 3


def _message(requested: str, aliases: list[str], permitted: set[str]) -> str:
    service = OpenAIGatewayService(MagicMock(), MagicMock())
    rows = [(MagicMock(alias=alias), alias) for alias in aliases]
    with (
        patch.object(service, "_subject_model_allowlists", return_value=[]),
        patch.object(
            service,
            "_allowlists_permit",
            lambda model, _lists: model.alias in permitted,
        ),
    ):
        return service._unknown_model_message(requested, rows)


def test_unknown_model_never_names_a_model_the_agent_may_not_use() -> None:
    message = _message("claude-sonnet-4", _ALIASES, {"openai/gpt-5.4"})
    assert "openai/gpt-5.4" in message
    assert "claude-sonnet-4-5" not in message


def test_unknown_model_without_any_model_says_where_to_add_one() -> None:
    message = _message("claude-sonnet-4", [], set())
    assert "no other model to use" in message
    assert "Preloop console under Models" in message


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (
            "litellm.BadRequestError: LLM Provider NOT provided. Pass in the LLM "
            "provider you are trying to call. You passed model=acme/k3\n Pass "
            "model as E.g. For 'Huggingface' inference endpoints",
            UNREACHABLE_PROVIDER_MESSAGE,
        ),
        (
            "litellm.BadRequestError: Anthropic requires at least one non-system "
            "message. Received Messages=[{'role': 'system', 'content': 'private'}]",
            "Anthropic requires at least one non-system message.",
        ),
        (
            "litellm.APIError: Upstream said no. litellm.RateLimitError: slow down "
            "LiteLLM Retried: 2 times, LiteLLM Max Retries: 2",
            "Upstream said no. slow down",
        ),
        (
            "Boom\nTraceback (most recent call last):\n  File 'x.py', line 1",
            "Boom",
        ),
    ],
)
def test_library_internals_are_not_shown(raw: str, shown: str) -> None:
    assert extract_upstream_error_detail(raw).message == shown


@pytest.mark.parametrize("status", [401, 402, 403, 404])
def test_provider_sentence_survives_the_label(status: int) -> None:
    """Consumers that store the provider's wording read it back unchanged."""
    labelled = upstream_origin_message("openrouter", status, "Key is disabled.")
    assert provider_message_from_label(labelled) == "Key is disabled."
    assert ("Preloop console" in labelled) == (status == 401)
