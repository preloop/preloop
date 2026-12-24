"""Synthetic MCP OAuth providers; no external provider traffic."""

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.upstream_mcp_oauth import (
    OAuthError,
    OAuthHTTP,
    OAuthPrivateAddressError,
    discover,
)

ORIGIN = "https://resource.example.com"
RESOURCE = ORIGIN + "/mcp"
ROOT_METADATA = ORIGIN + "/.well-known/oauth-protected-resource"
METADATA = ROOT_METADATA + "/mcp"
ISSUER = "https://identity.example.com/tenant"


@pytest.fixture
def provider():
    requests = []
    routes = {
        RESOURCE: (
            401,
            {},
            {"WWW-Authenticate": f'Bearer resource_metadata="{METADATA}"'},
        ),
        METADATA: (
            200,
            {"resource": RESOURCE, "authorization_servers": [ISSUER]},
            {},
        ),
        "https://identity.example.com/.well-known/oauth-authorization-server/tenant": (
            200,
            {
                "issuer": ISSUER,
                "authorization_endpoint": ISSUER + "/authorize",
                "token_endpoint": ISSUER + "/token",
                "registration_endpoint": ISSUER + "/register",
                "code_challenge_methods_supported": ["S256"],
            },
            {},
        ),
    }

    async def resolve(host, port):
        return ["93.184.216.34"]

    def handle(request):
        requests.append(request)
        url = str(request.url.copy_with(host=request.headers["host"]))
        status, body, headers = routes.get(
            (request.method, url), routes.get(url, (404, {}, {}))
        )
        return httpx.Response(status, json=body, headers=headers)

    return (
        OAuthHTTP(transport=httpx.MockTransport(handle), resolver=resolve),
        routes,
        requests,
    )


@pytest.mark.asyncio
async def test_challenge_separate_issuer(provider):
    http, _, requests = provider
    metadata = await discover(RESOURCE, {}, http)
    assert metadata["issuer"] == ISSUER
    assert metadata["resource"] == RESOURCE
    assert all("authorization" not in r.headers for r in requests)


