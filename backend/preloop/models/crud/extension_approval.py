"""Tenant-scoped account decisions and stable pagination helpers."""

import base64
import binascii
import builtins
import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    case,
    cast,
    delete,
    exists,
    func,
    literal,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONPATH, insert
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_label
from preloop.models import models
from preloop.schemas.discovered_extension import (
    BulkExtensionApproval,
    ExtensionApprovalUpdate,
    ExtensionIdentity,
    ExtensionPinCreate,
)

from .expected_device import crud_expected_device
from .extension_decision_event import crud_extension_decision_event


def encode_cursor(values: list[str]) -> str:
    """Encode a public sort key without database offsets."""
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode()


def decode_cursor(
    cursor: str | None, size: int, *, max_value_length: int = 128
) -> list[str] | None:
    """Reject malformed cursors before querying storage."""
    if cursor is None:
        return None
    try:
        values = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if (
            not isinstance(values, list)
            or len(values) != size
            or any(not isinstance(v, str) or len(v) > max_value_length for v in values)
        ):
            raise ValueError("Invalid cursor")
        return values
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise ValueError("Invalid cursor") from exc


class CRUDExtensionApproval:
    """Name approvals survive every discovery data purge."""

    def get(
        self,
        db: Session,
        *,
        account_id: UUID,
        agent_kind: str,
        extension_kind: str,
        extension_id: str,
    ) -> models.ExtensionApproval | None:
        """Get an account decision by its complete natural key."""
        model = models.ExtensionApproval
        return db.scalar(
            select(model)
            .where(
                model.account_id == account_id,
                model.agent_kind == agent_kind,
                model.extension_kind == extension_kind,
                model.extension_id == extension_id,
            )
            .execution_options(populate_existing=True)
        )

    def list(
        self,
        db: Session,
        *,
        account_id: UUID,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[models.ExtensionApproval], str | None]:
        """Read decisions in UUID order; no cap hides subsequent pages."""
        model = models.ExtensionApproval
        query = select(model).where(model.account_id == account_id)
        key = decode_cursor(cursor, 1)
        if key:
            query = query.where(model.id > UUID(key[0]))
        rows = list(db.scalars(query.order_by(model.id).limit(limit + 1)))
        return rows[:limit], encode_cursor([str(rows[limit - 1].id)]) if len(
            rows
        ) > limit else None

    def list_all(
        self, db: Session, *, account_id: UUID
    ) -> Sequence[models.ExtensionApproval]:
        """Return every decision for an account, past the list page size."""
        model = models.ExtensionApproval
        return list(
            db.scalars(
                select(model)
                .where(model.account_id == account_id)
                .order_by(model.agent_kind, model.extension_kind, model.extension_id)
            )
        )

    def set_state(
        self,
        db: Session,
        *,
        account_id: UUID,
        agent_kind: str,
        extension_kind: str,
        extension_id: str,
        decided_by_user_id: UUID,
        payload: ExtensionApprovalUpdate,
    ) -> models.ExtensionApproval:
        """Replace a decision atomically; the caller owns the transaction."""
        crud_expected_device.lock_account(db, account_id=account_id)
        row = self.get(
            db,
            account_id=account_id,
            agent_kind=agent_kind,
            extension_kind=extension_kind,
            extension_id=extension_id,
        )
        if row is None:
            row = models.ExtensionApproval(
                revision=0,
                account_id=account_id,
                agent_kind=agent_kind,
                extension_kind=extension_kind,
                extension_id=extension_id,
            )
            db.add(row)
        previous_state = row.approval_state
        row.revision += 1
        for key, value in payload.model_dump(
            include={"approval_state", "version_constraint", "note"}
        ).items():
            setattr(row, key, value)
        row.decided_by_user_id = decided_by_user_id
        row.decided_at = datetime.now(UTC)
        if row.approval_state != "approved":
            row.content_scope = None
        else:
            row.content_scope = "any" if payload.content_scope == "any" else "exact"
        db.flush()
        crud_extension_decision_event.record(
            db,
            account_id=account_id,
            agent_kind=agent_kind,
            extension_kind=extension_kind,
            extension_id=extension_id,
            action="state_changed",
            decided_by_user_id=decided_by_user_id,
            previous_state=previous_state,
            new_state=row.approval_state,
            note=row.note,
            content_scope=row.content_scope,
            revision=row.revision,
        )
        if row.content_scope == "any":
            self._replace_pins(db, row, set(), decided_by_user_id, keep=False)
        elif row.content_scope == "exact":
            if payload.hashes is not None:
                wanted = set(payload.hashes)
            elif payload.pin is not None:
                wanted = {payload.pin.content_hash}
            else:
                wanted = set(self.current_hashes(db, approval=row))
            self._replace_pins(
                db,
                row,
                wanted,
                decided_by_user_id,
                keep=payload.keep_existing_pins,
                pin=payload.pin,
                remove_last=payload.remove_pin is not None,
            )
        db.flush()
        self._route(db, row, decided_by_user_id)
        return row

    def _route(
        self, db: Session, row: models.ExtensionApproval, actor: UUID | None
    ) -> None:
        """Reconcile only the definition whose decision or pins changed."""
        from . import discovery_review

        discovery_review.refresh(
            db,
            row.account_id,
            actor=actor,
            subjects={(row.agent_kind, row.extension_kind, row.extension_id)},
        )

    def current_hashes(
        self, db: Session, *, approval: models.ExtensionApproval
    ) -> builtins.list[str]:
        """Content hashes present devices report for an approval's name.

        At most ``MAX_PINS_PER_APPROVAL``, most widely installed first, then
        sorted for a stable listing.
        """
        key = (approval.agent_kind, approval.extension_kind, approval.extension_id)
        return self.current_hashes_for(
            db, account_id=approval.account_id, keys=[key]
        ).get(key, [])

    def current_contents(
        self,
        db: Session,
        *,
        approval: models.ExtensionApproval,
        hashes: builtins.list[str],
    ) -> builtins.list[dict[str, Any]]:
        """Say which version each hash is and how many devices run it.

        A hash alone tells a person nothing they can check. Counts devices,
        not agent profiles, and names one device when it is the only one.
        """
        model = models.DiscoveredExtension
        rows = db.execute(
            select(
                model.content_hash,
                func.array_agg(func.distinct(model.version)),
                func.count(func.distinct(model.workstation_fingerprint)),
                func.min(model.workstation_fingerprint),
                func.max(model.last_seen_at),
            )
            .where(
                model.account_id == approval.account_id,
                model.agent_kind == approval.agent_kind,
                model.extension_kind == approval.extension_kind,
                model.extension_id == approval.extension_id,
                model.present.is_(True),
                model.content_hash.in_(hashes),
            )
            .group_by(model.content_hash)
            .order_by(func.max(model.last_seen_at).desc(), model.content_hash)
        )
        return [
            {
                "content_hash": content_hash,
                "versions": sorted(v for v in versions if v),
                "device_count": devices,
                "device": device[:12] if devices == 1 else None,
                "last_seen_at": seen,
            }
            for content_hash, versions, devices, device, seen in rows
        ]

    def current_hashes_for(
        self,
        db: Session,
        *,
        account_id: UUID,
        keys: Iterable[tuple[str, str, str]],
    ) -> dict[tuple[str, str, str], builtins.list[str]]:
        """Current hashes per ``(agent, kind, id)`` in one query, capped per key.

        An Approve pins these. The cap keeps a widely forked extension inside
        the pin limit; the hashes left out read as changed until reviewed.
        """
        wanted = builtins.list(dict.fromkeys(keys))
        if not wanted:
            return {}
        model = models.DiscoveredExtension
        columns = (model.agent_kind, model.extension_kind, model.extension_id)
        rows = db.execute(
            select(*columns, model.content_hash, func.count())
            .where(
                model.account_id == account_id,
                tuple_(*columns).in_(wanted),
                model.present.is_(True),
                model.content_hash.is_not(None),
            )
            .group_by(*columns, model.content_hash)
            .order_by(*columns, func.count().desc(), model.content_hash)
        )
        result: dict[tuple[str, str, str], builtins.list[str]] = defaultdict(
            builtins.list
        )
        for agent, kind, ident, content_hash, _ in rows:
            bucket = result[(agent, kind, ident)]
            if len(bucket) < MAX_PINS_PER_APPROVAL:
                bucket.append(content_hash)
        return {key: sorted(hashes) for key, hashes in result.items()}

    def _replace_pins(
        self,
        db: Session,
        approval: models.ExtensionApproval,
        wanted: set[str],
        user_id: UUID,
        *,
        keep: bool,
        pin: ExtensionPinCreate | None = None,
        remove_last: bool = False,
    ) -> None:
        """Make the reviewed hashes ``wanted``, keeping older ones when asked.

        An exact approve with nothing to pin (no device has reported content)
        keeps the pins it has: there is no newer content to replace them with.
        """
        pins = self.pins_for(db, approval_ids=[approval.id]).get(approval.id, [])
        if not keep and (wanted or remove_last or approval.content_scope == "any"):
            for existing in pins:
                if existing["content_hash"] not in wanted:
                    self.delete_pin(
                        db,
                        approval=approval,
                        pin_id=existing["id"],
                        removed_by_user_id=user_id,
                        within_decision=True,
                    )
        held = {existing["content_hash"] for existing in pins}
        if keep and len(held | wanted) > MAX_PINS_PER_APPROVAL:
            raise PinConflictError(
                f"Keeping older versions would exceed {MAX_PINS_PER_APPROVAL} "
                "pins; approve without keeping them, or unpin some first"
            )
        for content_hash in sorted(wanted - held):
            self.add_pin(
                db,
                approval=approval,
                pin=pin or ExtensionPinCreate(content_hash=content_hash),
                pinned_by_user_id=user_id,
                within_decision=True,
            )

    def states_for(
        self,
        db: Session,
        *,
        account_id: UUID,
        identities: Iterable[ExtensionIdentity],
    ) -> dict[tuple[str, str, str], str]:
        """Return the stored state per ``(agent, kind, id)``; absent keys are new."""
        keys = [
            (item.agent_kind, item.extension_kind, item.extension_id)
            for item in identities
        ]
        if not keys:
            return {}
        model = models.ExtensionApproval
        rows = db.execute(
            select(
                model.agent_kind,
                model.extension_kind,
                model.extension_id,
                model.approval_state,
            ).where(
                model.account_id == account_id,
                tuple_(model.agent_kind, model.extension_kind, model.extension_id).in_(
                    keys
                ),
            )
        ).all()
        return {(a, k, i): state for a, k, i, state in rows}

    def set_bulk_state(
        self,
        db: Session,
        *,
        account_id: UUID,
        decided_by_user_id: UUID,
        payload: BulkExtensionApproval,
    ) -> dict[ExtensionIdentity, str | None]:
        """Apply decisions and return the previous state of each updated identity."""
        crud_expected_device.lock_account(db, account_id=account_id)
        identities = dict.fromkeys(payload.extensions)
        previous = self.states_for(db, account_id=account_id, identities=identities)
        decision = {
            "approval_state": payload.approval_state,
            "decided_by_user_id": decided_by_user_id,
            "decided_at": datetime.now(UTC),
        }
        statement = insert(models.ExtensionApproval).values(
            [
                {"account_id": account_id, **identity.model_dump(), **decision}
                for identity in identities
            ]
        )
        model = models.ExtensionApproval
        revisions = db.execute(
            statement.on_conflict_do_update(
                constraint="uq_extension_approval",
                set_={
                    **decision,
                    "updated_at": func.now(),
                    "revision": model.revision + 1,
                },
                where=model.approval_state == "unknown"
                if payload.only_undecided
                else None,
            ).returning(
                model.agent_kind,
                model.extension_kind,
                model.extension_id,
                model.revision,
            )
        ).tuples()
        changed = {
            (agent, kind, name): revision for agent, kind, name, revision in revisions
        }
        applied = {
            item: previous.get(key)
            for item in identities
            if (key := (item.agent_kind, item.extension_kind, item.extension_id))
            in changed
        }
        if not applied:
            return applied
        for item, previous_state in applied.items():
            crud_extension_decision_event.record(
                db,
                account_id=account_id,
                agent_kind=item.agent_kind,
                extension_kind=item.extension_kind,
                extension_id=item.extension_id,
                action="state_changed",
                decided_by_user_id=decided_by_user_id,
                previous_state=previous_state,
                new_state=payload.approval_state,
                revision=changed[
                    (item.agent_kind, item.extension_kind, item.extension_id)
                ],
                content_scope="exact" if payload.approval_state == "approved" else None,
            )
        self._pin_bulk(
            db,
            account_id=account_id,
            keys=[(i.agent_kind, i.extension_kind, i.extension_id) for i in applied],
            approved=payload.approval_state == "approved",
            user_id=decided_by_user_id,
        )
        from . import discovery_review

        discovery_review.refresh(
            db, account_id, actor=decided_by_user_id, subjects=set(changed)
        )
        return applied

    def _pin_bulk(
        self,
        db: Session,
        *,
        account_id: UUID,
        keys: builtins.list[tuple[str, str, str]],
        approved: bool,
        user_id: UUID,
    ) -> None:
        """Pin each item's current content, as a single Approve, in few queries.

        Reads the rows, current hashes and pins once for the whole batch, then
        deletes and inserts pins and their history rows in bulk. An item with
        nothing reported keeps its pins, like a single Approve.
        """
        model, pin = models.ExtensionApproval, models.ExtensionApprovalPin
        columns = (model.agent_kind, model.extension_kind, model.extension_id)
        match = (model.account_id == account_id) & tuple_(*columns).in_(keys)
        db.execute(
            update(model)
            .where(match)
            .values(content_scope="exact" if approved else None)
            .execution_options(synchronize_session=False)
        )
        if not approved:
            return
        rows = builtins.list(
            db.scalars(
                select(model).where(match).execution_options(populate_existing=True)
            )
        )
        current = self.current_hashes_for(db, account_id=account_id, keys=keys)
        pins = self.pins_for(db, approval_ids=[row.id for row in rows])
        now = datetime.now(UTC)
        removed: builtins.list[UUID] = []
        added: builtins.list[Any] = []
        events: builtins.list[Any] = []
        for row in rows:
            wanted = set(
                current.get((row.agent_kind, row.extension_kind, row.extension_id), [])
            )
            if not wanted:
                continue
            held = {p["content_hash"]: p["id"] for p in pins.get(row.id, [])}
            changes = [(h, "pin_removed") for h in sorted(set(held) - wanted)]
            changes += [(h, "pin_added") for h in sorted(wanted - set(held))]
            removed += [held[h] for h, action in changes if action == "pin_removed"]
            added += [
                pin(
                    approval_id=row.id,
                    content_hash=h,
                    pinned_by_user_id=user_id,
                    pinned_at=now,
                )
                for h, action in changes
                if action == "pin_added"
            ]
            events += [
                models.ExtensionDecisionEvent(
                    account_id=account_id,
                    agent_kind=row.agent_kind,
                    extension_kind=row.extension_kind,
                    extension_id=row.extension_id,
                    action=action,
                    revision=row.revision,
                    previous_state="approved",
                    new_state="approved",
                    content_hash=h,
                    decided_by_user_id=user_id,
                    created_at=now,
                )
                for h, action in changes
            ]
        if removed:
            db.execute(delete(pin).where(pin.id.in_(removed)))
        db.add_all(added + events)
        db.flush()

    def _has_pin(self, db: Session, *, approval_id: UUID, content_hash: str) -> bool:
        """Report whether a hash is already pinned under an approval."""
        pin = models.ExtensionApprovalPin
        return bool(
            db.scalar(
                select(
                    exists().where(
                        pin.approval_id == approval_id,
                        pin.content_hash == content_hash,
                    )
                )
            )
        )

    def add_pin(
        self,
        db: Session,
        *,
        approval: models.ExtensionApproval,
        pin: ExtensionPinCreate,
        pinned_by_user_id: UUID,
        within_decision: bool = False,
    ) -> models.ExtensionApprovalPin:
        """Pin an approved decision to one content hash; caller owns the commit.

        Raises:
            PinStateError: The approval is not ``approved``.
            PinConflictError: The hash is already pinned, or the limit is reached.
        """
        if not within_decision:
            crud_expected_device.lock_account(db, account_id=approval.account_id)
            db.refresh(approval)
        # Lock the approval row so concurrent pins cannot pass the limit check.
        db.execute(
            select(models.ExtensionApproval.id)
            .where(models.ExtensionApproval.id == approval.id)
            .with_for_update()
        )
        if approval.approval_state != "approved":
            raise PinStateError("Only an approved extension can be pinned")
        if approval.content_scope == "any":
            raise PinStateError(
                "This approval covers any version; approve this content to pin it"
            )
        if self._has_pin(db, approval_id=approval.id, content_hash=pin.content_hash):
            raise PinConflictError("Content hash is already pinned")
        model = models.ExtensionApprovalPin
        count = db.scalar(select(func.count()).where(model.approval_id == approval.id))
        if (count or 0) >= MAX_PINS_PER_APPROVAL:
            raise PinConflictError(
                f"An approval holds at most {MAX_PINS_PER_APPROVAL} pins"
            )
        if not within_decision:
            approval.revision += 1
        row = model(
            approval_id=approval.id,
            content_hash=pin.content_hash,
            version=pin.version,
            note=pin.note,
            pinned_by_user_id=pinned_by_user_id,
            pinned_at=datetime.now(UTC),
        )
        db.add(row)
        db.flush()
        self._record_pin(db, approval, "pin_added", pin.content_hash, pinned_by_user_id)
        if not within_decision:
            self._route(db, approval, pinned_by_user_id)
        return row

    def _record_pin(
        self,
        db: Session,
        approval: models.ExtensionApproval,
        action: str,
        content_hash: str,
        user_id: UUID | None,
    ) -> None:
        """Append a pin change to the decision history."""
        crud_extension_decision_event.record(
            db,
            account_id=approval.account_id,
            agent_kind=approval.agent_kind,
            extension_kind=approval.extension_kind,
            extension_id=approval.extension_id,
            action=action,
            decided_by_user_id=user_id,
            previous_state=approval.approval_state,
            new_state=approval.approval_state,
            content_hash=content_hash,
            revision=approval.revision,
        )

    def delete_pin(
        self,
        db: Session,
        *,
        approval: models.ExtensionApproval,
        pin_id: UUID,
        removed_by_user_id: UUID | None = None,
        within_decision: bool = False,
    ) -> bool:
        """Delete a pin only through its own approval; False when not found."""
        if not within_decision:
            crud_expected_device.lock_account(db, account_id=approval.account_id)
            db.refresh(approval)
        model = models.ExtensionApprovalPin
        row = db.scalar(
            select(model).where(model.id == pin_id, model.approval_id == approval.id)
        )
        if row is None:
            return False
        content_hash = row.content_hash
        if not within_decision:
            approval.revision += 1
        db.delete(row)
        db.flush()
        self._record_pin(db, approval, "pin_removed", content_hash, removed_by_user_id)
        if not within_decision:
            self._route(db, approval, removed_by_user_id)
        return True

    def pins_for(
        self, db: Session, *, approval_ids: Iterable[UUID]
    ) -> dict[UUID, builtins.list[dict[str, Any]]]:
        """Return pins per approval, oldest first, with the pinning user's name."""
        ids = builtins.list(approval_ids)
        if not ids:
            return {}
        model, user = models.ExtensionApprovalPin, models.User
        rows = db.execute(
            select(model, member_label(user))
            .outerjoin(user, user.id == model.pinned_by_user_id)
            .where(model.approval_id.in_(ids))
            .order_by(model.pinned_at, model.id)
        )
        result: dict[UUID, builtins.list[dict[str, Any]]] = defaultdict(builtins.list)
        for pin, username in rows:
            result[pin.approval_id].append(
                dict(
                    id=pin.id,
                    content_hash=pin.content_hash,
                    version=pin.version,
                    note=pin.note,
                    pinned_by_user_id=pin.pinned_by_user_id,
                    pinned_by=username,
                    pinned_at=pin.pinned_at,
                )
            )
        return result

    def summary(
        self, db: Session, rows: builtins.list[models.ExtensionApproval]
    ) -> builtins.list[dict[str, Any]]:
        """Serialize approvals together with their pins in one extra query."""
        pins = self.pins_for(db, approval_ids=[row.id for row in rows])
        return [
            dict(
                id=row.id,
                revision=row.revision,
                agent_kind=row.agent_kind,
                extension_kind=row.extension_kind,
                extension_id=row.extension_id,
                approval_state=row.approval_state,
                version_constraint=row.version_constraint,
                note=row.note,
                decided_by_user_id=row.decided_by_user_id,
                decided_at=row.decided_at,
                pins=pins.get(row.id, []),
                content_scope=row.content_scope,
                approval_mode=approval_mode(
                    row.approval_state, row.content_scope, len(pins.get(row.id, []))
                ),
            )
            for row in rows
        ]


