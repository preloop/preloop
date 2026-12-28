"""Limits on hostile documents, arguments, addresses and reports."""

import inspect
import ipaddress
import json
import logging
import subprocess
import sys
import time
from typing import Any

import httpx
import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from preloop.config import settings
from preloop.models.schemas.rest_api import RestOperation
from preloop.services.mcp_client_pool import MCPClient
from preloop.services.rest_api import network, openapi
from preloop.services.rest_api.client import RestApiClient, _decode
from preloop.services.rest_api.errors import RestApiError, RestApiRefusedError
from preloop.services.rest_api.request import credential, prepare
from tests.rest_api_upstream import Answer, running_upstream

PATHS = "paths:\n  /a:\n    get: {operationId: a}\n"


def document(**values: Any) -> str:
    """A JSON document with one operation unless paths are given."""
    return json.dumps(
        {"openapi": "3.0.3", "paths": {"/a": {"get": {}}}, **values}, default=str
    )


def read(**values: Any) -> RestOperation:
    """A GET operation as an administrator would write it."""
    return RestOperation.model_validate(
        {"method": "GET", "path": "/a", "name": "a", **values}
    )


def test_deep_nesting_does_not_end_the_process() -> None:
    """The document is refused before a recursive reader sees it."""
    code = (
        "from preloop.services.rest_api import openapi, errors\n"
        "for text in ('[' * 100000, 'a: ' + '{a: ' * 100000, "
        "'{\"a\": ' + '[' * 100000):\n"
        "    try:\n"
        "        openapi.parse_document(text)\n"
        "    except errors.RestApiError:\n"
        "        print('refused')\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr[-500:]
    assert done.stdout.split() == ["refused"] * 3


def test_a_shared_part_counts_at_its_deepest_place() -> None:
    """A part that is fine near the top can be too deep further down."""
    deep = 60
    shared = "[" * deep + "]" * deep
    content = f"openapi: '3.0.3'\nx: &x {shared}\n{PATHS}"
    assert openapi.parse_document(content).operations
    with pytest.raises(RestApiError, match="too deeply"):
        openapi.parse_document(content + f"y: {'[' * deep}*x{']' * deep}\n")


def merge_keys(levels: int) -> str:
    """Mappings that each merge the previous one twice."""
    lines = ["openapi: '3.0.3'", "x0: &x0 {k: v}"]
    lines += [
        f"x{i}: &x{i}\n  <<: [*x{i - 1}, *x{i - 1}]" for i in range(1, levels + 1)
    ]
    return "\n".join([*lines, PATHS])


def aliases(levels: int) -> str:
    """Lists that each hold the previous one twice, used as a parameter name."""
    lines = ["openapi: '3.0.3'", "x0: &x0 [v]"]
    lines += [f"x{i}: &x{i} [*x{i - 1}, *x{i - 1}]" for i in range(1, levels + 1)]
    name = f"{{in: query, name: *x{levels}}}"
    return "\n".join([*lines, f"paths:\n  /a:\n    get: {{parameters: [{name}]}}\n"])


@pytest.mark.parametrize("content", [merge_keys(22), aliases(22)])
def test_yaml_references_cannot_multiply_a_document(content: str) -> None:
    """A few hundred bytes stay a few hundred bytes of work."""
    started = time.process_time()
    with pytest.raises(RestApiError):
        openapi.parse_document(content)
    assert time.process_time() - started < 2


def test_ordinary_yaml_references_still_work() -> None:
    """Anchors and merge keys are common in documents written by hand."""
    parsed = openapi.parse_document(
        "openapi: 3.0.3\nx-base: &base {summary: Shared}\n"
        "paths:\n  /a:\n    get: {<<: *base, operationId: a}\n"
    )
    assert parsed.operations[0].operation.description == "Shared"


def test_long_numbers_are_text() -> None:
    """Base 60 and very long integers take quadratic time to convert."""
    started = time.process_time()
    parsed = openapi.parse_document(
        f"openapi: '3.0.3'\nx: 1{':1' * 100_000}\n"
        f"info: {{version: 0x{'f' * 20_000}}}\n{PATHS}"
    )
    assert time.process_time() - started < 2
    assert (parsed.version or "").startswith("0xff")


def test_server_variables_cannot_expand_without_bound() -> None:
    """Each variable names the next one four times."""
    variables = {f"v{i}": {"default": f"{{v{i + 1}}}" * 4} for i in range(10)}
    server = {"url": "https://api.example.com/{v0}", "variables": variables}
    fine = {
        "url": "https://{region}.example.com",
        "variables": {"region": {"default": "eu"}},
    }
    import tracemalloc

    tracemalloc.start()
    parsed = openapi.parse_document(document(servers=[server, fine]))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert parsed.base_urls == ["https://eu.example.com"]
    assert peak < 2_000_000


def bodies(schema: dict[str, Any], count: int = 20) -> dict[str, Any]:
    """Operations that all send one schema."""
    media = {"application/json": {"schema": schema}}
    return {
        f"/a{i}": {"post": {"requestBody": {"content": media}}} for i in range(count)
    }


def test_long_text_counts_towards_the_schema_budget() -> None:
    """A long pattern that is referred to often is not stored every time."""
    parsed = openapi.parse_document(
        document(
            components={
                "schemas": {
                    "S": {"pattern": "a" * 20_000},
                    "W": {"allOf": [{"$ref": "#/components/schemas/S"}] * 900},
                }
            },
            paths=bodies({"$ref": "#/components/schemas/W"}),
        )
    )
    stored = sum(len(json.dumps(o.operation.stored())) for o in parsed.operations)
    assert stored < 1_000_000


@pytest.mark.parametrize(
    "value",
    [
        "!!binary QUFBQUFB",
        "!!set {a, b}",
        "!!timestamp 2026-01-01",
        "{1: !!binary QQ==}",
    ],
)
def test_only_json_values_are_read(value: str) -> None:
    """Every value is counted, so one of an unknown size is refused."""
    with pytest.raises(RestApiError, match="JSON"):
        openapi.parse_document(f"openapi: '3.0.3'\nx: {value}\n{PATHS}")
    with pytest.raises(RestApiError, match="JSON"):
        openapi.parse_document(document(x=int("9" * 4000)))


def test_long_references_are_not_followed() -> None:
    """Following one costs time for every character, every time."""
    reference = {"$ref": "#/components/schemas/" + "%41" * 1_000}
    started = time.process_time()
    parsed = openapi.parse_document(
        document(
            components={"schemas": {"W": {"allOf": [reference] * 900}}},
            paths=bodies({"$ref": "#/components/schemas/W"}, 200),
        )
    )
    assert time.process_time() - started < 2
    assert {o.unsupported for o in parsed.operations} == {"Refers to another document"}


@pytest.mark.parametrize(
    "parameters",
    [
        [{"name": "X.Foo", "in": "header"}],
        [{"name": "x" * 300, "in": "query"}],
        [{"name": f"p{i}", "in": "query"} for i in range(5000)],
    ],
)
def test_unusable_parameters_are_explained(parameters: list[dict[str, Any]]) -> None:
    """One bad operation does not make the document unreadable."""
    paths = {"/a": {"get": {"parameters": parameters}}, "/b": {"get": {}}}
    first, second = openapi.parse_document(document(paths=paths)).operations
    assert first.unsupported == "Uses parameters Preloop cannot send"
    assert second.unsupported is None


@pytest.mark.parametrize(
    "name",
    [
        "X_HTTP_Method_Override",
        "X-HTTP_Method",
        "x_method-override",
        "X_Forwarded_For",
        "Content_Length",
        "X-Original-URL",
        "X-Rewrite-URL",
    ],
)
def test_header_spellings_a_server_may_read_as_one(name: str) -> None:
    """Many servers read an underscore in a header name as a dash."""
    with pytest.raises(ValueError, match="header"):
        read(parameters=[{"name": name, "in": "header"}])


def test_an_argument_cannot_choose_the_method() -> None:
    """Some frameworks take the method from a parameter called _method."""
    with pytest.raises(ValueError, match="_method"):
        read(parameters=[{"name": "_method", "in": "query"}])
    for kind in ("application/json", "application/x-www-form-urlencoded"):
        for schema in ({}, {"properties": {"_method": {"type": "string"}}}):
            write = read(method="POST", body={"content_type": kind, "schema": schema})
            with pytest.raises(RestApiRefusedError):
                prepare(write, {"body": {"_method": "DELETE"}})


def exploded(schema: dict[str, Any], value: dict[str, Any]) -> list[tuple[str, str]]:
    """Query of an object parameter whose properties become parameters."""
    found = read(
        parameters=[
            {"name": "filter", "in": "query", "schema": schema},
            {"name": "limit", "in": "query"},
        ]
    )
    return prepare(found, {"filter": value}).query


def test_an_object_argument_adds_only_reviewed_parameters() -> None:
    """Its keys are parameter names, so they need the same care as names."""
    declared = {"type": "object", "properties": {"q": {"type": "string"}}}
    assert exploded(declared, {"q": "1"}) == [("q", "1")]
    assert exploded({"type": "object"}, {"anything": "1"}) == [("anything", "1")]
    more = {**declared, "additionalProperties": {}}
    assert exploded(more, {"other": "1"}) == [("other", "1")]
    for closed in (declared, {"type": "object", "additionalProperties": False}):
        with pytest.raises(RestApiRefusedError):
            exploded(closed, {"other": "1"})
    assert exploded({"type": "object"}, {"monkey": "1"}) == [("monkey", "1")]
    for name in ("_method", "sessionToken", "api_key", "Limit", "token[]"):
        with pytest.raises(RestApiRefusedError):
            exploded({"type": "object"}, {name: "1"})


@pytest.mark.parametrize(
    ("address", "opened"),
    [
        ("fec0::1", ""),
        ("fd00:ec2::254", "fd00::/8"),
        ("fd00:c1::a9fe:a9fe", "fd00::/8"),
        ("fd00:ec2::23", "fc00::/7"),
        ("fd00:42::42", "fd00::/8"),
        ("fd00:a9fe:a9fe::1", "fd00::/8"),
        ("fd00:100::100:200", "fd00::/8"),
        ("fd12:3456::a9fe:a9fe", "fd00::/8"),
        ("fd20:ce::254", "fc00::/7"),
        ("100.100.100.200", "100.64.0.0/10"),
        ("::ffff:100.100.100.200", "100.64.0.0/10"),
        ("192.0.0.192", "192.0.0.0/24"),
        ("168.63.129.16", ""),
        ("::1", "127.0.0.0/8"),
    ],
)
def test_internal_addresses_stay_closed(
    monkeypatch: pytest.MonkeyPatch, address: str, opened: str
) -> None:
    """Metadata services outside the link-local range are closed too."""
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", opened)
    with pytest.raises(RestApiError):
        network._check_address(
            ipaddress.ip_address(address), "https", network.allowed_networks()
        )


def test_operator_can_open_ipv6_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    """The setting takes any private range, so localhost can be opened."""
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "127.0.0.0/8,::1/128")
    assert network.normalize_base_url("http://[::1]:8080") == "http://[::1]:8080"
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "fd00::/8,100.64.0.0/10")
    for address in ("http://[fd00:10:244::5]", "http://100.64.0.1"):
        assert network.normalize_base_url(address) == address


