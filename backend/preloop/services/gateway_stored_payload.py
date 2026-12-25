"""Remove response fields that nothing reads before a gateway call is stored.

Two provider fields grow with the session and have no reader:

* ``usage.attribution`` holds one entry per conversation item, so on a long
  session it outweighs the rest of the call.
* Encrypted reasoning is opaque to everyone but the provider. The client has
  already received it and sends it back itself; the stored copy cannot be
  displayed, searched or replayed. The same goes for the signatures that
  providers attach to reasoning.

The functions copy only the containers they change. The caller's payload,
which may still be on its way to the client, is never modified.
"""

from __future__ import annotations

from typing import Any, Optional

#: Provider ``usage`` keys that are never stored.
UNREAD_USAGE_KEYS = frozenset({"attribution"})
#: Provider ``usage`` keys kept on the usage row: what the cost report, the
#: cache figures and a later repricing read. Counters outside this list stay
#: with the response, in the stored call.
READ_USAGE_KEYS = frozenset(
    {
        # Token counts, in the names of the supported wire shapes.
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "prompt_tokens_details",
        "completion_tokens_details",
        "input_tokens_details",
        "output_tokens_details",
        # Cache counts.
        "cache_creation",
        "cache_creation_input_tokens",
        "cache_creation_tokens",
        "cache_miss_input_tokens",
        "cache_read_input_tokens",
        "cache_read_tokens",
        "prompt_cache_hit_tokens",
        "prompt_cache_miss_tokens",
        # The provider's own price, and what changes the price.
        "cost",
        "cost_details",
        "is_byok",
        # Set by the gateway: which cache tariff applies.
        "_preloop_cache_mode",
        "inference_geo",
        "server_tool_use",
        "service_tier",
        "speed",
        # Units of models that are not priced by token.
        "audio_seconds",
        "character_count",
        "characters",
        "duration_seconds",
        "image_count",
        "input_images",
        "n_images",
        "num_images",
        "output_images",
        "seconds",
        "tts_characters",
        "voice_count",
        "voices",
    }
)
#: Block fields only the provider can read.
_OPAQUE_KEYS = ("encrypted_content", "signature", "thoughtSignature")
#: Reasoning blocks whose ``data`` is ciphertext.
_ENCRYPTED_DATA_TYPES = frozenset({"redacted_thinking", "reasoning.encrypted"})


def stored_usage(usage: dict[str, Any]) -> dict[str, Any]:
    """Return a provider usage object without the keys nothing reads."""
    if UNREAD_USAGE_KEYS.isdisjoint(usage):
        return usage
    return {key: value for key, value in usage.items() if key not in UNREAD_USAGE_KEYS}


def usage_facts(usage: dict[str, Any]) -> dict[str, Any]:
    """Return the part of a provider usage object kept on the usage row."""
    return {key: value for key, value in usage.items() if key in READ_USAGE_KEYS}


def _without_ciphertext(item: Any) -> Any:
    """Replace one block's opaque fields with their lengths."""
    if not isinstance(item, dict):
        return item
    keys = _OPAQUE_KEYS
    if item.get("type") in _ENCRYPTED_DATA_TYPES:
        keys += ("data",)
    lengths = {
        f"{key}_length": len(item[key])
        for key in keys
        if isinstance(item.get(key), str)
    }
    if not lengths:
        return item
    return {name: field for name, field in item.items() if name not in keys} | lengths


def _without_ciphertext_in(items: Any) -> Any:
    if not isinstance(items, list):
        return items
    return [_without_ciphertext(item) for item in items]


def stored_response(payload: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Return the response as it may be stored.

    Only the places a provider puts reasoning are visited. Tool arguments are
    customer content and stay as they are, whatever their keys are called.

    Args:
        payload: The response in any supported wire shape. Not modified.

    Returns:
        The payload without unread usage keys, and with every encrypted
        reasoning blob and signature replaced by its length.
    """
    if not isinstance(payload, dict):
        return payload
    result = dict(payload)
    if isinstance(result.get("usage"), dict):
        result["usage"] = stored_usage(result["usage"])
    for key in ("output", "content"):
        if key in result:
            result[key] = _without_ciphertext_in(result[key])
    if isinstance(result.get("choices"), list):
        result["choices"] = [_stored_choice(choice) for choice in result["choices"]]
    if isinstance(result.get("candidates"), list):
        result["candidates"] = [
            _stored_candidate(candidate) for candidate in result["candidates"]
        ]
    return result


def _stored_choice(choice: Any) -> Any:
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(message, dict) or "reasoning_details" not in message:
        return choice
    details = _without_ciphertext_in(message["reasoning_details"])
    return {**choice, "message": {**message, "reasoning_details": details}}


def _stored_candidate(candidate: Any) -> Any:
    content = candidate.get("content") if isinstance(candidate, dict) else None
    if not isinstance(content, dict) or "parts" not in content:
        return candidate
    parts = _without_ciphertext_in(content["parts"])
    return {**candidate, "content": {**content, "parts": parts}}
