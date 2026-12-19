"""Serialized argument boundaries for effective-access previews."""

import json
from uuid import uuid4

import pytest
from preloop.api.endpoints.effective_access import MAX_ARGUMENT_BYTES, PreviewRequest
from pydantic import ValidationError


@pytest.mark.parametrize("character", ["a", "é", "界", "🟠", '"', "\n"])
def test_preview_limits_serialized_utf8_bytes(character: str) -> None:
    """Accept exactly 64 KiB and reject one byte more, including JSON escapes."""
    overhead = len(b'{"value":""}')
    width = len(json.dumps(character, ensure_ascii=False).encode("utf-8")) - 2
    count, rest = divmod(MAX_ARGUMENT_BYTES - overhead, width)
    value = character * count + "x" * rest
    body = {
        "subject": {"kind": "member", "id": str(uuid4())},
        "tool_id": "example/read",
        "arguments": {"value": value},
    }
    assert PreviewRequest.model_validate(body).arguments == {"value": value}
    with pytest.raises(ValidationError, match="Arguments are too large"):
        PreviewRequest.model_validate({**body, "arguments": {"value": value + "x"}})
