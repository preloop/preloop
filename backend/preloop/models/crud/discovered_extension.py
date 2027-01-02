"""Extension presence reconciliation; incomplete scans never prove removal."""

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import String, and_, case, cast, func, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.orm import Session, aliased

from preloop.models import models
from preloop.schemas.discovery_evidence import DiscoveryEvidence
from preloop.schemas.extension_capabilities import (
    capability_keys,
    extension_capabilities,
)

from .expected_device import crud_expected_device
from .extension_approval import (
    approval_join,
    crud_extension_approval,
    decode_cursor,
    effective_state,
    effective_state_sql,
    encode_cursor,
    is_preloop_managed_hook,
    legacy_any_version_sql,
    preloop_managed_sql,
)
from .extension_approval import approval_mode as mode_of

CONTENT_HASH_BUCKETS = 20

#: Effective states behind each Compliance verdict.
EXTENSION_VERDICT_STATES: dict[str, tuple[str, ...]] = {
    "needs_decision": ("unknown", "content_changed", "content_unverified"),
    "not_allowed": ("unapproved",),
    "approved": ("approved",),
}


def identity_preloop_managed() -> Any:
    """Preloop-hook test over every present row of one extension identity.

    A hook's identifier is its event, so a Preloop hook and a third-party hook
    on the same event share an identity. Like the grouped inventory, the
    identity counts as Preloop's only when every one of its rows is.
    """
    model = models.DiscoveredExtension
    return func.bool_and(preloop_managed_sql()).over(
        partition_by=(model.agent_kind, model.extension_kind, model.extension_id)
    )


#: Devices and people named per extension; the rest load on demand.
SAMPLE_LIMIT = 20


def after_inventory() -> Any:
    """Identify later installations and changes, even for pre-upgrade reports.

    A removed installation is still evidence of an earlier scan. The marker
    also covers empty scans, which leave no installation behind.
    """
    d, start = models.DiscoveredExtension, models.DiscoveryStart
    earlier = aliased(d)
    return or_(
        d.content_changed_at > d.first_seen_at,
        select(start.id)
        .where(
            start.account_id == d.account_id,
            start.workstation_fingerprint == d.workstation_fingerprint,
            start.agent_kind == d.agent_kind,
            start.received_at < d.first_seen_at,
        )
        .exists(),
        select(earlier.id)
        .where(
            earlier.account_id == d.account_id,
            earlier.workstation_fingerprint == d.workstation_fingerprint,
            earlier.agent_kind == d.agent_kind,
            earlier.first_seen_at < d.first_seen_at,
        )
        .exists(),
    )


def needs_decision_sql(
    account_id: UUID, state: Any, *, inbox_only: bool = False
) -> Any:
    """Select actionable installations joined to their account approval.

    A configured rule keeps the existing page verdicts. The unruled Inbox
    and pages skip initial inventory unless an explicit approval is stale.
    Keep the account rule lookup independent of the installation scan.
    """
    eligible = or_(
        after_inventory(), models.ExtensionApproval.approval_state == "approved"
    )
    if not inbox_only:
        rule = models.DiscoveryRule
        eligible = or_(
            select(rule.id).where(rule.account_id == account_id).exists(), eligible
        )
    return and_(state.in_(EXTENSION_VERDICT_STATES["needs_decision"]), eligible)


