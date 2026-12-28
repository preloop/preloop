"""Building requests from arguments, and where they may be sent."""

import base64
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from preloop.config import settings
from preloop.models.schemas.rest_api import RestOperation
from preloop.services.rest_api import network
from preloop.services.rest_api.errors import (
    RestApiError,
    RestApiRefusedError,
    RestApiUnreachableError,
)
from preloop.services.rest_api.request import (
    build_url,
    credential,
    credential_query,
    prepare,
)
from tests.rest_api_upstream import SECRET

BASE = "https://api.example.com/base"


def operation(path: str = "/v1/items/{id}", **values: Any) -> RestOperation:
    """A definition as an administrator would write it."""
    return RestOperation(**{"method": "GET", "path": path, "name": "item", **values})


def url(found: RestOperation, arguments: dict[str, Any], **auth: Any) -> str:
    """The address a call would use, as the HTTP client sends it."""
    key = credential(**auth or {"auth_type": "none", "config": None})
    built = build_url(BASE, prepare(found, arguments), key)
    if private := credential_query(key):
        built += ("&" if "?" in built else "?") + private
    parsed = httpx.URL(built)
    assert parsed.host == "api.example.com"
    return str(parsed)


@pytest.mark.parametrize(
    ("value", "encoded"),
    [
        ("a/b", "a%2Fb"),
        ("a?x=1#y", "a%3Fx%3D1%23y"),
        ("é ü", "%C3%A9%20%C3%BC"),
        ("@evil.example.com", "%40evil.example.com"),
        ("50%", "50%25"),
        (7, "7"),
        (True, "true"),
        ("..a", "..a"),
    ],
)
def test_a_path_value_stays_one_segment(value: Any, encoded: str) -> None:
    """Separators in a value cannot reach another path, query or host."""
    assert url(operation(), {"id": value}) == f"{BASE}/v1/items/{encoded}"


@pytest.mark.parametrize(
    "value",
    [
        "",
        ".",
        "..",
        "../admin",
        "a/../b",
        "..\\x",
        "%2e%2e",
        "%252e%252e/x",
        "a\nb",
        "a%0d%0ab",
        {"a": 1},
    ],
)
def test_a_path_value_cannot_traverse(value: Any) -> None:
    """Dot segments are refused in every encoding a server might undo."""
    with pytest.raises(RestApiRefusedError):
        prepare(operation(), {"id": value})


@pytest.mark.parametrize("name", ["filter[id]", "größe"])
def test_a_placeholder_name_may_need_encoding(name: str) -> None:
    """Only the literal parts of a path and the values are encoded."""
    found = operation(
        f"/v1/größen/{{{name}}}/x",
        parameters=[{"name": name, "in": "path", "arg": "value", "required": True}],
    )
    assert url(found, {"value": "a/b"}) == f"{BASE}/v1/gr%C3%B6%C3%9Fen/a%2Fb/x"


def test_values_cannot_form_a_dot_segment_together() -> None:
    """Two harmless values next to each other are checked as one segment."""
    found = operation("/v1/{a}.{b}")
    assert url(found, {"a": "x", "b": "json"}) == f"{BASE}/v1/x.json"
    with pytest.raises(RestApiRefusedError):
        prepare(operation("/v1/.{a}"), {"a": "."})


def test_query_styles() -> None:
    """Lists and objects are written the way the document describes."""
    found = operation(
        "/v1/items",
        parameters=[
            {"name": "tag", "in": "query"},
            {"name": "ids", "in": "query", "explode": False},
            {"name": "filter", "in": "query", "style": "deepObject"},
            {"name": "X-Trace", "in": "header"},
        ],
    )
    request = prepare(
        found,
        {
            "tag": ["a&b", "c"],
            "ids": [1, 2],
            "filter": {"state": "open"},
            "X_Trace": "t1",
        },
    )
    assert request.query == [
        ("tag", "a&b"),
        ("tag", "c"),
        ("ids", "1,2"),
        ("filter[state]", "open"),
    ]
    assert request.headers == {"X-Trace": "t1"}
    assert "tag=a%26b&tag=c" in build_url(BASE, request, credential("none", None))


def test_missing_unknown_and_unsafe_arguments_are_refused() -> None:
    """Nothing is sent when the arguments do not fit the definition."""
    found = operation(parameters=[{"name": "X-Trace", "in": "header"}])
    for arguments in (
        {},
        {"id": None},
        {"id": "1", "url": "https://evil.example.com"},
        {"id": "1", "X_Trace": "a\r\nHost: evil.example.com"},
    ):
        with pytest.raises(RestApiRefusedError):
            prepare(found, arguments)


def test_bodies() -> None:
    """JSON and form bodies carry the ``body`` argument and nothing else."""
    as_json = operation("/v1/items", method="POST", body={"required": True})
    request = prepare(as_json, {"body": {"name": "é"}})
    assert request.content == '{"name": "é"}'.encode()
    assert request.headers == {"Content-Type": "application/json"}
    with pytest.raises(RestApiRefusedError):
        prepare(as_json, {})
    with pytest.raises(RestApiRefusedError):
        prepare(as_json, {"body": {"x": "y" * (1024 * 1024)}})
    form = operation(
        "/v1/items",
        method="POST",
        body={"content_type": "application/x-www-form-urlencoded"},
    )
    sent = prepare(form, {"body": {"a": "1 2", "b": {"c": [1, True]}}})
    assert sent.content == b"a=1+2&b%5Bc%5D%5B%5D=1&b%5Bc%5D%5B%5D=true"


