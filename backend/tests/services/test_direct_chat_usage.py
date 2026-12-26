"""Regression cases for direct Chat Completions measurement evidence."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import httpx
import pytest
from litellm.types.utils import Usage

from preloop.services.direct_chat_usage import (
    DirectChatUsage,
    _counts,
    _identifier,
    _ObservedBytes,
    _unique,
)
from preloop.services.gateway_execution import GatewayModelSnapshot
from preloop.services.model_gateway_budget import BudgetCheckResult
from preloop.services.model_pricing import _estimate_cost_from_pricing
from preloop.services.openai_gateway import (
    LiteLLMModelGatewayBackend,
    OpenAIGatewayService,
)


def _usage(**details: Any) -> dict[str, Any]:
    return {
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "total_tokens": 120,
        "prompt_tokens_details": {"cached_tokens": 40, **details},
    }


@pytest.mark.parametrize("name", ["cache_creation_tokens", "cache_write_tokens"])
@pytest.mark.parametrize(("writes", "cost"), [(0, 0.030), (10, 0.034)])
def test_single_write_count(name: str, writes: int, cost: float) -> None:
    """The two names on converted usage represent one original measurement."""
    original = _usage(**{name: writes})
    counts = _counts(original, wire=True)
    converted = Usage(**original).model_dump()
    assert counts.written == writes
    assert _counts(converted, wire=False) == counts
    assert _estimate_cost_from_pricing(
        {
            "input_price_per_1k": 0.2,
            "output_price_per_1k": 0.4,
            "cache_read_input_price_per_1k": 0,
            "cache_creation_input_price_per_1k": 0.6,
            "request_price": 0.01,
        },
        prompt_tokens=counts.prompt,
        completion_tokens=counts.completion,
        total_tokens=counts.total,
        usage_details=converted,
    ) == pytest.approx(cost)


def test_ambiguous_cache_counts() -> None:
    """Never use coerced originals or resolve conflicting aliases by precedence."""
    assert _counts(_usage(), wire=True).written is None
    for value in (False, None, "0", 0.0, -1, 61):
        with pytest.raises(ValueError):
            _counts(_usage(cache_write_tokens=value), wire=True)
    for value in (0, 10, None):
        with pytest.raises(ValueError):
            _counts(
                _usage(cache_write_tokens=0, cache_creation_tokens=value), wire=True
            )
    for details in (
        {"cache_write_tokens": 10},
        {"cache_creation_tokens": 10, "cache_write_tokens": 0},
        {"cache_creation_tokens": 0, "cache_write_tokens": False},
        {"cache_creation_input_tokens": 10},
    ):
        with pytest.raises(ValueError):
            _counts(_usage(**details), wire=False)
    with pytest.raises(ValueError):
        json.loads(
            r'{"cache_write_tokens":0,"cache_write_\u0074okens":0}',
            object_pairs_hook=_unique,
        )


def test_generation_identity() -> None:
    """Blank or control-bearing IDs cannot identify a measured generation."""
    for value in ("", "   ", "a\tb", "a\nb", "\x00", "x\x7f"):
        with pytest.raises(ValueError):
            _identifier(value)
    assert _identifier("sample-1") != _identifier("sample-2")


def _observing(source: httpx.SyncByteStream) -> _ObservedBytes:
    proof = DirectChatUsage(
        Mock(model_identifier="sample"), UUID(int=1), UUID(int=2), "request", "override"
    )
    proof._stage = "choices"
    return _ObservedBytes(source, proof)


def test_observation_fault_preserves_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """Inspection cannot swallow a source error, trigger a read or change close."""
    calls: list[str] = []

    class Source(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            calls.append("first")
            yield b"data: fir"
            calls.append("second")
            yield b"st\n\ndata: second\n\n"
            raise OSError("read failure")

        def close(self) -> None:
            calls.append("close")
            raise OSError("close failure")

    stream = _observing(Source())
    fault = Mock(side_effect=StopIteration)
    monkeypatch.setattr(stream.proof, "_frame", fault)
    it = iter(stream)
    assert calls == []
    assert next(it) == b"data: fir"
    assert calls == ["first"]
    assert next(it) == b"st\n\ndata: second\n\n"
    assert not stream._pending
    with pytest.raises(OSError, match="read failure"):
        next(it)
    with pytest.raises(OSError, match="close failure"):
        stream.close()
    assert calls == ["first", "second", "close"]
    assert stream.proof._stage == "invalid"
    fault.assert_called_once_with(b"first")


def test_frame_limit_is_independent_of_read_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bound each frame, including its delimiter, even in a larger read."""
    frame = b"data:" + b"x" * (65536 - 7) + b"\n\n"
    block = frame + frame + frame[:-1]
    stream = _observing(httpx.ByteStream(block))
    observe = Mock()
    monkeypatch.setattr(stream.proof, "_frame", observe)
    it = iter(stream)
    assert next(it) is block
    assert observe.call_count == 2
    assert len(stream._pending) == 65535
    stream.close()
    assert not stream._pending and stream.proof._stage == "invalid"

    class Overflow(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield frame[:-2]
            yield b"x\n\n"

    stream = _observing(Overflow())
    monkeypatch.setattr(stream.proof, "_frame", observe)
    assert list(stream) == [frame[:-2], b"x\n\n"]
    assert observe.call_count == 2
    assert not stream._pending and stream.proof._stage == "invalid"


def test_only_observe_matching_installation_default() -> None:
    """Preflight must already have found an override on the held default."""
    gateway = OpenAIGatewayService(
        Mock(), Mock(account_id=UUID(int=1)), LiteLLMModelGatewayBackend()
    )
    gateway._begin_request_accounting()
    model = GatewayModelSnapshot(
        id=UUID(int=2),
        account_id=None,
        name="Sample",
        provider_name="openai-compatible",
        model_identifier="sample",
        api_endpoint="https://example.com/v1",
        parameters_json="{}",
        metadata_json='{"gateway":{"enabled":true}}',
        credential_type=None,
        uses_ambient_credentials=False,
        has_api_key=False,
        is_principal_bound_oauth=False,
        supports_server_side_generation=False,
        is_default=True,
        created_at=None,
    )
    budget = Mock(spec=BudgetCheckResult, pricing_override_id="override")
    assert gateway._start_agent_chat(model, budget) is None
    gateway._agent_reservation = UUID(int=3)
    assert (
        gateway._start_agent_chat(
            model, Mock(spec=BudgetCheckResult, pricing_override_id=None)
        )
        is None
    )
    for other in (
        replace(model, is_default=False),
        replace(model, account_id=UUID(int=1)),
    ):
        assert gateway._start_agent_chat(other, budget) is None
    proof = gateway._start_agent_chat(model, budget)
    assert proof is not None and proof.override_id == "override"
    # A hosted tariff has its own rates, so it needs no override.
    tariff = replace(
        model, metadata_json='{"gateway":{"enabled":true},"hosted_metering":{}}'
    )
    assert gateway._start_agent_chat(tariff, None) is not None
