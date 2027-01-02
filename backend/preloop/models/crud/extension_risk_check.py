"""Account-scoped risk checks: what waits, what was found and in what order.

The rows are both the results and the queue. A worker claims one row at a
time, so a restart or a second replica continues where another stopped.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Iterable, Sequence
from uuid import UUID

from cryptography.fernet import InvalidToken
from sqlalchemy import and_, case, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Row as ResultRow
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.extension_risk import CHECK_VERSION, reason_text
from preloop.utils.encryption import _get_fernet

#: ``(extension_kind, content_hash, baseline_hash or "")``.
Key = tuple[str, str, str]
Row = models.ExtensionRiskCheck

#: Identities sent in one ``IN`` list.
CHUNK = 1000
#: A claim nobody renewed for this long belongs to a worker that is gone.
STALE = timedelta(minutes=5)
#: A row whose worker disappeared this often fails instead of starting again.
MAX_ATTEMPTS = 3
#: Checks of one account that run at the same time.
PARALLEL = 2


def _touched(result: Any) -> int:
    """How many rows an UPDATE changed."""
    return int(result.rowcount)


#: What a reader learns about a text nobody checked.
UNCHECKED: dict[str, Any] = {
    "status": "unchecked",
    "risk": None,
    "coverage": None,
    "categories": [],
    "model": None,
    "checked_at": None,
    "failure": None,
    "clear": False,
    "own": False,
}
#: What a reader learns about a hook that Preloop installed. No model reads it,
#: and it is neither a risk nor a gap.
OWN: dict[str, Any] = {**UNCHECKED, "own": True}


@dataclass(frozen=True)
class Target:
    """One waiting item: the version to check and the one it replaces."""

    key: Key
    name: str


def is_clear(row: Any) -> bool:
    """Whether the whole text was read and no risk was found."""
    return bool(row.status == "done" and row.risk == "none" and row.coverage == "full")


def rank_of(check: dict[str, Any]) -> int:
    """Place in the Inbox: a risk first, then everything open, then no risk."""
    if check["status"] != "done":
        return 0
    if check["risk"] in ("high", "look"):
        return -2 if check["risk"] == "high" else -1
    return 1 if check["clear"] else 0


def rank_sql() -> Any:
    """The same as :func:`rank_of`, for a joined row that may be missing."""
    return case(
        (and_(Row.status == "done", Row.risk == "high"), -2),
        (and_(Row.status == "done", Row.risk == "look"), -1),
        (clear_sql(), 1),
        else_=0,
    )


def clear_sql() -> Any:
    """The same as :func:`is_clear`."""
    return and_(Row.status == "done", Row.risk == "none", Row.coverage == "full")


def on_facts(account_id: Any, kind: Any, facts: Any) -> Any:
    """Join a review to the check of its version, by the unique key."""
    return and_(
        Row.account_id == account_id,
        Row.extension_kind == kind,
        Row.content_hash == facts["content_hash"].as_string(),
        Row.baseline_hash == func.coalesce(facts["baseline_hash"].as_string(), ""),
        Row.check_version == CHECK_VERSION,
    )


def key_of(evidence: dict[str, Any]) -> Key | None:
    """The check an Inbox item needs, or None without one exact version."""
    if not evidence.get("content_hash") or evidence.get("evidence_only"):
        return None
    return (
        evidence["extension_kind"],
        evidence["content_hash"],
        evidence.get("baseline_hash") or "",
    )


class CRUDExtensionRiskCheck:
    """Queue, results and Inbox projection of risk checks."""

    def _by_key(self, db: Session, account_id: UUID, keys: Iterable[Key]) -> list[Row]:
        wanted = sorted(set(keys))
        found: list[Row] = []
        for start in range(0, len(wanted), CHUNK):
            found.extend(
                db.scalars(
                    select(Row).where(
                        Row.account_id == account_id,
                        Row.check_version == CHECK_VERSION,
                        tuple_(
                            Row.extension_kind, Row.content_hash, Row.baseline_hash
                        ).in_(wanted[start : start + CHUNK]),
                    )
                )
            )
        return found

    def add_checks(
        self, db: Session, account_id: UUID, items: Iterable[dict[str, Any]]
    ) -> None:
        """Add ``check`` to Inbox evidence. It holds fixed words only.

        Args:
            db: Active session.
            account_id: Account the text belongs to.
            items: Evidence with the version and the approved version.
        """
        rows = [(item, key_of(item)) for item in items]
        found = {
            (row.extension_kind, row.content_hash, row.baseline_hash): row
            for row in self._by_key(db, account_id, [k for _, k in rows if k])
        }
        own = self.own_hooks(db, account_id, [k for _, k in rows if k])
        for item, key in rows:
            row = found.get(key) if key else None
            if key and key[:2] in own:
                item["check"] = dict(OWN)
                continue
            item["check"] = self.describe(row) if row is not None else dict(UNCHECKED)

    def own_hooks(
        self, db: Session, account_id: UUID, keys: Iterable[Key]
    ) -> set[tuple[str, str]]:
        """The versions among ``keys`` whose stored text is Preloop's own hook."""
        content = models.ExtensionContent
        wanted = sorted({key[1] for key in keys if key[0] == "hook"})
        found: set[tuple[str, str]] = set()
        for start in range(0, len(wanted), CHUNK):
            found.update(
                ("hook", digest)
                for digest in db.scalars(
                    select(content.content_hash).where(
                        content.account_id == account_id,
                        content.extension_kind == "hook",
                        content.content_hash.in_(wanted[start : start + CHUNK]),
                        content.preloop_own.is_(True),
                    )
                )
            )
        return found

    def describe(self, row: Row | ResultRow[Any]) -> dict[str, Any]:
        """Say how a check stands, without any text of the item."""
        return {
            "status": row.status,
            "risk": row.risk,
            "coverage": row.coverage,
            "categories": list(row.categories or []),
            "model": row.model_name,
            "checked_at": row.checked_at.isoformat() if row.checked_at else None,
            "failure": reason_text(row.failure_reason) if row.failure_reason else None,
            "clear": is_clear(row),
            "own": False,
        }

    def targets(self, db: Session, *, account_id: UUID) -> list[Target]:
        """Every waiting item with one exact version. See ``waiting``."""
        return self.waiting(db, account_id=account_id)[0]

    def waiting(self, db: Session, *, account_id: UUID) -> tuple[list[Target], int]:
        """Every waiting item, as the Inbox lists them.

        Args:
            db: Active session.
            account_id: Account to read.

        Returns:
            One target per row with one exact version, where alike rows share
            a key, and the number of rows without one: agent types and items
            with several open versions.
        """
        from . import discovery_facts, discovery_rule
        from .console_inbox import GROUP_LIMIT
        from .discovered_extension import crud_discovered_extension

        rule = discovery_rule.get(db, account_id)
        if rule is not None:
            review = models.DiscoveryReview
            found = []
            others = 0
            for kind, review_facts in db.execute(
                select(review.kind, review.facts).where(
                    review.account_id == account_id,
                    review.rule_id == rule.id,
                    review.state == "waiting",
                )
            ):
                key = key_of({**review_facts, "extension_kind": kind})
                if key is None:
                    others += 1
                    continue
                found.append(
                    Target(
                        key,
                        review_facts.get("name")
                        or review_facts.get("extension_id", ""),
                    )
                )
            return found, others
        items, _ = crud_discovered_extension.list_for_account(
            db,
            account_id=account_id,
            group="identity",
            verdict="needs_decision",
            inbox_only=True,
            limit=GROUP_LIMIT,
        )
        facts_by = discovery_facts.read(db, account_id) if items else {}
        result = []
        for item in items:
            facts = facts_by.get(
                (item["agent_kind"], item["extension_kind"], item["extension_id"])
            )
            if facts and len(facts["open"]) == 1:
                result.append(
                    Target(
                        (
                            item["extension_kind"],
                            facts["open"][0],
                            facts["baseline"] or "",
                        ),
                        (item.get("details") or {}).get("name") or item["extension_id"],
                    )
                )
        return result, len(items) - len(result)

    def inventory(self, db: Session, *, account_id: UUID) -> list[dict[str, Any]]:
        """List present versions independently of Inbox rules and approvals.

        Use the same comparison as the Inbox for a changed item. A shared
        version reuses its existing check even after an approval changes.
        Never read the encrypted findings in this list.
        """
        from . import discovery_facts

        ext = models.DiscoveredExtension
        content = models.ExtensionContent
        identities = (ext.agent_kind, ext.extension_kind, ext.extension_id)
        versions = (
            select(
                *identities,
                ext.content_hash,
                func.max(ext.content_hash_status).label("hash_status"),
                func.bool_and(ext.source_kind == "builtin").label("builtin"),
                func.max(ext.details["skill_origin"].as_string()).label("origin"),
                func.max(ext.details["read_problem"].as_string()).label("reason"),
            )
            .where(ext.account_id == account_id, ext.present.is_(True))
            .group_by(*identities, ext.content_hash)
            .subquery()
        )
        v = versions.c
        query = (
            select(
                versions,
                content.id.label("text_id"),
                content.stored_bytes,
                content.stored_count,
                content.withheld_reason,
                content.preloop_own,
                Row.baseline_hash,
                Row.status,
                Row.coverage,
                Row.risk,
                Row.categories,
                Row.model_name,
                Row.checked_at,
                Row.failure_reason,
            )
            .outerjoin(
                content,
                and_(
                    content.account_id == account_id,
                    content.extension_kind == v.extension_kind,
                    content.content_hash == v.content_hash,
                ),
            )
            .outerjoin(
                Row,
                and_(
                    Row.account_id == account_id,
                    Row.content_id == content.id,
                    Row.check_version == CHECK_VERSION,
                ),
            )
            .order_by(
                Row.created_at.desc(),
                Row.id.desc(),
                v.extension_id,
                v.agent_kind,
                v.content_hash,
            )
        )
        facts = discovery_facts.read(db, account_id)
        baselines: dict[tuple[str, str], str] = {}
        entries: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for row in db.execute(query):
            identity = (row.agent_kind, row.extension_kind, row.extension_id)
            digest = row.content_hash or ""
            version = (*identity, digest)
            if version in entries:
                continue
            fact = facts.get(identity, {})
            baseline = fact.get("baseline") if digest in fact.get("open", []) else ""
            base = baselines.setdefault(
                (row.extension_kind, digest),
                row.baseline_hash if row.status else baseline or "",
            )
            problem = None
            if row.extension_kind == "mcp_server":
                problem = "metadata_only"
            elif not digest and row.extension_kind == "plugin" and row.builtin:
                problem = "builtin_plugin"
            elif not digest:
                problem = row.reason or row.hash_status
            elif not row.stored_count:
                problem = row.withheld_reason or "no_text"
            entries[version] = {
                "agent_kind": row.agent_kind,
                "extension_kind": row.extension_kind,
                "extension_id": row.extension_id,
                "content_hash": row.content_hash,
                "baseline_hash": base,
                "check": dict(OWN)
                if row.preloop_own
                else self.describe(row)
                if row.status
                else dict(UNCHECKED),
                "problem": problem,
                "skill_origin": row.origin,
                "stored_bytes": row.stored_bytes,
                "text_id": row.text_id,
            }
        return list(entries.values())

    def readable(
        self, db: Session, *, account_id: UUID, targets: Sequence[Target]
    ) -> dict[tuple[str, str], tuple[UUID, int]]:
        """Stored text of the targets: row id and bytes. Counts only."""
        content = models.ExtensionContent
        wanted = sorted({target.key[:2] for target in targets})
        found: dict[tuple[str, str], tuple[UUID, int]] = {}
        for start in range(0, len(wanted), CHUNK):
            for row in db.execute(
                select(
                    content.id,
                    content.extension_kind,
                    content.content_hash,
                    content.stored_bytes,
                ).where(
                    content.account_id == account_id,
                    content.stored_count > 0,
                    tuple_(content.extension_kind, content.content_hash).in_(
                        wanted[start : start + CHUNK]
                    ),
                )
            ):
                found[(row.extension_kind, row.content_hash)] = (
                    row.id,
                    row.stored_bytes,
                )
        return found

    def rows_for(
        self, db: Session, *, account_id: UUID, targets: Sequence[Target]
    ) -> dict[Key, Row]:
        """Checks that exist for the targets."""
        return {
            (row.extension_kind, row.content_hash, row.baseline_hash): row
            for row in self._by_key(db, account_id, [t.key for t in targets])
        }

    def enqueue(
        self,
        db: Session,
        *,
        account_id: UUID,
        targets: Sequence[Target],
        user_id: UUID | None,
        retry_failed: bool,
        destination: str | None = None,
    ) -> int:
        """Queue what has text and no result. The caller commits.

        A hook that is Preloop's own is never queued.

        Args:
            db: Active session.
            account_id: Owning account.
            targets: Items to check.
            user_id: Who asked. The calls run and are metered as this person.
            retry_failed: Start failed checks again.
            destination: Confirmed model binding for a manual batch.

        Returns:
            How many checks now wait because of this call.
        """
        own = self.own_hooks(db, account_id, [target.key for target in targets])
        targets = [target for target in targets if target.key[:2] not in own]
        texts = self.readable(db, account_id=account_id, targets=targets)
        values = [
            {
                "id": Row.generate_id(),
                "account_id": account_id,
                "content_id": texts[key[:2]][0],
                "extension_kind": key[0],
                "content_hash": key[1],
                "baseline_hash": key[2],
                "check_version": CHECK_VERSION,
                "requested_by": user_id,
                "destination": destination,
            }
            for key in dict.fromkeys(target.key for target in targets)
            if key[:2] in texts
        ]
        if not values:
            return 0
        queued = 0
        for start in range(0, len(values), CHUNK):
            queued += len(
                db.execute(
                    insert(Row)
                    .values(values[start : start + CHUNK])
                    .on_conflict_do_nothing(constraint="uq_extension_risk_check_key")
                    .returning(Row.id)
                ).all()
            )
        if retry_failed:
            failed = [
                row.id
                for row in self.rows_for(
                    db, account_id=account_id, targets=targets
                ).values()
                if row.status == "failed"
            ]
            if failed:
                queued += _touched(
                    db.execute(
                        update(Row)
                        .where(Row.id.in_(failed), Row.status == "failed")
                        .values(
                            status="waiting",
                            failure_reason=None,
                            attempts=0,
                            requested_by=user_id,
                            destination=destination,
                        )
                        .execution_options(synchronize_session="fetch")
                    )
                )
        return queued

    def open_count(self, db: Session, *, account_id: UUID) -> int:
        """Checks that wait or run."""
        return int(
            db.scalar(
                select(func.count())
                .select_from(Row)
                .where(
                    Row.account_id == account_id,
                    Row.status.in_(("waiting", "running")),
                )
            )
            or 0
        )

    def claim(
        self, db: Session, *, account_id: UUID, now: datetime | None = None
    ) -> Row | None:
        """Take the oldest waiting check. Commits.

        A check whose worker is gone waits again. At most :data:`PARALLEL`
        checks of an account run at once, whatever process asks.
        """
        moment = now or datetime.now(UTC)
        # One claim at a time, so the count below cannot be passed twice.
        db.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(account_id)))))
        gone = and_(
            Row.account_id == account_id,
            Row.status == "running",
            or_(Row.claimed_at.is_(None), Row.claimed_at < moment - STALE),
        )
        db.execute(
            update(Row)
            .where(gone)
            .values(
                status=case((Row.attempts >= MAX_ATTEMPTS, "failed"), else_="waiting"),
                failure_reason=case((Row.attempts >= MAX_ATTEMPTS, "interrupted")),
            )
            .execution_options(synchronize_session=False)
        )
        running = db.scalar(
            select(func.count())
            .select_from(Row)
            .where(Row.account_id == account_id, Row.status == "running")
        )
        row = None
        if (running or 0) < PARALLEL:
            row = db.scalar(
                select(Row)
                .where(Row.account_id == account_id, Row.status == "waiting")
                .order_by(Row.created_at, Row.id)
                .limit(1)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        if row is not None:
            row.status = "running"
            row.claimed_at = moment
            row.attempts += 1
        db.commit()
        return row

    def beat(self, db: Session, *, check_id: UUID) -> bool:
        """Say that the worker still reads. False when the row is gone. Commits."""
        changed = db.execute(
            update(Row)
            .where(Row.id == check_id, Row.status == "running")
            .values(claimed_at=datetime.now(UTC))
            .execution_options(synchronize_session=False)
        )
        db.commit()
        return bool(_touched(changed))

    def finish(
        self,
        db: Session,
        *,
        check_id: UUID,
        risk: str,
        coverage: str,
        categories: Sequence[str],
        model_name: str | None,
        details: dict[str, Any],
    ) -> bool:
        """Store a result. Commits.

        Returns:
            False when the text was deleted or replaced meanwhile: a result
            about text that is gone must not come back.
        """
        text = json.dumps(details, separators=(",", ":"), ensure_ascii=False)
        changed = db.execute(
            update(Row)
            .where(Row.id == check_id, Row.status == "running")
            .values(
                status="done",
                risk=risk,
                coverage=coverage,
                categories=list(categories),
                model_name=(model_name or "")[:255] or None,
                ciphertext=_get_fernet().encrypt(text.encode("utf-8")),
                failure_reason=None,
                checked_at=datetime.now(UTC),
            )
            .execution_options(synchronize_session=False)
        )
        db.commit()
        return bool(_touched(changed))

    def fail(self, db: Session, *, check_id: UUID, reason: str) -> None:
        """Store why one check has no result. Commits."""
        db.execute(
            update(Row)
            .where(Row.id == check_id, Row.status == "running")
            .values(status="failed", failure_reason=reason[:64])
            .execution_options(synchronize_session=False)
        )
        db.commit()

    def fail_waiting(
        self,
        db: Session,
        *,
        account_id: UUID,
        requested_by: UUID | None,
        reason: str,
    ) -> None:
        """Stop what one person asked for: the next call would fail as well.

        Permission and budgets can differ between people of an account, so the
        checks of others stay and are tried for themselves.
        """
        db.execute(
            update(Row)
            .where(
                Row.account_id == account_id,
                Row.status == "waiting",
                Row.requested_by.is_not_distinct_from(requested_by),
            )
            .values(status="failed", failure_reason=reason[:64])
            .execution_options(synchronize_session=False)
        )
        db.commit()

    def forget(self, db: Session, *, content_id: UUID) -> None:
        """Drop checks of a text that was replaced. The caller commits."""
        db.execute(
            delete(Row)
            .where(Row.content_id == content_id)
            .execution_options(synchronize_session=False)
        )

    def get(self, db: Session, *, account_id: UUID, key: Key) -> Row | None:
        """Read one check of this account."""
        found = self._by_key(db, account_id, [key])
        return found[0] if found else None

    def details(self, row: Row) -> dict[str, Any]:
        """Decrypt the sentence, the findings and what was not read.

        Raises:
            ValueError: The stored token cannot be decrypted any more.
        """
        if row.ciphertext is None:
            return {}
        try:
            plain = _get_fernet().decrypt(bytes(row.ciphertext))
        except InvalidToken:
            raise ValueError("extension_risk_undecryptable") from None
        loaded = json.loads(plain)
        return loaded if isinstance(loaded, dict) else {}


crud_extension_risk_check = CRUDExtensionRiskCheck()
