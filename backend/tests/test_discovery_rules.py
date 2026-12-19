"""Discovery routing, preview, scope and receipt regressions."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from preloop.models import models
from preloop.models.crud import console_inbox, discovery_review, discovery_rule
from preloop.schemas.discovery_rule import DiscoveryRuleDraft
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.permission_helpers import grant_permission

MANAGER = console_inbox.InboxAccess(manage_agents=True, view_agents=True)


def report(
    db: Session,
    user: models.User,
    name: str = "lookup",
    kind: str = "skill",
    content: str | None = "a",
) -> models.DiscoveredExtension:
    """Create one synthetic installation."""
    row = models.DiscoveredExtension(
        account_id=user.account_id,
        workstation_fingerprint=uuid4().hex,
        agent_kind="claude_code",
        extension_kind=kind,
        extension_id=name,
        version="1.0",
        source_kind="file",
        scope="user",
        content_hash="sha256:" + content * 64 if content else None,
        first_seen_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return row


def save(db: Session, user: models.User, **options: object) -> models.DiscoveryRule:
    """Save only the exact preview."""
    draft = DiscoveryRuleDraft.model_validate(dict(enabled=True, **options))
    preview = discovery_rule.preview(db, user, draft)
    return discovery_rule.save(db, user, draft, preview["token"])


def test_backlog(db_session: Session, test_user: models.User) -> None:
    """A repeated sighting stays excluded. Changed bytes reopen the same release."""
    db = db_session
    a = report(db, test_user)
    save(db, test_user)
    report(db, test_user)
    discovery_review.refresh(db, test_user.account_id)
    assert not console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[0]
    a.content_hash = "sha256:" + "b" * 64
    report(db, test_user, content="b")
    for _ in range(2):
        discovery_review.refresh(db, test_user.account_id)
    rows = console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[0]
    assert len(rows) == 1 and rows[0]["evidence"]["devices"] == 2
    assert len(db.scalars(select(models.DiscoveryNotice)).all()) == 1
    assert not console_inbox.read_page(
        db, test_user, console_inbox.InboxAccess(), kind="discoveries"
    )[0]


def test_heartbeat_keeps_prior_review_until_authoritative_removal(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only a current, complete extension list can withdraw a pending review."""
    from preloop.models.crud import crud_discovery_observation
    from tests.test_extension_inventory import REPORTS, report as scan

    account = test_user.account_id
    save(db_session, test_user, extension_kinds=["plugin"])
    now = datetime.now(UTC)
    initial = scan(at=now - timedelta(minutes=3))
    assert client.post(REPORTS, json=initial).status_code == 202
    pending = discovery_review.active_keys(db_session, account)
    assert len(pending) == 1

    heartbeat = {"workstation_fingerprint": initial["workstation_fingerprint"]}
    with patch.object(discovery_rule, "get", wraps=discovery_rule.get) as read_rule:
        assert client.post(REPORTS, json=heartbeat).status_code == 202
        read_rule.assert_not_called()
    assert discovery_review.active_keys(db_session, account) == pending
    partial = scan([], completeness="partial", at=now - timedelta(minutes=2))
    assert client.post(REPORTS, json=partial).status_code == 202
    assert discovery_review.active_keys(db_session, account) == pending

    removal = scan([], at=now)
    delayed = scan(at=now - timedelta(minutes=1))
    for payload in (removal, delayed, initial):
        assert client.post(REPORTS, json=payload).status_code == 202
        assert not discovery_review.active_keys(db_session, account)
    _, count = crud_discovery_observation.list_for_account(
        db_session, account_id=account
    )
    assert count == 4


