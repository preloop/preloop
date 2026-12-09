"""Unit tests for Claude seat token resolution (no network)."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest

from preloop.services import claude_profile
from preloop.services import gateway_claude_seat_auth as seat
from preloop.services.claude_org_settings import (
    build_org_hooks_block,
    build_org_managed_settings,
)
from preloop.services.model_gateway_errors import ModelGatewayAPIError

PROFILE = {
    "account": {"uuid": "acct-1", "email": "Jane.Doe@Example.com"},
    "organization": {"uuid": "11111111-2222-4333-8444-555555555555"},
}


def test_parse_profile_lowercases_email_and_org():
    profile = claude_profile.parse_profile(
        {**PROFILE, "organization": {"uuid": "ABCDEF00-2222-4333-8444-555555555555"}}
    )
    assert profile.email == "jane.doe@example.com"
    assert profile.organization_uuid == "abcdef00-2222-4333-8444-555555555555"


def test_parse_profile_accepts_email_address_spelling():
    profile = claude_profile.parse_profile(
        {**PROFILE, "account": {"uuid": "a", "email_address": "x@example.com"}}
    )
    assert profile.email == "x@example.com"


@pytest.mark.parametrize(
    "payload",
    [None, {}, {"account": {"uuid": "a"}}, {"account": {}, "organization": {}}],
)
def test_parse_profile_without_org_is_rejected(payload):
    with pytest.raises(seat.SeatTokenRejectedError):
        claude_profile.parse_profile(payload)


def test_looks_like_seat_token():
    assert seat.looks_like_seat_token("sk-ant-oat01-abc")
    assert not seat.looks_like_seat_token("sk-ant-api03-abc")
    assert not seat.looks_like_seat_token("pk_live_example")


def _response(status, body=None):
    request = httpx.Request("GET", claude_profile.PROFILE_URL)
    return httpx.Response(status, json=body or {}, request=request)


def test_fetch_profile_sends_bearer_and_oauth_beta():
    with patch.object(
        claude_profile.httpx, "get", return_value=_response(200, PROFILE)
    ) as get:
        profile = claude_profile.fetch_profile("sk-ant-oat01-t")
    assert profile.account_uuid == "acct-1"
    headers = get.call_args.kwargs["headers"]
    assert headers["authorization"] == "Bearer sk-ant-oat01-t"
    assert headers["anthropic-beta"] == claude_profile.OAUTH_BETA
    assert get.call_args.args[0] == "https://api.anthropic.com/api/oauth/profile"


@pytest.mark.parametrize("status", [401, 403])
def test_fetch_profile_maps_auth_failures_to_rejection(status):
    with patch.object(claude_profile.httpx, "get", return_value=_response(status)):
        with pytest.raises(seat.SeatTokenRejectedError):
            claude_profile.fetch_profile("sk-ant-oat01-t")


def test_fetch_profile_maps_outage_to_503():
    with patch.object(
        claude_profile.httpx, "get", side_effect=httpx.ConnectError("down")
    ):
        with pytest.raises(ModelGatewayAPIError) as exc:
            claude_profile.fetch_profile("sk-ant-oat01-t")
    assert exc.value.status_code == 503
    with patch.object(claude_profile.httpx, "get", return_value=_response(500)):
        with pytest.raises(ModelGatewayAPIError):
            claude_profile.fetch_profile("sk-ant-oat01-t")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_cache_ttls_and_outages_are_not_cached():
    clock = Clock()
    calls: list[str] = []
    outcomes: list[object] = [
        ModelGatewayAPIError(provider="anthropic", status_code=503, message="x"),
        claude_profile.parse_profile(PROFILE),
        seat.SeatTokenRejectedError("token_rejected_upstream"),
    ]

    def fetcher(token: str) -> seat.SeatProfile:
        calls.append(token)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # type: ignore[return-value]

    cache = seat.SeatProfileCache(fetcher, clock=clock)
    with pytest.raises(ModelGatewayAPIError):
        cache.resolve("sk-ant-oat01-a")
    assert cache.resolve("sk-ant-oat01-a").account_uuid == "acct-1"
    clock.now += seat.POSITIVE_TTL_SECONDS - 1
    cache.resolve("sk-ant-oat01-a")
    assert len(calls) == 2
    clock.now += 2
    with pytest.raises(seat.SeatTokenRejectedError):
        cache.resolve("sk-ant-oat01-a")
    with pytest.raises(seat.SeatTokenRejectedError):
        cache.resolve("sk-ant-oat01-a")
    assert len(calls) == 3


def test_cache_never_stores_the_token():
    cache = seat.SeatProfileCache(lambda token: claude_profile.parse_profile(PROFILE))
    cache.resolve("sk-ant-oat01-secret-value")
    assert all("secret-value" not in key for key in cache._entries)


def test_cache_is_bounded():
    cache = seat.SeatProfileCache(
        lambda token: claude_profile.parse_profile(PROFILE), max_entries=2
    )
    for i in range(5):
        cache.resolve(f"sk-ant-oat01-{i}")
    assert len(cache._entries) == 2


def test_managed_settings_blocks_use_oauth_mcp() -> None:
    tool_settings = {
        "managedMcpServers": {
            "preloop": {"type": "http", "url": "https://preloop.example.com/mcp/v1"}
        }
    }
    assert build_org_managed_settings("https://preloop.example.com/") == tool_settings
    assert build_org_managed_settings("https://preloop.example.com/", "c.sig") == {
        **tool_settings,
        "env": {
            "ANTHROPIC_BASE_URL": "https://preloop.example.com/anthropic",
            "ANTHROPIC_CUSTOM_HEADERS": "X-Preloop-Claude-Org: c.sig",
        },
    }


def test_connection_header_round_trip_and_tamper():
    import uuid

    connection_id = uuid.uuid4()
    value = seat.connection_header_value(connection_id)
    assert seat.parse_connection_header(value) == connection_id
    assert seat.parse_connection_header(f"  {value}  ") == connection_id
    other = uuid.uuid4()
    assert seat.parse_connection_header(f"{other}.{value.split('.')[1]}") is None
    assert seat.parse_connection_header(value[:-1] + "0") in (None, connection_id)
    assert seat.parse_connection_header("garbage") is None
    assert seat.parse_connection_header(f"{connection_id}.caf\u00e9") is None


def test_hooks_block_matches_onboarding_commands():
    hooks = build_org_hooks_block('"/opt/preloop"')["hooks"]
    assert hooks["PreToolUse"][0]["matcher"] == "*"
    assert (
        hooks["PreToolUse"][0]["hooks"][0]["command"]
        == '"/opt/preloop" agents permission-hook --source claude-code'
    )
    assert (
        hooks["SessionStart"][0]["hooks"][0]["command"]
        == '"/opt/preloop" agents permission-hook session --source claude-code'
    )
    assert hooks["UserPromptSubmit"] == hooks["SessionStart"]


def test_token_digest_is_keyed():
    import hashlib

    digest = seat.token_digest("sk-ant-oat01-x")
    assert digest == seat.token_digest("sk-ant-oat01-x")
    assert digest != hashlib.sha256(b"sk-ant-oat01-x").hexdigest()
