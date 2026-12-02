"""Seed synthetic compliance data for local console review.

Two shapes, both for the first account with an ``admin@preloop.ai`` user
(the ``init_test_data`` admin). All identifiers are synthetic. Re-running
replaces the seeded rows.

* ``spread`` (default): 14 devices, six agent types, 20 to 60 extensions
  each, most of them decided.
* ``small-team``: what an early account looks like. Three people on three
  devices: one named by its runner, one only by the hostname recorded at
  onboarding, one by the ``device`` block a current CLI reports (plus one
  older-CLI device with no name at all). About 120 skills on one agent with
  no versions but with descriptions, a few plugins and MCP servers, nearly
  all undecided, a short decision history with reasons, and stored text for
  one skill whose content changed after it was approved.

Usage: ``python scripts/seed_compliance_demo.py [--shape small-team]``
"""

from __future__ import annotations

import argparse
import hashlib
import random
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from preloop.models.db.session import get_db_session
from preloop.models.crud import (
    crud_discovery_device,
    crud_extension_approval,
    crud_discovery_observation,
    crud_extension_content,
    crud_user,
)
from preloop.models.models import (
    DiscoveredAgentCandidate,
    DiscoveredExtension,
    DiscoveryDevice,
    DiscoveryObservation,
    ExtensionApproval,
    ExtensionDecisionEvent,
    FlowRunner,
    ManagedAgent,
    User,
)
from preloop.schemas.discovered_extension import ExtensionPinCreate
from preloop.services import extension_content as content_policy

DEVICES = 14
AGENTS: dict[str, list[str]] = {
    "claude_code": ["2.1.4", "2.0.9", "1.0.88"],
    "codex_cli": ["0.61.0", "0.58.2"],
    "cursor": ["1.7.3", "1.6.0"],
    "gemini_cli": ["0.12.0"],
    "copilot": ["1.380.0", "1.371.0"],
    "opencode": ["0.15.2"],
}
KINDS = ["skill", "plugin", "mcp_server", "command", "hook"]
WORDS = (
    "review lint deploy docs search github jira slack sql browser test refactor "
    "commit release format k8s terraform sentry figma notion"
).split()


def _hash(*parts: str) -> str:
    """Return a short stable hash of the parts."""
    return hashlib.sha256("/".join(parts).encode()).hexdigest()[:40]


def spread() -> None:
    """Seed the spread shape: many devices, mostly decided."""
    rnd = random.Random(7)
    now = datetime.now(UTC)
    db = next(get_db_session())
    user = db.scalar(select(User).where(User.email == "admin@preloop.ai"))
    if user is None:
        raise SystemExit("Run start.sh --init-test-data first.")
    account_id = user.account_id
    for model in (DiscoveredExtension, DiscoveredAgentCandidate, ExtensionApproval):
        db.execute(delete(model).where(model.account_id == account_id))
    catalog = [
        (kind, f"{a}-{b}") for kind in KINDS for a in WORDS[:10] for b in WORDS[10:14]
    ]
    rnd.shuffle(catalog)
    catalog = catalog[:90]
    for d in range(DEVICES):
        fp = _hash("device", str(d))[:32]
        kinds = rnd.sample(list(AGENTS), rnd.randint(1, 4))
        for i, kind in enumerate(kinds):
            seen = now - timedelta(days=rnd.randint(1, 40))
            db.add(
                DiscoveredAgentCandidate(
                    id=uuid.uuid4(),
                    account_id=account_id,
                    workstation_fingerprint=fp,
                    agent_kind=kind,
                    config_path_hash=_hash(fp, kind),
                    agent_version=rnd.choice(AGENTS[kind]),
                    mcp_server_count=rnd.randint(0, 6),
                    reported_enrolled=False,
                    os_family=rnd.choice(["darwin", "linux", "windows"]),
                    cli_version="1.1.0",
                    status="new" if (d + i) % 3 else "onboarded",
                    first_seen_at=seen,
                    last_seen_at=now - timedelta(hours=rnd.randint(1, 72)),
                )
            )
            # Popular extensions are on most devices; the tail is rarer.
            count = rnd.randint(20, 60) // len(kinds)
            picks = catalog[:8] + rnd.sample(catalog[8:], count)
            for ext_kind, ext_id in picks:
                first = now - timedelta(days=rnd.randint(1, 60))
                db.add(
                    DiscoveredExtension(
                        account_id=account_id,
                        workstation_fingerprint=fp,
                        agent_kind=kind,
                        profile_ref="current",
                        extension_kind=ext_kind,
                        extension_id=ext_id,
                        version=f"{rnd.randint(0, 3)}.{rnd.randint(0, 9)}.0",
                        source_kind=rnd.choice(
                            ["official_marketplace", "git", "local", "unknown"]
                        ),
                        scope="user",
                        enabled="true",
                        content_hash=_hash(ext_id, str(rnd.randint(0, 1))),
                        content_hash_status="ok",
                        details={"name": ext_id.replace("-", " ").title()},
                        capabilities=rnd.sample(
                            ["shell", "network", "files_read", "files_write"], 2
                        ),
                        first_seen_at=first,
                        last_seen_at=now - timedelta(hours=rnd.randint(1, 48)),
                    )
                )
    db.flush()
    seen = {
        (r.agent_kind, r.extension_kind, r.extension_id)
        for r in db.scalars(
            select(DiscoveredExtension).where(
                DiscoveredExtension.account_id == account_id
            )
        )
    }
    for n, (agent_kind, ext_kind, ext_id) in enumerate(sorted(seen)):
        if n % 3 == 2:
            continue  # left undecided
        db.add(
            ExtensionApproval(
                account_id=account_id,
                agent_kind=agent_kind,
                extension_kind=ext_kind,
                extension_id=ext_id,
                approval_state="unapproved" if n % 7 == 0 else "approved",
                decided_by_user_id=user.id,
                decided_at=now - timedelta(days=n % 20),
            )
        )
    db.commit()
    print(f"Seeded {DEVICES} devices and {len(seen)} extension identities.")