@pytest.mark.asyncio
async def test_query_variant_uses_challenged_resource(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """Probe the exact transport URL and send the advertised token audience."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.services.upstream_mcp_oauth import (
        authorization_url,
        configure_client,
        request_tokens,
    )

    http, routes, requests = provider
    variant = RESOURCE + "?split_writes=true"
    routes[variant] = routes.pop(RESOURCE)
    metadata = await discover(variant, {}, http)
    config = await configure_client({"client_id": "sample"}, metadata, CALLBACK, http)
    query = parse_qs(urlsplit(authorization_url(config, "state", "verifier")).query)
    assert requests[0].url.query == b"split_writes=true"
    assert query["resource"] == [RESOURCE]
    routes[ISSUER + "/token"] = (200, {"access_token": "fixture"}, {})
    await request_tokens(config, http, code="example", verifier="verifier")
    assert parse_qs(requests[-1].content.decode())["resource"] == [RESOURCE]


@pytest.mark.asyncio
@pytest.mark.parametrize("advertised", [RESOURCE + "?mode=other", RESOURCE + "/other"])
async def test_query_variant_rejects_other_resources(
    provider: tuple[OAuthHTTP, dict, list], advertised: str
) -> None:
    """Variants cannot change the path or substitute a different query."""
    http, routes, _ = provider
    variant = RESOURCE + "?mode=split"
    routes[variant] = routes.pop(RESOURCE)
    routes[METADATA][1]["resource"] = advertised
    with pytest.raises(OAuthError, match="does not match"):
        await discover(variant, {}, http)


@pytest.mark.asyncio
async def test_explicit_resource_mismatch_never_uses_legacy(provider):
    http, routes, requests = provider
    routes[METADATA] = (
        200,
        {"resource": "https://other.example.com", "authorization_servers": [ISSUER]},
        {},
    )
    with pytest.raises(OAuthError, match="resource"):
        await discover(RESOURCE, {}, http)
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_path_aware_well_known_fallback(provider):
    http, routes, _ = provider
    routes[RESOURCE] = (401, {}, {})
    assert (await discover(RESOURCE, {}, http))["issuer"] == ISSUER


@pytest.mark.asyncio
async def test_multiple_issuers_require_explicit_selection(provider):
    http, routes, _ = provider
    routes[METADATA][1]["authorization_servers"].append("https://other.example.com")
    with pytest.raises(OAuthError, match="Configure an issuer"):
        await discover(RESOURCE, {}, http)
    assert (await discover(RESOURCE, {"issuer": ISSUER}, http))["issuer"] == ISSUER
    with pytest.raises(OAuthError, match="contradicts"):
        await discover(RESOURCE, {"issuer": "https://unlisted.example.com"}, http)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"issuer": "https://wrong.example.com"},
        {"authorization_endpoint": None},
        {"code_challenge_methods_supported": ["plain"]},
        {"response_types_supported": ["token"]},
    ],
)
async def test_invalid_authorization_metadata_is_terminal(provider, change):
    http, routes, _ = provider
    routes[
        "https://identity.example.com/.well-known/oauth-authorization-server/tenant"
    ][1].update(change)
    with pytest.raises(OAuthError):
        await discover(RESOURCE, {}, http)


@pytest.mark.asyncio
async def test_malformed_explicit_metadata_never_falls_back(provider):
    http, routes, requests = provider
    routes[METADATA] = (200, ["invalid"], {})
    with pytest.raises(OAuthError, match="malformed"):
        await discover(RESOURCE, {}, http)
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_legacy_metadata_only_when_resource_metadata_is_absent(provider):
    http, routes, _ = provider
    routes[RESOURCE] = (401, {}, {})
    routes.pop(METADATA)
    metadata = dict(
        routes[
            "https://identity.example.com/.well-known/oauth-authorization-server/tenant"
        ][1]
    )
    metadata["issuer"] = "https://resource.example.com"
    routes[
        "https://resource.example.com/.well-known/oauth-authorization-server/mcp"
    ] = (200, metadata, {})
    assert (await discover(RESOURCE, {}, http))["issuer"] == metadata["issuer"]


@pytest.mark.asyncio
async def test_public_registration_and_explicit_client(provider):
    from preloop.services.upstream_mcp_oauth import configure_client

    http, routes, requests = provider
    metadata = await discover(RESOURCE, {}, http)
    redirect = "https://console.example.com/callback"
    routes[ISSUER + "/register"] = (
        201,
        {"client_id": "synthetic-public", "redirect_uris": [redirect]},
        {},
    )
    config = await configure_client({}, metadata, redirect, http)
    assert config["client_id"] == "synthetic-public"
    registration = requests[-1]
    assert registration.method == "POST"
    import json

    assert json.loads(registration.content)["token_endpoint_auth_method"] == "none"
    count = len(requests)
    assert (
        await configure_client({"client_id": "explicit"}, metadata, redirect, http)
    )["client_id"] == "explicit"
    assert len(requests) == count
    routes[ISSUER + "/register"] = (
        400,
        {"error": "invalid_redirect_uri", "error_description": "private value"},
        {},
    )
    with pytest.raises(
        OAuthError, match="Register the Preloop callback URI"
    ) as refused:
        await configure_client({}, metadata, redirect, http)
    assert "private value" not in str(refused.value)
    metadata.pop("registration_endpoint")
    with pytest.raises(OAuthError, match="Configure a client_id"):
        await configure_client({}, metadata, redirect, http)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
        "100.64.0.1",
        "0.0.0.0",
    ],
)
async def test_private_destinations_blocked_before_network(address):
    calls = []

    async def resolver(host, port):
        return ["93.184.216.34", address]

    http = OAuthHTTP(
        resolver=resolver,
        transport=httpx.MockTransport(lambda request: calls.append(request)),
    )
    with pytest.raises(OAuthError, match="blocked"):
        await http.get("https://provider.example.com")
    assert calls == []


@pytest.mark.asyncio
async def test_http_loopback_requires_operator_opt_in(monkeypatch):
    async def resolver(host, port):
        return ["127.0.0.1"]

    http = OAuthHTTP(resolver=resolver)
    with pytest.raises(OAuthError):
        await http.validate("http://localhost:8080/mcp")
    monkeypatch.setenv("MCP_OAUTH_ALLOWED_CIDRS", "127.0.0.1/32")
    assert (await http.validate("http://localhost:8080/mcp"))[1] == "127.0.0.1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "answers", "private"),
    [
        ("https://tools.example.com/mcp", ["10.0.0.5"], True),
        ("http://localhost:8080/mcp", ["127.0.0.1"], True),
        # No setting opens these, so none is suggested.
        ("https://tools.example.com/mcp", ["169.254.169.254"], False),
        ("https://tools.example.com/mcp", ["10.0.0.5", "169.254.169.254"], False),
        ("http://tools.example.com/mcp", ["93.184.215.14"], False),
    ],
)
async def test_a_private_address_is_refused_with_its_reason(
    url: str, answers: list[str], private: bool
) -> None:
    """Only the wording differs. Every one of these stays refused."""

    async def resolver(host: str, port: int) -> list[str]:
        return answers

    with pytest.raises(OAuthError) as refused:
        await OAuthHTTP(resolver=resolver).validate(url)
    assert isinstance(refused.value, OAuthPrivateAddressError) is private


@pytest.mark.asyncio
async def test_redirects_revalidated_and_loops_bounded(provider):
    http, routes, requests = provider
    routes[RESOURCE] = (302, {}, {"location": "/challenge"})
    routes[ORIGIN + "/challenge"] = (302, {}, {"location": RESOURCE})
    with pytest.raises(OAuthError, match="redirect loop"):
        await http.get(RESOURCE)
    assert len(requests) == 3
    assert all("authorization" not in request.headers for request in requests)


@pytest.mark.asyncio
async def test_retry_budget_and_retry_after(provider, monkeypatch):
    http, routes, requests = provider
    delays = []

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr("preloop.services.upstream_mcp_oauth.asyncio.sleep", sleep)
    routes[RESOURCE] = (503, {}, {"retry-after": "1"})
    with pytest.raises(OAuthError, match="temporarily unavailable"):
        await http.get(RESOURCE)
    assert delays == [1, 1]
    assert len(requests) == 3
    routes[RESOURCE] = (429, {}, {"retry-after": "60"})
    http.retries = 0
    with pytest.raises(OAuthError):
        await http.get(RESOURCE)
    assert len(requests) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 429, 500, 503, 307])
async def test_token_failures_never_retry_or_expose_provider_body(
    provider, status, caplog
):
    from preloop.services.upstream_mcp_oauth import request_tokens

    http, routes, requests = provider
    routes[ISSUER + "/token"] = (
        status,
        {"error": "invalid_grant", "error_description": "synthetic-do-not-log"},
        {"location": "https://other.example.com"},
    )
    config = {
        "client_id": "synthetic",
        "refresh_token": "synthetic-refresh",
        "resource": RESOURCE,
        "token_endpoint": ISSUER + "/token",
    }
    with pytest.raises(OAuthError) as caught:
        await request_tokens(config, http)
    assert len(requests) == 1
    assert "token exchange" in str(caught.value)
    assert "synthetic-do-not-log" not in str(caught.value) + caplog.text
    assert "synthetic-refresh" not in str(caught.value) + caplog.text


@pytest.mark.asyncio
async def test_token_timeout_no_retry():
    calls = []

    async def resolver(host, port):
        return ["93.184.216.34"]

    def handle(request):
        calls.append(request)
        raise httpx.ReadTimeout("synthetic-sensitive-provider-message")

    http = OAuthHTTP(resolver=resolver, transport=httpx.MockTransport(handle))
    with pytest.raises(OAuthError, match="Reconnect") as caught:
        await http.post(ISSUER + "/token", data={"code": "synthetic-code"})
    assert len(calls) == 1
    assert "sensitive" not in str(caught.value)


@pytest.mark.asyncio
async def test_refresh_retains_old_refresh_only_when_omitted(provider):
    from preloop.services.upstream_mcp_oauth import request_tokens

    http, routes, _ = provider
    routes[ISSUER + "/token"] = (200, {"access_token": "new-access"}, {})
    config = {
        "client_id": "synthetic",
        "refresh_token": "old-refresh",
        "expires_at": 1,
        "resource": RESOURCE,
        "token_endpoint": ISSUER + "/token",
    }
    updated = await request_tokens(config, http)
    assert updated["refresh_token"] == "old-refresh"
    assert "expires_at" not in updated
    routes[ISSUER + "/token"] = (
        200,
        {"access_token": "new-access", "refresh_token": ""},
        {},
    )
    with pytest.raises(OAuthError):
        await request_tokens(config, http)


def test_authorization_binds_scope_resource_redirect_and_s256():
    from urllib.parse import parse_qs, urlsplit
    from preloop.services.upstream_mcp_oauth import authorization_url

    url = authorization_url(
        {
            "authorization_endpoint": ISSUER + "/authorize",
            "client_id": "synthetic",
            "redirect_uri": "https://console.example.com/callback",
            "resource": RESOURCE,
            "scopes": ["read", "write"],
        },
        "synthetic-state",
        "synthetic-verifier",
    )
    params = parse_qs(urlsplit(url).query)
    assert params["scope"] == ["read write"]
    assert params["resource"] == [RESOURCE]
    assert params["code_challenge_method"] == ["S256"]
    assert "synthetic-verifier" not in url


def _gzip_provider(body: bytes):
    """Every route answers with the same gzip-encoded body, like a CDN would."""

    async def resolve(host, port):
        return ["93.184.216.34"]

    def handle(request):
        return httpx.Response(
            200,
            content=body,
            headers={
                "content-type": "application/json",
                "content-encoding": "gzip",
                "content-length": str(len(body)),
            },
        )

    return OAuthHTTP(transport=httpx.MockTransport(handle), resolver=resolve)


@pytest.mark.asyncio
async def test_gzip_encoded_metadata_is_decoded_once():
    """#2249: compressed metadata must not be decompressed a second time."""
    import gzip
    import json

    payload = {"resource": RESOURCE, "authorization_servers": [ISSUER]}
    http = _gzip_provider(gzip.compress(json.dumps(payload).encode()))
    response = await http.get(METADATA)
    assert response.json() == payload
    assert "content-encoding" not in response.headers
    token = await http.post(ISSUER + "/token", data={"code": "synthetic-code"})
    assert token == payload


@pytest.mark.asyncio
async def test_undecodable_body_is_oauth_error():
    http = _gzip_provider(b"not gzip at all")
    with pytest.raises(OAuthError, match="could not be decoded"):
        await http.get(METADATA)
    with pytest.raises(OAuthError, match="could not be decoded"):
        await http.post(ISSUER + "/token", data={"code": "synthetic-code"})


@pytest.mark.asyncio
async def test_transport_errors_still_reach_retry_logic(monkeypatch):
    """Only decode failures become OAuthError; network errors keep retrying."""
    from preloop.services.upstream_mcp_oauth import OAuthTokenError

    calls = []

    async def resolve(host, port):
        return ["93.184.216.34"]

    async def sleep(delay):
        pass

    def handle(request):
        calls.append(request)
        raise httpx.ConnectError("synthetic connect failure")

    monkeypatch.setattr("preloop.services.upstream_mcp_oauth.asyncio.sleep", sleep)
    http = OAuthHTTP(transport=httpx.MockTransport(handle), resolver=resolve)
    with pytest.raises(OAuthError, match="temporarily unavailable"):
        await http.get(METADATA)
    assert len(calls) == 3
    with pytest.raises(OAuthTokenError, match="Reconnect"):
        await http.post(ISSUER + "/token", data={"code": "synthetic-code"})
    assert len(calls) == 4


GOOGLE_RESOURCE = "https://calendar.mcp.example.com/mcp/v1"


def _google_provider(advertised: str):
    """Resource metadata advertising Google's issuer with or without a slash."""
    routes = {
        GOOGLE_RESOURCE: (401, {}, {}),
        "https://calendar.mcp.example.com/.well-known/oauth-protected-resource/mcp/v1": (
            200,
            {"resource": GOOGLE_RESOURCE, "authorization_servers": [advertised]},
            {},
        ),
        "https://accounts.google.com/.well-known/oauth-authorization-server": (
            200,
            {
                "issuer": "https://accounts.google.com",
                "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_endpoint": "https://oauth2.googleapis.com/token",
                "code_challenge_methods_supported": ["plain", "S256"],
            },
            {},
        ),
    }

    async def resolve(host, port):
        return ["93.184.216.34"]

    def handle(request):
        url = str(request.url.copy_with(host=request.headers["host"]))
        status, body, headers = routes.get(url, (404, {}, {}))
        return httpx.Response(status, json=body, headers=headers)

    return OAuthHTTP(transport=httpx.MockTransport(handle), resolver=resolve)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "config",
    [
        {},
        {"issuer": "https://accounts.google.com"},
        {"issuer": "https://accounts.google.com/"},
    ],
)
async def test_google_trailing_slash_issuer_is_mapped(config):
    http = _google_provider("https://accounts.google.com/")
    metadata = await discover(GOOGLE_RESOURCE, config, http)
    assert metadata["issuer"] == "https://accounts.google.com"