@pytest.mark.asyncio
async def test_an_international_name_reaches_the_host_that_was_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The resolver's older encoding would turn this name into another one."""
    asked: list[str] = []
    dialled: list[httpx.Request] = []

    async def resolve(host: str, port: int) -> list[Any]:
        asked.append(host)
        return [ipaddress.ip_address("93.184.216.34")]

    async def send(request: httpx.Request) -> httpx.Response:
        dialled.append(request)
        return httpx.Response(200)

    monkeypatch.setattr(network, "_resolve", resolve)
    async with network.http_client(1) as client:
        monkeypatch.setattr(client._transport._transport, "handle_async_request", send)
        await client.get("https://fa\u00df.example/")
    assert asked == ["xn--fa-hia.example"]
    assert dialled[0].extensions["sni_hostname"] == "xn--fa-hia.example"
    assert dialled[0].headers["host"] == "xn--fa-hia.example"


class Reports(Transport):
    """Keep error reports and traces instead of sending them."""

    def __init__(self) -> None:
        super().__init__({"dsn": "http://key@127.0.0.1:1/1"})
        self.sent: list[str] = []

    def capture_envelope(self, envelope: Any) -> None:
        """Remember the text of one report."""
        self.sent += [i.payload.get_bytes().decode() for i in envelope.items]