class CRUDDiscoveredExtension:
    """Persist bounded reports and expose joined inventory for console and plugins."""

    def upsert_from_report(
        self,
        db: Session,
        *,
        account_id: UUID,
        workstation_fingerprint: str,
        evidence: DiscoveryEvidence,
        observation_id: UUID,
        now: datetime | None = None,
    ) -> None:
        """Union app contexts before reconciliation, serialized per account.

        A delayed or replayed observation cannot overwrite a newer context. Every
        context must be complete to remove an absent row from that profile/app.
        """
        crud_expected_device.lock_account(db, account_id=account_id)
        from . import discovery_rule, hook_ownership
        from .notification_delivery import publish

        legacy = discovery_rule.get(db, account_id) is None
        received = now or datetime.now(UTC)
        model = models.DiscoveredExtension
        contexts: dict[tuple[str, str], list[Any]] = defaultdict(list)
        for app in evidence.applications:
            if app.extensions is not None:
                contexts[(app.profile_ref or "current", app.agent_kind)].append(app)
        initial: dict[str, bool] = {}
        limits = hook_ownership.limits(
            db,
            account_id,
            (
                extension.content_hash
                for apps in contexts.values()
                for app in apps
                for extension in app.extensions
                if extension.kind == "hook" and extension.content_hash
            ),
        )
        for (profile_ref, agent_kind), apps in contexts.items():
            rows = list(
                db.scalars(
                    select(model).where(
                        model.account_id == account_id,
                        model.workstation_fingerprint == workstation_fingerprint,
                        model.profile_ref == profile_ref,
                        model.agent_kind == agent_kind,
                    )
                )
            )
            # Stored source windows, not client-controlled receipt times, determine
            # whether this report is newer than the current context snapshot.
            observation = models.DiscoveryObservation
            previous = db.execute(
                select(observation.ended_at, observation.received_at)
                .where(
                    observation.account_id == account_id,
                    observation.workstation_fingerprint == workstation_fingerprint,
                    observation.id != observation_id,
                    observation.evidence.contains(
                        {
                            "applications": [
                                {
                                    "agent_kind": agent_kind,
                                    "extensions": [],
                                    "profile_ref": None
                                    if profile_ref == "current"
                                    else profile_ref,
                                }
                            ],
                        }
                    ),
                )
                .order_by(observation.ended_at.desc(), observation.received_at.desc())
                .limit(1)
            ).first()
            latest = previous.ended_at if previous else None
            if (
                latest is not None
                and (
                    latest.replace(tzinfo=UTC)
                    if latest.tzinfo is None
                    else latest.astimezone(UTC)
                )
                > evidence.ended_at
            ):
                continue
            if agent_kind not in initial:
                start = models.DiscoveryStart
                marker = db.scalar(
                    select(start.id).where(
                        start.account_id == account_id,
                        start.workstation_fingerprint == workstation_fingerprint,
                        start.agent_kind == agent_kind,
                    )
                )
                initial[agent_kind] = False
                if marker is None:
                    prior = db.scalar(
                        select(model.first_seen_at)
                        .where(
                            model.account_id == account_id,
                            model.workstation_fingerprint == workstation_fingerprint,
                            model.agent_kind == agent_kind,
                        )
                        .order_by(model.first_seen_at)
                        .limit(1)
                    )
                    initial[agent_kind] = prior is None and latest is None
                    db.add(
                        start(
                            account_id=account_id,
                            workstation_fingerprint=workstation_fingerprint,
                            agent_kind=agent_kind,
                            received_at=prior
                            or (previous.received_at if previous else received),
                        )
                    )
            existing = {
                (
                    row.extension_kind,
                    row.extension_id,
                    row.scope,
                    row.project_ref_hash,
                ): row
                for row in rows
            }
            seen = set()
            for app in apps:
                for extension in app.extensions:
                    key = (
                        extension.kind,
                        extension.id,
                        extension.scope,
                        extension.project_ref_hash,
                    )
                    seen.add(key)
                    row = existing.get(key)
                    # Text that no scan could read before, such as a linked
                    # skill under an older CLI, has nothing to differ from.
                    first_read = (
                        row is not None
                        and not row.content_hash
                        and row.version == extension.version
                        and (
                            row.content_changed_at is None
                            or row.content_changed_at <= row.first_seen_at
                        )
                    )
                    changed = (
                        row is None
                        or (
                            row.content_hash != extension.content_hash
                            and not first_read
                        )
                        or (
                            not extension.content_hash
                            and row.version != extension.version
                        )
                    )
                    if legacy and not initial[agent_kind] and changed:
                        # A second device seeing the same version is not a new review.
                        known = select(model.id).where(
                            model.account_id == account_id,
                            model.agent_kind == agent_kind,
                        )
                        phase = extension.content_hash or "unknown"
                        if not extension.content_hash and extension.version:
                            known = known.where(model.version == extension.version)
                            phase = f"version:{extension.version}"
                        if not db.scalar(
                            known.where(
                                model.extension_kind == extension.kind,
                                model.extension_id == extension.id,
                                model.content_hash == extension.content_hash,
                            ).limit(1)
                        ):
                            publish(
                                db,
                                account_id,
                                f"discovery:{agent_kind}:{extension.kind}:{extension.id}",
                                "review",
                                phase=phase,
                            )
                    if row is None:
                        row = model(
                            account_id=account_id,
                            workstation_fingerprint=workstation_fingerprint,
                            profile_ref=profile_ref,
                            agent_kind=agent_kind,
                            extension_kind=extension.kind,
                            extension_id=extension.id,
                            scope=extension.scope,
                            project_ref_hash=extension.project_ref_hash,
                            first_seen_at=received,
                            content_changed_at=received,
                        )
                        db.add(row)
                        existing[key] = row
                    elif changed:
                        row.content_changed_at = received
                    for field in (
                        "version",
                        "source_kind",
                        "source_ref_hash",
                        "enabled",
                        "content_hash",
                        "content_hash_status",
                        "event",
                        "id_hashed",
                    ):
                        setattr(row, field, getattr(extension, field))
                    if agent_kind == "codex":
                        row.load_state = extension.load_state
                    row.details = (
                        extension.details.model_dump(mode="json")
                        if extension.details is not None
                        else None
                    )
                    if extension.kind == "hook" and row.details is not None:
                        # Stored text outranks the flags of an older collector.
                        row.details = hook_ownership.corrected(
                            row.details, limits.get(extension.content_hash or "")
                        )
                    row.capabilities = capability_keys(extension.kind, row.details)
                    row.hook_count = extension.count
                    row.present = True
                    row.last_seen_at = received
                    row.last_observation_id = observation_id
            complete = evidence.completeness != "failed" and all(
                app.completeness == "complete" for app in apps
            )
            # Failed profiles make their app claims insufficient for absence.
            complete = complete and all(
                profile.completeness != "failed"
                for profile in evidence.profiles
                if profile.profile_ref == profile_ref
            )
            # A kind the collector fully enumerated proves its removals even
            # when another kind (an unreadable linked skill, say) was partial.
            usable = evidence.completeness != "failed" and all(
                profile.completeness != "failed"
                for profile in evidence.profiles
                if profile.profile_ref == profile_ref
            )
            complete_kinds = {
                kind
                for kind in (
                    "plugin",
                    "skill",
                    "hook",
                    "command",
                    "mcp_server",
                )
                if usable
                and all(
                    app.completeness == "complete"
                    or (app.kind_completeness or {}).get(kind) == "complete"
                    for app in apps
                )
            }
            managed_complete = all(
                app.codex_managed_policy is not None
                and not app.codex_managed_policy.incomplete
                for app in apps
            )
            legacy_codex = agent_kind == "codex" and all(
                app.codex_managed_policy is None for app in apps
            )
            for key, row in existing.items():
                if legacy_codex:
                    row.load_state = None
                if row.scope == "managed" and not managed_complete:
                    continue
                if key not in seen and (complete or key[0] in complete_kinds):
                    row.present = False
                    row.last_observation_id = observation_id
            db.flush()

    def coverage(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprint: str | None = None,
        fingerprints: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return coverage facts from each device's latest account-local report."""
        model = models.DiscoveryObservation
        query = select(model.id, model.workstation_fingerprint).where(
            model.account_id == account_id
        )
        if fingerprint:
            query = query.where(model.workstation_fingerprint == fingerprint)
        if fingerprints is not None:
            query = query.where(model.workstation_fingerprint.in_(fingerprints))
        latest = (
            query.distinct(model.workstation_fingerprint)
            .order_by(
                model.workstation_fingerprint,
                model.ended_at.desc(),
                model.received_at.desc(),
            )
            .subquery()
        )
        # First select one id per device through the ordered index. Only then
        # extract bounded coverage metadata; never transfer extension payloads.
        rows = db.execute(
            select(
                model.workstation_fingerprint,
                model.evidence["collector_version"].as_string(),
                model.evidence["schema_version"].as_integer(),
                func.coalesce(
                    model.evidence["extension_completeness"].as_string(),
                    model.evidence["scope_completeness"]["user_config"].as_string(),
                    model.evidence["completeness"].as_string(),
                ),
                model.evidence["scan_scope"].contains(["user_config"]),
                model.evidence["extension_errors"],
                model.evidence["errors"],
                model.ended_at,
                # Only the small per-kind claims, not the extension lists.
                func.jsonb_path_query_array(
                    model.evidence,
                    cast("$.applications[*].kind_completeness", JSONPATH),
                ),
            ).join(latest, latest.c.id == model.id)
        )
        result = []
        for row in rows:
            device, collector, version, state, user_scope, errors, generic = row[:7]
            reported_at = row[7]
            # None: the collector made no per-kind claims (older CLIs).
            claims = [claim for claim in row[8] or [] if claim]
            partial_kinds = (
                sorted(
                    {
                        kind
                        for claim in claims
                        for kind, state in claim.items()
                        if state != "complete"
                    }
                )
                if claims
                else None
            )
            completeness = (
                "unknown"
                if (version or 1) < 3 or not user_scope
                else "complete"
                if state == "complete"
                else "partial"
            )
            result.append(
                {
                    "fingerprint": device,
                    "collector_version": collector,
                    "completeness": completeness,
                    # The report-wide codes cover every scan, such as an app
                    # that did not answer. They explain missing extensions only
                    # when the extension scan itself was not complete.
                    "reasons": errors
                    or (generic if completeness != "complete" else None)
                    or [],
                    "partial_kinds": partial_kinds,
                    "reported_at": reported_at,
                }
            )
        return result

    def completeness(
        self, db: Session, *, account_id: UUID, fingerprint: str | None = None
    ) -> Literal["complete", "partial", "unknown"]:
        """Describe the latest report per device without claiming unseen scope."""
        rows = self.coverage(db, account_id=account_id, fingerprint=fingerprint)
        return self.coverage_completeness(rows)

    @staticmethod
    def coverage_completeness(
        rows: list[dict[str, Any]],
    ) -> Literal["complete", "partial", "unknown"]:
        """Combine coverage, preserving unknown scope across devices."""
        if not rows or any(row["completeness"] == "unknown" for row in rows):
            return "unknown"
        return (
            "complete"
            if all(row["completeness"] == "complete" for row in rows)
            else "partial"
        )

    def name_for_content(
        self, db: Session, *, account_id: UUID, extension_kind: str, content_hash: str
    ) -> str:
        """Name the newest report of one version, or an empty string."""
        model = models.DiscoveredExtension
        row = db.execute(
            select(model.extension_id, model.details)
            .where(
                model.account_id == account_id,
                model.extension_kind == extension_kind,
                model.content_hash == content_hash,
            )
            .order_by(model.last_seen_at.desc(), model.id)
            .limit(1)
        ).first()
        return str((row.details or {}).get("name") or row.extension_id) if row else ""

    def count_for_account(self, db: Session, *, account_id: UUID) -> int:
        """Count distinct present extension identities without loading inventory."""
        model = models.DiscoveredExtension
        identities = (
            select(model.agent_kind, model.extension_kind, model.extension_id)
            .where(model.account_id == account_id, model.present.is_(True))
            .distinct()
            .subquery()
        )
        return int(db.scalar(select(func.count()).select_from(identities)) or 0)

    def count_by_decision(
        self, db: Session, *, account_id: UUID, require_evidence: bool = False
    ) -> dict[str, Any]:
        """Count distinct present identities by account decision.

        An identity with no decision row counts as ``unknown``.

        Args:
            db: Active session.
            account_id: Account to count.
            require_evidence: Require readable hashes for exact approvals.

        Returns:
            ``approved``, ``unapproved``, ``unknown`` and ``total`` counts, and
            ``verdicts``: identities per Compliance tab.
        """
        model, approval = models.DiscoveredExtension, models.ExtensionApproval
        identities = (
            select(
                model.agent_kind,
                model.extension_kind,
                model.extension_id,
                case(
                    (
                        approval.approval_state.is_(None) & identity_preloop_managed(),
                        literal("approved"),
                    ),
                    else_=func.coalesce(approval.approval_state, "unknown"),
                ).label("state"),
            )
            .outerjoin(approval, approval_join())
            .where(model.account_id == account_id, model.present.is_(True))
            .subquery()
        )
        identities = select(identities).distinct().subquery()
        counts = {"approved": 0, "unapproved": 0, "unknown": 0}
        for state, count in db.execute(
            select(identities.c.state, func.count()).group_by(identities.c.state)
        ).all():
            counts[str(state)] = int(count)
        return {
            **counts,
            "total": sum(counts.values()),
            "verdicts": self._count_by_verdict(
                db, account_id=account_id, require_evidence=require_evidence
            ),
            "legacy_any_version": self._count_legacy(db, account_id=account_id),
        }

    def count_waiting(
        self, db: Session, *, account_id: UUID, require_evidence: bool = False
    ) -> int:
        """Count installed identities with at least one actionable observation."""
        d = models.DiscoveredExtension
        state = effective_state_sql(require_evidence=require_evidence)
        keys = (
            select(d.agent_kind, d.extension_kind, d.extension_id)
            .outerjoin(models.ExtensionApproval, approval_join())
            .where(
                d.account_id == account_id,
                d.present,
                needs_decision_sql(account_id, state),
            )
            .distinct()
            .subquery()
        )
        return int(db.scalar(select(func.count()).select_from(keys)) or 0)

    def device_counts(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprints: list[str] | None = None,
        require_evidence: bool = False,
    ) -> list[dict[str, Any]]:
        """Count each device's present extensions and actionable decisions.

        One grouped statement for the whole account, so a fleet list never
        asks once per device. Counts are present rows, one per profile, scope
        and project, which is what the device's Extensions card lists, so a
        number in the list matches the rows its link opens.

        Args:
            db: Active session.
            account_id: Account to count.
            require_evidence: Require readable hashes for exact approvals.
            fingerprints: Only count the devices in this page when supplied.

        Returns:
            One dict per device with present extensions: ``fingerprint``,
            ``total``, ``needs_decision`` (actionable new, changed or unverified
            content), ``not_allowed`` and ``changed`` (content changed since
            approval, also counted in ``needs_decision``).
        """
        model = models.DiscoveredExtension
        state = effective_state_sql(require_evidence=require_evidence)
        query = (
            select(
                model.workstation_fingerprint,
                func.count(),
                func.count().filter(needs_decision_sql(account_id, state)),
                func.count().filter(state == "unapproved"),
                func.count().filter(state == "content_changed"),
            )
            .outerjoin(models.ExtensionApproval, approval_join())
            .where(model.account_id == account_id, model.present.is_(True))
            .group_by(model.workstation_fingerprint)
            .order_by(model.workstation_fingerprint)
        )
        if fingerprints is not None:
            query = query.where(model.workstation_fingerprint.in_(fingerprints))
        return [
            {
                "fingerprint": fingerprint,
                "total": int(total),
                "needs_decision": int(needs_decision),
                "not_allowed": int(not_allowed),
                "changed": int(changed),
            }
            for fingerprint, total, needs_decision, not_allowed, changed in db.execute(
                query
            ).all()
        ]

    def device_fingerprints(
        self,
        *,
        account_id: UUID,
        verdict: str,
        require_evidence: bool = False,
    ) -> Any:
        """Select the devices with a present extension in one verdict.

        The statement is composable, so a paged device list filters and
        counts by it in SQL instead of reading every device's counts.

        Args:
            account_id: Account whose reports count.
            verdict: ``needs_decision``, ``not_allowed``, ``content_changed``
                or ``present`` (any present extension).
            require_evidence: Require readable hashes for exact approvals.

        Returns:
            A select of distinct ``workstation_fingerprint`` values.
        """
        model = models.DiscoveredExtension
        query = (
            select(model.workstation_fingerprint)
            .where(model.account_id == account_id, model.present.is_(True))
            .distinct()
        )
        if verdict == "present":
            return query
        state = effective_state_sql(require_evidence=require_evidence)
        query = query.outerjoin(models.ExtensionApproval, approval_join())
        if verdict == "needs_decision":
            return query.where(needs_decision_sql(account_id, state))
        states = {"not_allowed": "unapproved", "content_changed": "content_changed"}
        return query.where(state == states[verdict])

    def _count_legacy(self, db: Session, *, account_id: UUID) -> int:
        """Count present identities whose approval predates content pinning."""
        model = models.DiscoveredExtension
        keys = (
            select(model.agent_kind, model.extension_kind, model.extension_id)
            .join(models.ExtensionApproval, approval_join())
            .where(
                model.account_id == account_id,
                model.present.is_(True),
                legacy_any_version_sql(),
            )
            .distinct()
            .subquery()
        )
        return int(db.scalar(select(func.count()).select_from(keys)) or 0)

    def _count_by_verdict(
        self, db: Session, *, account_id: UUID, require_evidence: bool = False
    ) -> dict[str, int]:
        """Count identities with any present device in each verdict.

        Matches the Compliance tabs: needs a decision covers ``unknown``,
        ``content_changed`` and ``content_unverified``.
        """
        model = models.DiscoveredExtension
        state = effective_state_sql(
            identity_preloop_managed(), require_evidence=require_evidence
        )
        verdict = case(
            (state == "approved", literal("approved")),
            (state == "unapproved", literal("not_allowed")),
            else_=literal("needs_decision"),
        ).label("verdict")
        rows = (
            select(model.agent_kind, model.extension_kind, model.extension_id, verdict)
            .outerjoin(models.ExtensionApproval, approval_join())
            .where(model.account_id == account_id, model.present.is_(True))
            .subquery()
        )
        rows = select(rows).distinct().subquery()
        counts = {"needs_decision": 0, "not_allowed": 0, "approved": 0}
        for key, count in db.execute(
            select(rows.c.verdict, func.count()).group_by(rows.c.verdict)
        ).all():
            counts[str(key)] = int(count)
        return counts

    def present_for_profile(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprint: str,
        profile_ref: str,
        agent_kind: str,
    ) -> list[models.DiscoveredExtension]:
        """Present rows of one device profile and agent, as ORM rows.

        Args:
            db: Database session.
            account_id: Owning account.
            fingerprint: Workstation fingerprint.
            profile_ref: Profile reference.
            agent_kind: Agent kind.

        Returns:
            The rows still present.
        """
        model = models.DiscoveredExtension
        return list(
            db.scalars(
                select(model).where(
                    model.account_id == account_id,
                    model.workstation_fingerprint == fingerprint,
                    model.profile_ref == profile_ref,
                    model.agent_kind == agent_kind,
                    model.present.is_(True),
                )
            )
        )

    def present_from_source(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprint: str,
        source_ref: UUID,
        agent_kind: str,
    ) -> list[models.DiscoveredExtension]:
        """Present rows of one device whose last report came from one source.

        The CLI layer of an enrolled organization device reports with its
        runner credential under a profile reference only the device can
        compute, so its rows are found by the reporting runner instead.

        Args:
            db: Database session.
            account_id: Owning account.
            fingerprint: Workstation fingerprint.
            source_ref: Reporter of record, for example the device's runner.
            agent_kind: Agent kind.

        Returns:
            The rows still present.
        """
        model = models.DiscoveredExtension
        observation = models.DiscoveryObservation
        return list(
            db.scalars(
                select(model).where(
                    model.account_id == account_id,
                    model.workstation_fingerprint == fingerprint,
                    model.agent_kind == agent_kind,
                    model.present.is_(True),
                    model.last_observation_id.in_(
                        select(observation.id).where(
                            observation.account_id == account_id,
                            observation.source_ref == source_ref,
                        )
                    ),
                )
            )
        )

    def retire_profile(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprint: str,
        profile_ref: str,
        source_ref: UUID | None = None,
    ) -> int:
        """Mark every row of one device profile absent.

        Used when the reporter of record for those rows goes away (a
        rejected plugin device, or one whose CLI layer took over).

        Args:
            db: Database session.
            account_id: Owning account.
            fingerprint: Workstation fingerprint.
            profile_ref: Profile reference.
            source_ref: Restrict retirement to the last report from this source.

        Returns:
            Rows changed.
        """
        model = models.DiscoveredExtension
        query = select(model).where(
            model.account_id == account_id,
            model.workstation_fingerprint == fingerprint,
            model.profile_ref == profile_ref,
            model.present.is_(True),
        )
        if source_ref is not None:
            observation = models.DiscoveryObservation
            query = query.where(
                model.last_observation_id.in_(
                    select(observation.id).where(
                        observation.account_id == account_id,
                        observation.source_ref == source_ref,
                    )
                )
            )
        rows = list(db.scalars(query))
        for row in rows:
            row.present = False
        db.flush()
        return len(rows)

    def list_for_device(
        self, db: Session, *, account_id: UUID, fingerprint: str, **filters: Any
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Use the same tenant-safe join and pagination for a single device."""
        return self.list_for_account(
            db, account_id=account_id, fingerprint=fingerprint, **filters
        )

    def list_for_account(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprint: str | None = None,
        agent_kind: str | None = None,
        state: str | None = None,
        source_kind: str | None = None,
        present: bool = True,
        limit: int = 50,
        cursor: str | None = None,
        group: str | None = None,
        q: str | None = None,
        extension_kind: str | None = None,
        extension_id: str | None = None,
        capability: str | None = None,
        person_id: UUID | None = None,
        approval_mode: str | None = None,
        verdict: str | None = None,
        inbox_only: bool = False,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Return presence, raw approvals and content-pinned effective state.

        ``person_id`` keeps rows whose latest report came from that user's
        sign-in or one of their API keys. ``approval_mode`` accepts only
        ``legacy_any_version``: approvals from before Approve pinned content.
        ``verdict=needs_decision`` returns actionable rows. Compliance reads
        effective states directly, including unreviewed first scans.

        Name approval does not imply version compliance; callers evaluating a
        constraint can read version_constraint alongside observed version.
        ``state`` filters on the per-device effective state, so in group mode
        an aggregate counts only the devices in that state.
        """
        model, approval = models.DiscoveredExtension, models.ExtensionApproval
        approval_state = func.coalesce(approval.approval_state, "unknown")
        filters = [model.account_id == account_id, model.present == present]
        for column, value in (
            (model.workstation_fingerprint, fingerprint),
            (model.agent_kind, agent_kind),
            (effective_state_sql(), state),
            (model.source_kind, source_kind),
            (model.extension_kind, extension_kind),
            (model.extension_id, extension_id),
        ):
            if value is not None:
                filters.append(column == value)
        if capability is not None:
            filters.append(model.capabilities.contains([capability]))
        if inbox_only or verdict == "needs_decision":
            filters.append(
                needs_decision_sql(
                    account_id, effective_state_sql(), inbox_only=inbox_only
                )
            )
        elif verdict is not None:
            filters.append(effective_state_sql().in_(EXTENSION_VERDICT_STATES[verdict]))
        if approval_mode == "legacy_any_version":
            # Every query below outer-joins the approval on its natural key.
            filters.append(legacy_any_version_sql())
        if person_id is not None:
            sources = select(models.ApiKey.id).where(models.ApiKey.user_id == person_id)
            filters.append(
                model.last_observation_id.in_(
                    select(models.DiscoveryObservation.id).where(
                        models.DiscoveryObservation.account_id == account_id,
                        or_(
                            models.DiscoveryObservation.owner_user_id == person_id,
                            models.DiscoveryObservation.source_ref == person_id,
                            models.DiscoveryObservation.source_ref.in_(sources),
                        ),
                    )
                )
            )
        if q and q.strip():
            term = q.strip()
            matches = or_(
                model.extension_id.icontains(term, autoescape=True),
                model.details["name"].as_string().icontains(term, autoescape=True),
                model.details["description"]
                .as_string()
                .icontains(term, autoescape=True),
            )
            if group:
                # Search selects extension keys. Every observation for those
                # keys still contributes to counts and the worst effective state.
                columns = (model.agent_kind, model.extension_kind, model.extension_id)
                matching_keys = select(*columns).where(
                    model.account_id == account_id, model.present == present, matches
                )
                filters.append(tuple_(*columns).in_(matching_keys))
            else:
                filters.append(matches)
        display_name = func.coalesce(
            func.nullif(model.details["name"].as_string(), ""), model.extension_id
        )
        key = decode_cursor(cursor, 4 if group else 3, max_value_length=300)
        if group:
            observation, api_key = models.DiscoveryObservation, models.ApiKey
            user = models.User
            # A person is the user behind the reporting credential: an API
            # key's owner, or the signed-in user. Runner reports name nobody.
            reporter = func.coalesce(
                observation.owner_user_id, api_key.user_id, user.id
            )
            columns = (model.agent_kind, model.extension_kind, model.extension_id)
            # Pick the same latest matching observation for both display and
            # sorting, before paginating the grouped inventory.
            latest_details = (
                select(*columns, model.details, display_name.label("display_name"))
                .outerjoin(approval, approval_join())
                .where(*filters)
                .distinct(*columns)
                .order_by(*columns, model.last_seen_at.desc(), model.id.desc())
                .subquery()
            )
            ordering = (
                model.extension_kind,
                latest_details.c.display_name,
                model.extension_id,
                model.agent_kind,
            )
            query = (
                select(
                    *columns,
                    func.count(func.distinct(model.workstation_fingerprint)),
                    func.array_agg(func.distinct(model.version)),
                    func.array_agg(func.distinct(model.source_kind)),
                    approval_state,
                    func.max(approval.id.cast(String)),
                    func.bool_or(effective_state_sql() == "content_changed"),
                    func.bool_or(effective_state_sql() == "content_unverified"),
                    latest_details.c.details,
                    latest_details.c.display_name,
                    func.min(model.first_seen_at),
                    func.count(func.distinct(reporter)),
                    func.array_agg(func.distinct(model.workstation_fingerprint)),
                    func.array_agg(func.distinct(reporter)),
                    func.max(model.last_seen_at),
                    func.max(approval.content_scope),
                    func.bool_and(preloop_managed_sql()),
                )
                .outerjoin(approval, approval_join())
                .outerjoin(observation, observation.id == model.last_observation_id)
                .outerjoin(api_key, api_key.id == observation.source_ref)
                .outerjoin(user, user.id == observation.source_ref)
                .where(*filters)
                .join(
                    latest_details,
                    and_(
                        model.agent_kind == latest_details.c.agent_kind,
                        model.extension_kind == latest_details.c.extension_kind,
                        model.extension_id == latest_details.c.extension_id,
                    ),
                )
                .group_by(
                    *columns,
                    approval_state,
                    latest_details.c.details,
                    latest_details.c.display_name,
                )
                .order_by(*ordering)
            )
            if key:
                query = query.where(tuple_(*ordering) > tuple(key))
            rows = list(db.execute(query.limit(limit + 1)))
            page = rows[:limit]
            pins = crud_extension_approval.pins_for(
                db, approval_ids=[UUID(r[7]) for r in page if r[7]]
            )
            buckets = self._content_hashes(
                db, account_id=account_id, keys=[tuple(r[:3]) for r in page]
            )
            items = []
            for r in page:
                pinned = (
                    {p["content_hash"] for p in pins.get(UUID(r[7]), [])}
                    if r[7]
                    else set()
                )
                items.append(
                    dict(
                        details=r[10],
                        capabilities=extension_capabilities(r[1], r[10]),
                        first_seen_at=r[12],
                        people_count=r[13],
                        # Samples for naming who and where inline; the
                        # counts above stay exact.
                        device_refs=sorted(r[14])[:SAMPLE_LIMIT],
                        person_ids=sorted((p for p in r[15] if p is not None), key=str)[
                            :SAMPLE_LIMIT
                        ],
                        last_seen_at=r[16],
                        agent_kind=r[0],
                        extension_kind=r[1],
                        extension_id=r[2],
                        device_count=r[3],
                        versions=sorted(v for v in r[4] if v is not None),
                        source_kinds=sorted(r[5]),
                        approval_state=r[6],
                        # Worst state over exactly the rows counted above, so
                        # filters and bucket truncation cannot change the badge.
                        preloop_managed=bool(r[18]),
                        effective_state=(
                            "approved"
                            if r[6] == "unknown" and r[18]
                            else r[6]
                            if r[6] != "approved"
                            else "content_changed"
                            if r[8]
                            else "content_unverified"
                            if r[9]
                            else "approved"
                        ),
                        pin_count=len(pinned),
                        approval_mode=mode_of(r[6], r[17], len(pinned)),
                        content_hashes=hash_buckets(
                            buckets.get(tuple(r[:3]), []), pinned
                        ),
                    )
                )
            next_cursor = (
                encode_cursor(
                    [
                        rows[limit - 1][1],
                        rows[limit - 1][11],
                        rows[limit - 1][2],
                        rows[limit - 1][0],
                    ]
                )
                if len(rows) > limit
                else None
            )
        else:
            device_ordering = (model.extension_kind, display_name, model.id)
            device_query = (
                select(model, approval)
                .outerjoin(approval, approval_join())
                .where(*filters)
                .order_by(*device_ordering)
            )
            if key:
                device_query = device_query.where(
                    tuple_(*device_ordering) > (key[0], key[1], UUID(key[2]))
                )
            rows = list(db.execute(device_query.limit(limit + 1)))
            pins = crud_extension_approval.pins_for(
                db, approval_ids={d.id for _, d in rows[:limit] if d is not None}
            )
            items = []
            for row, decision in rows[:limit]:
                item = row.to_dict()
                item.update(
                    capabilities=extension_capabilities(
                        row.extension_kind, row.details
                    ),
                    fingerprint=row.workstation_fingerprint,
                    preloop_managed=is_preloop_managed_hook(row),
                    approval_state=decision.approval_state if decision else "unknown",
                    approval_mode=mode_of(
                        decision.approval_state,
                        decision.content_scope,
                        len(pins.get(decision.id, [])),
                    )
                    if decision
                    else None,
                    effective_state=effective_state(
                        row,
                        decision,
                        [p["content_hash"] for p in pins.get(decision.id, [])]
                        if decision
                        else [],
                    ),
                    version_constraint=decision.version_constraint
                    if decision
                    else None,
                )
                items.append(item)
            next_cursor = (
                encode_cursor(
                    [
                        rows[limit - 1][0].extension_kind,
                        (rows[limit - 1][0].details or {}).get("name")
                        or rows[limit - 1][0].extension_id,
                        str(rows[limit - 1][0].id),
                    ]
                )
                if len(rows) > limit
                else None
            )
        return items, next_cursor

    def _content_hashes(
        self,
        db: Session,
        *,
        account_id: UUID,
        keys: list[tuple[str, str, str]],
    ) -> dict[tuple[str, str, str], list[tuple[str | None, str, int, list[str]]]]:
        """Count present (device, profile) pairs per content hash for each key.

        Null hashes form one bucket whose status is the greatest reported one
        (``unreadable`` > ``too_large`` > ``ok``).
        """
        if not keys:
            return {}
        model = models.DiscoveredExtension
        columns = (model.agent_kind, model.extension_kind, model.extension_id)
        rows = db.execute(
            select(
                *columns,
                model.content_hash,
                func.max(model.content_hash_status),
                func.count(
                    func.distinct(
                        tuple_(model.workstation_fingerprint, model.profile_ref)
                    )
                ),
                func.array_agg(func.distinct(model.scope)),
            )
            .where(
                model.account_id == account_id,
                model.present.is_(True),
                tuple_(*columns).in_(keys),
            )
            .group_by(*columns, model.content_hash)
        )
        result: dict[
            tuple[str, str, str], list[tuple[str | None, str, int, list[str]]]
        ] = defaultdict(list)
        for kind, ext_kind, ext_id, content_hash, status, count, scopes in rows:
            result[(kind, ext_kind, ext_id)].append(
                (content_hash, status, count, sorted(scopes))
            )
        return result


def hash_buckets(
    observed: list[tuple[str | None, str, int, list[str]]], pinned: set[str]
) -> list[dict[str, Any]]:
    """Most common hashes first (ties by hash, null last), top 20, plus all pins."""
    ordered = sorted(observed, key=lambda b: (-b[2], b[0] is None, b[0] or ""))
    top = ordered[:CONTENT_HASH_BUCKETS]
    shown = {b[0] for b in top}
    counts = {b[0]: b for b in ordered}
    for content_hash in sorted(pinned - shown):
        top.append(counts.get(content_hash, (content_hash, "ok", 0, [])))
    return [
        dict(
            content_hash=content_hash,
            status=status if content_hash is None else "ok",
            device_count=count,
            scopes=scopes,
            pinned=content_hash in pinned,
        )
        for content_hash, status, count, scopes in top
    ]


crud_discovered_extension = CRUDDiscoveredExtension()
