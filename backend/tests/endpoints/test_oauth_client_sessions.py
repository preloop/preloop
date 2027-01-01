"""Which OAuth client receives which kind of token, and when PKCE is needed.

These run the real consent, token and registration routes against the test
database. The stored authorization code decides the outcome, never the fields
of the token request.
"""

import base64
import hashlib
import time
from typing import Any, Iterator
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import decode_token
from preloop.api.endpoints.oauth_consent import router as consent_router
from preloop.api.endpoints.oauth_server import router as oauth_router
from preloop.models import models
from preloop.models.crud import crud_cli_session
from preloop.models.crud.oauth_mcp_client import crud_oauth_mcp_client
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_auth_code
from preloop.models.models.user import User
from preloop.services.oauth_provider import PreloopOAuthProvider

VERIFIER = "v" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest())
    .rstrip(b"=")
    .decode()
)
APP_CALLBACK = "https://app.example.test/callback"
CLI_CALLBACK = "http://127.0.0.1:53112/callback"
CLI_MANUAL = "urn:ietf:wg:oauth:2.0:oob"


class _NoCloseSession:
    """Hand the shared test session to code that closes what it opens."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def close(self) -> None:
        """Keep the per-test transaction open."""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    """Serve the OAuth routes on the test transaction."""
    app = FastAPI()
    app.include_router(oauth_router)
    app.include_router(consent_router)
    shared = _NoCloseSession(db_session)
    with (
        patch(
            "preloop.models.db.session.get_db_session",
            side_effect=lambda: iter([shared]),
        ),
        patch(
            "preloop.api.endpoints.oauth_consent.get_db_session",
            side_effect=lambda: iter([shared]),
        ),
        patch("preloop.services.oauth_provider._get_db", return_value=shared),
    ):
        yield TestClient(app, follow_redirects=False)


def _register(client: TestClient, **metadata: Any) -> dict[str, Any]:
    """Register a client the way an MCP client does."""
    response = client.post(
        "/oauth/register",
        json={"client_name": "App", "redirect_uris": [APP_CALLBACK], **metadata},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _store_code(
    db: Session,
    user: User,
    *,
    client_id: str,
    redirect_uri: str,
    code_challenge: str = "",
) -> str:
    """Store a code directly, as one approved before an upgrade would be."""
    code = f"code-{client_id}-{code_challenge[:4]}"
    crud_oauth_mcp_auth_code.create(
        db,
        code=code,
        client_id=client_id,
        user_id=user.id,
        account_id=user.account_id,
        redirect_uri=redirect_uri,
        redirect_uri_provided_explicitly=True,
        code_challenge=code_challenge,
        scopes=["mcp"],
        auth_context={
            "amr": ["password"],
            "auth_account_id": str(user.account_id),
            "nsg": user.non_sso_auth_generation,
        },
        auth_generation=user.auth_generation,
        expires_at=time.time() + 300,
    )
    return code


def _exchange(client: TestClient, code: str, redirect_uri: str, **fields: str) -> Any:
    """Exchange a code; extra fields are added to the form."""
    return client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            **fields,
        },
    )


@pytest.mark.parametrize("send_client_id", [True, False])
def test_registered_client_without_pkce_gets_no_token(
    client: TestClient, db_session: Session, test_user: User, send_client_id: bool
) -> None:
    """A code stored without a challenge is refused for any registered client."""
    app = _register(client)
    code = _store_code(
        db_session, test_user, client_id=app["client_id"], redirect_uri=APP_CALLBACK
    )

    fields = {"client_id": app["client_id"]} if send_client_id else {}
    response = _exchange(client, code, APP_CALLBACK, **fields)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert "PKCE" in response.json()["error_description"]
    assert crud_cli_session.list_active(db_session, user_id=test_user.id) == []


def test_naming_the_cli_at_exchange_does_not_find_another_clients_code(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """The client in the token request never replaces the stored one."""
    app = _register(client)
    code = _store_code(
        db_session, test_user, client_id=app["client_id"], redirect_uri=APP_CALLBACK
    )

    response = _exchange(client, code, APP_CALLBACK, client_id="cli")

    assert response.status_code == 400
    assert crud_cli_session.list_active(db_session, user_id=test_user.id) == []


@pytest.mark.parametrize("send_client_id", [True, False])
def test_registered_client_with_pkce_gets_opaque_tokens(
    client: TestClient, db_session: Session, test_user: User, send_client_id: bool
) -> None:
    """Connected MCP clients keep working, including those that omit client_id."""
    app = _register(client)
    code = _store_code(
        db_session,
        test_user,
        client_id=app["client_id"],
        redirect_uri=APP_CALLBACK,
        code_challenge=CHALLENGE,
    )

    fields = {"client_id": app["client_id"]} if send_client_id else {}
    response = _exchange(client, code, APP_CALLBACK, code_verifier=VERIFIER, **fields)

    assert response.status_code == 200, response.text
    assert "." not in response.json()["access_token"]
    assert crud_cli_session.list_active(db_session, user_id=test_user.id) == []


@pytest.mark.parametrize("redirect_uri", [CLI_CALLBACK, CLI_MANUAL])
@pytest.mark.parametrize("send_client_id", [True, False])
def test_released_cli_login_still_gets_a_session(
    client: TestClient,
    db_session: Session,
    test_user: User,
    redirect_uri: str,
    send_client_id: bool,
) -> None:
    """Released command line clients send no PKCE and no client_id here."""
    code = _store_code(
        db_session, test_user, client_id="cli", redirect_uri=redirect_uri
    )

    fields = {"client_id": "cli"} if send_client_id else {}
    response = _exchange(client, code, redirect_uri, **fields)

    assert response.status_code == 200, response.text
    assert decode_token(response.json()["refresh_token"]).sid is not None


def test_authorize_returns_the_pkce_error_to_the_registered_address(
    client: TestClient,
) -> None:
    """The client learns what is missing and keeps its state."""
    app = _register(client)

    response = client.get(
        "/oauth/authorize",
        params={
            "client_id": app["client_id"],
            "redirect_uri": APP_CALLBACK,
            "state": "s1",
        },
    )

    assert response.status_code == 302
    target = urlsplit(response.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == APP_CALLBACK
    query = parse_qs(target.query)
    assert query["error"] == ["invalid_request"]
    assert "code_challenge" in query["error_description"][0]
    assert query["state"] == ["s1"]


@pytest.mark.parametrize("known", [True, False])
def test_authorize_never_redirects_an_error_to_an_unregistered_address(
    client: TestClient, known: bool
) -> None:
    """An address that was not registered is answered here, not visited."""
    client_id = _register(client)["client_id"] if known else "unknown"

    response = client.get(
        "/oauth/authorize",
        params={"client_id": client_id, "redirect_uri": "https://other.test/cb"},
    )

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"


def test_authorize_refuses_a_challenge_method_other_than_s256(
    client: TestClient,
) -> None:
    """Only S256 is checked at exchange, so only S256 is accepted here."""
    app = _register(client)

    response = client.get(
        "/oauth/authorize",
        params={
            "client_id": app["client_id"],
            "redirect_uri": APP_CALLBACK,
            "code_challenge": VERIFIER,
            "code_challenge_method": "plain",
        },
    )

    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["error"] == ["invalid_request"]
    assert "S256" in query["error_description"][0]


@pytest.mark.parametrize("method", ["S256", ""])
def test_authorize_continues_to_consent_with_pkce(
    client: TestClient, method: str
) -> None:
    """A challenge without a method keeps working as S256."""
    app = _register(client)

    response = client.get(
        "/oauth/authorize",
        params={
            "client_id": app["client_id"],
            "redirect_uri": APP_CALLBACK,
            "code_challenge": CHALLENGE,
            "code_challenge_method": method,
        },
    )

    assert response.status_code == 302
    assert response.headers["location"].startswith("/mcp/authorize/consent?")


@pytest.mark.parametrize("client_id", ["cli", ""])
def test_authorize_continues_to_consent_for_the_cli(
    client: TestClient, client_id: str
) -> None:
    """The command line login keeps starting without PKCE."""
    response = client.get(
        "/oauth/authorize",
        params={"client_id": client_id, "redirect_uri": CLI_CALLBACK, "state": "s"},
    )

    assert response.status_code == 302
    assert response.headers["location"].startswith("/mcp/authorize/consent?")


def test_consent_page_and_form_require_pkce(client: TestClient) -> None:
    """Opening the consent page directly does not skip the check."""
    app = _register(client)
    request = {"client_id": app["client_id"], "redirect_uri": APP_CALLBACK}

    page = client.get("/mcp/authorize/consent", params=request)
    form = client.post(
        "/mcp/authorize/consent", data={**request, "username": "u", "password": "p"}
    )

    for response in (page, form):
        assert response.status_code == 400
        assert "code_challenge" in response.text


def test_no_code_is_stored_for_another_client_without_pkce(
    client: TestClient, test_user: User
) -> None:
    """Every consent route creates its code here, so none can skip the check."""
    with pytest.raises(ValueError, match="code_challenge"):
        PreloopOAuthProvider(
            base_url="http://localhost:8000"
        ).create_authorization_code_for_user(
            client_id="preloop_app",
            user_id=test_user.id,
            account_id=test_user.account_id,
            redirect_uri=APP_CALLBACK,
            redirect_uri_provided_explicitly=True,
            code_challenge="",
            scopes=[],
        )


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://127.0.0.1:3000/app/landing",
        "http://localhost:3000/callback?next=elsewhere",
        "https://localhost:3000/callback",
        "http://localhost/callback",
        "http://app.example.test/callback",
        "http://127.0.0.1.example.test:80/callback",
        "http://127.0.0.1:0/callback",
    ],
)
def test_cli_client_only_returns_to_the_cli_callback(
    client: TestClient, redirect_uri: str
) -> None:
    """Another app cannot use the command line client with its own address."""
    response = client.get(
        "/mcp/authorize/consent",
        params={"client_id": "cli", "redirect_uri": redirect_uri},
    )

    assert response.status_code == 400


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_cli_client_returns_to_loopback_callback(client: TestClient, host: str) -> None:
    """Every loopback spelling of the released callback stays accepted."""
    response = client.get(
        "/mcp/authorize/consent",
        params={"client_id": "cli", "redirect_uri": f"http://{host}:53112/callback"},
    )

    assert response.status_code == 307


def test_the_cli_client_id_cannot_be_registered(
    client: TestClient, db_session: Session
) -> None:
    """A requested id is ignored, and storage refuses the reserved one."""
    assert _register(client, client_id="cli")["client_id"] != "cli"
    with pytest.raises(ValueError, match="reserved"):
        crud_oauth_mcp_client.create(
            db_session, obj_in={"client_id": "cli", "redirect_uris": [APP_CALLBACK]}
        )
    assert crud_oauth_mcp_client.get_by_client_id(db_session, client_id="cli") is None


def test_metadata_says_pkce_is_required(client: TestClient) -> None:
    """Clients can discover the requirement."""
    body = client.get("/.well-known/oauth-authorization-server").json()

    assert body["code_challenge_methods_supported"] == ["S256"]
    assert body["require_pkce"] is True
    assert body["token_endpoint_auth_methods_supported"] == [
        "client_secret_post",
        "client_secret_basic",
        "none",
    ]


def _with_pkce(client: TestClient, db: Session, user: User, app: dict, **send: Any):
    """Exchange a PKCE code of a registered client; return it for a refresh."""
    code = _store_code(
        db,
        user,
        client_id=app["client_id"],
        redirect_uri=APP_CALLBACK,
        code_challenge=CHALLENGE,
    )
    headers = send.pop("headers", {})
    return client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": APP_CALLBACK,
            "code_verifier": VERIFIER,
            **send,
        },
        headers=headers,
    )


def _renew(client: TestClient, token: str, **fields: str) -> Any:
    return client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": token, **fields},
    )


def test_public_client_works_with_and_without_its_secret(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """Registration issues a secret to everyone; sending it is optional."""
    app = _register(client)

    first = _with_pkce(client, db_session, test_user, app)
    assert first.status_code == 200, first.text
    second = _renew(
        client, first.json()["refresh_token"], client_secret=app["client_secret"]
    )
    assert second.status_code == 200, second.text
    assert _renew(client, second.json()["refresh_token"]).status_code == 200


def test_a_wrong_secret_is_refused_and_uses_nothing_up(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """The same code and refresh token still work for the right client."""
    app = _register(client)

    wrong = _with_pkce(client, db_session, test_user, app, client_secret="wrong")
    assert wrong.status_code == 401
    assert wrong.json()["error"] == "invalid_client"
    db_session.query(models.OAuthMCPAuthorizationCode).delete()
    pair = _with_pkce(client, db_session, test_user, app).json()
    refused = _renew(client, pair["refresh_token"], client_secret="wrong")
    assert refused.status_code == 401
    assert _renew(client, pair["refresh_token"]).status_code == 200


@pytest.mark.parametrize("send", ["form", "basic", "missing"])
def test_client_registered_with_a_secret_is_checked_or_logged(
    client: TestClient,
    db_session: Session,
    test_user: User,
    send: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Both ways to send it work. Leaving it out continues, with a warning."""
    app = _register(client, token_endpoint_auth_method="client_secret_post")
    fields: dict[str, Any] = {}
    if send == "form":
        fields["client_secret"] = app["client_secret"]
    elif send == "basic":
        pair = f"{app['client_id']}:{app['client_secret']}".encode()
        fields["headers"] = {
            "Authorization": "Basic " + base64.b64encode(pair).decode()
        }

    response = _with_pkce(client, db_session, test_user, app, **fields)

    assert response.status_code == 200, response.text
    assert ("sent no secret" in caplog.text) is (send == "missing")
    token = response.json()["refresh_token"]
    assert _renew(client, token, client_secret="wrong").status_code == 401
    renewed = _renew(client, token, client_secret=app["client_secret"])
    assert renewed.status_code == 200
