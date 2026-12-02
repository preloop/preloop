"""Seed synthetic compliance data for local console review.

Creates discovered agents and extensions on 14 synthetic devices for the
first account with an ``admin@preloop.ai`` user (the ``init_test_data``
admin). All identifiers are synthetic. Re-running replaces the seeded rows.

Usage: ``python scripts/seed_compliance_demo.py``
"""

from __future__ import annotations

import hashlib
import random
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from preloop.models.db.session import get_db_session
from preloop.models.models import (
    DiscoveredAgentCandidate,
    DiscoveredExtension,
    ExtensionApproval,
    User,
)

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


def main() -> None:
    """Seed the demo rows."""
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


if __name__ == "__main__":
    main()
