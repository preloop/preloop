"""Every client for a member's address, against real listeners on loopback.

A refusal counts only when the listener saw no connection at all.
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import gitlab
import httpx
import pytest
import requests
from jira import JIRA

from preloop.config import settings
from preloop.services import outbound, tracker_probe
from preloop.services.ai_model_provider import (
    ProviderValidationError,
    _clear_endpoint_resolution_cache,
    validate_gateway_api_endpoint,
)
from preloop.services.event_webhooks import targets
from preloop.services.event_webhooks.transport import (
    OutboundTransport,
    WebhookTransport,
)
from preloop.services.grant_introspection import GrantIntrospector
from preloop.services.mcp_client_pool import (
    MCPClient,
    describe_mcp_connection_error,
    is_mcp_unavailable_error,
)
from preloop.services.persistent_workspace import remote_default_branch
from preloop.services.upstream_mcp_oauth import OAuthHTTP, OAuthPrivateAddressError

PUBLIC = "93.184.216.34"
CHUNK = {
    "id": "c",
    "object": "chat.completion.chunk",
    "created": 1,
    "model": "m",
    "choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": "stop"}],
}
REPLY = {
    "id": "c",
    "object": "chat.completion",
    "created": 1,
    "model": "m",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "hi"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


class Listener(ThreadingHTTPServer):
    """An internal service that records connections and the hosts it was asked for."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.connections = 0
        self.hosts: list[str] = []
        self.location = ""

    def get_request(self) -> Any:
        self.connections += 1
        return super().get_request()

    @property
    def port(self) -> int:
        return int(self.server_address[1])


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Listener

    def _answer(self) -> None:
        self.server.hosts.append(self.headers["Host"])
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.server.location:
            self.send_response(302)
            self.send_header("Location", self.server.location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        streamed = b'"stream": true' in body or b'"stream":true' in body
        data = (
            f"data: {json.dumps(CHUNK)}\n\ndata: [DONE]\n\n".encode()
            if streamed
            else json.dumps(REPLY).encode()
        )
        self.send_response(200)
        self.send_header(
            "Content-Type", "text/event-stream" if streamed else "application/json"
        )
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _answer  # noqa: N815 - names the base class calls

    def log_message(self, *args: Any) -> None:
        """Stay quiet."""


@pytest.fixture
def listener() -> Iterator[Listener]:
    """A service on loopback."""
    server = Listener()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn on the one operator setting."""
    monkeypatch.setattr(settings, "outbound_block_private_targets", True)
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "")
    _clear_endpoint_resolution_cache()


def dns(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, list[list[str]]]
) -> list[str]:
    """Answer names from a list, one entry per lookup; the last one repeats."""
    system = tracker_probe._SYSTEM_GETADDRINFO
    asked: list[str] = []

    def resolve(host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        name = str(host).rstrip(".")
        if name not in answers:
            return system(host, port, *args, **kwargs)
        asked.append(str(host))
        queue = answers[name]
        addresses = queue.pop(0) if len(queue) > 1 else queue[0]
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (address, port or 0),
            )
            for address in addresses
        ]

    monkeypatch.setattr(tracker_probe, "_SYSTEM_GETADDRINFO", resolve)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return asked


def _async(url: str) -> None:
    async def send() -> None:
        async with outbound.async_client(timeout=5) as client:
            await client.get(url)

    asyncio.run(send())


def _sync(url: str) -> None:
    with outbound.sync_client(timeout=5) as client:
        client.get(url)


def _requests(url: str) -> None:
    with requests.Session() as session:
        outbound.guard_session(SimpleNamespace(session=session))
        session.get(url, timeout=5)


def _mcp(url: str) -> None:
    asyncio.run(MCPClient(url).connect())


def _litellm(url: str, stream: bool = False) -> None:
    import litellm

    result = outbound.model_call(
        litellm.completion,
        model="openai/m",
        api_base=url,
        api_key="synthetic",
        messages=[{"role": "user", "content": "x"}],
        stream=stream,
        num_retries=0,
        max_retries=0,
        timeout=5,
    )
    if stream:
        list(result)


def _litellm_stream(url: str) -> None:
    _litellm(url, stream=True)


def _gitlab(url: str) -> None:
    client = gitlab.Gitlab(url.rstrip("/"), private_token="synthetic", timeout=5)
    outbound.guard_session(client)
    client.http_get("/projects")


def _jira(url: str) -> None:
    outbound.guarded_call(
        JIRA, server=url, basic_auth=("a", "synthetic"), timeout=5, max_retries=0
    )


CLIENTS: list[Callable[[str], None]] = [
    _async,
    _sync,
    _requests,
    _mcp,
    _litellm,
    _litellm_stream,
    _gitlab,
    _jira,
]
#: Spellings of loopback that a resolver or an IP stack accepts.
SPELLINGS = [
    "127.0.0.1",
    "127.1",
    "2130706433",
    "0177.0.0.1",
    "0x7f.0.0.1",
    "[::ffff:127.0.0.1]",
    "[::ffff:7f00:1]",
    "[64:ff9b::7f00:1]",
    "localhost",
    "service.localhost",
]


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("host", SPELLINGS)
def test_no_spelling_of_loopback_is_contacted(
    guarded: None, listener: Listener, client: Callable[[str], None], host: str
) -> None:
    with pytest.raises(Exception) as caught:
        client(f"http://{host}:{listener.port}/")
    assert listener.connections == 0
    text = str(caught.value)
    assert "Connection refused" not in text
    # A library may repeat what was typed, but never what it resolved to.
    assert "127.0.0.1" in host or "127.0.0.1" not in text


@pytest.mark.parametrize("client", CLIENTS)
def test_a_name_that_changes_its_answer_is_pinned_or_refused(
    guarded: None,
    listener: Listener,
    monkeypatch: pytest.MonkeyPatch,
    client: Callable[[str], None],
) -> None:
    """The first answer is public, every later one is loopback."""
    dns(monkeypatch, {"changing.example": [["127.0.0.1"]]})
    with pytest.raises(Exception):  # noqa: B017 - each library has its own error
        client(f"http://changing.example:{listener.port}/")
    assert listener.connections == 0


@pytest.mark.parametrize("client", [_async, _sync, _requests])
def test_a_second_lookup_cannot_move_the_connection(
    guarded: None,
    listener: Listener,
    monkeypatch: pytest.MonkeyPatch,
    client: Callable[[str], None],
) -> None:
    """One lookup decides. The next answer would be the metadata address."""
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "127.0.0.1/32")
    asked = dns(monkeypatch, {"changing.example": [["127.0.0.1"], ["169.254.169.254"]]})
    client(f"http://changing.example:{listener.port}/")
    assert listener.hosts == [f"changing.example:{listener.port}"]
    assert asked == ["changing.example"]


@pytest.mark.parametrize("addresses", [[PUBLIC, "10.0.0.5"], ["::1", PUBLIC]])
def test_one_internal_address_refuses_the_whole_answer(
    guarded: None, monkeypatch: pytest.MonkeyPatch, addresses: list[str]
) -> None:
    dns(monkeypatch, {"mixed.example": [addresses]})
    with pytest.raises(targets.BlockedTargetError):
        targets.checked_target_addresses("mixed.example")


@pytest.mark.parametrize("client", [_requests, _gitlab])
def test_a_redirect_is_checked_like_a_first_request(
    guarded: None,
    listener: Listener,
    monkeypatch: pytest.MonkeyPatch,
    client: Callable[[str], None],
) -> None:
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "127.0.0.1/32")
    inner = Listener()
    threading.Thread(target=inner.serve_forever, daemon=True).start()
    try:
        dns(monkeypatch, {"inner.example": [["10.1.1.1"]]})
        listener.location = f"http://inner.example:{inner.port}/"
        with pytest.raises(Exception):  # noqa: B017
            client(f"http://127.0.0.1:{listener.port}/")
    finally:
        inner.shutdown()
        inner.server_close()
    assert listener.connections == 1
    assert inner.connections == 0


def test_httpx_checks_every_redirect_hop(
    guarded: None, listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "127.0.0.1/32")
    listener.location = "http://169.254.169.254/latest/meta-data/"
    with outbound.sync_client(timeout=5, follow_redirects=True) as client:
        with pytest.raises(httpx.ConnectError) as caught:
            client.get(f"http://127.0.0.1:{listener.port}/")
    assert outbound.is_blocked(caught.value)


def test_a_pooled_connection_is_not_reused_after_the_answer_changed(
    guarded: None, listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "127.0.0.1/32")
    dns(
        monkeypatch,
        {"pooled.example": [["127.0.0.1"], ["127.0.0.1"], ["10.0.0.1"]]},
    )
    url = f"http://pooled.example:{listener.port}/"
    with outbound.sync_client(timeout=5) as client:
        client.get(url)
        client.get(url)
        assert listener.connections == 1, "the connection is kept and reused"
        with pytest.raises(httpx.ConnectError):
            client.get(url)
    assert len(listener.hosts) == 2


@pytest.mark.parametrize("client", CLIENTS)
def test_off_by_default_so_a_private_server_answers(
    listener: Listener, client: Callable[[str], None]
) -> None:
    """Self-hosted installations connect to private servers on purpose."""
    assert settings.outbound_block_private_targets is False
    try:
        client(f"http://127.0.0.1:{listener.port}/")
    except Exception:  # noqa: BLE001 - the fake is no MCP, Jira or GitLab server
        pass
    assert listener.connections >= 1


@pytest.mark.parametrize("client", CLIENTS)
def test_a_named_network_stays_reachable(
    guarded: None,
    listener: Listener,
    monkeypatch: pytest.MonkeyPatch,
    client: Callable[[str], None],
) -> None:
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "10.0.0.0/8, 127.0.0.1/32")
    try:
        client(f"http://localhost:{listener.port}/")
    except Exception:  # noqa: BLE001
        pass
    # localhost may also answer ::1, which is not listed: one address is enough to
    # refuse the name, so ask by address too.
    try:
        client(f"http://127.0.0.1:{listener.port}/")
    except Exception:  # noqa: BLE001
        pass
    assert listener.connections >= 1


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "fe80::1",
        "fe80::1%eth0",
        "::ffff:169.254.169.254",
        "fd00:ec2::254",
        "168.63.129.16",
        "100.100.100.200",
        "0.0.0.0",
        "::",
        "224.0.0.1",
        "64:ff9b::a9fe:a9fe",
        "2002:a9fe:a9fe::1",
    ],
)
def test_no_network_opens_metadata_or_link_local(address: str) -> None:
    everything = [
        targets.ipaddress.ip_network("0.0.0.0/0"),
        targets.ipaddress.ip_network("::/0"),
    ]
    assert targets.blocked_reason_for_address(address, everything) is not None


@pytest.mark.parametrize("name", ["postgres", "nats.prod.svc", "db.internal"])
def test_an_internal_name_is_refused_without_a_lookup(
    guarded: None, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Otherwise the error would tell which services exist."""
    asked = dns(monkeypatch, {name: [[PUBLIC]]})
    with pytest.raises(targets.BlockedTargetError):
        targets.checked_target_addresses(name)
    assert asked == []


def test_the_cluster_search_path_is_not_consulted(
    guarded: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = dns(monkeypatch, {"api.default": [[PUBLIC]]})
    targets.checked_target_addresses("api.default")
    assert asked == ["api.default."]


def test_an_internal_name_works_inside_a_named_network(
    guarded: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "10.20.0.0/16")
    dns(monkeypatch, {"mcp.internal": [["10.20.1.1"]], "db.internal": [["10.9.1.1"]]})
    assert targets.checked_target_addresses("mcp.internal") == ["10.20.1.1"]
    for name in ("db.internal", "missing.internal"):
        with pytest.raises(targets.BlockedTargetError) as caught:
            targets.checked_target_addresses(name)
        assert str(caught.value) == "internal host name"


def test_an_mcp_error_is_the_same_whether_or_not_something_listens(
    guarded: None, listener: Listener
) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
    messages = set()
    for port in (listener.port, closed):
        with pytest.raises(Exception) as caught:
            _mcp(f"http://127.0.0.1:{port}/mcp")
        messages.add(describe_mcp_connection_error(caught.value))
        assert is_mcp_unavailable_error(caught.value) is False
    assert messages == {targets.INTERNAL_ADDRESS_MESSAGE}
    assert "internal address" in targets.INTERNAL_ADDRESS_MESSAGE
    assert "runner" in targets.INTERNAL_ADDRESS_MESSAGE
    assert targets.RUNNER_GUIDE_URL in targets.INTERNAL_ADDRESS_MESSAGE


@pytest.mark.asyncio
async def test_grant_introspection_uses_the_guard(
    guarded: None, listener: Listener
) -> None:
    from types import SimpleNamespace

    from pydantic import SecretStr

    config: Any = SimpleNamespace(
        endpoint=f"http://127.0.0.1:{listener.port}/introspect",
        client_auth="basic",
        client_id="client",
        client_secret=SecretStr("synthetic"),
        timeout_seconds=5,
        fail_open=False,
        required_scopes=[],
        negative_cache_ttl_seconds=0,
        max_cache_ttl_seconds=0,
        consent_ref_claim="consent",
        model_dump=lambda **_: {},
    )
    result = await GrantIntrospector().evaluate("token", config, server_id="s")
    assert result.deny_reason == "introspection_unavailable"
    assert listener.connections == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["64:ff9b::a00:1", "fec0::1", "100.64.0.1"])
async def test_sign_in_discovery_refuses_translated_and_shared_ranges(
    guarded: None, address: str
) -> None:
    async def resolver(host: str, port: int) -> list[str]:
        return [address]

    with pytest.raises(OAuthPrivateAddressError):
        await OAuthHTTP(resolver=resolver).validate("https://login.example/")


@pytest.mark.parametrize(
    "answer", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1", "fec0::1"]
)
def test_a_model_endpoint_gets_one_sentence_for_every_internal_address(
    guarded: None, answer: str
) -> None:
    address = targets.ipaddress.ip_address(answer)
    with pytest.raises(ProviderValidationError) as caught:
        validate_gateway_api_endpoint(
            "https://model.example/v1", resolve=lambda _: [address]
        )
    assert "internal address" in str(caught.value)
    assert "runner" in str(caught.value)
    assert "ALLOWED_CIDRS" not in str(caught.value)


def test_a_model_network_stays_open_under_the_shared_setting(
    guarded: None, listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MODEL_ENDPOINT_ALLOWED_CIDRS keeps working without a second entry."""
    monkeypatch.setattr(settings, "model_endpoint_allowed_cidrs", "127.0.0.1/32")
    _litellm(f"http://127.0.0.1:{listener.port}/v1")
    assert listener.connections == 1
    with pytest.raises(httpx.ConnectError):
        _sync(f"http://127.0.0.1:{listener.port}/")


def test_the_gateway_passthrough_client_is_guarded(
    guarded: None, listener: Listener
) -> None:
    from preloop.services.openai_gateway import _PassthroughClientSlot

    slot = _PassthroughClientSlot(5)
    try:
        with pytest.raises(httpx.ConnectError):
            slot.get().post(f"http://127.0.0.1:{listener.port}/v1/responses", json={})
    finally:
        slot.close()
    assert listener.connections == 0


def test_an_sdk_client_is_guarded(guarded: None, listener: Listener) -> None:
    import openai

    client = openai.OpenAI(
        api_key="synthetic",
        base_url=f"http://127.0.0.1:{listener.port}/v1",
        max_retries=0,
        **outbound.sdk_client_options(),
    )
    with pytest.raises(openai.APIConnectionError):
        client.models.list()
    assert listener.connections == 0


def test_git_reads_no_internal_remote(guarded: None, listener: Listener) -> None:
    for remote in (
        f"http://127.0.0.1:{listener.port}/a/b.git",
        f"http://2130706433:{listener.port}/a/b.git",
        f"git://127.0.0.1:{listener.port}/a/b.git",
        "ssh://git@127.0.0.1/a/b.git",
        "file:///etc",
    ):
        assert remote_default_branch(remote) is None
    assert listener.connections == 0


def test_git_connects_to_the_checked_address_only(
    guarded: None, listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git is told the address, so a name only this process knows still works."""
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "127.0.0.1/32")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    dns(monkeypatch, {"code.example": [["127.0.0.1"]]})
    url = f"http://code.example:{listener.port}/a/b.git"
    subprocess.run(
        ["git", *outbound.git_network_options(url), "ls-remote", url],
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert set(listener.hosts) == {f"code.example:{listener.port}"}


def test_git_keeps_its_behaviour_while_the_setting_is_off() -> None:
    assert outbound.git_network_options("ssh://git@127.0.0.1/a/b.git") == []


@pytest.mark.asyncio
async def test_the_identity_document_is_pinned_even_with_the_setting_off(
    listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name passes the first check and changes before the connection."""
    from preloop.services import gateway_idp_auth as idp

    dns(monkeypatch, {"idp.example": [[PUBLIC], ["127.0.0.1"]]})
    with pytest.raises(idp.IssuerUnavailableError):
        await idp.guarded_fetch_json(f"https://idp.example:{listener.port}/d", False)
    assert listener.connections == 0


@pytest.mark.asyncio
async def test_a_private_issuer_needs_a_named_network_under_the_setting(
    guarded: None, listener: Listener
) -> None:
    from preloop.services import gateway_idp_auth as idp

    with pytest.raises(idp.IssuerUnavailableError):
        await idp.guarded_fetch_json(f"https://127.0.0.1:{listener.port}/d", True)
    assert listener.connections == 0


@pytest.mark.asyncio
async def test_the_shared_setting_covers_webhooks(
    guarded: None, listener: Listener
) -> None:
    assert settings.webhook_block_private_targets is False
    async with httpx.AsyncClient(transport=WebhookTransport()) as client:
        with pytest.raises(httpx.ConnectError):
            await client.post(f"http://127.0.0.1:{listener.port}/hook")
    assert listener.connections == 0


@pytest.mark.parametrize("client", CLIENTS)
def test_an_environment_proxy_is_not_asked(
    guarded: None,
    listener: Listener,
    monkeypatch: pytest.MonkeyPatch,
    client: Callable[[str], None],
) -> None:
    """A proxy would resolve the name itself, past every check.

    The proxy address passes the policy here, as a public proxy would.
    """
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "127.0.0.0/8")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{listener.port}")
        monkeypatch.setenv(name.lower(), f"http://127.0.0.1:{listener.port}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with pytest.raises(Exception):  # noqa: B017 - each library has its own error
        client("http://10.0.0.5:9/")
    assert listener.connections == 0


def test_a_client_built_earlier_cannot_use_its_proxy(
    guarded: None, listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Libraries keep clients, so the proxy may be set before the guarded call."""
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "127.0.0.0/8")
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{listener.port}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with httpx.Client(timeout=5) as client:
        with pytest.raises(httpx.ConnectError):
            outbound.guarded_call(client.get, "http://10.0.0.5:9/")
    assert listener.connections == 0


@pytest.mark.asyncio
async def test_a_public_only_delivery_ignores_every_exception(
    listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A private notification may not reach a network opened for other uses."""
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "127.0.0.0/8")
    for shared in (False, True):
        monkeypatch.setattr(settings, "outbound_block_private_targets", shared)
        async with httpx.AsyncClient(
            transport=WebhookTransport(public_only=True)
        ) as client:
            with pytest.raises(httpx.ConnectError):
                await client.post(f"http://127.0.0.1:{listener.port}/")
    assert listener.connections == 0


@pytest.mark.parametrize(
    "address", ["64:ff9b::808:808", "2002:808:808::1", "2001:0:808:808::1"]
)
def test_a_transition_address_is_refused_unless_its_network_is_named(
    address: str,
) -> None:
    """A gateway chooses the destination behind it."""
    assert targets.blocked_reason_for_address(address)
    named = [targets.ipaddress.ip_network("8.8.8.0/24")]
    if not address.startswith("2001:"):
        assert targets.blocked_reason_for_address(address, named) is None


@pytest.mark.asyncio
async def test_the_webhook_switch_keeps_its_own_scope(
    listener: Listener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turning it into an alias would cut off private servers on an upgrade."""
    monkeypatch.setattr(settings, "webhook_block_private_targets", True)
    assert targets.blocked_target_reason("https://10.0.0.5/hook") == "private"
    async with outbound.async_client(timeout=5) as client:
        await client.get(f"http://127.0.0.1:{listener.port}/")
    assert listener.connections == 1


@pytest.mark.asyncio
async def test_a_saved_tracker_probe_is_strict_under_the_setting(
    guarded: None,
) -> None:
    async def work() -> None:
        raise AssertionError("the tracker client must not be built")

    with pytest.raises(tracker_probe.TrackerTargetRefusedError) as caught:
        await tracker_probe.run_tracker_probe(work, url="https://10.0.0.5")
    assert caught.value.strerror == "it is an internal address"


@pytest.mark.asyncio
async def test_a_caller_with_its_own_rule_is_not_opened_by_the_shared_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "outbound_block_private_targets", False)
    monkeypatch.setattr(settings, "outbound_allowed_cidrs", "10.0.0.0/8")
    async with httpx.AsyncClient(transport=OutboundTransport(always=True)) as client:
        with pytest.raises(httpx.ConnectError) as caught:
            await client.get("https://10.0.0.5/")
    assert outbound.is_blocked(caught.value)
