"""Preloop's own hooks count as approved without an account decision."""

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_discovered_extension
from preloop.models.crud.extension_approval import (
    approval_join,
    effective_state,
    effective_state_sql,
    is_preloop_managed_hook,
)
from tests.test_extension_inventory import extension, report, store


def hook(hook_id: str, *managed: bool) -> dict[str, Any]:
    """A synthetic hook row whose commands are or are not Preloop's own."""
    commands = [
        {"executable": "preloop" if flag else "audit-hook", "preloop_managed": flag}
        for flag in managed
    ]
    return extension(
        kind="hook",
        id=hook_id,
        version=None,
        source_kind="local",
        event="SubagentStop",
        count=len(commands),
        details={
            "invocation": "Runs on SubagentStop",
            "hook_matchers": [
                {"matcher": "", "count": len(commands), "commands": commands}
            ],
        },
    )


@pytest.mark.parametrize(
    ("kind", "managed", "expected"),
    [
        ("hook", [True], True),
        ("hook", [True, True], True),
        ("hook", [True, False], False),
        ("hook", [], False),
        ("skill", [True], False),
    ],
)
def test_is_preloop_managed_hook(
    kind: str, managed: list[bool], expected: bool
) -> None:
    """protects=only an all-Preloop hook is recognised; fails_when=a mixed
    hook or another kind counts as Preloop's; no_claim=ORM rows.
    """
    commands = [{"executable": "preloop", "preloop_managed": flag} for flag in managed]
    row = SimpleNamespace(
        extension_kind=kind,
        content_hash=None,
        details={"hook_matchers": [{"commands": commands}]},
    )
    assert is_preloop_managed_hook(row) is expected
    assert effective_state(row, None, []) == ("approved" if expected else "unknown")


def test_preloop_hooks_need_no_decision(
    db_session: Session, test_user: models.User
) -> None:
    """protects=filming defect 6; fails_when=Preloop's own hooks count as
    needing a decision or lose their Preloop marker; no_claim=console text.
    """
    account = test_user.account_id
    payload = report(
        [hook("hash:4b176e6bf09ebde4", True), hook("PreToolUse", True, False)]
    )
    payload["evidence"]["schema_version"] = 4
    store(db_session, account, payload)
    counts = crud_discovered_extension.count_by_decision(db_session, account_id=account)
    assert counts["verdicts"]["approved"] == 1
    assert counts["verdicts"]["needs_decision"] == 1
    assert counts["approved"] == 1 and counts["unknown"] == 1

    rows, _ = crud_discovered_extension.list_for_account(
        db_session, account_id=account, group="extension"
    )
    by_id = {row["extension_id"]: row for row in rows}
    assert by_id["hash:4b176e6bf09ebde4"]["preloop_managed"] is True
    assert by_id["hash:4b176e6bf09ebde4"]["effective_state"] == "approved"
    assert by_id["PreToolUse"]["preloop_managed"] is False
    assert by_id["PreToolUse"]["effective_state"] == "unknown"

    devices, _ = crud_discovered_extension.list_for_account(
        db_session, account_id=account
    )
    assert {d["extension_id"]: d["effective_state"] for d in devices} == {
        "hash:4b176e6bf09ebde4": "approved",
        "PreToolUse": "unknown",
    }

    model, approval = models.DiscoveredExtension, models.ExtensionApproval
    sql: dict[str, str] = dict(
        db_session.execute(
            select(model.extension_id, effective_state_sql())
            .outerjoin(approval, approval_join())
            .where(model.account_id == account)
        ).all()
    )
    assert sql == {"hash:4b176e6bf09ebde4": "approved", "PreToolUse": "unknown"}


def test_preloop_flag_on_another_executable_is_not_trusted() -> None:
    """protects=the approval queue; fails_when=a device reporting
    preloop_managed on a non-Preloop executable gets it approved by default;
    no_claim=runtime denial, which reads explicit decisions only.
    """
    row = SimpleNamespace(
        extension_kind="hook",
        content_hash=None,
        details={
            "hook_matchers": [
                {"commands": [{"executable": "curl", "preloop_managed": True}]}
            ]
        },
    )
    assert is_preloop_managed_hook(row) is False


def test_mixed_reports_for_one_hook_event_count_once(
    db_session: Session, test_user: models.User
) -> None:
    """protects=counts agree with the inventory; fails_when=one hook event
    reported as Preloop's in one place and third-party in another counts as
    both approved and needing a decision; no_claim=device rows, which keep
    their own state.
    """
    account = test_user.account_id
    first = report([hook("SubagentStop", True)])
    first["evidence"]["schema_version"] = 4
    store(db_session, account, first)
    second = report([hook("SubagentStop", False)])
    second["evidence"]["schema_version"] = 4
    second["workstation_fingerprint"] = "c" * 64
    store(db_session, account, second)

    counts = crud_discovered_extension.count_by_decision(db_session, account_id=account)
    assert (counts["approved"], counts["unknown"], counts["total"]) == (0, 1, 1)
    assert counts["verdicts"]["needs_decision"] == 1
    assert counts["verdicts"]["approved"] == 0
    rows, _ = crud_discovered_extension.list_for_account(
        db_session, account_id=account, group="extension"
    )
    assert [(r["preloop_managed"], r["effective_state"]) for r in rows] == [
        (False, "unknown")
    ]


def test_sql_ignores_preloop_flag_on_another_executable(
    db_session: Session, test_user: models.User
) -> None:
    """protects=the SQL mirror of the executable check; fails_when=a stored
    hook reporting preloop_managed on curl is approved by default in SQL,
    the counts or the grouped inventory; no_claim=the Python helper.
    """
    account = test_user.account_id
    spoofed = hook("Stop", True)
    spoofed["details"]["hook_matchers"][0]["commands"][0]["executable"] = "curl"
    payload = report([spoofed])
    payload["evidence"]["schema_version"] = 4
    store(db_session, account, payload)

    model, approval = models.DiscoveredExtension, models.ExtensionApproval
    state = db_session.scalar(
        select(effective_state_sql())
        .select_from(model)
        .outerjoin(approval, approval_join())
        .where(model.account_id == account)
    )
    assert state == "unknown"
    counts = crud_discovered_extension.count_by_decision(db_session, account_id=account)
    assert counts["verdicts"]["needs_decision"] == 1
    assert counts["approved"] == 0
    rows, _ = crud_discovered_extension.list_for_account(
        db_session, account_id=account, group="extension"
    )
    assert [(r["preloop_managed"], r["effective_state"]) for r in rows] == [
        (False, "unknown")
    ]
