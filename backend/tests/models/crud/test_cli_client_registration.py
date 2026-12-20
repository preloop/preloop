"""CLI check-ins preserve known identity and only request necessary enrichment."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from preloop.models.crud import crud_cli_client
from preloop.models.crud.cli_client import CliCheckIn


def test_cli_check_in_preserves_identity_and_geo(
    db_session: Session, create_account: Any
) -> None:
    """An anonymous retry keeps optional details and does not regress last_seen."""
    account = create_account()
    client_id = uuid4()
    now = datetime.now(UTC)
    first = crud_cli_client.record_check_in(
        db_session,
        client_id=client_id,
        cli_version="1",
        ip_address="192.0.2.1",
        now=now,
        os="linux",
        arch="amd64",
        account_id=account.id,
        preloop_url="https://preloop.example.org",
        token_fingerprint="a" * 16,
        metadata={"first_run": True},
    )
    assert first == CliCheckIn(created=True, needs_geo=True)
    client = crud_cli_client.get_by_client_id(db_session, client_id=client_id)
    assert client is not None
    client.lat = 0.0
    db_session.flush()

    retry = crud_cli_client.record_check_in(
        db_session,
        client_id=client_id,
        cli_version="2",
        ip_address="192.0.2.1",
        now=now - timedelta(seconds=1),
        metadata={},
    )
    assert retry == CliCheckIn(created=False, needs_geo=False)
    assert client.check_count == 2
    assert client.cli_version == "2"
    assert client.first_seen == client.last_seen == now
    assert client.account_id == account.id
    assert client.os == "linux"
    assert client.arch == "amd64"
    assert client.preloop_url == "https://preloop.example.org"
    assert client.token_fingerprint == "a" * 16
    assert client.metadata_ == {"first_run": True}

    later = now + timedelta(hours=1)
    moved = crud_cli_client.record_check_in(
        db_session,
        client_id=client_id,
        cli_version="3",
        ip_address="192.0.2.2",
        now=later,
        metadata={"first_run": False},
    )
    assert moved == CliCheckIn(created=False, needs_geo=True)
    assert client.first_seen == now
    assert client.last_seen == later
    assert client.check_count == 3
    assert client.metadata_ == {"first_run": False}
