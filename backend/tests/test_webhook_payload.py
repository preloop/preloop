"""Tests for parsing the body of a webhook-triggered flow delivery."""

import pytest
from fastapi import HTTPException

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


def test_deeply_nested_json_is_a_400():
    """json.loads raises RecursionError, not ValueError, past the stack limit."""
    body = b"[" * 2000 + b"]" * 2000
    with pytest.raises(HTTPException) as exc:
        parse_webhook_payload(body)
    assert exc.value.status_code == 400
    assert exc.value.detail == "Webhook body is not valid JSON"
