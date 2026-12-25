"""One-pass evidence for direct Chat Completions personal usage accounting."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from typing import Any, NamedTuple, Never
from uuid import UUID
from weakref import ReferenceType, ref

import httpx
import openai
from litellm import CustomStreamWrapper

from preloop.services.gateway_execution import GatewayModelSnapshot
from preloop.services.usage_token_details import extract_token_details

_MAX_FRAME_BYTES = 64 * 1024
_WRITE_NAMES = {"cache_write_tokens", "cache_creation_tokens"}


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate keys even if their values agree."""
    value = dict(items)
    if len(value) != len(items):
        raise ValueError
    return value


def _invalid_constant(value: str) -> Never:
    """Reject the non-JSON NaN and infinity extensions of json.loads."""
    raise ValueError


def _identifier(value: Any) -> bytes:
    """Compare visible generation IDs without retaining provider strings."""
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,255}", value):
        raise ValueError
    return sha256(value.encode("ascii")).digest()


class _Counts(NamedTuple):
    prompt: int
    completion: int
    total: int
    cached: int | None
    written: int | None


def _counts(usage: dict[str, Any], *, wire: bool) -> _Counts:
    """Validate original JSON integers separately from the adapter's mirrors."""
    fields = {k for k, v in usage.items() if wire or v is not None}
    if fields - {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "prompt_tokens_details",
        "completion_tokens_details",
        "cost",
    }:
        raise ValueError
    prompt, completion, total = (
        usage["prompt_tokens"],
        usage["completion_tokens"],
        usage["total_tokens"],
    )
    if (
        any(type(n) is not int or n < 0 for n in (prompt, completion, total))
        or not prompt
        or prompt + completion != total
    ):
        raise ValueError
    details = usage.get("prompt_tokens_details")
    if details is None:
        details = {}
    for key, value in details.items():
        if not wire and value is None:
            continue
        if key not in _WRITE_NAMES | {"cached_tokens", "audio_tokens"} or (
            type(value) is not int or not 0 <= value <= prompt
        ):
            raise ValueError
    cached = details.get("cached_tokens")
    written = details.get("cache_creation_tokens")
    if wire:
        # Either name is valid on its own. Never pick between two originals.
        if _WRITE_NAMES <= details.keys():
            raise ValueError
        written = details.get("cache_write_tokens", written)
    else:
        # LiteLLM sets both names. The pricing helper reads the creation field.
        if details.get("cache_write_tokens") != written:
            raise ValueError
        extracted = extract_token_details(usage)
        if (extracted["cache_read_tokens"], extracted["cache_creation_tokens"]) != (
            cached,
            written,
        ):
            raise ValueError
    if (cached or 0) + (written or 0) > prompt:
        raise ValueError
    output = usage.get("completion_tokens_details")
    if output is not None:
        for key, n in output.items():
            if n is not None and (
                key
                not in {
                    "reasoning_tokens",
                    "text_tokens",
                    "audio_tokens",
                    "accepted_prediction_tokens",
                    "rejected_prediction_tokens",
                }
                or type(n) is not int
                or not 0 <= n <= completion
            ):
                raise ValueError
    return _Counts(prompt, completion, total, cached, written)