@pytest.mark.asyncio
async def test_trailing_slash_mismatch_still_fails_for_other_issuers(provider):
    http, routes, _ = provider
    routes[METADATA][1]["authorization_servers"] = [ISSUER + "/"]
    routes["https://identity.example.com/.well-known/openid-configuration/tenant"] = (
        routes[
            "https://identity.example.com/.well-known/oauth-authorization-server/tenant"
        ]
    )
    with pytest.raises(OAuthError, match="issuer mismatch"):
        await discover(RESOURCE, {}, http)
    with pytest.raises(OAuthError, match="contradicts"):
        await discover(RESOURCE, {"issuer": ISSUER}, http)


def _auth_params(config):
    from urllib.parse import parse_qs, urlsplit
    from preloop.services.upstream_mcp_oauth import authorization_url

    base = {
        "authorization_endpoint": ISSUER + "/authorize",
        "issuer": ISSUER,
        "client_id": "synthetic",
        "redirect_uri": "https://console.example.com/callback",
        "resource": RESOURCE,
    }
    url = authorization_url({**base, **config}, "synthetic-state", "verifier")
    return parse_qs(urlsplit(url).query)


def test_extra_authorization_params_are_sent():
    params = _auth_params(
        {"authorization_params": {"access_type": "offline", "prompt": "consent"}}
    )
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]
    assert params["state"] == ["synthetic-state"]


def test_google_defaults_to_offline_access_and_is_overridable():
    google = {"issuer": "https://accounts.google.com"}
    params = _auth_params(google)
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]
    params = _auth_params(
        {**google, "authorization_params": {"prompt": "select_account"}}
    )
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["select_account"]
    assert "access_type" not in _auth_params({})


@pytest.mark.parametrize(
    "value",
    [
        {"state": "x"},
        {"client_id": "x"},
        {"redirect_uri": "x"},
        {"code_challenge": "x"},
        {"code_challenge_method": "plain"},
        {"resource": "x"},
        {"scope": "x"},
        {"response_type": "token"},
        {"access_type": 1},
        {"": "x"},
        ["access_type"],
    ],
)
def test_protected_or_malformed_authorization_params_rejected(value):
    from preloop.models.schemas.mcp_server import MCPServerCreate
    from pydantic import ValidationError

    with pytest.raises(OAuthError):
        _auth_params({"authorization_params": value})
    with pytest.raises(ValidationError, match="authorization_params"):
        MCPServerCreate(
            name="s",
            url=RESOURCE,
            auth_type="oauth",
            auth_config={"authorization_params": value},
        )


