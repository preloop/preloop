"""Tests for parsing the body of a webhook-triggered flow delivery."""

import json
import sys
from types import SimpleNamespace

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


def test_deeply_nested_json_is_a_400(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise a real decoder overflow without changing process stack limits.

    The CPython C scanner can parse past sys.getrecursionlimit() on newer
    interpreters. Select the standard library's Python scanner for this
    decoder only so the nesting reliably exhausts the Python recursion budget.
    """
    decoder = json.JSONDecoder()
    decoder.scan_once = json.scanner.py_make_scanner(decoder)

    def decode(body: bytes) -> object:
        return decoder.decode(body.decode("utf-8"))

    monkeypatch.setattr(webhook_payload, "json", SimpleNamespace(loads=decode))
    depth = sys.getrecursionlimit() + 1
    body = b"[" * depth + b"]" * depth
    with pytest.raises(HTTPException) as exc:
        parse_webhook_payload(body)
    assert exc.value.status_code == 400
    assert exc.value.detail == "Webhook body is not valid JSON"