@pytest.mark.asyncio
@pytest.mark.parametrize("drop", [False, True])
async def test_a_query_key_stays_out_of_logs_and_reports(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, drop: bool
) -> None:
    """HTTP libraries record the address of a request, so it has no key."""
    secret = "plainwordsecretvalue"
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "127.0.0.0/8")
    found = read(method="POST")

    async def published(*_: Any) -> RestOperation:
        return found

    monkeypatch.setattr(RestApiClient, "_operation", published)
    monkeypatch.setattr(logging.getLogger("httpx"), "propagate", True)
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.INFO, logger="httpx")
    reports = Reports()
    with running_upstream() as upstream, sentry_sdk.isolation_scope() as scope:
        upstream.answers["/a"] = Answer(drop=drop)
        scope.set_client(sentry_sdk.Client(transport=reports, traces_sample_rate=1.0))
        client = RestApiClient(
            url=upstream.url,
            auth_type="api_key",
            auth_config={"api_key": secret, "key_name": "sub", "key_in": "query"},
            transport="rest-api",
        )
        with sentry_sdk.start_transaction(name="call"):
            try:
                await client.call_tool("a", {})
            except Exception as error:  # noqa: BLE001 - what is reported matters
                assert secret not in str(error)
        assert upstream.calls[0]["path"] == f"/a?sub={secret}"
    assert "http.client" in "".join(reports.sent)
    assert secret not in "".join(reports.sent)
    assert "HTTP Request" in caplog.text or drop
    assert secret not in caplog.text


