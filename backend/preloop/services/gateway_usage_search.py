"""Helpers for building the gateway interaction search corpus.

A gateway call resends the whole conversation, so the text indexed for it is
only what the call added: the new messages and tool results of the request,
and the response. Fields are picked from an allow-list, so provider metadata,
ids, usage and tool definitions never reach the corpus.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models.crud import crud_gateway_usage_search_document
from preloop.models.models.api_usage import ApiUsage
from preloop.models.models.gateway_usage_search_document import (
    GatewayUsageSearchDocument,
)
from preloop.utils.request_fingerprint import public_request_fingerprint

# Runs of non-whitespace, scanned lazily so a large value is never split
# into every word it contains.
_WHITESPACE_RUN = re.compile(r"\S+")


class _LineBuffer:
    """Document lines with a hard ceiling on count and total characters.

    The flattening pass used to run to the end of the payload and throw the
    excess away afterwards, so a multi-megabyte response paid for text work
    and allocations it could never use. This stops at the first line past
    the ceiling instead.
    """

    def __init__(self, *, max_lines: int, max_chars: int) -> None:
        self._lines: list[str] = []
        self._chars = 0
        self._max_lines = max_lines
        self._max_chars = max_chars

    def __len__(self) -> int:
        return len(self._lines)

    @property
    def full(self) -> bool:
        """Whether the document has reached either ceiling."""
        return len(self._lines) >= self._max_lines or self._chars >= self._max_chars

    def append(self, line: str) -> None:
        """Add one line, unless the document is already full."""
        if self.full:
            return
        self._lines.append(line)
        self._chars += len(line) + 1

    def render(self) -> str:
        """Join the lines."""
        return "\n".join(self._lines)


def _is_model_item(item: Any) -> bool:
    """Return whether a conversation item was produced by the model.

    Covers assistant and Gemini ``model`` turns, and the Responses items that
    carry no role: ``reasoning`` and every ``*_call``.
    """
    if not isinstance(item, dict):
        return False
    if str(item.get("role") or "").lower() in ("assistant", "model"):
        return True
    item_type = str(item.get("type") or "")
    return item_type == "reasoning" or item_type.endswith("_call")


def _is_reasoning(item: Any) -> bool:
    """Return whether a response item or block is the model's reasoning."""
    return isinstance(item, dict) and item.get("type") in ("reasoning", "thinking")


def _has_message_text(output: Any) -> bool:
    """Return whether a Responses ``output`` list carries the reply itself."""
    for item in output if isinstance(output, list) else []:
        if not isinstance(item, dict) or _is_reasoning(item):
            continue
        content = item.get("content")
        if isinstance(content, str) and content:
            return True
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("text") for part in content
        ):
            return True
    return False


def added_items(items: list[Any]) -> list[Any]:
    """Return the conversation items one call added, oldest first.

    That is the run after the previous model turn. A trailing model turn is a
    response prefill, so the run before it is the one the call added.

    Args:
        items: The request's full conversation, oldest first.
    """
    end = len(items)
    while end and _is_model_item(items[end - 1]):
        end -= 1
    start = end
    while start and not _is_model_item(items[start - 1]):
        start -= 1
    return items[start:end]


