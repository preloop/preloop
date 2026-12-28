"""What a provider itself counted for one streamed answer.

LiteLLM fills a missing usage report with its own estimate before the gateway
sees it. A charge must not rest on that estimate, so this reads the chunks of
one dispatched attempt before LiteLLM rebuilds them. It never changes, delays
or drops a chunk, and it keeps counters only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from typing import Any

import litellm

from preloop.services.model_pricing import _estimate_cost_from_pricing
from preloop.services.usage_token_details import (
    coerce_token_count,
    extract_token_details,
)

logger = logging.getLogger(__name__)


def _get(item: Any, name: str) -> Any:
    """Read a field of a provider chunk, whichever type its adapter uses."""
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


class ReportedUsage:
    """The provider's own final count for one stream, or nothing."""

    def __init__(self) -> None:
        """Start without a report."""
        self._finished = False
        self._final = False
        self._prompt = self._completion = self._total = 0
        self._cached: int | None = None
        self._written: int | None = None

    def attach(self, stream: Any) -> None:
        """Watch the provider's chunks of a LiteLLM stream nobody has read yet.

        A stream of any other kind is left alone and never counts as reported.
        """
        source = getattr(stream, "completion_stream", None)
        make: Callable[..., Any] | None = getattr(stream, "make_call", None)
        if not isinstance(stream, litellm.CustomStreamWrapper):
            return
        if source is None and callable(make):
            # Some adapters send the request with the first read.
            stream.make_call = lambda *args, **kwargs: _Observed(
                make(*args, **kwargs), self
            )
        elif hasattr(source, "__next__"):
            stream.completion_stream = _Observed(source, self)

    def observe(self, chunk: Any) -> None:
        """Take the counters of one chunk.

        A provider reports once at the end, or repeats running totals. Each
        counter only grows, so the largest value is the final one. The report
        counts once the answer has ended: an earlier one misses what follows.
        """
        choices = _get(chunk, "choices") or []
        self._finished = self._finished or bool(
            _get(chunk, "finish_reason")
            or any(_get(choice, "finish_reason") for choice in choices)
        )
        usage = _get(chunk, "usage")
        if usage is None:
            return
        prompt, completion, total = (
            coerce_token_count(_get(usage, name))
            for name in ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        if completion is None or (
            # An adapter that converts the report writes 0 for a missing count.
            completion == 0 and isinstance(usage, (litellm.Usage, dict))
        ):
            return
        details = usage if isinstance(usage, dict) else usage.model_dump()
        split = extract_token_details(details)
        if (prompt or 0) >= self._prompt:
            self._cached = split["cache_read_tokens"]
            self._written = split["cache_creation_tokens"]
            if self._written is None:
                parts = details.get("prompt_tokens_details")
                self._written = coerce_token_count(
                    parts.get("cache_write_tokens") if isinstance(parts, dict) else None
                )
        self._prompt = max(self._prompt, prompt or 0)
        self._completion = max(self._completion, completion)
        self._total = max(self._total, total or 0)
        self._final = self._final or self._finished

    def cost(self, pricing: dict[str, Any]) -> float | None:
        """Price the final report, or return None when there is none.

        Args:
            pricing: The rates that bounded the request.

        Returns:
            The cost. Tokens the report does not explain are priced at the
            rate that cannot be low: a total above its parts counts as
            output, and cache writes that are not reported cost what a write
            costs.
        """
        if not self._final or not self._prompt:
            return None
        completion = max(self._completion, self._total - self._prompt)
        cached = min(self._cached or 0, self._prompt)
        written = self._written
        if written is None:
            write_rate = pricing.get("cache_creation_input_price_per_1k") or 0
            dearer = write_rate > (pricing.get("input_price_per_1k") or 0)
            written = self._prompt if dearer else 0
        return _estimate_cost_from_pricing(
            pricing,
            prompt_tokens=self._prompt,
            completion_tokens=completion,
            total_tokens=self._prompt + completion,
            usage_details={
                "prompt_tokens_details": {
                    "cached_tokens": cached,
                    "cache_creation_tokens": min(written, self._prompt - cached),
                }
            },
        )


class _Observed:
    """The provider's iterator, unchanged, with each chunk also counted."""

    def __init__(self, source: Any, usage: ReportedUsage) -> None:
        self.source = source
        self._usage = usage

    def __iter__(self) -> Iterator[Any]:
        return self

    def __next__(self) -> Any:
        chunk = next(self.source)
        try:
            self._usage.observe(chunk)
        except Exception:
            # Without a readable count the request costs its bound.
            logger.debug("Provider usage could not be read", exc_info=True)
        return chunk

    def __getattr__(self, name: str) -> Any:
        """Leave everything but reading to the provider's stream."""
        return getattr(self.source, name)
