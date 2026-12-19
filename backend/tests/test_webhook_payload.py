"""Tests for parsing the body of a webhook-triggered flow delivery."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from preloop.api import webhook_payload
from preloop.api.webhook_payload import parse_webhook_payload


@pytest.mark.parametrize("body", [b"", b"   ", b"\r\n\t"])
def test_an_empty_body_is_an_empty_payload(body):
    assert parse_webhook_payload(body) == {}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'{"data": "x"}', {"data": "x"}),
        (b"[1, 2]", [1, 2]),
        ('{"name": "café"}'.encode(), {"name": "café"}),
    ],
)
def test_a_json_body_is_parsed(body, expected):
    assert parse_webhook_payload(body) == expected


@pytest.mark.parametrize(
    "body", [b"not json", b'{"data": ', b"\xff\xfe", b"{'single': 'quotes'}"]
)
def test_a_malformed_body_is_a_400_not_an_empty_run(body):
    with pytest.raises(HTTPException) as exc:
        parse_webhook_payload(body)
    assert exc.value.status_code == 400


def test_valid_nested_json_is_preserved() -> None:
    """A webhook may carry nested data within the decoder's capacity."""
    depth = 32
    value = parse_webhook_payload(b"[" * depth + b"42" + b"]" * depth)
    for _ in range(depth):
        assert isinstance(value, list) and len(value) == 1
        value = value[0]
    assert value == 42


def test_decoder_recursion_error_is_a_400(monkeypatch: pytest.MonkeyPatch) -> None:
    """Map decoder recursion errors to 400 independently of interpreter limits."""
    loads = Mock(side_effect=RecursionError)
    monkeypatch.setattr(webhook_payload, "json", SimpleNamespace(loads=loads))

    with pytest.raises(HTTPException) as exc:
        parse_webhook_payload(b"{}")

    loads.assert_called_once_with(b"{}")
    assert exc.value.status_code == 400
    assert exc.value.detail == "Webhook body is not valid JSON"