def _share_budget(sizes: list[int], budget: int) -> list[int]:
    """Split a character budget so no section starves another.

    Every section may use an equal share; what a short one leaves unused goes
    to the longer ones.
    """
    shares = [0] * len(sizes)
    order = sorted(range(len(sizes)), key=lambda index: sizes[index])
    for position, index in enumerate(order):
        shares[index] = min(sizes[index], budget // (len(order) - position))
        budget -= shares[index]
    return shares


@dataclass(frozen=True)
class GatewayUsageIndexDocument:
    """A prepared corpus row: an id plus bounded text and metadata.

    Deliberately holds no payloads. Once one of these exists the request and
    response bodies it was derived from can be released, which is what lets
    the write happen off the response path.
    """

    api_usage_id: str
    searchable_text: str
    meta_data: dict[str, Any]


class GatewayUsageSearchService:
    """Build and persist normalized search documents for gateway interactions."""

    MAX_VALUE_CHARS = 2000
    MAX_LINE_COUNT = 256
    #: Characters indexed for one call, over everything it added.
    MAX_TEXT_CHARS = 4000
    REDACTED_VALUE = "[redacted]"

    def __init__(self, db: Optional[Session] = None) -> None:
        self.db = db

    def build_searchable_text(
        self,
        *,
        usage: ApiUsage,
        request_payload: Optional[dict[str, Any]],
        response_payload: Optional[dict[str, Any]],
    ) -> str:
        """Build the plain text indexed for one gateway interaction.

        Only what the call added is indexed: new user and developer messages,
        the response with its tool calls, and new tool results. Older turns
        were added, and indexed, by an earlier call. Messages and results are
        walked newest first. The three groups share the text ceiling, so a
        large tool result cannot push out the prompt or the reply.

        Args:
            usage: The metered gateway call.
            request_payload: The captured request, or ``None``.
            response_payload: The captured response, or ``None``.

        Returns:
            At most ``MAX_TEXT_CHARS`` characters. A call without indexable
            content yields a short descriptor instead, because the lists that
            read this corpus need a row for every call.
        """
        meta_data = usage.meta_data or {}
        messages, reply, results = self._buffer(), self._buffer(), self._buffer()
        self._append_scalar(messages, "error_detail", meta_data.get("error_detail"))
        if request_payload is not None:
            self._append_request(
                messages,
                results,
                request_payload,
                batch=meta_data.get("endpoint_kind") == "embeddings",
            )
        if response_payload is not None:
            self._append_response(reply, response_payload)

        sections = [
            text
            for text in (part.render() for part in (messages, reply, results))
            if text
        ]
        if not sections:
            return self._descriptor(usage)
        budget = self.MAX_TEXT_CHARS - (len(sections) - 1)
        shares = _share_budget([len(text) for text in sections], budget)
        return "\n".join(
            text[:share] for text, share in zip(sections, shares, strict=True)
        )

    @classmethod
    def _buffer(cls) -> _LineBuffer:
        return _LineBuffer(max_lines=cls.MAX_LINE_COUNT, max_chars=cls.MAX_TEXT_CHARS)

    @classmethod
    def _descriptor(cls, usage: ApiUsage) -> str:
        """Describe a call that has no indexable content."""
        meta_data = usage.meta_data or {}
        lines = cls._buffer()
        for key, value in (
            ("kind", "gateway_interaction"),
            ("endpoint", usage.endpoint),
            ("method", usage.method),
            ("status_code", usage.status_code),
            ("outcome", cls._derive_outcome(usage.status_code)),
            ("provider_name", usage.provider_name),
            ("model_alias", usage.model_alias),
            ("requested_model", meta_data.get("requested_model")),
            ("endpoint_kind", meta_data.get("endpoint_kind")),
            ("runtime_principal_name", usage.runtime_principal_name),
        ):
            cls._append_scalar(lines, key, value)
        return lines.render()

    @classmethod
    def _append_request(
        cls,
        messages: _LineBuffer,
        results: _LineBuffer,
        payload: dict[str, Any],
        *,
        batch: bool,
    ) -> None:
        """Append the messages and tool results a request added.

        Args:
            messages: Receives user and developer text.
            results: Receives tool results.
            payload: The request in any supported wire shape.
            batch: The input is a list of independent texts (embeddings), not
                a conversation, so all of it is new and keeps its order.
        """
        cls._append_content(messages, results, "user", payload.get("prompt"))
        for key in ("messages", "input", "contents"):
            value = payload.get(key)
            if not isinstance(value, list) or batch:
                cls._append_content(messages, results, "user", value)
                continue
            for item in reversed(added_items(value)):
                role = "user"
                if isinstance(item, dict):
                    role = str(item.get("role") or "user").lower()
                    if role == "system":
                        continue
                    if role in ("tool", "function"):
                        cls._append_content(
                            results, results, "tool_result", item.get("content")
                        )
                        continue
                    if isinstance(item.get("content"), list):
                        # The prompt is usually the last block, after context
                        # the client put in front of it.
                        item = {**item, "content": item["content"][::-1]}
                cls._append_content(messages, results, role, item)

    @classmethod
    def _append_response(cls, lines: _LineBuffer, payload: dict[str, Any]) -> None:
        """Append the reply text and the tool calls of a response."""
        output = payload.get("output")
        if not _has_message_text(output):
            # Normally a copy of the message in ``output``. Some bridges
            # return the reply only here, next to reasoning in ``output``.
            cls._append_content(lines, lines, "assistant", payload.get("output_text"))
        for value in (output, payload.get("content")):
            if isinstance(value, list):
                # The reply goes before long reasoning when space is short.
                value = sorted(value, key=_is_reasoning)
            cls._append_content(lines, lines, "assistant", value)
        for key in ("choices", "candidates"):
            choices = payload.get(key)
            for choice in choices if isinstance(choices, list) else []:
                if isinstance(choice, dict):
                    cls._append_content(
                        lines,
                        lines,
                        "assistant",
                        choice.get("message") or choice.get("content") or choice,
                    )

    @classmethod
    def _append_content(
        cls,
        lines: _LineBuffer,
        results: _LineBuffer,
        label: str,
        value: Any,
    ) -> None:
        """Append the readable parts of one message, item or content block.

        This is the allow-list: a field not named here is not indexed, which
        is what keeps the next unknown provider field out of the corpus.

        Args:
            lines: Receives text and tool calls.
            results: Receives tool results.
            label: Line label for text, normally the role.
            value: A string, a content block, an item, or a list of those.
        """
        if isinstance(value, str):
            if not value.startswith("data:"):
                cls._append_scalar(lines, label, value)
            return
        if isinstance(value, list):
            for item in value:
                if lines.full and results.full:
                    return
                cls._append_content(lines, results, label, item)
            return
        if not isinstance(value, dict):
            return
        if value.get("redacted") is True:
            cls._append_value(lines, label, value)
            return

        kind = str(value.get("type") or "")
        if kind.endswith("tool_result") or kind.endswith("_output"):
            cls._append_content(
                results,
                results,
                "tool_result",
                value.get("output", value.get("content")),
            )
            return
        if kind.endswith("tool_use") or kind.endswith("_call"):
            cls._append_tool_call(lines, value, fallback_name=kind)
            return
        for key in (
            "text",
            "refusal",
            "content",
            "parts",
            "summary",
            "reasoning_content",
            "thinking",
        ):
            cls._append_content(lines, results, label, value.get(key))
        tool_calls = value.get("tool_calls")
        for call in tool_calls if isinstance(tool_calls, list) else []:
            if isinstance(call, dict):
                cls._append_tool_call(lines, call, fallback_name="function")
        for key in ("function_call", "functionCall"):
            if isinstance(value.get(key), dict):
                cls._append_tool_call(lines, value[key], fallback_name="function")
        if isinstance(value.get("functionResponse"), dict):
            cls._append_value(
                results, "tool_result", value["functionResponse"].get("response")
            )

    @classmethod
    def _append_tool_call(
        cls, lines: _LineBuffer, call: dict[str, Any], *, fallback_name: str
    ) -> None:
        """Append a tool call's name and arguments, secret keys masked."""
        function = call.get("function")
        spec = function if isinstance(function, dict) else call
        cls._append_scalar(lines, "tool_call", spec.get("name") or fallback_name)
        for key in ("arguments", "input", "args", "action"):
            if spec.get(key) is not None:
                cls._append_value(lines, "tool_call", spec[key])
                return

    def build_document_metadata(
        self,
        *,
        usage: ApiUsage,
        request_payload: Optional[dict[str, Any]],
        response_payload: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        """Build compact metadata describing the corpus source."""
        usage_meta = usage.meta_data or {}
        return {
            "source": "gateway_interaction",
            "endpoint": usage.endpoint,
            "method": usage.method,
            "status_code": usage.status_code,
            "provider_name": usage.provider_name,
            "model_alias": usage.model_alias,
            "request_fingerprint": public_request_fingerprint(
                usage_meta.get("request_fingerprint")
            ),
            "gateway_attempt": usage_meta.get("gateway_attempt"),
            "is_retry": usage_meta.get("is_retry"),
            "retry_of_api_usage_id": usage_meta.get("retry_of_api_usage_id"),
            "error_detail": usage_meta.get("error_detail"),
            "upstream_request_id": usage.upstream_request_id,
            "request_payload_present": request_payload is not None,
            "response_payload_present": response_payload is not None,
        }

    def index_interaction(
        self,
        *,
        usage: ApiUsage,
        request_payload: Optional[dict[str, Any]],
        response_payload: Optional[dict[str, Any]],
    ) -> GatewayUsageSearchDocument:
        """Create or update the corpus row for a gateway interaction."""
        if self.db is None:
            raise ValueError("GatewayUsageSearchService requires a database session")

        searchable_text = self._storage_redacted(
            usage,
            self.build_searchable_text(
                usage=usage,
                request_payload=request_payload,
                response_payload=response_payload,
            ),
        )
        meta_data = self.build_document_metadata(
            usage=usage,
            request_payload=request_payload,
            response_payload=response_payload,
        )
        return crud_gateway_usage_search_document.upsert_for_api_usage(
            self.db,
            api_usage=usage,
            searchable_text=searchable_text,
            meta_data=meta_data,
        )

    @staticmethod
    def _storage_redacted(usage: ApiUsage, text: str) -> str:
        """Apply the account's redact rules to the searchable text (#1123)."""
        from preloop.services.sensitive_data.storage import (
            StorageScope,
            apply_storage_redaction,
        )

        return apply_storage_redaction(
            getattr(usage, "account_id", None),
            text,
            scope=StorageScope(
                managed_agent_id=getattr(usage, "managed_agent_id", None)
            ),
        )

    def build_index_document(
        self,
        *,
        usage: ApiUsage,
        request_payload: Optional[dict[str, Any]],
        response_payload: Optional[dict[str, Any]],
    ) -> Optional[GatewayUsageIndexDocument]:
        """Prepare a corpus row for one interaction, or ``None`` when policy says no.

        The payloads are read once and never copied: no value contributes more
        than ``MAX_VALUE_CHARS`` and the text ends at ``MAX_TEXT_CHARS``.
        Callers on the response path can release the payloads as soon as this
        returns.
        """
        if not settings.model_gateway_auto_index_interactions:
            return None
        if (
            usage.status_code >= 400
            and not settings.model_gateway_auto_index_failed_interactions
        ):
            return None

        indexable_request = self._payload_for_indexing(request_payload)
        indexable_response = self._payload_for_indexing(response_payload)
        return GatewayUsageIndexDocument(
            api_usage_id=str(usage.id),
            searchable_text=self._storage_redacted(
                usage,
                self.build_searchable_text(
                    usage=usage,
                    request_payload=indexable_request,
                    response_payload=indexable_response,
                ),
            ),
            meta_data=self.build_document_metadata(
                usage=usage,
                request_payload=indexable_request,
                response_payload=indexable_response,
            ),
        )

    def persist_index_document(
        self, document: GatewayUsageIndexDocument
    ) -> GatewayUsageSearchDocument:
        """Write one prepared corpus row."""
        if self.db is None:
            raise ValueError("GatewayUsageSearchService requires a database session")
        return crud_gateway_usage_search_document.upsert_for_api_usage_id(
            self.db,
            api_usage_id=document.api_usage_id,
            searchable_text=document.searchable_text,
            meta_data=document.meta_data,
        )

    def auto_index_interaction(
        self,
        *,
        usage: ApiUsage,
        request_payload: Optional[dict[str, Any]],
        response_payload: Optional[dict[str, Any]],
    ) -> Optional[GatewayUsageSearchDocument]:
        """Index one gateway interaction inline when the policy allows it.

        Kept for callers that are already off the response path (imports,
        backfills, tests). The gateway itself queues instead, see
        ``preloop.services.gateway_usage_index_queue``.
        """
        document = self.build_index_document(
            usage=usage,
            request_payload=request_payload,
            response_payload=response_payload,
        )
        if document is None:
            return None
        return self.persist_index_document(document)

    @classmethod
    def payload_for_indexing(
        cls, payload: Optional[dict[str, Any]]
    ) -> Optional[dict[str, Any]]:
        """Public entry point to the indexing policy for one payload.

        The session search corpus indexes the same gateway payloads and must
        apply the same capture policy and the same redaction, so it calls this
        rather than growing a second sanitiser.
        """
        return cls._payload_for_indexing(payload)

    @classmethod
    def _payload_for_indexing(
        cls, payload: Optional[dict[str, Any]]
    ) -> Optional[dict[str, Any]]:
        """Decide whether a payload may be indexed, without copying it.

        An earlier version deep-copied both payloads into sanitized dicts
        before flattening them, which doubled the memory a large interaction
        cost at exactly the moment the process was holding the most. Secret
        keys are redacted during flattening instead, so the copy bought
        nothing.
        """
        if not isinstance(payload, dict) or not payload:
            return None
        if not settings.model_gateway_capture_content:
            return None
        return payload

    @classmethod
    def _append_value(
        cls,
        lines: _LineBuffer,
        prefix: str,
        value: Any,
    ) -> None:
        if lines.full or value is None:
            return

        if isinstance(value, dict):
            if value.get("redacted") is True:
                # A redacted stand-in carries no content worth indexing; the
                # length, when the redactor recorded one, is the only useful
                # part of it.
                if "length" in value:
                    lines.append(f"{prefix}: [redacted length={value['length']}]")
                return

            for key in sorted(value):
                next_prefix = f"{prefix}.{key}"
                if cls._is_secret_key(key):
                    lines.append(f"{next_prefix}: {cls.REDACTED_VALUE}")
                    if lines.full:
                        return
                    continue
                cls._append_value(lines, next_prefix, value[key])
                if lines.full:
                    return
            return

        if isinstance(value, list):
            for index, item in enumerate(value):
                cls._append_value(lines, f"{prefix}.{index}", item)
                if lines.full:
                    return
            return

        cls._append_scalar(lines, prefix, value)

    @classmethod
    def _append_scalar(cls, lines: _LineBuffer, key: str, value: Any) -> None:
        if lines.full or value is None:
            return

        normalized = cls._normalize_scalar(value)
        if not normalized:
            return
        lines.append(f"{key}: {normalized}")

    @classmethod
    def _normalize_scalar(cls, value: Any) -> str:
        """Collapse whitespace in at most ``MAX_VALUE_CHARS`` of a value.

        Reads lazily rather than splitting the whole value: a megabyte of
        response text used to become a list of every word in it before the
        first ``MAX_VALUE_CHARS`` were kept, which was the single largest
        allocation on the gateway response path.
        """
        text = value if isinstance(value, str) else str(value)
        pieces: list[str] = []
        used = 0
        truncated = False
        for match in _WHITESPACE_RUN.finditer(text):
            token = match.group(0)
            separator = 1 if pieces else 0
            remaining = cls.MAX_VALUE_CHARS - used - separator
            if remaining <= 0:
                truncated = True
                break
            if len(token) > remaining:
                pieces.append(token[:remaining])
                truncated = True
                break
            pieces.append(token)
            used += separator + len(token)
        if not pieces:
            return ""
        normalized = " ".join(pieces)
        if truncated:
            return normalized + "... [truncated]"
        return normalized

    @staticmethod
    def _derive_outcome(status_code: int) -> str:
        if status_code >= 400:
            return "error"
        return "success"

    @staticmethod
    def _is_secret_key(key: str) -> bool:
        lowered = key.lower()
        return any(token in lowered for token in ("api_key", "authorization", "token"))