class DirectChatUsage:
    """Bind one unread adapter response to the original request and hold.

    The SDK can coerce booleans to integers. The gateway must see both an
    unambiguous original measurement and its consumption before cost recovery
    clears the retained chunks. Only counters and identity metadata survive.
    """

    def __init__(
        self,
        model: GatewayModelSnapshot,
        hold: UUID,
        account: UUID,
        request: str,
        override_id: str,
    ) -> None:
        self.model = model
        self.hold = hold
        self.account = account
        self.request = request
        self.override_id = override_id
        self._stage = "new"
        self._wrapper: ReferenceType[CustomStreamWrapper] | None = None
        self._generation: tuple[bytes, int] | None = None
        self._reason: str | None = None
        self._counts: _Counts | None = None
        self._live: ReferenceType[_ObservedBytes] | None = None

    def invalidate(self) -> None:
        """Drop unfinished bytes even if a cancelled consumer keeps the SDK alive."""
        self._stage = "invalid"
        if self._live is not None and (stream := self._live()) is not None:
            stream._pending.clear()
        self._live = None

    @contextmanager
    def observing(self) -> Iterator[None]:
        """Only guard optional inspection, never transport or accounting."""
        try:
            yield
        except Exception:
            self.invalidate()

    def dispatch(self, kwargs: dict[str, Any]) -> None:
        """Credential preparation can read a newer route than the snapshot."""
        if (
            self._stage == "new"
            and kwargs.get("model") == f"openai/{self.model.model_identifier}"
            and kwargs.get("api_base") == self.model.api_endpoint
            and kwargs.get("stream") is True
        ):
            self._stage = "prepared"
        else:
            self.invalidate()

    def observe_call(self, details: dict[str, Any]) -> None:
        """Bind the existing pre/post notifications to a single dispatch."""
        event = details.get("log_event_type")
        if event == "pre_api_call" and self._stage == "prepared":
            body = details["additional_args"]["complete_input_dict"]
            if (
                body["model"] == self.model.model_identifier
                and body["stream"] is True
                and body["stream_options"]["include_usage"] is True
            ):
                self._stage = "called"
                return
        elif event == "post_api_call" and self._stage == "called":
            raw = details["original_response"]
            if type(raw) is CustomStreamWrapper:
                self._wrapper = ref(raw)
                self._stage = "returned"
                return
        if event in ("pre_api_call", "post_api_call"):
            self.invalidate()

    def attach(self, raw: Any) -> None:
        """Decorate only the unread identity-encoded response before prefetch."""
        stage = self._stage
        self.invalidate()
        if (
            stage != "returned"
            or self._wrapper is None
            or self._wrapper() is not raw
            or raw.custom_llm_provider != "openai"
            or raw.model != self.model.model_identifier
            or raw.is_mock
            or raw.chunks
            or not raw.send_stream_usage
            or raw.sent_stream_usage
            or type(raw.completion_stream) is not openai.Stream
        ):
            return
        response = raw.completion_stream.response
        if (
            type(response) is not httpx.Response
            or response.is_closed
            or response.is_stream_consumed
            or response.status_code != 200
            or response.history
            or response.headers.get("content-type", "").split(";")[0].strip().lower()
            != "text/event-stream"
            or response.headers.get("content-encoding", "identity").lower()
            != "identity"
            or not isinstance(response.stream, httpx.SyncByteStream)
        ):
            return
        self._stage = "choices"
        response.stream = _ObservedBytes(response.stream, self)

    def _frame(self, data: bytes) -> None:
        if data == b"[DONE]" and self._stage == "usage":
            self._stage = "done"
            return
        event = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_invalid_constant,
        )
        generation = _identifier(event["id"]), event["created"]
        if (
            event.keys()
            - {
                "id",
                "object",
                "model",
                "created",
                "choices",
                "usage",
                "system_fingerprint",
                "service_tier",
                "obfuscation",
            }
            or event["object"] != "chat.completion.chunk"
            or event["model"] != self.model.model_identifier
            or type(event["created"]) is not int
            or event["created"] < 0
            or self._generation not in (None, generation)
        ):
            raise ValueError
        self._generation = generation
        choices = event["choices"]
        if self._stage == "stopped" and choices == []:
            self._counts = _counts(event["usage"], wire=True)
            self._stage = "usage"
            return
        if (
            self._stage != "choices"
            or event.get("usage") is not None
            or not isinstance(choices, list)
            or len(choices) != 1
        ):
            raise ValueError
        choice = choices[0]
        if (
            type(choice["index"]) is not int
            or choice["index"] != 0
            or {"error", "status", "usage"} & choice["delta"].keys()
            or choice.keys() - {"index", "delta", "finish_reason", "logprobs"}
        ):
            raise ValueError
        reason = choice.get("finish_reason")
        if reason is not None:
            if reason not in ("stop", "tool_calls"):
                raise ValueError
            self._reason = reason
            self._stage = "stopped"

    def finish(self, raw: Any, response_id: str | None, reason: str | None) -> None:
        """Check the actual usage chunk after normal gateway exhaustion."""
        stage = self._stage
        self.invalidate()
        if (
            stage != "closed"
            or self._wrapper is None
            or self._wrapper() is not raw
            or self._generation is None
            or self._generation[0] != _identifier(response_id)
            or self._reason != reason
            or raw.received_finish_reason != reason
            or not raw.sent_stream_usage
        ):
            return
        # No default, merged, or second retained usage can substitute.
        (chunk,) = (c for c in raw.chunks if getattr(c, "usage", None) is not None)
        if (
            chunk.id == response_id
            and chunk.choices == []
            and _counts(chunk.usage.model_dump(), wire=False) == self._counts
        ):
            self._stage = "confirmed"

    def matches(
        self, upstream: dict[str, Any], pricing: dict[str, Any], total: int
    ) -> bool:
        """Require agreement through final recording, including priced zeros."""
        counts = self._counts
        if self._stage != "confirmed" or counts is None:
            return False
        split = (pricing.get("input_price_per_1k"), pricing.get("output_price_per_1k"))
        return (
            (
                None not in split
                or (split == (None, None) and pricing.get("price_per_1k") is not None)
            )
            and type(total) is int
            and counts.total == total
            and (
                counts.cached is not None
                or pricing.get("cache_read_input_price_per_1k") is None
            )
            and (
                counts.written is not None
                or pricing.get("cache_creation_input_price_per_1k") is None
            )
            and self._generation is not None
            and self._generation[0] == _identifier(upstream["id"])
            and upstream["choices"][0]["finish_reason"] == self._reason
            and _counts(upstream["usage"], wire=False) == counts
        )