@pytest.mark.asyncio
async def test_a_key_is_masked_wherever_an_answer_repeats_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Headers of a HEAD answer and JSON escapes are answers too."""
    secret = 'quote"and\\slash/123'
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "127.0.0.0/8")
    found = {"head": read(method="HEAD"), "get": read()}

    async def published(_: Any, name: str) -> RestOperation:
        return found[name]

    monkeypatch.setattr(RestApiClient, "_operation", published)
    with running_upstream() as upstream:
        body = json.dumps({"key": secret}).encode()
        upstream.answers["/a"] = Answer(body=body, headers={"ETag": secret})
        client = RestApiClient(
            url=upstream.url,
            auth_type="bearer",
            auth_config={"token": secret},
            transport="rest-api",
        )
        for name in found:
            text = (await client.call_tool(name, {}))[0].text
            assert "***" in text and "slash" not in text


def test_only_text_encodings_are_decoded() -> None:
    """Other codecs of the runtime can take quadratic time."""

    def decode(charset: str, body: bytes) -> str | None:
        kind = {"content-type": f"text/plain; charset={charset}"}
        return _decode(httpx.Response(200, headers=kind), body, "text/plain")

    assert decode("latin-1", b"\xe9") == "\u00e9"
    assert decode("shift_jis", "\u3042".encode("shift_jis")) == "\u3042"
    assert decode("punycode", b"fa-hia") == "fa-hia"
    assert decode("unicode_escape", rb"\x41") == r"\x41"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address",
    [
        "https://user:pw@api.example.com/openapi.json",
        "https://api.example.com/openapi.json?access_token=x",
        "https://api.example.com/openapi.json?v=1&X-Amz-Signature=x",
        "https://api.example.com/openapi.json?api_key=x",
        "https://api.example.com/openapi.json?v=1;access_token=x",
        "https://api.example.com/openapi.json#access_token=x",
        "https://api.example.com/openapi.json?access%5Ftoken=x",
        "https://api.example.com/openapi.json?sessionToken=x",
        "https://api.example.com/openapi.json?clientSecret=x",
        "https://api.example.com/openapi.json?xAmzSignature=x",
        "https://api.example.com/openapi.json?sessiontoken=x",
        "https://api.example.com/openapi.json?privateKey=x",
    ],
)
async def test_a_document_address_holds_no_credential(address: str) -> None:
    """The address is shown to viewers and exported with policies."""
    from preloop.models.schemas.rest_api import RestApiDefinition, RestSource
    from preloop.services.rest_api.service import load_document

    with pytest.raises(RestApiError, match="credential"):
        await load_document(RestSource(spec_url=address))
    with pytest.raises(ValueError, match="credential"):
        RestApiDefinition(spec_url=address)


def test_credential_forms_cover_what_is_sent() -> None:
    """The encoded pair and the password are both masked."""
    found = credential("basic", {"username": "ann", "password": "pass word+1"})
    assert {"pass word+1", "pass%20word%2B1", "pass+word%2B1"} <= set(found.secrets)


@pytest.mark.asyncio
async def test_a_reviewed_code_mode_write_is_sent_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gateway passes the same arguments to every kind of client."""
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "127.0.0.0/8")
    found = read(method="POST")

    async def published(*_: Any) -> RestOperation:
        return found

    async def verified() -> bool:
        return True

    monkeypatch.setattr(RestApiClient, "_operation", published)
    accepted = inspect.signature(MCPClient.call_tool).parameters
    assert set(accepted) <= set(inspect.signature(RestApiClient.call_tool).parameters)
    with running_upstream() as upstream:
        client = RestApiClient(url=upstream.url, transport="rest-api")
        await client.call_tool("a", {}, reviewed_write=True, before_dispatch=verified)
        assert [call["method"] for call in upstream.calls] == ["POST"]


@pytest.mark.asyncio
async def test_document_addresses_keep_their_query_and_every_hop_is_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A version in the query is sent, and a redirect gets the same checks."""
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "127.0.0.0/8")
    with running_upstream() as upstream:
        address = f"{upstream.url}/openapi.json?version=2"
        assert (await network.fetch_document(address))[1] == address
        await network.fetch_document(f"{address}#part")
        assert [r["path"] for r in upstream.requests] == ["/openapi.json?version=2"] * 2
        for target in ("http://10.0.0.1/a", "http://169.254.169.254/", "file:///a"):
            upstream.answers["/moved"] = Answer(302, headers={"Location": target})
            with pytest.raises(RestApiError):
                await network.fetch_document(f"{upstream.url}/moved")