MAX_PINS_PER_APPROVAL = 50


class PinStateError(ValueError):
    """A pin was requested on an approval that is not approved."""


class PinConflictError(ValueError):
    """The hash is already pinned or the approval has no pin capacity left."""


def effective_state(
    row: Any,
    approval: Any | None,
    pins: Iterable[Any] | None,
    *,
    require_evidence: bool = False,
) -> str:
    """Derive the state a device row is in under its account decision.

    This is the single definition; ``effective_state_sql`` mirrors it for
    filtering and the tests assert both agree on every row of the table.

    Args:
        row: Discovered extension (anything with ``content_hash``).
        approval: The matching approval, or None.
        pins: Pinned hashes, as strings or objects with ``content_hash``.
        require_evidence: Mark missing bytes as unverified for exact reviews.

    Returns:
        ``unknown``, ``unapproved``, ``approved``, ``content_changed`` or
        ``content_unverified``.
    """
    if approval is None:
        return "approved" if is_preloop_managed_hook(row) else "unknown"
    if approval.approval_state != "approved":
        return str(approval.approval_state)
    hashes = {pin if isinstance(pin, str) else pin.content_hash for pin in pins or ()}
    scope = getattr(approval, "content_scope", None)
    if scope == "any":
        return "approved"
    if require_evidence and scope == "exact" and row.content_hash is None:
        return "content_unverified"
    if not hashes:
        # An exact approval with nothing pinned approved no content yet: any
        # content a device reports since is new and needs review.
        if scope == "exact" and row.content_hash is not None:
            return "content_changed"
        return "approved"
    if row.content_hash is None:
        return "content_unverified"
    return "approved" if row.content_hash in hashes else "content_changed"


