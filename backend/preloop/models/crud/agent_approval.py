"""Agent-type approvals, their history, and the sightings they apply to."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Text, cast, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_label
from preloop.models import models

MAX_AGENT_DECISION_EVENTS = 500


def _aware_utc(value: datetime | None) -> datetime | None:
    """Read a naive timestamp as UTC so every sighting compares.

    Args:
        value: Aware, naive (implicitly UTC) or missing timestamp.

    Returns:
        The same instant as an aware UTC datetime, or None.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


#: Runner harness ids that name the same product as a discovery agent kind.
HARNESS_AGENT_KINDS = {
    "claude_code": "claude_code",
    "codex_cli": "codex_cli",
    "cursor_cli": "cursor",
    "gemini_cli": "gemini_cli",
    "copilot_cli": "copilot",
    "opencode": "opencode",
    "deepseek": "deepseek",
    "devin_cli": "devin_cli",
    "claude_desktop": "claude_desktop",
    "vscode_copilot": "vscode_copilot",
}


class CRUDAgentApproval:
    """Read and write ``agent_approval`` rows and their history."""

    def get(
        self, db: Session, *, account_id: UUID, agent_kind: str
    ) -> models.AgentApproval | None:
        """Return the decision for one agent type, or None.

        Args:
            db: Active session.
            account_id: Account to read.
            agent_kind: Agent type, for example ``claude_code``.

        Returns:
            The row, or None when nobody decided.
        """
        return db.scalar(
            select(models.AgentApproval).where(
                models.AgentApproval.account_id == account_id,
                models.AgentApproval.agent_kind == agent_kind,
            )
        )

    def list_for_account(
        self, db: Session, *, account_id: UUID
    ) -> list[models.AgentApproval]:
        """Return every agent-type decision on the account, by type.

        Args:
            db: Active session.
            account_id: Account to read.

        Returns:
            Rows ordered by agent type.
        """
        return list(
            db.scalars(
                select(models.AgentApproval)
                .where(models.AgentApproval.account_id == account_id)
                .order_by(models.AgentApproval.agent_kind)
            )
        )

    def type_scope(
        self,
        db: Session,
        *,
        account_id: UUID,
        agent_kind: str,
        actor: UUID,
        review_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Bind the account-wide policy to the exact set of reported installations."""
        from preloop.schemas.agent_approval import AgentApprovalSummary

        from . import discovery_review, discovery_rule

        c = models.DiscoveredAgentCandidate
        routed = (
            discovery_review.require_waiting(
                db, account_id, actor, review_id, (agent_kind, "agent", "")
            )
            if review_id
            else None
        )
        # The digest excludes heartbeat times. No paths or device lists leave SQL.
        entries = func.jsonb_agg(
            aggregate_order_by(
                func.jsonb_build_array(
                    c.id, c.workstation_fingerprint, c.agent_version
                ),
                c.id,
            )
        )
        total, count, versions, signature = db.execute(
            select(
                func.count(c.id),
                func.count(c.workstation_fingerprint.distinct()),
                func.array_agg(c.agent_version.distinct()),
                func.sha256(func.convert_to(cast(entries, Text), "UTF8")),
            ).where(
                c.account_id == account_id,
                c.agent_kind == agent_kind,
                c.status != "ignored",
            )
        ).one()
        from preloop.services.agent_policy import _policy_of, evaluate

        row = self.get(db, account_id=account_id, agent_kind=agent_kind)
        policy = _policy_of(row)
        impact = []
        for version, installations, devices in db.execute(
            select(
                c.agent_version,
                func.count(),
                func.count(c.workstation_fingerprint.distinct()),
            )
            .where(
                c.account_id == account_id,
                c.agent_kind == agent_kind,
                c.status != "ignored",
            )
            .group_by(c.agent_version)
            .order_by(c.agent_version)
        ):
            verdict, reason = evaluate(policy, version)
            impact.append(
                dict(
                    version=version,
                    installations=installations,
                    devices=devices,
                    verdict=verdict,
                    reason=reason,
                )
            )
        return dict(
            impact=impact,
            agent_kind=agent_kind,
            total=total,
            device_count=count,
            decision=AgentApprovalSummary.model_validate(row) if row else None,
            releases=routed.facts["versions"]
            if routed
            else sorted(v for v in (versions or []) if v),
            evidence_revision=discovery_rule.digest(
                account_id,
                actor,
                review_id,
                agent_kind,
                row.revision if row else 0,
                bytes(signature).hex() if signature else None,
            ),
        )

    def type_page(
        self,
        db: Session,
        *,
        account_id: UUID,
        agent_kind: str,
        viewer: models.User,
        cursor: UUID | None,
        limit: int,
    ) -> dict[str, Any]:
        """Read a bounded installation page with a tenant and type scoped anchor."""
        if account_id != viewer.account_id:
            raise ValueError("Check the latest devices")
        c = models.DiscoveredAgentCandidate
        query = select(c).where(
            c.account_id == account_id,
            c.agent_kind == agent_kind,
            c.status != "ignored",
        )
        if cursor:
            if db.scalar(query.where(c.id == cursor)) is None:
                raise ValueError("Check the latest devices")
            query = query.where(c.id > cursor)
        rows = list(db.scalars(query.order_by(c.id).limit(limit + 1)))
        from preloop.services.agent_policy import _policy_of, evaluate

        from . import discovery_progress

        decision = self.get(db, account_id=account_id, agent_kind=agent_kind)
        evidence = discovery_progress.version_reports(
            db, viewer, rows[:limit], {agent_kind: decision} if decision else {}
        )
        devices = []
        for r in rows[:limit]:
            verdict, reason = evaluate(_policy_of(decision), r.agent_version)
            devices.append(
                dict(
                    device=r.workstation_fingerprint,
                    version=r.agent_version,
                    source="discovery",
                    last_seen_at=_aware_utc(r.last_seen_at),
                    verdict=verdict,
                    reason=reason,
                    **evidence[r.id],
                )
            )
        return dict(
            next_cursor=rows[limit - 1].id if len(rows) > limit else None,
            devices=devices,
        )

    def set_state(
        self,
        db: Session,
        *,
        account_id: UUID,
        agent_kind: str,
        approval_state: str,
        min_version: str | None,
        blocked_versions: list[str],
        note: str | None,
        decided_by_user_id: UUID | None,
        expected_revision: int | None = None,
        exact_version: str | None = None,
        review_id: UUID | None = None,
        evidence_revision: str | None = None,
    ) -> tuple[models.AgentApproval, str | None]:
        """Upsert one decision and append its history row.

        The caller owns the transaction.

        Args:
            db: Active session.
            account_id: Account that owns the decision.
            agent_kind: Agent type.
            approval_state: ``approved``, ``unapproved`` or ``unknown``.
            min_version: Oldest allowed version, or None.
            blocked_versions: Exact versions or ``prefix.*`` entries.
            note: Optional reason.
            decided_by_user_id: User making the change.
            expected_revision: Current decision revision at preview.
            exact_version: Complete release string, including any suffix.
            review_id: Optional routed Inbox item.
            evidence_revision: Fingerprint of the reviewed installations.

        Returns:
            The row and the state it replaced (None when new).
        """
        from . import discovery_review
        from .expected_device import crud_expected_device

        if exact_version and (
            approval_state != "approved" or min_version or blocked_versions
        ):
            raise ValueError("A pin cannot be combined with version ranges")
        crud_expected_device.lock_account(db, account_id=account_id)
        if expected_revision is not None or review_id or exact_version:
            if not decided_by_user_id or expected_revision is None:
                raise ValueError("Review this type first")
            scope = self.type_scope(
                db,
                account_id=account_id,
                agent_kind=agent_kind,
                actor=decided_by_user_id,
                review_id=review_id,
            )
            if (
                not scope["total"]
                or scope["evidence_revision"] != evidence_revision
                or exact_version
                and exact_version not in scope["releases"]
            ):
                raise ValueError("Reports changed. Check the latest devices.")
        now = datetime.now(UTC)
        row = db.scalar(
            select(models.AgentApproval)
            .where(
                models.AgentApproval.account_id == account_id,
                models.AgentApproval.agent_kind == agent_kind,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        previous = row.approval_state if row is not None else None
        revision = row.revision if row else 0
        if expected_revision is not None and revision != expected_revision:
            raise ValueError("This decision changed. Check the latest version.")
        if row and row.exact_version and expected_revision is None:
            raise ValueError("Review the release pin before replacing it")
        if row is None:
            row = models.AgentApproval(account_id=account_id, agent_kind=agent_kind)
            db.add(row)
        row.revision = revision + 1
        row.exact_version = exact_version
        row.approval_state = approval_state
        row.min_version = min_version
        row.blocked_versions = blocked_versions or None
        row.note = note
        row.decided_by_user_id = decided_by_user_id
        row.decided_at = now
        db.add(
            models.AgentDecisionEvent(
                account_id=account_id,
                agent_kind=agent_kind,
                revision=row.revision,
                exact_version=exact_version,
                previous_state=previous,
                new_state=approval_state,
                min_version=min_version,
                blocked_versions=blocked_versions or None,
                note=note,
                decided_by_user_id=decided_by_user_id,
                created_at=now,
            )
        )
        db.flush()
        discovery_review.refresh(
            db,
            account_id,
            actor=decided_by_user_id,
            subjects={(agent_kind, "agent", "")},
        )
        return row, previous

    def list_events(
        self, db: Session, *, account_id: UUID, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Return the newest agent decisions first, with the decider's name.

        Args:
            db: Active session.
            account_id: Account to read.
            limit: Maximum rows, capped at ``MAX_AGENT_DECISION_EVENTS``.

        Returns:
            Plain dicts ready for the response schema.
        """
        event, user = models.AgentDecisionEvent, models.User
        statement = (
            select(event, member_label(user), user.id)
            .outerjoin(
                user,
                (user.id == event.decided_by_user_id)
                & (user.account_id == event.account_id),
            )
            .where(event.account_id == account_id)
            .order_by(event.created_at.desc(), event.id.desc())
            .limit(max(1, min(limit, MAX_AGENT_DECISION_EVENTS)))
        )
        return [
            {
                "id": row.id,
                "created_at": row.created_at,
                "agent_kind": row.agent_kind,
                "previous_state": row.previous_state,
                "new_state": row.new_state,
                "exact_version": row.exact_version,
                "revision": row.revision,
                "min_version": row.min_version,
                "blocked_versions": row.blocked_versions or [],
                "note": row.note,
                "decided_by_user_id": actor_id,
                "decided_by": name,
            }
            for row, name, actor_id in db.execute(statement).all()
        ]

    def sightings(
        self, db: Session, *, account_id: UUID, include_runner_versions: bool
    ) -> list[dict[str, Any]]:
        """Return every place an agent type was seen on the account.

        Sources are discovery candidates (one per agent on a workstation,
        ignored ones left out) and, where a runner reports one, its harness
        inventory, which carries the installed version.

        Args:
            db: Active session.
            account_id: Account to read.
            include_runner_versions: Harness versions are admin-only data;
                False drops them, leaving the version unknown.

        Returns:
            Dicts with ``agent_kind``, ``version``, ``device``, ``source``,
            ``onboarded``, ``candidate_id``, ``first_seen_at``, ``last_seen_at``.
        """
        out: list[dict[str, Any]] = []
        candidate = models.DiscoveredAgentCandidate
        for row in db.scalars(
            select(candidate).where(
                candidate.account_id == account_id, candidate.status != "ignored"
            )
        ):
            out.append(
                {
                    "agent_kind": row.agent_kind,
                    "version": row.agent_version,
                    "device": row.workstation_fingerprint,
                    "source": "discovery",
                    "onboarded": models.candidate_is_onboarded(
                        row.status, row.managed_agent_id
                    ),
                    "candidate_id": row.id,
                    # Candidate columns are naive (UTC); runner ones are aware.
                    "first_seen_at": _aware_utc(row.first_seen_at),
                    "last_seen_at": _aware_utc(row.last_seen_at),
                }
            )
        runner = models.FlowRunner
        for runner_row in db.scalars(
            select(runner).where(
                runner.account_id == account_id,
                runner.harness_inventory.is_not(None),
            )
        ):
            entries = (runner_row.harness_inventory or {}).get("entries") or []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                kind = HARNESS_AGENT_KINDS.get(str(entry.get("harness") or ""))
                if kind is None:
                    continue
                version = entry.get("version") if include_runner_versions else None
                out.append(
                    {
                        "agent_kind": kind,
                        "version": version if isinstance(version, str) else None,
                        "device": runner_row.workstation_fingerprint
                        or str(runner_row.id),
                        "source": "runner",
                        "onboarded": True,
                        "candidate_id": None,
                        "first_seen_at": _aware_utc(runner_row.created_at),
                        "last_seen_at": _aware_utc(
                            runner_row.harness_inventory_updated_at
                            or runner_row.updated_at
                        ),
                    }
                )
        return out


crud_agent_approval = CRUDAgentApproval()
