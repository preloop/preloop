"""Account-scoped persistence for encrypted extension content.

Every read and write filters on ``account_id``. Two accounts that report the
same content hash hold two independent rows. The stored document is encrypted
with the process Fernet key, the same key and primitive that protect session
artifacts; nothing in this module logs a document or a file name.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, Iterable
from uuid import UUID

from cryptography.fernet import InvalidToken
from sqlalchemy import and_, delete, exists, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.history_policy import (
    longest_history_promise,
    subscription_history_retention,
)
from preloop.models.crud import hook_ownership
from preloop.models.crud.extension_risk_check import crud_extension_risk_check
from preloop.services import extension_content as policy
from preloop.services.preloop_hooks import read_hooks
from preloop.utils.encryption import _get_fernet

Pair = tuple[str, str]
#: Distinct matcher assignments kept for one hook hash, newest last.
MAX_MATCHER_SETS = 10
_VERIFICATION_RANK = {"none": 0, "unverified": 1, "partial": 2, "verified": 3}


class CRUDExtensionContent:
    """Store, read and delete extension content inside one account."""

    def _rows(
        self, db: Session, *, account_id: UUID, pairs: Iterable[Pair]
    ) -> list[models.ExtensionContent]:
        wanted = list(set(pairs))
        if not wanted:
            return []
        model = models.ExtensionContent
        return list(
            db.scalars(
                select(model).where(
                    model.account_id == account_id,
                    tuple_(model.extension_kind, model.content_hash).in_(wanted),
                )
            )
        )

    def missing(
        self,
        db: Session,
        *,
        account_id: UUID,
        pairs: list[Pair],
        now: datetime | None = None,
    ) -> list[Pair]:
        """Return the pairs this account has no text for, in request order.

        A row that records only "withheld on the device" still counts as
        missing, so another device that may send the text is asked for it.
        Rows that exist are stamped as reported now, which is what keeps
        content in use from ageing out.
        """
        rows = self._rows(db, account_id=account_id, pairs=pairs)
        if rows:
            db.execute(
                update(models.ExtensionContent)
                .where(models.ExtensionContent.id.in_([row.id for row in rows]))
                .values(last_reported_at=now or datetime.now(UTC))
            )
        # A row that holds no text is not an answer: either the device that
        # sent it withheld the extension, or every entry it listed came
        # without text. Another device may do better, so it is asked again.
        complete = {
            (row.extension_kind, row.content_hash)
            for row in rows
            if row.withheld_reason is None
            and row.stored_count > 0
            # A hook is always asked for again: its matchers are not part of
            # the hash, so only a fresh upload shows whether they changed.
            and row.extension_kind != "hook"
        }
        seen: set[Pair] = set()
        result: list[Pair] = []
        for pair in pairs:
            if pair not in complete and pair not in seen:
                seen.add(pair)
                result.append(pair)
        return result

    def reported_pairs(
        self,
        db: Session,
        *,
        account_id: UUID,
        workstation_fingerprint: str,
        pairs: Iterable[Pair],
    ) -> set[Pair]:
        """Pairs that this device's inventory in this account reports.

        Content is accepted only for a hash that a discovery report from the
        same device already carries. A reporting credential therefore cannot
        fill the store with text that belongs to no extension row, and a
        credential bound to one device cannot supply content for another's.
        """
        wanted = list(set(pairs))
        if not wanted:
            return set()
        model = models.DiscoveredExtension
        found = db.execute(
            select(model.extension_kind, model.content_hash)
            .where(
                model.account_id == account_id,
                model.workstation_fingerprint == workstation_fingerprint,
                tuple_(model.extension_kind, model.content_hash).in_(wanted),
            )
            .distinct()
        ).all()
        return {(row[0], row[1]) for row in found}

    def account_bytes(self, db: Session, *, account_id: UUID) -> int:
        """Stored text bytes of one account."""
        model = models.ExtensionContent
        return int(
            db.scalar(
                select(func.coalesce(func.sum(model.stored_bytes), 0)).where(
                    model.account_id == account_id
                )
            )
            or 0
        )

    def summary(self, db: Session, *, account_id: UUID) -> tuple[int, int]:
        """Return ``(rows, stored text bytes)`` for one account."""
        model = models.ExtensionContent
        row = db.execute(
            select(func.count(), func.coalesce(func.sum(model.stored_bytes), 0)).where(
                model.account_id == account_id
            )
        ).one()
        return int(row[0]), int(row[1])

    def store(
        self,
        db: Session,
        *,
        account_id: UUID,
        extension_kind: str,
        content_hash: str,
        item: policy.VerifiedItem,
        workstation_fingerprint: str,
        collector_version: str | None,
        redaction_rules: str | None,
        now: datetime | None = None,
        available_bytes: int | None = None,
    ) -> tuple[bool, int]:
        """Store one item under the caller's account lock and transaction.

        The first upload of a hash wins. A later upload replaces it only when
        it is strictly better evidence and loses nothing:

        * it has text and the stored row has none;
        * it is fully verified against its hashes, the stored row is not, and
          it carries at least as many texts;
        * it carries more texts and is at least as well verified.

        A device therefore cannot overwrite verified content, and cannot
        replace a fuller row with one that lists files as unreadable.

        Returns:
            Whether content was inserted or replaced, and the signed change
            in stored text bytes. A kept hook can still change matcher bytes.

        Raises:
            policy.ContentRejectedError: When the change exceeds available_bytes.
        """
        moment = now or datetime.now(UTC)
        for entry in item.document.get("matcher_sets") or []:
            entry.setdefault("first_seen_at", moment.isoformat())
            entry["last_seen_at"] = moment.isoformat()
        document = json.dumps(item.document, separators=(",", ":"), sort_keys=True)
        values: dict[str, Any] = {
            "ciphertext": _get_fernet().encrypt(document.encode("utf-8")),
            "stored_bytes": item.stored_bytes,
            "entry_count": item.entry_count,
            "stored_count": item.stored_count,
            "withheld_count": item.withheld_count,
            "redaction_count": item.redaction_count,
            "withheld_reason": item.withheld_reason,
            "verification": item.verification,
            "redacted": item.redacted,
            "redaction_rules": redaction_rules,
            "collector_version": collector_version,
            "uploaded_fingerprint": workstation_fingerprint,
            "last_reported_at": moment,
        }
        # The commands decide, and a kept row keeps its commands.
        reading = read_hooks(item.document) if extension_kind == "hook" else None
        if reading is not None:
            values.update(preloop_commands=reading.commands, preloop_own=reading.own)
        model = models.ExtensionContent
        existing = db.execute(
            select(model)
            .where(
                model.account_id == account_id,
                model.extension_kind == extension_kind,
                model.content_hash == content_hash,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if existing is None:
            if available_bytes is not None and item.stored_bytes > max(
                0, available_bytes
            ):
                raise policy.ContentRejectedError(policy.REJECT_BUDGET)
            # The account lock serializes inserts as well as budget decisions.
            content_id = model.generate_id()
            db.execute(
                insert(model).values(
                    id=content_id,
                    account_id=account_id,
                    extension_kind=extension_kind,
                    content_hash=content_hash,
                    created_at=moment,
                    **values,
                )
            )
            if reading is not None:
                hook_ownership.settle(
                    db,
                    account_id=account_id,
                    content_id=content_id,
                    content_hash=content_hash,
                    reading=reading,
                )
            return True, item.stored_bytes
        old_rank = _VERIFICATION_RANK.get(existing.verification, 0)
        new_rank = _VERIFICATION_RANK.get(item.verification, 0)
        gains_text = existing.stored_count == 0 and item.stored_count > 0
        gains_proof = (
            item.verification == "verified"
            and existing.verification != "verified"
            and item.stored_count >= existing.stored_count
        )
        gains_entries = item.stored_count > existing.stored_count and (
            new_rank >= old_rank
        )
        replace = gains_text or gains_proof or gains_entries
        merged = self._merge_matcher_sets(existing, item, replace)
        next_document = merged[0] if merged is not None else item.document
        next_bytes = (
            policy.stored_text_bytes(next_document)
            if replace or merged is not None
            else existing.stored_bytes
        )
        byte_delta = next_bytes - existing.stored_bytes
        if available_bytes is not None and byte_delta > max(0, available_bytes):
            raise policy.ContentRejectedError(policy.REJECT_BUDGET)
        if not replace:
            # A matcher-only update keeps the commands. Its byte delta still
            # spends or releases budget. Row-level redaction totals follow the
            # matchers now shown beside the stored commands.
            existing.last_reported_at = moment
            if reading is not None and existing.preloop_commands is None:
                # Stored by a version that did not read hooks yet.
                self._classify(db, existing)
            if merged is not None:
                document, delta = merged
                existing.ciphertext = self._encrypt(document)
                existing.stored_bytes = next_bytes
                existing.redaction_count = max(0, existing.redaction_count + delta)
                existing.redacted = existing.redaction_count > 0
                crud_extension_risk_check.forget(db, content_id=existing.id)
                db.flush()
            return False, byte_delta
        if merged is not None:
            values["ciphertext"] = self._encrypt(merged[0])
        values["stored_bytes"] = next_bytes
        for key, value in values.items():
            setattr(existing, key, value)
        # A result describes the text that was read, not the one stored now.
        crud_extension_risk_check.forget(db, content_id=existing.id)
        db.flush()
        if reading is not None:
            hook_ownership.settle(
                db,
                account_id=account_id,
                content_id=existing.id,
                content_hash=content_hash,
                reading=reading,
            )
        return True, byte_delta

    def _classify(self, db: Session, row: models.ExtensionContent) -> None:
        """Read the stored commands of a hook and act on what they say."""
        try:
            reading = read_hooks(self.document(row))
        except ValueError:
            return
        row.preloop_commands, row.preloop_own = reading.commands, reading.own
        hook_ownership.settle(
            db,
            account_id=row.account_id,
            content_id=row.id,
            content_hash=row.content_hash,
            reading=reading,
        )

    def _encrypt(self, document: dict[str, Any]) -> bytes:
        text = json.dumps(document, separators=(",", ":"), sort_keys=True)
        return bytes(_get_fernet().encrypt(text.encode("utf-8")))

    def _merge_matcher_sets(
        self,
        existing: models.ExtensionContent,
        item: policy.VerifiedItem,
        replace: bool,
    ) -> tuple[dict[str, Any], int] | None:
        """Fold an upload's matcher set into a stored hook's sets.

        The same commands can run under different matchers on two devices, or
        under a changed matcher later, without the content hash moving. Each
        distinct assignment is kept (the newest :data:`MAX_MATCHER_SETS`), so
        a reader sees that the matchers differ or changed.

        Returns:
            None when nothing about matchers changed, else the document to
            store and the change in matcher redactions shown beside the
            stored commands (always 0 when ``replace`` is set, because the
            replacing upload's own counts are stored).
        """
        incoming = item.document.get("matcher_sets") or []
        if existing.extension_kind != "hook" or not incoming:
            return None
        try:
            stored = self.document(existing)
        except ValueError:
            return None
        sets = list(stored.get("matcher_sets") or [])
        if not sets and stored.get("hooks"):
            derived = policy.matcher_set(stored["hooks"])
            derived["first_seen_at"] = existing.created_at.isoformat()
            derived["last_seen_at"] = existing.created_at.isoformat()
            sets = [derived]
        fresh = incoming[0]
        known = next((s for s in sets if s.get("digest") == fresh["digest"]), None)
        if known is not None:
            known["last_seen_at"] = fresh["last_seen_at"]
            sets.remove(known)
            sets.append(known)
        else:
            sets.append(fresh)
        sets = sets[-MAX_MATCHER_SETS:]
        document = dict(item.document if replace else stored)
        document["matcher_sets"] = sets
        delta = 0
        if not replace:
            # The stored commands keep their text; the matcher shown beside
            # each one follows the latest report.
            latest: dict[str, list[dict[str, Any]]] = {}
            for hook in item.document.get("hooks") or []:
                latest.setdefault(hook["command_hash"], []).append(hook)
            for hook in document.get("hooks") or []:
                queue = latest.get(hook.get("command_hash")) or []
                if queue:
                    source = queue.pop(0)
                    before = hook.get("matcher_redactions") or {}
                    after = source.get("matcher_redactions") or {}
                    delta += sum(after.values()) - sum(before.values())
                    hook["matcher"] = source.get("matcher")
                    hook["matcher_redactions"] = after
        return document, delta

    def get(
        self, db: Session, *, account_id: UUID, extension_kind: str, content_hash: str
    ) -> models.ExtensionContent | None:
        """Read one row of this account, or None."""
        model = models.ExtensionContent
        return db.execute(
            select(model).where(
                model.account_id == account_id,
                model.extension_kind == extension_kind,
                model.content_hash == content_hash,
            )
        ).scalar_one_or_none()

    def document(self, row: models.ExtensionContent) -> dict[str, Any]:
        """Decrypt a row's document.

        Raises:
            ValueError: ``extension_content_undecryptable`` when the stored
                token cannot be decrypted with the current key.
        """
        try:
            plain = _get_fernet().decrypt(bytes(row.ciphertext))
        except InvalidToken:
            raise ValueError("extension_content_undecryptable") from None
        loaded = json.loads(plain)
        return loaded if isinstance(loaded, dict) else {}

    def delete_for_account(self, db: Session, *, account_id: UUID) -> int:
        """Delete every stored content of one account; caller commits."""
        result = db.execute(
            delete(models.ExtensionContent).where(
                models.ExtensionContent.account_id == account_id
            )
        )
        return int(result.rowcount)

    def purge(self, db: Session, *, now: datetime | None = None) -> int:
        """Background retention across all accounts; the sweeper commits.

        Two rules. Content that no inventory row and no approval pin of its
        account refers to is deleted: this is what removes content when the
        discovery purge removes the inventory. Content nobody has reported
        for the retention window is deleted even if a pin still names its
        hash; the pin survives and the console says the text is gone.

        Returns:
            Rows deleted.
        """
        moment = now or datetime.now(UTC)
        content = models.ExtensionContent
        extension = models.DiscoveredExtension
        approval = models.ExtensionApproval
        pin = models.ExtensionApprovalPin
        referenced = exists().where(
            extension.account_id == content.account_id,
            extension.extension_kind == content.extension_kind,
            extension.content_hash == content.content_hash,
        )
        pinned = exists().where(
            and_(
                pin.approval_id == approval.id,
                approval.account_id == content.account_id,
                approval.extension_kind == content.extension_kind,
                pin.content_hash == content.content_hash,
            )
        )
        deleted = int(
            db.execute(
                delete(content)
                .where(~referenced, ~pinned)
                .execution_options(synchronize_session=False)
            ).rowcount
        )
        accounts = db.execute(
            select(
                models.Account.id, models.Account.subscription_history_retention_days
            ).where(models.Account.id.in_(select(content.account_id).distinct()))
        ).all()
        for account_id, promised in accounts:
            plan_days = longest_history_promise(
                promised, subscription_history_retention(db, account_id=account_id)
            )
            cutoff = moment - timedelta(days=policy.retention_days(plan_days))
            deleted += int(
                db.execute(
                    delete(content)
                    .where(
                        content.account_id == account_id,
                        content.last_reported_at < cutoff,
                    )
                    .execution_options(synchronize_session=False)
                ).rowcount
            )
        return deleted


crud_extension_content = CRUDExtensionContent()