def test_empty_scan_still_reconciles_and_records_complete_evidence(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A complete observation with no applications is more than a heartbeat."""
    from preloop.models.crud import device_evidence
    from tests.test_discovery_evidence import envelope
    from tests.test_extension_inventory import REPORTS

    fingerprint = "a" * 64
    evidence = envelope(schema_version=3, applications=[])
    with (
        patch.object(
            discovery_review, "reported", wraps=discovery_review.reported
        ) as review,
        patch.object(
            device_evidence, "received", wraps=device_evidence.received
        ) as receipt,
    ):
        response = client.post(
            REPORTS, json={"workstation_fingerprint": fingerprint, "evidence": evidence}
        )
        assert response.status_code == 202
        review.assert_called_once_with(
            db_session, test_user.account_id, fingerprint, folded=False
        )
        receipt.assert_called_once()
        observation = receipt.call_args.kwargs["observation"]
        assert str(observation.observation_id) == evidence["observation_id"]


def test_preview_and_paging(db_session: Session, test_user: models.User) -> None:
    """Preview is exact, paging and counts independent, withdrawal retains history."""
    db = db_session
    draft = DiscoveryRuleDraft(enabled=True, include_backlog=True)
    before = discovery_rule.preview(db, test_user, draft)
    for i in range(101):
        report(db, test_user, name=f"lookup-{i}")
    with pytest.raises(ValueError):
        discovery_rule.save(db, test_user, draft, before["token"])
    save(db, test_user, include_backlog=True)
    assert (
        console_inbox.read_counts(db, test_user, MANAGER)["by_kind"]["discoveries"]
        == 101
    )
    ids: set[str] = set()
    cursor = None
    for size in (50, 50, 1):
        page, cursor = console_inbox.read_page(
            db, test_user, MANAGER, kind="discoveries", cursor=cursor
        )
        assert len(page) == size
        ids.update(r["id"] for r in page)
    assert len(ids) == 101 and not cursor
    off = DiscoveryRuleDraft()
    preview = discovery_rule.preview(db, test_user, off)
    discovery_rule.save(db, test_user, off, preview["token"])
    assert not console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[0]
    assert (
        len(
            db.scalars(
                select(models.DiscoveryReview).filter_by(state="withdrawn")
            ).all()
        )
        == 101
    )


def test_decision_is_exact(db_session: Session, test_user: models.User) -> None:
    """Pin one hash, keep the other open and reject a stale or unrelated review."""
    from preloop.models.crud import extension_review
    from preloop.models.crud.extension_approval import PinConflictError
    from preloop.schemas.discovered_extension import (
        ExtensionApprovalUpdate,
        ExtensionIdentity,
    )

    db = db_session
    account = test_user.account_id
    report(db, test_user)
    report(db, test_user, content="b")
    report(db, test_user, name="another")
    save(db, test_user, include_backlog=True)
    r = models.DiscoveryReview
    rows = db.scalars(select(r).where(r.state == "waiting")).all()
    key = ExtensionIdentity(
        agent_kind="claude_code", extension_kind="skill", extension_id="lookup"
    )
    scope = extension_review.review(db, account, key)
    content = "sha256:" + "a" * 64
    exact = next(
        row
        for row in rows
        if row.subject == "lookup" and row.facts["content_hash"] == content
    )
    decision = ExtensionApprovalUpdate(
        approval_state="approved",
        content_scope="exact",
        hashes=[content],
        idempotency_key=uuid4(),
        expected_revision=scope["revision"],
        evidence_revision=scope["evidence_revision"],
        review_id=exact.id,
    )

    def apply(payload: ExtensionApprovalUpdate) -> bool:
        return extension_review.apply_review(
            db,
            account_id=account,
            actor_id=test_user.id,
            identity=key,
            decision=payload,
        )[2]

    with pytest.raises(PinConflictError):
        apply(
            decision.model_copy(
                update={
                    "review_id": next(
                        row.id for row in rows if row.subject == "another"
                    )
                }
            )
        )
    with pytest.raises(PinConflictError):
        apply(
            decision.model_copy(
                update={"hashes": ["sha256:" + "b" * 64], "content_scope": None}
            )
        )
    assert apply(decision)
    assert not apply(decision)
    with pytest.raises(PinConflictError):
        apply(decision.model_copy(update={"idempotency_key": uuid4()}))
    assert exact.state == "decided"
    assert (
        len(
            console_inbox.read_page(
                db, test_user, MANAGER, kind="discoveries", state="decided"
            )[0]
        )
        == 1
    )
    assert (
        len(console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[0]) == 2
    )
    assert (
        console_inbox.read_counts(db, test_user, MANAGER, kind="discoveries")["decided"]
        == 1
    )


def test_unsupported_and_runtime(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both evaluators refuse supported third parties without a blanket local rule."""
    from contextlib import nullcontext

    from preloop.api.endpoints import agent_permission
    from preloop.services import extension_decision_set as sets

    db = db_session
    account = test_user.account_id
    with pytest.raises(ValueError):
        DiscoveryRuleDraft(enabled=True, mode="refuse", extension_kinds=["hook"])
    skill = report(db, test_user)
    mcp = report(db, test_user, name="catalog", kind="mcp_server", content=None)
    ambiguous = report(db, test_user, name="other__catalog", kind="mcp_server")
    builtin = report(db, test_user, name="built-in")
    hook = report(db, test_user, name="setup", kind="hook")
    managed = report(db, test_user, name="preloop", kind="mcp_server", content=None)
    for row in (skill, mcp, managed, hook, ambiguous):
        row.source_kind = "local"
    builtin.source_kind = "builtin"
    monkeypatch.setattr(
        sets,
        "_reported_rows",
        lambda *_: [skill, mcp, builtin, hook, managed, ambiguous],
    )
    monkeypatch.setattr(
        agent_permission, "get_session_factory", lambda: lambda: nullcontext(db)
    )

    def evaluate(tool: str, argument: str = "") -> bool:
        return (
            agent_permission._unapproved_extension_reason(
                account, "claude_code", tool, {"skill": argument}
            )
            is not None
        )

    device = models.ClaudeOrgDevice(account_id=account)
    save(db, test_user, include_backlog=True)
    assert not evaluate("Skill", "lookup")
    assert not sets.build(db, device=device, org_name="Example").entries
    save(db, test_user, mode="refuse")
    offline = sets.build(
        db, device=device, org_name="Example", base_url="https://example.com"
    )
    assert {e.extension_id for e in offline.entries} == {"lookup", "catalog"}
    assert all("review=1" in e.reason for e in offline.entries)
    assert not offline.block and sets.render_json(offline)["undecided_local"] == "allow"
    assert evaluate("Skill", "lookup") and evaluate("mcp__catalog__read")
    assert not evaluate("Skill", "built-in") and not evaluate("Skill", "unreported")
    assert not evaluate("mcp__preloop__read")
    report(db, test_user, name="catalog__other", kind="mcp_server")
    assert not evaluate("mcp__catalog__other__read")
    assert {
        e.extension_id
        for e in sets.build(db, device=device, org_name="Example").entries
    } == {"lookup"}
    save(db, test_user, mode="review")
    refreshed = sets.build(db, device=device, org_name="Example")
    assert not refreshed.entries and refreshed.revision != offline.revision
    assert not evaluate("Skill", "lookup")
    assert not db.scalars(
        select(models.ApprovalRequest).filter_by(account_id=account)
    ).first()
    assert not db.scalars(
        select(models.ExtensionEnforcementPolicy).filter_by(account_id=account)
    ).first()


def test_review_tracks_refusal(db_session: Session, test_user: models.User) -> None:
    """A rule edit changes the reviewed effect even with identical file bytes."""
    from preloop.models.crud import extension_review
    from preloop.models.crud.extension_approval import PinConflictError
    from preloop.schemas.discovered_extension import (
        ExtensionApprovalUpdate,
        ExtensionIdentity,
    )

    db = db_session
    account = test_user.account_id
    row = report(db, test_user)
    row.source_kind = "local"
    key = ExtensionIdentity(
        agent_kind=row.agent_kind, extension_kind="skill", extension_id=row.extension_id
    )
    save(db, test_user, include_backlog=True)
    before = extension_review.review(db, account, key)
    save(db, test_user, mode="refuse")
    current = extension_review.review(db, account, key)
    assert current["evidence_revision"] != before["evidence_revision"]
    assert current["scoped_refusal"] and not before["scoped_refusal"]
    with pytest.raises(PinConflictError):
        extension_review.apply_review(
            db,
            account_id=account,
            actor_id=test_user.id,
            identity=key,
            decision=ExtensionApprovalUpdate(
                approval_state="unapproved",
                hashes=[],
                idempotency_key=uuid4(),
                expected_revision=0,
                evidence_revision=before["evidence_revision"],
            ),
        )


def test_missing_bytes_still_need_evidence(
    db_session: Session, test_user: models.User
) -> None:
    """An empty exact pin set cannot authorize an unreadable installation."""
    db = db_session
    row = report(db, test_user, content=None)
    db.add(
        models.ExtensionApproval(
            account_id=test_user.account_id,
            agent_kind=row.agent_kind,
            extension_kind=row.extension_kind,
            extension_id=row.extension_id,
            approval_state="approved",
            content_scope="exact",
        )
    )
    db.flush()
    save(db, test_user, include_backlog=True)
    queue, _ = console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")
    assert len(queue) == 1
    assert queue[0]["evidence"]["effective_state"] == "content_unverified"


def test_device_work(db_session: Session, test_user: models.User) -> None:
    """Assignment is idempotent and only the exact receipt closes a repair."""
    from preloop.models.crud import device_evidence, crud_flow_runner, extension_receipt
    from preloop.models.crud import extension_policy_delivery as deliveries
    from preloop.schemas.discovery_rule import Assignment

    db = db_session
    account = test_user.account_id
    fp = "a" * 64

    runner = crud_flow_runner.create(
        db,
        obj_in={
            "account_id": account,
            "registered_by_user_id": test_user.id,
            "name": "reporter",
            "token_hash": uuid4().hex,
            "workstation_fingerprint": fp,
        },
    )

    def delivery(state: str, content: str) -> None:
        extension_receipt.append(
            db,
            account_id=account,
            agent_kind="claude_code",
            workstation_fingerprint=fp,
            platform="macos",
            result=state,
            policy_revision_hash=content * 64,
            reason="locked",
            target_path=None,
            runner_id=runner.id,
            source="runner",
            observed_at=datetime.now(UTC),
        )
        receipt = deliveries.latest(
            db, account_id=account, agent_kind="claude_code", workstation_fingerprint=fp
        )
        device_evidence.received(
            db, account, fp, receipt=receipt, current="a" * 64, revision=3
        )

    def facts() -> dict[str, Any]:
        return device_evidence.read(
            db,
            test_user,
            fp,
            hashes={"macos": "a" * 64},
            revision=3,
            manage=True,
            roster=False,
        )

    delivery("not_delivered", "b")
    p = facts()
    assert p["status"] == "failed" and p["runtime"] is None
    task = Assignment(reason="failed", recipient_id=test_user.id, token=p["token"])
    with pytest.raises(ValueError):
        device_evidence.assign(
            db, test_user, task.model_copy(update={"recipient_id": uuid4()}), p
        )
    row = device_evidence.assign(db, test_user, task, p)
    assert device_evidence.assign(db, test_user, task, facts()).id == row.id
    assert (
        len(console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[0]) == 1
    )
    legacy = deliveries.record(
        db,
        account_id=account,
        agent_kind="claude_code",
        workstation_fingerprint=fp,
        platform="macos",
        state="delivered",
        policy_revision_hash="a" * 64,
        reason=None,
        target_path=None,
    )
    device_evidence.received(
        db, account, fp, receipt=legacy, current="a" * 64, revision=3
    )
    assert facts()["status"] == "unverified" and row.state == "waiting"
    delivery("delivered", "b")
    assert facts()["status"] == "stale" and row.state == "waiting"
    with pytest.raises(ValueError):
        device_evidence.assign(db, test_user, task, facts())
    delivery("delivered", "a")
    assert facts()["status"] == "current" and row.state == "decided"
    assert not facts()["runtime"]


def test_release(db_session: Session, test_user: models.User) -> None:
    """A later release suffix opens a distinct type item. No key is changed."""
    from preloop.models.crud import crud_agent_approval
    from preloop.schemas.agent_approval import AgentApprovalUpdate
    from preloop.services.agent_policy import AgentPolicy, evaluate

    db = db_session
    now = datetime.now(UTC).replace(tzinfo=None)
    c = models.DiscoveredAgentCandidate(
        account_id=test_user.account_id,
        agent_kind="claude_code",
        workstation_fingerprint="e" * 64,
        config_path_hash="d" * 64,
        first_seen_at=now,
        last_seen_at=now,
        agent_version="1.0-beta",
    )
    db.add(c)
    db.flush()
    save(db, test_user, include_backlog=True)
    first = db.scalars(select(models.DiscoveryReview).filter_by(state="waiting")).one()
    with pytest.raises(ValueError):
        AgentApprovalUpdate(
            approval_state="approved",
            exact_version="1.0",
            min_version="1.0",
            expected_revision=0,
        )
    scope = crud_agent_approval.type_scope(
        db,
        account_id=test_user.account_id,
        actor=test_user.id,
        agent_kind="claude_code",
        review_id=first.id,
    )
    crud_agent_approval.set_state(
        db,
        evidence_revision=scope["evidence_revision"],
        account_id=test_user.account_id,
        agent_kind="claude_code",
        approval_state="approved",
        exact_version="1.0-beta",
        expected_revision=0,
        review_id=first.id,
        decided_by_user_id=test_user.id,
        note=None,
        min_version=None,
        blocked_versions=[],
    )
    assert first.state == "decided"
    c.agent_version = "1.0"
    discovery_review.refresh(db, test_user.account_id)
    assert (
        db.scalars(select(models.DiscoveryReview).filter_by(state="waiting")).one().id
        != first.id
    )
    policy = AgentPolicy("approved", exact_version="1.0-beta")
    assert evaluate(policy, None)[0] == "needs_decision"
    assert evaluate(policy, "1.0")[0] == "not_allowed"
    assert evaluate(policy, "1.0-beta")[0] == "approved"


ROOT = "/api/v1/agents"


def enable(db: Session, user: models.User) -> None:
    """Enable just the signed-in test person's console."""
    db.add(models.ConsolePreference(person_id=user.person_id, new_console=True))
    db.flush()


def test_api_is_scoped(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only a live preview can activate routing. Keep all overlay controls."""
    path = ROOT + "/discovery-rule"
    assert client.get(path).status_code == 403
    enable(db_session, test_user)
    assert not client.get(path).json()["draft"]["enabled"]
    overlay = ROOT + "/extension-policy/claude_code"
    assert (
        client.put(
            overlay,
            json={"options": {"managed_hooks_only": True}},
            headers={"If-Match": "0"},
        ).status_code
        == 200
    )
    before = client.get(overlay).json()
    draft = dict(enabled=True, extension_kinds=["hook"])
    assert (
        client.post(path + "/preview", json=dict(draft, mode="refuse")).status_code
        == 422
    )
    preview = client.post(path + "/preview", json=draft).json()
    assert preview["options"]["managed_hooks_only"]
    write = {"token": preview["token"], "draft": draft}
    assert client.put(path, json=write).json()["revision"] == 1
    assert client.put(path, json=write).status_code == 409
    assert client.get(overlay).json() == before
    assert (
        client.get(ROOT + "/discovery-devices/" + "e" * 64 + "/evidence").status_code
        == 404
    )


def test_workflow_and_rollback(db_session: Session, test_user: models.User) -> None:
    """A named workflow cannot be bypassed. Rollback includes the Inbox event."""
    from preloop.models.crud import crud_user

    db = db_session
    second = crud_user.create(
        db,
        obj_in=dict(
            account_id=test_user.account_id,
            username="reviewer",
            email="review@example.com",
            is_active=True,
            email_verified=True,
            hashed_password="synthetic",
            user_source="local",
        ),
    )
    grant_permission(db, second, "manage_agents")
    grant_permission(db, second, "view_agents")
    workflow = models.ApprovalWorkflow(
        account_id=test_user.account_id, name="Review", approver_user_ids=[second.id]
    )
    db.add(workflow)
    report(db, test_user)
    with db.begin_nested() as tx:
        save(db, test_user, include_backlog=True, workflow_id=workflow.id)
        assert not console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[
            0
        ]
        rows = console_inbox.read_page(db, second, MANAGER, kind="discoveries")[0]
        assert len(rows) == 1
        review = db.scalars(select(models.DiscoveryReview)).one()
        with pytest.raises(ValueError):
            discovery_review.require_waiting(
                db,
                test_user.account_id,
                test_user.id,
                review.id,
                ("claude_code", "skill", "lookup"),
            )
        db.delete(workflow)
        db.flush()
        assert (
            len(console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[0])
            == 1
        )
        tx.rollback()
    assert not discovery_rule.get(db, test_user.account_id)
    assert db.scalars(select(models.DiscoveryNotice)).first() is None


def test_decline_and_recheck(db_session: Session, test_user: models.User) -> None:
    """Retain a denial, refresh organization caches and review changed bytes."""
    from preloop.models.crud import crud_extension_approval
    from preloop.schemas.discovered_extension import ExtensionApprovalUpdate

    db = db_session
    row = report(db, test_user)
    row.source_kind = "local"
    save(db, test_user, mode="refuse", include_backlog=True)
    crud_extension_approval.set_state(
        db,
        account_id=test_user.account_id,
        agent_kind=row.agent_kind,
        extension_kind=row.extension_kind,
        extension_id=row.extension_id,
        decided_by_user_id=test_user.id,
        payload=ExtensionApprovalUpdate(approval_state="unapproved"),
    )
    assert len(discovery_rule.refusals(db, test_user.account_id)) == 1
    assert not console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[0]
    row.content_hash = "sha256:" + "c" * 64
    db.flush()
    discovery_review.reported(db, test_user.account_id, row.workstation_fingerprint)
    assert (
        len(console_inbox.read_page(db, test_user, MANAGER, kind="discoveries")[0]) == 1
    )
    report(db, test_user, kind="command")
    assert not discovery_rule.refusals(db, test_user.account_id)


def test_paged_type_scope(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Use a separate count and reject stale releases even when the pin remains."""
    db = db_session
    enable(db, test_user)
    now = datetime.now(UTC).replace(tzinfo=None)

    def add(i: int) -> None:
        db.add(
            models.DiscoveredAgentCandidate(
                account_id=test_user.account_id,
                agent_kind="claude_code",
                workstation_fingerprint=f"{i:064x}",
                config_path_hash="d" * 64,
                first_seen_at=now,
                last_seen_at=now,
                agent_version="1.0",
            )
        )
        db.flush()

    for i in range(11):
        add(i)
    url = ROOT + "/discovery-types/claude_code"
    scope = client.get(url + "?count=true").json()
    page = client.get(url).json()
    assert len(page["devices"]) == 10 and scope["total"] == 11
    assert (
        len(client.get(url + "?cursor=" + page["next_cursor"]).json()["devices"]) == 1
    )
    assert client.get(url + "?cursor=" + str(uuid4())).status_code == 409
    add(12)
    db.commit()
    write = ROOT + "/agent-approvals/claude_code"
    body = dict(
        approval_state="approved",
        expected_revision=0,
        exact_version="1.0",
        evidence_revision=scope["evidence_revision"],
    )
    assert client.put(write, json=body).status_code == 409
    body["evidence_revision"] = client.get(url + "?count=true").json()[
        "evidence_revision"
    ]
    assert client.put(write, json=body).json()["exact_version"] == "1.0"
    assert client.put(write, json=body).status_code == 409


def test_delivery_events(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Out-of-order and duplicate deliveries leave the current report intact."""
    enable(db_session, test_user)
    url = ROOT + "/extension-policy/claude_code/deliveries"
    device = "f" * 64
    stamp = datetime.now(UTC) - timedelta(days=1)
    data = dict(
        event_id=str(uuid4()),
        observed_at=stamp.isoformat(),
        workstation_fingerprint=device,
        platform="darwin",
        state="not_delivered",
        reason="locked",
    )
    assert client.post(url, json=data).status_code == 200
    assert client.post(url, json=data).status_code == 200
    assert client.post(url, json=dict(data, state="removed")).status_code == 409
    assert client.post(url, json=dict(data, reason="changed")).status_code == 409
    assert client.post(url, json=dict(data, observed_at=None)).status_code == 422
    older = dict(
        data,
        state="delivered",
        event_id=str(uuid4()),
        observed_at=(stamp - timedelta(days=1)).isoformat(),
    )
    assert client.post(url, json=older).status_code == 200
    path = ROOT + "/discovery-devices/" + device
    proof = client.get(path + "/evidence").json()
    assert (
        proof["status"] == "failed"
        and len(proof["history"]) == 2
        and proof["runtime"] is None
    )
    page = client.get(ROOT + "/extension-policy/claude_code/receipts").json()
    assert page["total"] == 2
    assert [row["source"] for row in page["items"]] == ["manual", "manual"]
    assert [row["current_report"] for row in proof["history"]] == [False, True]
    assert proof["history"][1]["received_at"] == page["items"][0]["received_at"]
    assert proof["history"][1]["observed_at"] == page["items"][0]["observed_at"]
    task = dict(reason="failed", recipient_id=str(test_user.id), token=proof["token"])
    first = client.put(path + "/follow-up", json=task).json()
    assert first == client.put(path + "/follow-up", json=task).json()
    task.update(withdraw=True, assignment_id=first["id"])
    assert client.put(path + "/follow-up", json=task).json()["state"] == "withdrawn"
    assert client.get(path + "/evidence").json()["gaps"] == ["failed"]


def test_missing_requires_fresh_complete_report(
    db_session: Session, test_user: models.User
) -> None:
    """A replay, a partial scan or another account cannot clear a missing device."""
    from preloop.models.crud import device_evidence
    from preloop.schemas.discovery_rule import Assignment

    db = db_session
    device = "a" * 64
    account = test_user.account_id
    db.add(
        models.ExpectedDevice(
            account_id=account, device_ref_hash=device, platform="darwin", attributes={}
        )
    )
    db.flush()
    proof = device_evidence.read(
        db, test_user, device, hashes={}, revision=0, manage=True, roster=True
    )
    row = device_evidence.assign(
        db,
        test_user,
        Assignment(reason="missing", token=proof["token"], recipient_id=test_user.id),
        proof,
    )
    db.flush()
    now = datetime.now(UTC)
    for complete, ended, fp in [
        ("complete", now - timedelta(days=1), device),
        ("partial", now, device),
        ("complete", now, "b" * 64),
        ("complete", now, device),
    ]:
        assert row.state == "waiting"
        observation = models.DiscoveryObservation(
            account_id=account,
            workstation_fingerprint=fp,
            received_at=now,
            ended_at=ended,
            evidence={"completeness": complete},
        )
        device_evidence.received(db, account, device, observation=observation)
    assert row.state == "decided"


def test_routed_review_api(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Load only the assigned hash, decide, replay and follow a changed release."""
    db = db_session
    enable(db, test_user)
    row = report(db, test_user)
    row.source_kind = "local"
    row.workstation_fingerprint = "c" * 64
    save(db, test_user, include_backlog=True)
    inbox = "/api/v1/console/inbox?kind=discoveries"
    entry = client.get(inbox).json()["items"][0]["evidence"]
    key = {
        k: entry[k]
        for k in (
            "extension_id",
            "extension_kind",
            "agent_kind",
            "review_id",
            "content_hash",
        )
    }
    path = ROOT + "/discovery-extensions/directory"
    scope = client.get(path, params={"view": "review", **key}).json()
    assert (
        client.get(
            path, params={"view": "review", **key, "content_hash": "sha256:" + "d" * 64}
        ).status_code
        == 409
    )
    decision = dict(
        approval_state="approved",
        content_scope="exact",
        hashes=[entry["content_hash"]],
        expected_revision=scope["revision"],
        review_id=entry["review_id"],
        evidence_revision=scope["evidence_revision"],
        idempotency_key=str(uuid4()),
    )
    url = ROOT + "/extension-approvals/claude_code/skill/lookup"
    receipt = client.put(url, json=decision)
    assert receipt.status_code == 200
    assert receipt.json() == client.put(url, json=decision).json()
    assert not client.get(inbox).json()["items"]
    assert client.get(path, params={"view": "review", **key}).status_code == 409
    row.content_hash = "sha256:" + "e" * 64
    db.flush()
    discovery_review.reported(db, test_user.account_id, row.workstation_fingerprint)
    changed = client.get(inbox).json()["items"][0]["evidence"]
    assert changed["effective_state"] == "content_changed"
    assert changed["review_id"] != entry["review_id"]