#: Executables a Preloop-managed hook command may report.
PRELOOP_EXECUTABLES = ("preloop", "preloop.exe")


def is_preloop_managed_hook(row: Any) -> bool:
    """True for a hook whose every reported command is Preloop's own hook.

    Preloop installs these during onboarding; with no account decision they
    count as approved instead of needing one. ``preloop_managed_sql`` mirrors
    this test.

    Args:
        row: Discovered extension (anything with ``extension_kind`` and
            ``details``).

    Returns:
        Whether the row is a Preloop-managed hook.
    """
    if getattr(row, "extension_kind", None) != "hook":
        return False
    details = getattr(row, "details", None) or {}
    commands = [
        command
        for matcher in details.get("hook_matchers") or []
        for command in matcher.get("commands") or []
    ]
    # The flag comes from the device: trust it only for the Preloop executable.
    return bool(commands) and all(
        c.get("preloop_managed") and c.get("executable") in PRELOOP_EXECUTABLES
        for c in commands
    )


def preloop_managed_sql() -> Any:
    """SQL form of ``is_preloop_managed_hook`` for a discovered extension row."""
    extension = models.DiscoveredExtension
    commands = "$.hook_matchers[*].commands[*]"
    return (
        (extension.extension_kind == "hook")
        & func.coalesce(
            func.jsonb_path_exists(extension.details, cast(commands, JSONPATH)),
            False,
        )
        & ~func.coalesce(
            func.jsonb_path_exists(
                extension.details,
                cast(
                    commands
                    + " ? (@.preloop_managed != true"
                    + ' || !(@.executable == "preloop"'
                    + ' || @.executable == "preloop.exe"))',
                    JSONPATH,
                ),
            ),
            False,
        )
    )