def test_valid_authorization_params_pass_schema():
    from preloop.models.schemas.mcp_server import MCPServerCreate

    server = MCPServerCreate(
        name="s",
        url=RESOURCE,
        auth_type="oauth",
        auth_config={"authorization_params": {"access_type": "offline"}},
    )
    assert server.auth_config == {"authorization_params": {"access_type": "offline"}}


def test_authorization_params_are_public_config():
    """Not a secret: readable on GET and kept in the public auth_config."""
    from preloop.models.crud.upstream_mcp_oauth import public_auth_config
    from preloop.models.schemas.mcp_server import (
        merge_auth_config,
        redact_auth_config,
    )

    params = {"access_type": "offline", "prompt": "consent"}
    config = {"client_secret": "synthetic-secret", "authorization_params": params}
    redacted = redact_auth_config(config)
    assert redacted["authorization_params"] == params
    assert public_auth_config(config) == {"authorization_params": params}
    # A detail GET echoed back on save keeps the value unchanged.
    assert merge_auth_config(redacted, config) == config


@pytest.mark.asyncio
async def test_posthog_registration_with_additional_redirect(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """Accept the extra redirect returned by PostHog's registration endpoint."""
    import json
    from pathlib import Path

    from preloop.services.upstream_mcp_oauth import configure_client

    http, routes, _ = provider
    recorded = json.loads(
        (Path(__file__).parent / "fixtures/posthog_mcp_registration.json").read_text()
    )
    endpoint = "https://oauth.posthog.com/oauth/register/"
    routes[endpoint] = (201, recorded, {})
    redirect = "https://example.com/api/v1/mcp-servers/oauth/callback"
    config = await configure_client(
        {}, {"registration_endpoint": endpoint}, redirect, http
    )
    assert config["client_id"] == recorded["client_id"]
    assert config["redirect_uri"] == redirect
    assert config["token_endpoint_auth_method"] == "none"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch, field",
    [
        ({"client_id": ""}, "client_id"),
        ({"redirect_uris": ["https://other.example.com/callback"]}, "redirect_uris"),
        ({"redirect_uris": None}, "redirect_uris"),
        (
            {"token_endpoint_auth_method": "private_key_jwt"},
            "token_endpoint_auth_method",
        ),
        ({"token_endpoint_auth_method": "client_secret_post"}, "client_secret"),
        ({"client_secret": "unexpected-secret"}, "token_endpoint_auth_method"),
        ({"client_secret": 123}, "client_secret"),
    ],
)
async def test_invalid_registration_names_field(
    provider: tuple[OAuthHTTP, dict, list], patch: dict, field: str
) -> None:
    """Reject mismatched registration metadata without reflecting its values."""
    from preloop.services.upstream_mcp_oauth import configure_client

    http, routes, _ = provider
    endpoint = ISSUER + "/register"
    redirect = "https://example.com/callback"
    registered = {
        "client_id": "fixture-client",
        "redirect_uris": [redirect],
        "token_endpoint_auth_method": "none",
        **patch,
    }
    routes[endpoint] = (201, registered, {})
    with pytest.raises(OAuthError, match=field) as error:
        await configure_client({}, {"registration_endpoint": endpoint}, redirect, http)
    assert "unexpected-secret" not in str(error.value)