class _ObservedBytes(httpx.SyncByteStream):
    """Keep source iteration and close outside all observation error handling."""

    def __init__(self, source: httpx.SyncByteStream, proof: DirectChatUsage) -> None:
        self.source = source
        self.proof = proof
        self._pending = bytearray()
        proof._live = ref(self)

    def _feed(self, block: bytes) -> None:
        """Bound a single data line and its blank terminator across HTTP reads."""
        if type(block) is not bytes:
            raise ValueError
        start = 0
        while start < len(block):
            limit = start + _MAX_FRAME_BYTES - len(self._pending)
            end = block.find(b"\n", start, limit) + 1 or len(block)
            if self.proof._stage == "done" or end > limit:
                raise ValueError
            self._pending.extend(block[start:end])
            start = end
            if self._pending.endswith((b"\n\n", b"\n\r\n")):
                frame = re.fullmatch(rb"data: ?([^\r\n]*)\r?\n\r?\n", self._pending)
                if frame is None:
                    raise ValueError
                self.proof._frame(frame[1])
                self._pending.clear()

    def _inspect(self, block: bytes) -> bytes:
        if self.proof._stage != "invalid":
            try:
                self._feed(block)
            except Exception:
                self.proof.invalidate()
        return block

    def __iter__(self) -> Iterator[bytes]:
        try:
            yield from map(self._inspect, self.source)
        except Exception:
            self.proof.invalidate()
            raise
        finally:
            if self._pending:
                self.proof.invalidate()

    def close(self) -> None:
        # The SDK closes on [DONE]. This says nothing about unread HTTP bytes.
        try:
            self.source.close()
        except BaseException:
            self.proof.invalidate()
            raise
        if self.proof._stage == "done" and not self._pending:
            self.proof._stage = "closed"
        else:
            self.proof.invalidate()