@pytest.mark.parametrize(
    "definition",
    [
        {"path": "v1"},
        {"path": "/v1?x=1"},
        {"path": "/v1/../admin"},
        {"path": "/v1/%2e%2e"},
        {"path": "/v1/{id"},
        {"path": "/v1", "parameters": [{"name": "id", "in": "path"}]},
        {"path": "/v1", "parameters": [{"name": "Authorization", "in": "header"}]},
        {"path": "/v1", "parameters": [{"name": "Host", "in": "header"}]},
        {"path": "/v1", "parameters": [{"name": "X-Forwarded-For", "in": "header"}]},
        {"path": "/v1", "parameters": [{"name": "Cookie", "in": "header"}]},
        {
            "path": "/v1",
            "parameters": [{"name": "q", "in": "query", "arg": "justification"}],
        },
        {"path": "/v1", "body": {}},
        {"path": "/v1", "name": "1st"},
        {"path": "/v1", "method": "CONNECT"},
    ],
)
def test_unsafe_definitions_are_refused(definition: dict[str, Any]) -> None:
    """A definition cannot leave the service or set Preloop's own headers."""
    with pytest.raises(ValidationError):
        operation(**{"path": "/v1", **definition})


def test_argument_names_stay_distinct() -> None:
    """Equal names in two places, keywords and reserved names get their own."""
    found = operation(
        "/v1/{id}",
        parameters=[
            {"name": name, "in": "query"}
            for name in ("id", "from", "justification", "page[size]", "page.size")
        ],
    )
    names = [item.arg for item in found.parameters]
    assert names == [
        "id",
        "id_query",
        "query_from",
        "justification_query",
        "page_size",
        "page_size_query",
    ]


def test_credentials_win_over_arguments() -> None:
    """An argument with the name of the key parameter is replaced."""
    found = operation("/v1", parameters=[{"name": "Key", "in": "query"}])
    config = {"api_key": SECRET, "key_name": "key", "key_in": "query"}
    assert url(found, {"Key": "other"}, auth_type="api_key", config=config) == (
        f"{BASE}/v1?key={SECRET}"
    )


def test_credential_kinds() -> None:
    """Each authentication type produces its documented form."""
    assert credential("bearer", {"token": SECRET}).headers == {
        "Authorization": f"Bearer {SECRET}"
    }
    assert credential("api_key", {"api_key": SECRET}).headers == {"X-API-Key": SECRET}
    expected = {
        "Authorization": "Basic " + base64.b64encode("ann:pä:ss".encode()).decode()
    }
    shared = credential("basic", {"username": "ann", "password": "pä:ss"})
    member = credential("basic", {"basic_credentials": "ann:pä:ss"})
    assert shared.headers == member.headers == expected
    for config in (None, {}, {"token": ""}, {"token": "a\nb"}):
        with pytest.raises(RestApiRefusedError):
            credential("bearer", config)
    assert SECRET not in repr(credential("bearer", {"token": SECRET}))


@pytest.mark.parametrize(
    "address",
    [
        "http://169.254.169.254/latest/meta-data",
        "https://169.254.169.254",
        "https://[fe80::1]",
        "https://127.0.0.1",
        "https://10.0.0.1",
        "https://100.64.0.1",
        "https://[::1]",
        "https://[::ffff:10.0.0.1]",
        "https://[64:ff9b::a9fe:a9fe]",
        "https://0.0.0.0",
        "http://93.184.216.34",
    ],
)
def test_private_and_plain_addresses_are_refused(address: str) -> None:
    """The default allows only the public internet over https."""
    with pytest.raises(RestApiError):
        network.normalize_base_url(address)


@pytest.mark.parametrize(
    "address",
    [
        "ftp://example.com",
        "https://user:pw@example.com",
        "https://example.com?x=1",
        "https://example.com/#a",
        "https://example.com/a/../b",
        "https://exa mple.com",
        "//example.com",
        "https://example.com\\@evil.example.com",
        "",
    ],
)
def test_malformed_base_urls_are_refused(address: str) -> None:
    """Anything that two parsers could read differently is refused."""
    with pytest.raises(RestApiError):
        network.normalize_base_url(address)


def test_operator_can_open_a_private_range(monkeypatch: pytest.MonkeyPatch) -> None:
    """Metadata addresses stay closed even inside an opened range."""
    monkeypatch.setattr(
        settings, "rest_api_allowed_cidrs", "10.0.0.0/8, bad, 0.0.0.0/0"
    )
    assert network.normalize_base_url("http://10.0.0.1/") == "http://10.0.0.1"
    with pytest.raises(RestApiError):
        network.normalize_base_url("http://169.254.169.254")


@pytest.mark.asyncio
async def test_every_resolved_address_is_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One private answer refuses the host, and nothing is dialled."""
    import ipaddress

    async def resolve(host: str, port: int) -> list[Any]:
        return [ipaddress.ip_address("93.184.216.34"), ipaddress.ip_address("10.0.0.1")]

    monkeypatch.setattr(network, "_resolve", resolve)
    async with network.http_client(1) as client:
        with pytest.raises(RestApiError, match="private network"):
            await client.get("https://api.example.com")


@pytest.mark.asyncio
async def test_unknown_host_is_unreachable() -> None:
    """A name that does not resolve reports that nothing was sent."""
    async with network.http_client(1) as client:
        with pytest.raises(RestApiUnreachableError):
            await client.get("https://does-not-exist.invalid")