CALLBACK = "https://console.example.com/api/v1/mcp-servers/oauth/callback"
CLIENT_URL = CALLBACK.removesuffix("callback") + "client.json"
CLIENT_DOC = {
    "client_name": "Preloop",
    "client_id": CLIENT_URL,
    "redirect_uris": [CALLBACK],
    "token_endpoint_auth_method": "none",
}
CIMD_METADATA = {
    "client_id_metadata_document_supported": True,
    "token_endpoint_auth_methods_supported": ["none"],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("with_dcr", [True, False])
async def test_advertised_client_document_before_registration(
    provider: tuple[OAuthHTTP, dict, list],
    with_dcr: bool,
) -> None:
    """Use a verified document even when the provider also advertises registration."""
    from preloop.services.upstream_mcp_oauth import configure_client

    http, routes, requests = provider
    metadata = dict(CIMD_METADATA)
    if with_dcr:
        metadata["registration_endpoint"] = ISSUER + "/register"
        routes[ISSUER + "/register"] = (400, {"error": "invalid_redirect_uri"}, {})
    routes[CLIENT_URL] = (200, CLIENT_DOC, {})
    config = await configure_client({}, metadata, CALLBACK, http)
    assert config["client_id"] == CLIENT_URL
    assert config["redirect_uri"] == CALLBACK
    assert config["token_endpoint_auth_method"] == "none"
    assert [r.method for r in requests] == ["GET"]
    doc = requests[-1]
    assert doc.headers["host"] == "console.example.com"
    assert "authorization" not in doc.headers and "cookie" not in doc.headers


@pytest.mark.asyncio
async def test_unavailable_document_falls_back_and_explicit_client_takes_precedence(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """Fall back to registration when the document is missing. Reuse explicit IDs."""
    from preloop.services.upstream_mcp_oauth import configure_client

    http, routes, requests = provider
    metadata = {
        **CIMD_METADATA,
        "registration_endpoint": ISSUER + "/register",
        "token_endpoint_auth_methods_supported": ["none", "client_secret_basic"],
    }
    routes[ISSUER + "/register"] = (
        201,
        {"client_id": "dynamic", "redirect_uris": [CALLBACK]},
        {},
    )
    assert (await configure_client({}, metadata, CALLBACK, http))[
        "client_id"
    ] == "dynamic"
    explicit = await configure_client(
        {
            "client_id": "registered",
            "client_secret": "fixture",
            "token_endpoint_auth_method": "client_secret_basic",
        },
        metadata,
        CALLBACK,
        http,
    )
    assert explicit["client_id"] == "registered"
    assert explicit["token_endpoint_auth_method"] == "client_secret_basic"
    assert [r.method for r in requests] == ["GET", "POST"]


@pytest.mark.asyncio
async def test_providers_other_registration_failures_are_reported(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """An ambiguous failed registration is not retried through another method."""
    from preloop.services.upstream_mcp_oauth import configure_client

    http, routes, requests = provider
    metadata = {**CIMD_METADATA, "registration_endpoint": ISSUER + "/register"}
    routes[ISSUER + "/register"] = (500, {}, {})
    with pytest.raises(OAuthError, match="OAuth registration failed"):
        await configure_client({}, metadata, CALLBACK, http)
    assert [r.method for r in requests] == ["GET", "POST"]


@pytest.mark.asyncio
@pytest.mark.parametrize("with_dcr", [True, False])
@pytest.mark.parametrize(
    ("status", "document", "headers"),
    [
        (403, {}, {}),
        (302, {}, {"location": "https://login.example.com/"}),
        (200, {"login": "required"}, {}),
        (200, {**CLIENT_DOC, "client_id": "https://other.example.com/client.json"}, {}),
        (
            200,
            {**CLIENT_DOC, "redirect_uris": ["https://other.example.com/callback"]},
            {},
        ),
        (200, CLIENT_DOC, {"content-type": "text/html"}),
    ],
)
async def test_unavailable_document_keeps_registration_diagnostic(
    provider: tuple[OAuthHTTP, dict, list],
    with_dcr: bool,
    status: int,
    document: dict,
    headers: dict,
) -> None:
    """A protected panel or mismatched document leaves the original recovery path."""
    from preloop.services.upstream_mcp_oauth import configure_client

    http, routes, requests = provider
    metadata = dict(CIMD_METADATA)
    if with_dcr:
        metadata["registration_endpoint"] = ISSUER + "/register"
        routes[ISSUER + "/register"] = (400, {"error": "invalid_redirect_uri"}, {})
    routes[CLIENT_URL] = (status, document, headers)
    with pytest.raises(
        OAuthError,
        match="Register the Preloop callback URI"
        if with_dcr
        else "Configure a client_id",
    ):
        await configure_client({}, metadata, CALLBACK, http)
    assert [r.method for r in requests] == (["GET", "POST"] if with_dcr else ["GET"])


@pytest.mark.asyncio
async def test_client_metadata_requires_public_https(
    provider: tuple[OAuthHTTP, dict, list],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A local network exception for upstream providers cannot publish client metadata."""
    from preloop.services.upstream_mcp_oauth import configure_client

    http, _, requests = provider
    with pytest.raises(OAuthError, match="Configure a client_id"):
        await configure_client(
            {}, CIMD_METADATA, CALLBACK.replace("https:", "http:"), http
        )

    async def resolve_private(host: str, port: int) -> list[str]:
        return ["10.0.0.2"]

    monkeypatch.setenv("MCP_OAUTH_ALLOWED_CIDRS", "10.0.0.0/8")
    http.resolver = resolve_private
    with pytest.raises(OAuthError, match="Configure a client_id"):
        await configure_client({}, CIMD_METADATA, CALLBACK, http)
    assert not requests


@pytest.mark.parametrize("advertised", [True, False])
def test_custom_url_probe(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    provider: tuple[OAuthHTTP, dict, list],
    advertised: bool,
) -> None:
    """The form and sign-in use the same validated upstream metadata."""
    from preloop.api.endpoints import mcp_servers

    http, routes, requests = provider
    if not advertised:
        routes.clear()
    monkeypatch.setattr(mcp_servers, "OAuthHTTP", lambda: http)
    response = client.post("/api/v1/mcp-servers/probe-auth", json={"url": RESOURCE})
    assert response.status_code == 200 and response.json() == {"oauth": advertised}
    assert requests and all("authorization" not in req.headers for req in requests)


def test_auth_probe_requires_create_permission(client: TestClient) -> None:
    """Deny a caller without create permission before contacting an upstream."""
    from unittest.mock import patch
    from fastapi import HTTPException
    from preloop.api.endpoints import mcp_servers

    with (
        patch.object(
            mcp_servers, "ensure_permission_in_oss", side_effect=HTTPException(403)
        ),
        patch.object(mcp_servers, "discover") as discover_metadata,
    ):
        response = client.post("/api/v1/mcp-servers/probe-auth", json={"url": RESOURCE})
    assert response.status_code == 403
    discover_metadata.assert_not_called()


def test_catalog_oauth_discovers_tools(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replay the catalog challenge, then exchange a code and scan a local MCP peer."""
    import base64
    import hashlib
    import json
    from contextlib import nullcontext
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    from preloop.api.auth.jwt import create_access_token, user_auth_generation
    from preloop.api.endpoints import mcp_servers
    from tests.services.test_mcp_outbound_protocol import Peer, install_peer

    fixture = Path(__file__).parent / "fixtures" / "inngest_mcp_discovery.json"
    responses = json.loads(fixture.read_text())
    origin = "https://api.inngest.com"
    resource = origin + "/mcp"
    challenge = responses[resource]["headers"]["www-authenticate"]
    expected = challenge.split('scope="')[1].removesuffix('"')
    seen: list[str] = []
    exchanges: list[dict[str, list[str]]] = []

    async def resolve(host: str, port: int) -> list[str]:
        """Keep discovery entirely on the mock transport."""
        return ["93.184.216.34"]

    def handle(request: httpx.Request) -> httpx.Response:
        """Serve the recorded metadata and a synthetic public-client token."""
        assert "authorization" not in request.headers
        url = str(request.url.copy_with(host=request.headers["host"]))
        if url == origin + "/oauth/token":
            assert request.method == "POST"
            exchanges.append(parse_qs(request.content.decode()))
            return httpx.Response(
                200,
                json={
                    "access_token": "fixture-grant",
                    "token_type": "Bearer",
                    "scope": expected,
                    "expires_in": 3600,
                },
            )
        assert request.method == "GET"
        seen.append(url)
        if url == CLIENT_URL:
            return httpx.Response(200, json=mcp_servers.mcp_oauth_client_metadata())
        r = responses[url]
        return httpx.Response(r["status"], headers=r["headers"], content=r["body"])

    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    http = OAuthHTTP(transport=httpx.MockTransport(handle), resolver=resolve)
    monkeypatch.setattr(mcp_servers, "OAuthHTTP", lambda: http)
    # Runtime credential lookup must see the callback's uncommitted test transaction.
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory",
        lambda: lambda: nullcontext(db_session),
    )
    peer = Peer()
    install_peer(monkeypatch, peer)
    client.headers["Authorization"] = "Bearer " + create_access_token(
        {"sub": str(test_user.id)},
        auth_generation=user_auth_generation(test_user),
        auth_context={
            "amr": ["password"],
            "auth_account_id": str(test_user.account_id),
            "nsg": 0,
        },
    )
    created = client.post(
        "/api/v1/mcp-servers",
        json={"name": "Example", "url": resource, "auth_type": "oauth"},
    )
    assert created.status_code == 201
    server = "/api/v1/mcp-servers/" + created.json()["id"]
    ticket = client.post(server + "/oauth/authorize-token").json()["authorize_token"]
    consent = client.get(
        server + "/oauth/authorize", params={"code": ticket}, follow_redirects=False
    )
    assert consent.status_code == 302
    redirect = urlsplit(consent.headers["location"])
    assert redirect._replace(query="").geturl() == origin + "/oauth/authorize"
    query = parse_qs(redirect.query)
    assert query["resource"] == [resource]
    assert query["client_id"] == [CLIENT_URL]
    assert query["redirect_uri"] == [CALLBACK]
    assert query["code_challenge_method"] == ["S256"]
    outcomes = responses[origin + "/oauth/authorize"]
    result = outcomes["with_challenge_scope" if "scope" in query else "without_scope"]
    assert result["status"] == 302, result
    assert query["scope"] == [expected]
    assert seen == [
        resource,
        origin + "/.well-known/oauth-protected-resource/mcp",
        origin + "/.well-known/oauth-authorization-server",
        CLIENT_URL,
    ]

    callback = client.get(
        "https://testserver/api/v1/mcp-servers/oauth/callback",
        params={"code": "fixture-code", "state": query["state"][0], "iss": origin},
        follow_redirects=False,
    )
    assert callback.status_code == 302
    assert callback.headers["location"].endswith("setup_mcp=success")
    [form] = exchanges
    assert form["grant_type"] == ["authorization_code"]
    assert form["code"] == ["fixture-code"]
    for key in ("client_id", "redirect_uri", "resource"):
        assert form[key] == query[key]
    digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
    assert query["code_challenge"] == [
        base64.urlsafe_b64encode(digest).decode().rstrip("=")
    ]
    assert client.get(server).json()["connection_state"] == "connected"
    assert "tools/list" in peer.methods
    assert all(
        headers.get("authorization") == "Bearer fixture-grant"
        for method, _, headers in peer.calls
        if method == "tools/list"
    )
    assert [tool["name"] for tool in client.get(server + "/tools").json()] == ["echo"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header", "configured", "expected"),
    [
        ('Bearer scope="read write"', {}, "read write"),
        ('Basic realm="example", BEARER Scope="read"', {}, "read"),
        ('Bearer scope="read write"', {"scope": "read"}, "read"),
        ('Bearer scope="read write"', {"scopes": ["write"]}, "write"),
        ('Bearer scope="read write"', {"scope": ""}, None),
        ('Basic scope="write"', {}, None),
        ('Bearer realm="example", Basic scope="write"', {}, None),
        ('Bearer error_description="failed, scope=write"', {}, None),
        ('Bearer scope="read admin"', {}, None),
        ('Bearer scope="read", scope="write"', {}, None),
        ('Bearer scope="read  write"', {}, None),
        ('Bearer scope="read', {}, None),
    ],
)
async def test_only_default_to_valid_bearer_scope(
    provider: tuple[OAuthHTTP, dict, list],
    header: str,
    configured: dict[str, object],
    expected: str | None,
) -> None:
    """Keep configured grants and ignore ambiguous or unrelated challenges."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.services.upstream_mcp_oauth import authorization_url, configure_client

    http, routes, _ = provider
    routes[RESOURCE][2]["WWW-Authenticate"] = header
    routes[METADATA][1]["scopes_supported"] = ["read", "write"]
    metadata = await discover(RESOURCE, {}, http)
    config = await configure_client(
        {"client_id": "explicit", **configured}, metadata, CALLBACK, http
    )
    query = parse_qs(urlsplit(authorization_url(config, "state", "verifier")).query)
    assert query.get("scope") == ([expected] if expected else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("appended", [False, True])
async def test_openid_fallback_order(
    provider: tuple[OAuthHTTP, dict, list], appended: bool
) -> None:
    """Try path insertion before path appending on the selected issuer host."""
    http, routes, requests = provider
    base = "https://identity.example.com/.well-known/"
    oauth = base + "oauth-authorization-server/tenant"
    inserted = base + "openid-configuration/tenant"
    suffix = ISSUER + "/.well-known/openid-configuration"
    routes[suffix if appended else inserted] = routes.pop(oauth)
    assert (await discover(RESOURCE, {}, http))["issuer"] == ISSUER
    assert [str(r.url.copy_with(host=r.headers["host"])) for r in requests[2:]] == [
        oauth,
        inserted,
        *([suffix] if appended else []),
    ]


@pytest.mark.asyncio
async def test_no_metadata_lists_all_locations(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """Differentiate absent issuer metadata from an issuer mismatch."""
    http, routes, _ = provider
    routes.pop(
        "https://identity.example.com/.well-known/oauth-authorization-server/tenant"
    )
    with pytest.raises(OAuthError, match="No authorization server metadata") as exc:
        await discover(RESOURCE, {}, http)
    for path in [
        "/.well-known/oauth-authorization-server/{path}",
        "/.well-known/openid-configuration/{path}",
        "/{path}/.well-known/openid-configuration",
    ]:
        assert path in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field",
    [
        "resource",
        "authorization_servers",
        "issuer",
        "authorization_endpoint",
        "token_endpoint",
    ],
)
async def test_discovery_names_missing_field(
    provider: tuple[OAuthHTTP, dict, list], field: str
) -> None:
    """Do not show a generic URL error for missing metadata fields."""
    http, routes, _ = provider
    for _, body, _ in routes.values():
        body.pop(field, None)
    with pytest.raises(OAuthError, match="missing " + field):
        await discover(RESOURCE, {}, http)


@pytest.mark.asyncio
async def test_dns_failure_does_not_disclose_the_transport_url() -> None:
    """An unresolvable custom hostname never returns an HTTP challenge."""
    import socket

    async def unresolved(host: str, port: int) -> list[str]:
        raise socket.gaierror(socket.EAI_NONAME, host)

    with pytest.raises(OAuthError, match="resolve") as exc:
        await discover(RESOURCE + "?value=private", {}, OAuthHTTP(resolver=unresolved))
    assert "private" not in str(exc.value) and "example.com" not in str(exc.value)


@pytest.mark.asyncio
async def test_root_issuer_falls_back_to_openid_once(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """A separate origin issuer has only two distinct discovery locations."""
    http, routes, requests = provider
    issuer = "https://login.example.com"
    routes[METADATA][1]["authorization_servers"] = [issuer]
    routes[issuer + "/.well-known/openid-configuration"] = (
        200,
        {
            "issuer": issuer,
            "authorization_endpoint": issuer + "/authorize",
            "token_endpoint": issuer + "/token",
        },
        {},
    )
    assert (await discover(RESOURCE, {}, http))["issuer"] == issuer
    assert [r.url.path for r in requests[2:]] == [
        "/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration",
    ]


@pytest.mark.asyncio
async def test_absent_metadata_uses_only_query_free_locations(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """Probe the exact transport once and keep query values out of diagnostics."""
    http, routes, requests = provider
    routes.clear()
    with pytest.raises(OAuthError, match="No metadata found") as exc:
        await discover(RESOURCE + "?value=private", {}, http)
    assert "private" not in str(exc.value)
    assert all(not r.url.query for r in requests[1:])
    assert [r.url.path for r in requests[1:]] == [
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-authorization-server/mcp",
        "/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration/mcp",
        "/mcp/.well-known/openid-configuration",
        "/.well-known/openid-configuration",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/"])
async def test_vercel_oauth(
    provider: tuple[OAuthHTTP, dict, list], suffix: str
) -> None:
    """Replay discovery and registration without contacting the provider."""
    import json
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    from preloop.services.upstream_mcp_oauth import (
        OAuthRedirectRejectedError,
        authorization_url,
        configure_client,
    )

    fixture = Path(__file__).parent / "fixtures" / "vercel_mcp_oauth.json"
    data = json.loads(fixture.read_text())
    http, routes, requests = provider
    origin = "https://mcp.vercel.com"
    issuer = "https://vercel.com"
    challenge = data["challenge"]
    routes[origin + suffix] = (
        challenge["status"],
        {},
        {"www-authenticate": challenge["www-authenticate"]},
    )
    routes[origin + "/.well-known/oauth-protected-resource"] = (
        200,
        data["resource"],
        {},
    )
    routes[issuer + "/.well-known/oauth-authorization-server"] = (
        200,
        data["issuer"],
        {},
    )
    routes[CLIENT_URL] = (200, CLIENT_DOC, {})
    refusal = data["registration"]
    routes[data["issuer"]["registration_endpoint"]] = (
        refusal["status"],
        refusal["body"],
        {},
    )

    metadata = await discover(origin + suffix, {}, http)
    config = await configure_client({}, metadata, CALLBACK, http)
    redirect = urlsplit(authorization_url(config, "state", "verifier"))
    params = parse_qs(redirect.query)
    assert redirect._replace(query="").geturl() == issuer + "/oauth/authorize"
    assert params["client_id"] == [CLIENT_URL]
    assert params["resource"] == [origin + "/"]
    assert params["code_challenge_method"] == ["S256"]
    assert "response_mode" not in params and "scope" not in params
    assert all(r.method == "GET" for r in requests)
    del routes[CLIENT_URL]
    with pytest.raises(OAuthRedirectRejectedError):
        await configure_client({}, metadata, CALLBACK, http)


@pytest.mark.asyncio
async def test_resource_slash_is_significant_for_non_root_paths(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """Keep distinct path audiences separate, even with a challenge."""
    http, routes, _ = provider
    routes[METADATA][1]["resource"] = RESOURCE + "/"
    with pytest.raises(OAuthError, match="does not match"):
        await discover(RESOURCE, {}, http)


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/"])
async def test_affonso_oauth(
    provider: tuple[OAuthHTTP, dict, list], suffix: str
) -> None:
    """Replay both transport spellings and verify the exact token audience."""
    import json
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    from preloop.services.upstream_mcp_oauth import (
        authorization_url,
        configure_client,
        request_tokens,
    )

    fixture = Path(__file__).parent / "fixtures" / "affonso_mcp_oauth.json"
    data = json.loads(fixture.read_text())
    http, routes, requests = provider
    origin = "https://api.affonso.io"
    endpoint = origin + "/mcp"
    redirect = data["redirect"]
    routes[endpoint + "/"] = (
        redirect["status"],
        {},
        {"location": redirect["location"]},
    )
    routes[origin + "/.well-known/oauth-protected-resource/mcp"] = routes[
        endpoint + "/"
    ]
    routes[endpoint] = (data["get"]["status"], {}, {})
    post = data["post"]
    routes["POST", endpoint] = (
        post["status"],
        {},
        {"www-authenticate": post["www-authenticate"]},
    )
    routes[origin + "/.well-known/oauth-protected-resource"] = (
        200,
        data["resource"],
        {},
    )
    routes[origin + "/.well-known/oauth-authorization-server"] = (
        200,
        data["issuer"],
        {},
    )
    metadata = await discover(endpoint + suffix, {}, http)
    assert metadata["server_url"] == endpoint
    assert [(r.method, r.url.path) for r in requests] == [
        *([("GET", "/mcp/")] if suffix else []),
        ("GET", "/mcp"),
        ("POST", "/mcp"),
        ("GET", "/.well-known/oauth-protected-resource"),
        ("GET", "/.well-known/oauth-authorization-server"),
    ]
    assert all(r.headers["host"] == "api.affonso.io" for r in requests)
    assert all("authorization" not in r.headers for r in requests)
    config = await configure_client({"client_id": "sample"}, metadata, CALLBACK, http)
    query = parse_qs(urlsplit(authorization_url(config, "state", "verifier")).query)
    assert query["resource"] == [origin]
    routes[config["token_endpoint"]] = (200, {"access_token": "fixture"}, {})
    await request_tokens(config, http, code="example", verifier="verifier")
    assert parse_qs(requests[-1].content.decode())["resource"] == [origin]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 301])
async def test_root_metadata_after_path_lookup(
    provider: tuple[OAuthHTTP, dict, list], status: int
) -> None:
    """Try root metadata after a missing path or blocked cross-origin redirect."""
    http, routes, requests = provider
    routes[RESOURCE] = (401, {}, {})
    routes[METADATA] = (status, {}, {"location": "https://other.example.com/"})
    routes[ROOT_METADATA] = (
        200,
        {"resource": ORIGIN, "authorization_servers": [ISSUER]},
        {},
    )
    assert (await discover(RESOURCE, {}, http))["resource"] == ORIGIN
    assert [r.url.path for r in requests[:3]] == [
        "/mcp",
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-protected-resource",
    ]
    assert all(r.headers["host"] != "other.example.com" for r in requests)


@pytest.mark.asyncio
async def test_challenged_parent_resource_after_slash_retry(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """Keep the transport query and accept a complete parent path segment."""
    http, routes, requests = provider
    endpoint = RESOURCE + "/tools"
    routes[endpoint + "/?split=true"] = (200, {}, {})
    routes[endpoint + "?split=true"] = routes.pop(RESOURCE)
    result = await discover(endpoint + "/?split=true", {}, http)
    assert result["server_url"] == endpoint + "?split=true"
    assert result["resource"] == RESOURCE
    assert [r.url.query for r in requests] == [b"split=true", b"split=true", b"", b""]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("location", "advertised"),
    [
        (ROOT_METADATA, "https://other.example.com"),
        (ROOT_METADATA + "/other", ORIGIN + "/other"),
        (ROOT_METADATA + "/mc", ORIGIN + "/mc"),
        (ROOT_METADATA, RESOURCE + "/"),
        (ROOT_METADATA, RESOURCE + "/other"),
        (ROOT_METADATA, RESOURCE + "?extra=true"),
        (ROOT_METADATA, RESOURCE + "#fragment"),
        (ROOT_METADATA, ORIGIN + ":8443/mcp"),
        (ROOT_METADATA, "http://resource.example.com/mcp"),
        (ROOT_METADATA, "https://other.example.com/mcp"),
        (ROOT_METADATA, "https://[invalid"),
        (ROOT_METADATA + "-other", RESOURCE),
        (METADATA, ORIGIN),
        (ORIGIN + "/metadata", RESOURCE),
        (
            "https://other.example.com/.well-known/oauth-protected-resource/mcp",
            RESOURCE,
        ),
        (METADATA + "?extra=true", RESOURCE),
    ],
)
async def test_resource_must_match_metadata_url_and_endpoint(
    provider: tuple[OAuthHTTP, dict, list], location: str, advertised: str
) -> None:
    """Reject unrelated audiences before contacting an issuer."""
    http, routes, requests = provider
    routes[RESOURCE] = (
        401,
        {},
        {"www-authenticate": f'Bearer resource_metadata="{location}"'},
    )
    routes[location] = (
        200,
        {"resource": advertised, "authorization_servers": [ISSUER]},
        {},
    )
    with pytest.raises(OAuthError, match="does not match"):
        await discover(RESOURCE, {}, http)
    assert len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suffix", "audience"),
    [
        ("", RESOURCE),
        ("/", RESOURCE + "/"),
        ("?mode=split", RESOURCE + "?mode=split"),
        ("", "https://RESOURCE.example.com:443/mcp"),
    ],
)
async def test_root_challenge_exact_endpoint(
    provider: tuple[OAuthHTTP, dict, list], suffix: str, audience: str
) -> None:
    """Root discovery can identify the transport itself, including its query."""
    http, routes, _ = provider
    routes[RESOURCE + suffix] = (
        401,
        {},
        {"www-authenticate": f'Bearer resource_metadata="{ROOT_METADATA}"'},
    )
    routes[ROOT_METADATA] = (
        200,
        {"resource": audience, "authorization_servers": [ISSUER]},
        {},
    )
    result = await discover(RESOURCE + suffix, {}, http)
    assert result["resource"] == audience
    assert result["server_url"] == RESOURCE + suffix


@pytest.mark.asyncio
async def test_resource_matches_final_metadata_location(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """A same-origin redirect cannot lend its original URL to another document."""
    http, routes, _ = provider
    routes[ROOT_METADATA] = routes[METADATA]
    routes[METADATA] = (302, {}, {"location": ROOT_METADATA})
    assert (await discover(RESOURCE, {}, http))["resource"] == RESOURCE
    routes[RESOURCE + "/child"] = routes[RESOURCE]
    with pytest.raises(OAuthError, match="does not match"):
        await discover(RESOURCE + "/child", {}, http)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target",
    ["https://other.example.com", ORIGIN + ":8443", "http://resource.example.com"],
)
async def test_explicit_metadata_redirect_cannot_change_origin(
    provider: tuple[OAuthHTTP, dict, list], target: str
) -> None:
    """Do not send a request to a changed host, port or scheme."""
    http, routes, requests = provider
    routes[METADATA] = (302, {}, {"location": target})
    with pytest.raises(OAuthError):
        await discover(RESOURCE, {}, http)
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_slash_retry_without_challenge_keeps_original_transport(
    provider: tuple[OAuthHTTP, dict, list],
) -> None:
    """A second redirect cannot change the URL or trigger another retry."""
    http, routes, requests = provider
    routes[RESOURCE + "/"] = routes[RESOURCE] = (
        301,
        {},
        {"location": "https://other.example.com"},
    )
    metadata = await discover(RESOURCE + "/", {}, http)
    assert metadata["server_url"] == RESOURCE + "/"
    assert [r.url.path for r in requests[:3]] == [
        "/mcp/",
        "/mcp",
        "/.well-known/oauth-protected-resource/mcp",
    ]
    assert len(requests) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/"])
async def test_same_origin_redirect_to_slash_root_metadata(
    provider: tuple[OAuthHTTP, dict, list], suffix: str
) -> None:
    """Host case and the default HTTPS port do not change the redirect origin."""
    http, routes, requests = provider
    target = "https://RESOURCE.example.com:443/.well-known/oauth-protected-resource/"
    routes[METADATA] = (302, {}, {"location": target})
    routes[ROOT_METADATA + "/"] = (
        200,
        {"resource": ORIGIN + suffix, "authorization_servers": [ISSUER]},
        {},
    )
    result = await discover(RESOURCE, {}, http)
    assert result["resource"] == ORIGIN + suffix
    assert requests[2].url.path == "/.well-known/oauth-protected-resource/"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metadata_query", "audience_query", "valid"),
    [
        ("?split=true", "?split=true", True),
        ("", "?split=true", True),
        ("?split=true", "", False),
        ("?split=false", "?split=false", False),
    ],
)
async def test_challenged_resource_query_binding(
    provider: tuple[OAuthHTTP, dict, list],
    metadata_query: str,
    audience_query: str,
    valid: bool,
) -> None:
    """An exact endpoint audience does not require a query on the metadata URL."""
    http, routes, _ = provider
    endpoint = RESOURCE + "?split=true"
    location = METADATA + metadata_query
    routes[endpoint] = (
        401,
        {},
        {"www-authenticate": f'Bearer resource_metadata="{location}"'},
    )
    routes[location] = (
        200,
        {"resource": RESOURCE + audience_query, "authorization_servers": [ISSUER]},
        {},
    )
    if valid:
        assert (await discover(endpoint, {}, http))["resource"] == endpoint
    else:
        with pytest.raises(OAuthError, match="does not match"):
            await discover(endpoint, {}, http)