def approval_mode(state: str | None, scope: str | None, pin_count: int) -> str | None:
    """Name how an approved decision treats content; None when not approved.

    Args:
        state: The stored approval state.
        scope: The stored ``content_scope``.
        pin_count: How many hashes the approval is pinned to.

    Returns:
        ``pinned``, ``any_version``, ``legacy_any_version`` or None.
    """
    if state != "approved":
        return None
    if scope == "any":
        return "any_version"
    if scope == "exact" or pin_count:
        return "pinned"
    return "legacy_any_version"


def legacy_any_version_sql() -> Any:
    """SQL test for an approval from before Approve pinned content."""
    approval, pin = models.ExtensionApproval, models.ExtensionApprovalPin
    return (
        (approval.approval_state == "approved")
        & approval.content_scope.is_(None)
        & ~exists().where(pin.approval_id == approval.id)
    )


def effective_state_sql(
    preloop_managed: Any = None, *, require_evidence: bool = False
) -> Any:
    """SQL form of ``effective_state`` for an extension outer-joined to approval.

    Args:
        preloop_managed: The Preloop-hook test to apply; defaults to this row's
            ``preloop_managed_sql``. Counts pass one aggregated per identity.
        require_evidence: Mark missing bytes as unverified for exact reviews.
    """
    if preloop_managed is None:
        preloop_managed = preloop_managed_sql()
    extension, approval = models.DiscoveredExtension, models.ExtensionApproval
    pin = models.ExtensionApprovalPin
    has_pins = exists().where(pin.approval_id == approval.id)
    pinned = exists().where(
        pin.approval_id == approval.id, pin.content_hash == extension.content_hash
    )
    without_pins = approval.content_scope.is_distinct_from("exact")
    if not require_evidence:
        without_pins = without_pins | extension.content_hash.is_(None)
    return case(
        (approval.id.is_(None) & preloop_managed, literal("approved")),
        (approval.id.is_(None), literal("unknown")),
        (approval.approval_state != "approved", approval.approval_state),
        (approval.content_scope == "any", literal("approved")),
        (~has_pins & without_pins, literal("approved")),
        (extension.content_hash.is_(None), literal("content_unverified")),
        (~has_pins, literal("content_changed")),
        (pinned, literal("approved")),
        else_=literal("content_changed"),
    )


def approval_join() -> Any:
    """Share the exact tenant and name join with inventory and future findings."""
    extension, approval = models.DiscoveredExtension, models.ExtensionApproval
    return (
        (extension.account_id == approval.account_id)
        & (extension.agent_kind == approval.agent_kind)
        & (extension.extension_kind == approval.extension_kind)
        & (extension.extension_id == approval.extension_id)
    )


crud_extension_approval = CRUDExtensionApproval()