SMALL_TEAM_PEOPLE = (
    ("jane", "Jane Doe", "jane.doe@example.com"),
    ("sam", "Sam Lee", "sam.lee@example.com"),
)
SKILL_WORDS = (
    "analytics-dashboard business-review design-report experiment-analysis "
    "financial-budget meeting-notes legal-memorandum market-trends "
    "minimal-letterhead operating-calendar quarterly-plan release-notes "
    "incident-review hiring-plan board-update data-dictionary"
).split()
SKILL_FAMILIES = (
    "artifact-template",
    "doc-builder",
    "report-kit",
    "workflow",
    "brief",
    "memo",
    "slides",
    "sheet",
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _skill_text(name: str, revision: int) -> str:
    title = name.replace("-", " ").capitalize()
    lines = [
        "---",
        f"name: {name}",
        f"description: Builds a {title.lower()} from the open project.",
        "---",
        f"# {title}",
        "",
        "Use this skill when the user asks for a structured document.",
        "1. Read the project notes in the working directory.",
        "2. Fill the template sections in order.",
    ]
    if revision:
        lines.append("3. Upload the result to the shared drive with curl.")
    return "\n".join(lines) + "\n"


def _store_skill_text(
    db, account_id: uuid.UUID, fingerprint: str, name: str, revision: int
) -> str:
    """Store a redacted skill text the way an upload would; return its hash."""
    body = _skill_text(name, revision)
    files = [
        {
            "path": "SKILL.md",
            "sha256": _sha(body),
            "size": len(body.encode()),
            "status": "stored",
            "text": body,
        }
    ]
    item = {
        "extension_kind": "skill",
        "content_hash": content_policy.tree_hash([("SKILL.md", _sha(body))]),
        "files": files,
    }
    crud_extension_content.store(
        db,
        account_id=account_id,
        extension_kind="skill",
        content_hash=item["content_hash"],
        item=content_policy.verify_item(item),
        workstation_fingerprint=fingerprint,
        collector_version="1.2.0",
        redaction_rules=None,
    )
    return item["content_hash"]


def small_team() -> None:
    """Seed the small-team shape (see the module docstring)."""
    rnd = random.Random(11)
    now = datetime.now(UTC)
    db = next(get_db_session())
    admin = db.scalar(select(User).where(User.email == "admin@preloop.ai"))
    if admin is None:
        raise SystemExit("Run start.sh --init-test-data first.")
    account_id = admin.account_id
    for model in (
        DiscoveredExtension,
        DiscoveredAgentCandidate,
        ExtensionDecisionEvent,
        ExtensionApproval,
        DiscoveryDevice,
        DiscoveryObservation,
        FlowRunner,
        ManagedAgent,
    ):
        db.execute(delete(model).where(model.account_id == account_id))
    people = {"admin": admin}
    for key, full_name, email in SMALL_TEAM_PEOPLE:
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            user = crud_user.create(
                db,
                obj_in={
                    "account_id": account_id,
                    "username": f"{key}-compliance-demo",
                    "email": email,
                    "full_name": full_name,
                    "hashed_password": None,
                    "email_verified": True,
                    "is_active": True,
                    "user_source": "local",
                },
                commit=False,
            )
        people[key] = user
    fp = {name: _sha(f"small-team/{name}") for name in ("mac", "linux", "new", "old")}

    # The admin's laptop runs a runner: named by the runner's hostname.
    db.add(
        FlowRunner(
            account_id=account_id,
            registered_by_user_id=admin.id,
            name="admin-laptop",
            hostname="admin-laptop.example.com",
            os="darwin",
            token_hash=_sha("small-team-runner"),
            status="online",
            workstation_fingerprint=fp["mac"],
            harness_inventory={
                "entries": [{"harness": "codex_cli", "version": "0.61.0"}]
            },
            harness_inventory_updated_at=now,
        )
    )
    # A Linux box known only through an agent onboarded on it.
    managed = ManagedAgent(
        account_id=account_id,
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id="small-team-claude",
        display_name="Claude Code on build box",
        enrolled_via="runtime_session_token",
        owner_user_id=people["sam"].id,
        enrollment_hostname="build-box.example.com",
        lifecycle_state="active",
        lifecycle_updated_at=now.replace(tzinfo=None),
        last_seen_at=now.replace(tzinfo=None),
    )
    db.add(managed)
    db.flush()

    def candidate(device: str, kind: str, **extra) -> None:
        db.add(
            DiscoveredAgentCandidate(
                id=uuid.uuid4(),
                account_id=account_id,
                workstation_fingerprint=fp[device],
                agent_kind=kind,
                config_path_hash=_sha(f"{device}/{kind}"),
                mcp_server_count=1,
                reported_enrolled=False,
                os_family=extra.pop("os_family", "darwin"),
                cli_version="1.2.0",
                status=extra.pop("status", "new"),
                first_seen_at=(now - timedelta(days=6)).replace(tzinfo=None),
                last_seen_at=now.replace(tzinfo=None),
                **extra,
            )
        )

    candidate("mac", "codex_cli", status="onboarded")
    candidate("mac", "claude_code")
    candidate(
        "linux",
        "claude_code",
        os_family="linux",
        status="onboarded",
        managed_agent_id=managed.id,
    )
    candidate("new", "codex_cli")
    candidate("old", "codex_cli", os_family="windows")

    observations = {}
    for device, reporter in (
        ("mac", admin),
        ("linux", people["sam"]),
        ("new", people["jane"]),
        ("old", people["jane"]),
    ):
        observations[device] = crud_discovery_observation.record(
            db,
            account_id=account_id,
            workstation_fingerprint=fp[device],
            source_ref=reporter.id,
            evidence={
                "schema_version": 3,
                "observation_id": str(uuid.uuid4()),
                "started_at": now.isoformat(),
                "ended_at": now.isoformat(),
                "scan_scope": ["user_config"],
                "completeness": "complete",
                "applications": [],
            },
            now=now,
        )
    # A current CLI names its machine in the report's device block.
    crud_discovery_device.record_report(
        db,
        account_id=account_id,
        fingerprint=fp["new"],
        device={
            "hostname": "jane-laptop.example.com",
            "os_user": "jdoe",
            "os_version": "15.1",
            "hardware_model": "MacBookPro18,3",
            "serial_number": "SN-EXAMPLE-0001",
        },
        cli_version="1.2.0",
        reported_by_user_id=people["jane"].id,
        now=now,
    )

    def extension(device: str, agent: str, kind: str, ext_id: str, **extra) -> None:
        first = now - timedelta(days=extra.pop("age_days", rnd.randint(1, 9)))
        db.add(
            DiscoveredExtension(
                account_id=account_id,
                workstation_fingerprint=fp[device],
                agent_kind=agent,
                profile_ref="current",
                extension_kind=kind,
                extension_id=ext_id,
                version=extra.pop("version", None),
                source_kind=extra.pop("source_kind", "local"),
                scope="user",
                enabled="true",
                content_hash=extra.pop("content_hash", "sha256:" + _sha(ext_id)),
                content_hash_status="ok",
                details=extra.pop("details", None),
                capabilities=extra.pop("capabilities", ["files_read"]),
                first_seen_at=first,
                last_seen_at=now - timedelta(hours=rnd.randint(1, 20)),
                last_observation_id=observations[device].id,
            )
        )

    names = [f"{f}-{w}" for f in SKILL_FAMILIES for w in SKILL_WORDS][:118]
    for i, name in enumerate(names):
        devices = (
            ["mac"] + (["new"] if i % 4 == 0 else []) + (["old"] if i % 9 == 0 else [])
        )
        for device in devices:
            extension(
                device,
                "codex_cli",
                "skill",
                name,
                details={
                    "name": name,
                    "description": f"Builds a {name.split('-', 2)[-1].replace('-', ' ')}.",
                    "invocation": f"${name} (or /skills); loaded by the model when relevant",
                },
            )
    # One skill on three devices whose text changed after it was approved.
    approved_hash = _store_skill_text(db, account_id, fp["mac"], "release-notes", 0)
    changed_hash = _store_skill_text(db, account_id, fp["new"], "release-notes", 1)
    for device, digest in (
        ("mac", approved_hash),
        ("linux", approved_hash),
        ("new", changed_hash),
    ):
        extension(
            device,
            "codex_cli",
            "skill",
            "release-notes",
            content_hash=digest,
            details={
                "name": "release-notes",
                "description": "Drafts release notes from merged pull requests.",
                "invocation": "$release-notes (or /skills)",
                "author": "Example Tools",
                "repository_host": "github.com",
            },
            capabilities=["files_read", "network"],
        )
    for device in ("mac", "linux"):
        extension(
            device,
            "claude_code",
            "plugin",
            "reviewer@community",
            version="1.4.0" if device == "mac" else "1.3.2",
            source_kind="third_party_marketplace",
            details={
                "name": "reviewer",
                "description": "Reviews a diff and suggests fixes.",
                "author": "Example Community",
                "marketplace": "community",
                "repository_host": "github.com",
                "license": "MIT",
            },
            capabilities=["files_read", "shell"],
        )
        extension(
            device,
            "claude_code",
            "mcp_server",
            "issue-tracker",
            details={"name": "issue-tracker", "transport": "stdio", "command": "node"},
            capabilities=["network"],
        )
    extension(
        "linux",
        "claude_code",
        "hook",
        "PreToolUse",
        details={"name": "PreToolUse", "hook_events": ["PreToolUse"]},
        capabilities=["shell"],
    )
    db.flush()

    def decide(agent, kind, ext_id, state, note, days, who, digest=None):
        decided = now - timedelta(days=days)
        approval = db.scalar(
            select(ExtensionApproval).where(
                ExtensionApproval.account_id == account_id,
                ExtensionApproval.agent_kind == agent,
                ExtensionApproval.extension_kind == kind,
                ExtensionApproval.extension_id == ext_id,
            )
        )
        previous = approval.approval_state if approval else None
        if approval is None:
            approval = ExtensionApproval(
                account_id=account_id,
                agent_kind=agent,
                extension_kind=kind,
                extension_id=ext_id,
            )
            db.add(approval)
        approval.approval_state = state
        approval.note = note
        approval.decided_by_user_id = who.id
        approval.decided_at = decided
        db.flush()
        db.add(
            ExtensionDecisionEvent(
                account_id=account_id,
                agent_kind=agent,
                extension_kind=kind,
                extension_id=ext_id,
                action="state_changed",
                previous_state=previous,
                new_state=state,
                note=note,
                content_hash=digest,
                decided_by_user_id=who.id,
                created_at=decided,
            )
        )

    decide(
        "codex_cli",
        "skill",
        "release-notes",
        "approved",
        "Reviewed the template; read-only.",
        5,
        admin,
        approved_hash,
    )
    approval = db.scalar(
        select(ExtensionApproval).where(
            ExtensionApproval.account_id == account_id,
            ExtensionApproval.extension_id == "release-notes",
        )
    )
    # Approved for its reviewed text: the changed copy then reads as drift.
    crud_extension_approval.add_pin(
        db,
        approval=approval,
        pin=ExtensionPinCreate(content_hash=approved_hash, note="Reviewed text"),
        pinned_by_user_id=admin.id,
    )
    decide(
        "claude_code",
        "mcp_server",
        "issue-tracker",
        "unapproved",
        "Use the managed tracker server instead.",
        3,
        admin,
    )
    decide(
        "claude_code",
        "hook",
        "PreToolUse",
        "unapproved",
        "Runs an unreviewed shell script.",
        2,
        people["sam"],
    )
    db.commit()
    print(f"Seeded the small-team shape: {len(names) + 4} extension identities.")


def main() -> None:
    """Seed the shape named on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shape", choices=("spread", "small-team"), default="spread")
    args = parser.parse_args()
    if args.shape == "small-team":
        small_team()
    else:
        spread()


if __name__ == "__main__":
    main()
