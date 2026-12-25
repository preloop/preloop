"""Write, read and expire the content of gateway calls.

:meth:`CRUDGatewayCallBody.load_gateway_call` is the way to read one call and
:meth:`CRUDGatewayCallBody.hydrate` the way to read many. Both return the
payload shape that used to be stored on the activity or log row, and both
return rows written before this table existed as they are.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, Optional, cast as typed_cast

from sqlalchemy import Date, cast, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.models.gateway_call_body import KEEP_MONTH, json_bytes

logger = logging.getLogger(__name__)

Part = Literal["preview", "body"]
#: Everything a reader could find on a row before the content moved.
ALL_PARTS: tuple[Part, ...] = ("preview", "body")

#: Partitions kept ready beyond the current month. A longer retention is
#: clamped to the last one and moved on before that partition is dropped.
MONTHS_AHEAD = 25
#: How long a plan window is remembered while stamping rows. The drop checks
#: the current window again, so a stale value cannot shorten retention.
_WINDOW_TTL_S = 600.0
#: ``last_seen`` is refreshed at most once a day, so it lags by up to this.
_CONTEXT_SEEN_LAG = timedelta(days=1)
#: Shared context is removed when unreferenced for at least this long.
_CONTEXT_GRACE = timedelta(days=7)
#: Partition changes lock tables that every request uses. Give up quickly
#: instead of queueing those requests; the next hourly pass tries again.
_LOCK_TIMEOUT = "500ms"

Body = models.GatewayCallBody
Context = models.GatewayRequestContext

_windows: dict[tuple[str, bool], tuple[float, Optional[int]]] = {}


@dataclass(frozen=True)
class GatewayCallRow:
    """One activity row with its content put back."""

    id: Any
    timestamp: datetime
    activity_type: str
    metadata_: Any


def month_of(value: datetime) -> date:
    """Return the first day of the UTC month ``value`` falls in."""
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    return date(value.year, value.month, 1)


def add_months(month: date, count: int) -> date:
    """Return the first day of the month ``count`` months after ``month``."""
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def _uuid(value: Any) -> Optional[uuid.UUID]:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def body_ref_id(metadata: Any) -> Any:
    """Return the SQL expression for the body a facts row points at.

    NULL for rows written before the content moved, whatever their
    ``api_usage_id`` looks like.
    """
    return cast(metadata["body_ref"]["api_usage_id"].astext, PGUUID(as_uuid=True))


class CRUDGatewayCallBody:
    """Storage of gateway call content and its shared request context."""

    # -- writing ------------------------------------------------------------

    def store(
        self,
        db: Session,
        payload: Any,
        *,
        account_id: Any,
        occurred_at: datetime,
        runtime_session_id: Optional[Any] = None,
        flow_execution_id: Optional[Any] = None,
    ) -> Any:
        """Move the content of one masked payload into its own row.

        Args:
            db: Database session. Not committed: the caller's activity or log
                row and the body belong in one transaction.
            payload: The payload as it would have been stored on the row,
                after every masking step.
            account_id: Owning account.
            occurred_at: When the call happened.
            runtime_session_id: Session whose activity row will point here.
            flow_execution_id: Execution whose log row will point here,
                instead of a session.

        Returns:
            The facts to store on the row, with ``body_ref``. The payload
            itself when it has no content or no usage id to key it by.
        """
        from preloop.services.gateway_call_body import (
            BODY_REF_KEY,
            call_prompt,
            has_content,
            split_gateway_call,
        )

        usage_id = _uuid(payload.get("api_usage_id")) if has_content(payload) else None
        if usage_id is None or account_id is None:
            return payload
        month = self.expires_month(
            db,
            account_id=account_id,
            occurred_at=occurred_at,
            flow=flow_execution_id is not None,
        )
        prompt = call_prompt(payload)
        prompt_id = None
        if prompt is not None and prompt.replayed:
            prompt_id = db.execute(
                select(Body.id)
                .where(
                    Body.prompt_sha256 == prompt.sha256,
                    Body.runtime_session_id == runtime_session_id
                    if flow_execution_id is None
                    else Body.flow_execution_id == flow_execution_id,
                    # Looks at three partitions, not all. A prompt from longer
                    # ago is stored again.
                    Body.expires_month.in_([month, add_months(month, -1), KEEP_MONTH]),
                )
                .limit(1)
            ).scalar()
        call = split_gateway_call(payload, keep_prompt=prompt_id is None)
        contexts = {
            kind: self._context_id(db, account_id=account_id, kind=kind, body=value)
            for kind, value in call.contexts.items()
        }
        db.execute(
            insert(Body)
            .values(
                api_usage_id=usage_id,
                expires_month=month,
                account_id=account_id,
                runtime_session_id=runtime_session_id,
                flow_execution_id=flow_execution_id,
                occurred_at=occurred_at,
                body=call.body,
                preview=call.preview,
                tools_context_id=contexts.get("tools"),
                system_context_id=contexts.get("system"),
                prompt_sha256=prompt.sha256 if prompt and not prompt_id else None,
                prompt_id=prompt_id,
                has_request=call.has_request,
                has_tools=call.has_tools,
                has_system=call.has_system,
                request_roles=call.request_roles,
                content_bytes=json_bytes(call.body) + json_bytes(call.preview),
                context_bytes=sum(json_bytes(v) for v in call.contexts.values()),
            )
            .on_conflict_do_nothing()
        )
        return {
            **call.facts,
            BODY_REF_KEY: {
                "api_usage_id": str(usage_id),
                "expires_month": month.isoformat(),
            },
        }

    def _context_id(
        self, db: Session, *, account_id: Any, kind: str, body: dict[str, Any]
    ) -> uuid.UUID:
        """Return the id of the shared copy of ``body``, storing it if new."""
        from preloop.services.gateway_call_body import context_sha256

        now = datetime.now(UTC)
        sha256 = context_sha256(body)
        same = (Context.account_id == account_id, Context.sha256 == sha256)
        stale = Context.last_seen < now - _CONTEXT_SEEN_LAG
        # The usual case. The shared lock, which the foreign key takes anyway,
        # keeps the row until this call's body refers to it.
        known = db.execute(
            select(Context.id)
            .where(*same, ~stale)
            .with_for_update(read=True, key_share=True)
        ).scalar()
        if known is not None:
            return known
        # On conflict the row is locked even when it is not updated.
        db.execute(
            insert(Context)
            .values(
                id=uuid.uuid4(),
                account_id=account_id,
                sha256=sha256,
                kind=kind,
                body=body,
                first_seen=now,
                last_seen=now,
            )
            .on_conflict_do_update(
                constraint="uq_gateway_request_context_account_sha",
                set_={"last_seen": now},
                where=stale,
            )
        )
        return db.execute(select(Context.id).where(*same)).scalar_one()

    # -- reading ------------------------------------------------------------

    def load_gateway_call(
        self,
        db: Session,
        api_usage_id: Any,
        parts: Sequence[Part] = ALL_PARTS,
        *,
        account_id: Any,
    ) -> Optional[dict[str, Any]]:
        """Return one gateway call's payload in the shape readers know.

        Args:
            db: Database session.
            api_usage_id: The call's usage row id.
            parts: ``preview`` for the capped transcript form, ``body`` for
                request and response. With both, preview texts are complete.
            account_id: Account the call must belong to.

        Returns:
            The payload, from the row itself for calls written before the
            content had its own table, or None when the call is not stored.
        """
        usage = db.execute(
            select(
                models.ApiUsage.runtime_session_id, models.ApiUsage.flow_execution_id
            ).where(
                models.ApiUsage.id == api_usage_id,
                models.ApiUsage.account_id == account_id,
            )
        ).one_or_none()
        stored = db.execute(
            select(Body.runtime_session_id, Body.flow_execution_id).where(
                Body.id == api_usage_id, Body.account_id == account_id
            )
        ).first()
        # The body knows its row even when the call was attributed to a
        # session that the usage row does not name.
        owner = stored or usage
        if owner is None:
            return None
        key = str(api_usage_id)
        facts = None
        if owner.flow_execution_id is not None:
            log = models.FlowExecutionLog
            facts = db.execute(
                select(log.metadata_)
                .where(
                    log.execution_id == owner.flow_execution_id,
                    log.log_type == "model_gateway_call",
                    log.metadata_["api_usage_id"].astext == key,
                )
                .limit(1)
            ).scalar()
        elif owner.runtime_session_id is not None:
            activity = models.RuntimeSessionActivity
            facts = db.execute(
                select(activity.metadata_)
                .where(
                    activity.account_id == account_id,
                    activity.runtime_session_id == owner.runtime_session_id,
                    activity.activity_type == "model_gateway_call",
                    activity.metadata_["api_usage_id"].astext == key,
                )
                .limit(1)
            ).scalar()
        payload: Optional[dict[str, Any]] = self.hydrate(db, [facts], parts)[0]
        return payload

    def hydrate(
        self, db: Session, payloads: Sequence[Any], parts: Sequence[Part] = ALL_PARTS
    ) -> list[Any]:
        """Return stored payloads with their content put back, in order.

        Args:
            db: Database session.
            payloads: Metadata of activity or log rows, any mix of old and new.
                Not modified.
            parts: As for :meth:`load_gateway_call`.

        Returns:
            One payload per input. A row that still has its own content comes
            back unchanged. A row whose content is gone is marked the way
            retention marks a stripped row.
        """
        from preloop.services.gateway_activity_body import COMPACTION_KEY
        from preloop.services.gateway_call_body import BODY_REF_KEY, join_gateway_call

        ids: dict[int, uuid.UUID] = {}
        for index, payload in enumerate(payloads):
            ref = payload.get(BODY_REF_KEY) if isinstance(payload, dict) else None
            usage_id = _uuid(ref.get("api_usage_id")) if isinstance(ref, dict) else None
            if usage_id is not None:
                ids[index] = usage_id
        if not ids:
            return list(payloads)
        with_body, with_preview = "body" in parts, "preview" in parts
        columns: list[Any] = [Body.id, Body.prompt_id]
        if with_preview:
            columns.append(Body.preview)
        if with_body:
            columns += [Body.body, Body.tools_context_id, Body.system_context_id]
        rows = {
            row.id: row
            for row in db.execute(
                select(*columns).where(Body.id.in_(set(ids.values())))
            )
        }
        contexts: dict[uuid.UUID, Any] = {}
        if with_body and (
            wanted := {
                context_id
                for row in rows.values()
                for context_id in (row.tools_context_id, row.system_context_id)
                if context_id is not None
            }
        ):
            contexts = {
                row.id: row.body
                for row in db.execute(
                    select(Context.id, Context.body).where(Context.id.in_(wanted))
                )
            }
        result = list(payloads)
        for index, usage_id in ids.items():
            row = rows.get(usage_id)
            if row is None:
                facts = join_gateway_call(payloads[index])
                facts[COMPACTION_KEY] = {
                    **(facts.get(COMPACTION_KEY) or {}),
                    "bodies_stripped": True,
                }
                result[index] = facts
                continue
            result[index] = join_gateway_call(
                payloads[index],
                preview=row.preview if with_preview else None,
                body=row.body if with_body else None,
                contexts=[
                    contexts[context_id]
                    for context_id in (row.tools_context_id, row.system_context_id)
                    if context_id in contexts
                ]
                if with_body
                else (),
            )
        if with_preview:
            self._restore_prompts(db, result, ids, rows, with_body=with_body)
        return result

    def hydrate_rows(
        self, db: Session, rows: Iterable[Any], parts: Sequence[Part] = ALL_PARTS
    ) -> list[GatewayCallRow]:
        """Return activity rows as detached rows with their content put back."""
        rows = list(rows)
        payloads = self.hydrate(db, [row.metadata_ for row in rows], parts)
        return [
            GatewayCallRow(
                id=row.id,
                timestamp=row.timestamp,
                activity_type=getattr(row, "activity_type", "model_gateway_call"),
                metadata_=payload,
            )
            for row, payload in zip(rows, payloads, strict=True)
        ]

    def _restore_prompts(
        self,
        db: Session,
        payloads: list[Any],
        ids: dict[int, uuid.UUID],
        rows: dict[uuid.UUID, Any],
        *,
        with_body: bool,
    ) -> None:
        """Give each call the user prompt that an earlier call stored."""
        from preloop.services.gateway_call_body import (
            join_gateway_call,
            restore_user_message,
            user_message_at,
        )

        missing = {
            index: rows[usage_id].prompt_id
            for index, usage_id in ids.items()
            if usage_id in rows and rows[usage_id].prompt_id is not None
        }
        if not missing:
            return
        sources = {usage_id: payloads[index] for index, usage_id in ids.items()}
        columns = [Body.id, Body.preview, *([Body.body] if with_body else [])]
        elsewhere = set(missing.values()) - set(sources)
        if elsewhere:
            for row in db.execute(select(*columns).where(Body.id.in_(elsewhere))):
                sources[row.id] = join_gateway_call(
                    {}, preview=row.preview, body=row.body if with_body else None
                )
        for index, prompt_id in missing.items():
            preview = payloads[index].get("conversation_preview")
            position = ((preview or {}).get("metadata") or {}).get("last_user_position")
            if not isinstance(position, int) or user_message_at(
                payloads[index], position
            ):
                continue
            # The row is gone when its retention ended first. The excerpt stays.
            message = user_message_at(sources.get(prompt_id), position)
            if message is not None:
                restore_user_message(payloads[index], message)

    # -- retention ----------------------------------------------------------

    def window_days(self, db: Session, *, account: Any, flow: bool) -> Optional[int]:
        """Return how long an account's gateway content is kept.

        Content follows the row it came from: session activity keeps the
        plan's history window, flow logs the evidence retention.

        Returns:
            Days, or None for no limit.
        """
        from preloop.services.analytics_history import storage_history_days
        from preloop.services.retention_policy import CLASS_EVIDENCE, resolve_retention

        days = (
            resolve_retention(account.meta_data, record_class=CLASS_EVIDENCE).days
            if flow
            else storage_history_days(db, account=account)
        )
        return days if days and days > 0 else None

    def expires_month(
        self, db: Session, *, account_id: Any, occurred_at: datetime, flow: bool
    ) -> date:
        """Return the partition month for a call: where its retention ends."""
        key = (str(account_id), flow)
        cached = _windows.get(key)
        if cached is None or time.monotonic() - cached[0] > _WINDOW_TTL_S:
            account = db.get(models.Account, account_id)
            days = self.window_days(db, account=account, flow=flow) if account else None
            if len(_windows) > 4096:
                _windows.clear()
            _windows[key] = cached = (time.monotonic(), days)
        if cached[1] is None:
            return KEEP_MONTH
        ends = month_of(occurred_at + timedelta(days=cached[1]))
        this_month = month_of(datetime.now(UTC))
        # Never into a month that is already due.
        return min(max(ends, this_month), add_months(this_month, MONTHS_AHEAD))

    def partition_months(self, db: Session) -> dict[date, str]:
        """Return the monthly partitions by month."""
        names = db.execute(
            text(
                "SELECT c.relname FROM pg_inherits i "
                "JOIN pg_class c ON c.oid = i.inhrelid "
                "WHERE i.inhparent = 'gateway_call_body'::regclass"
            )
        ).scalars()
        months = {}
        for name in names:
            suffix = name.rsplit("_", 1)[-1]
            if len(suffix) == 6 and suffix.isdigit():
                months[date(int(suffix[:4]), int(suffix[4:]), 1)] = name
        return months

    def add_partitions(self, db: Session, *, now: datetime) -> list[date]:
        """Create the partitions the coming months need. Commits each one.

        Rows that already landed in the default partition for a month move
        into the new partition in the same transaction.

        Returns:
            The months added, normally none or one.
        """
        existing = self.partition_months(db)
        first = month_of(now)
        added = []
        for step in range(MONTHS_AHEAD + 1):
            month = add_months(first, step)
            if month in existing:
                continue
            name = f"gateway_call_body_{month:%Y%m}"
            until = add_months(month, 1)
            # Attaching briefly blocks writes to the referenced tables.
            db.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
            db.execute(
                text(f"CREATE TABLE {name} (LIKE gateway_call_body INCLUDING ALL)")
            )
            db.execute(
                text(
                    "WITH moved AS (DELETE FROM gateway_call_body_other "
                    "WHERE expires_month = :month RETURNING *) "
                    f"INSERT INTO {name} SELECT * FROM moved"
                ),
                {"month": month},
            )
            db.execute(
                text(
                    f"ALTER TABLE gateway_call_body ATTACH PARTITION {name} "
                    f"FOR VALUES FROM ('{month}') TO ('{until}')"
                )
            )
            db.commit()
            added.append(month)
        return added

    @staticmethod
    def limit_lock_wait(db: Session) -> None:
        """Give up on a lock after a moment, for the rest of the transaction."""
        db.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))

    def due_months(self, db: Session, *, now: datetime) -> list[date]:
        """Return the months whose partitions hold only expired content."""
        current = month_of(now)
        return sorted(month for month in self.partition_months(db) if month < current)

    def month_counts(self, db: Session, month: date) -> dict[Any, int]:
        """Return the number of rows per account in one partition."""
        rows = db.execute(
            select(Body.account_id, func.count())
            .where(Body.expires_month == month)
            .group_by(Body.account_id)
            .order_by(Body.account_id)
        )
        return {account_id: int(count) for account_id, count in rows}

    def has_held(self, db: Session, *, account_id: Any, month: date) -> bool:
        """Tell whether a due partition still has held rows of an account."""
        return bool(
            db.execute(
                select(
                    select(Body.id)
                    .where(
                        Body.account_id == account_id,
                        Body.expires_month == month,
                        self.held_filter(account_id),
                    )
                    .exists()
                )
            ).scalar()
        )

    def keep_unexpired(
        self, db: Session, *, account: Any, month: date, now: datetime, limit: int
    ) -> int:
        """Move an account's rows out of a due partition if they must stay.

        Rows of held sessions and executions go to the partition without an
        end date.
        Rows whose retention was extended since they were written go to the
        month it ends now.

        Returns:
            Rows moved, at most about ``limit`` per reason. The caller commits
            and calls again until it is 0.
        """
        rows = (Body.account_id == account.id, Body.expires_month == month)
        moved = self._restamp(
            db, [*rows, self.held_filter(account.id)], KEEP_MONTH, limit=limit
        )
        current = month_of(now)
        for flow, owned in self._owners():
            days = self.window_days(db, account=account, flow=flow)
            if days is None:
                moved += self._restamp(db, [*rows, owned], KEEP_MONTH, limit=limit)
                continue
            ends = cast(
                func.date_trunc(
                    "month",
                    func.timezone("utc", Body.occurred_at) + timedelta(days=days),
                ),
                Date,
            )
            moved += self._restamp(
                db,
                [*rows, owned, ends >= current],
                func.least(ends, add_months(current, MONTHS_AHEAD)),
                limit=limit,
            )
        return moved

    def expire_early(
        self, db: Session, *, account: Any, now: datetime, limit: int
    ) -> int:
        """Bring expired rows of later partitions forward to this month's.

        Finds rows whose hold was released, or whose retention became shorter
        after they were written. Normally there are none.

        Returns:
            Rows moved. The caller commits.
        """
        current = month_of(now)
        moved = 0
        for flow, owned in self._owners():
            days = self.window_days(db, account=account, flow=flow)
            if days is None:
                continue
            expired = (
                select(Body.id)
                .where(
                    Body.account_id == account.id,
                    Body.occurred_at < now - timedelta(days=days),
                    Body.expires_month > current,
                    owned,
                    ~func.coalesce(self.held_filter(account.id), False),
                )
                .order_by(Body.occurred_at)
                .limit(limit)
            )
            moved += self._restamp(
                db, [Body.id.in_(expired), Body.expires_month > current], current
            )
        return moved

    @staticmethod
    def _owners() -> tuple[tuple[bool, Any], tuple[bool, Any]]:
        return (
            (False, Body.runtime_session_id.is_not(None)),
            (True, Body.flow_execution_id.is_not(None)),
        )

    @staticmethod
    def held_filter(account_id: Any) -> Any:
        """Return the condition for content of a held session or execution."""
        session, execution = models.RuntimeSession, models.FlowExecution
        return or_(
            Body.runtime_session_id.in_(
                select(session.id).where(
                    session.account_id == account_id, session.legal_hold.is_(True)
                )
            ),
            Body.flow_execution_id.in_(
                select(execution.id).where(execution.legal_hold.is_(True))
            ),
        )

    @staticmethod
    def _restamp(
        db: Session, filters: list[Any], month: Any, *, limit: Optional[int] = None
    ) -> int:
        """Move the matching rows to another partition, content and all."""
        if limit is not None:
            filters = [
                Body.id.in_(select(Body.id).where(*filters).limit(limit)),
                *filters,
            ]
        result = db.execute(
            update(Body)
            .where(*filters)
            .values(expires_month=month)
            .execution_options(synchronize_session=False)
        )
        return int(typed_cast(Any, result).rowcount or 0)

    def empty_month(self, db: Session, month: date) -> None:
        """Remove everything in one monthly partition. The caller commits.

        TRUNCATE locks only the partition. DROP also locks every table the
        partition refers to, so it is a step of its own, on an empty table.
        """
        db.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
        db.execute(text(f"TRUNCATE TABLE gateway_call_body_{month:%Y%m}"))

    def drop_month(self, db: Session, month: date) -> None:
        """Drop one emptied monthly partition. The caller commits."""
        db.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
        db.execute(text(f"DROP TABLE gateway_call_body_{month:%Y%m}"))

    # -- deletion -----------------------------------------------------------

    def delete_for_log_rows(self, db: Session, log_ids: Sequence[Any]) -> int:
        """Delete the content behind flow log rows that are being purged."""
        log = models.FlowExecutionLog
        result = db.execute(
            delete(Body)
            .where(
                Body.id.in_(
                    select(body_ref_id(log.metadata_)).where(
                        log.id.in_(log_ids), log.log_type == "model_gateway_call"
                    )
                ),
                Body.flow_execution_id.is_not(None),
            )
            .execution_options(synchronize_session=False)
        )
        return int(typed_cast(Any, result).rowcount or 0)

    def refresh_preview(self, db: Session, row: Any, *, rewritten: bool) -> bool:
        """Derive a row's preview again after its body was rewritten.

        The preview holds shortened copies of the body. A value cut in half
        there would escape a rewrite that looks for the whole value. Rewrite
        the shared context first: the preview has a copy of that too.

        Args:
            db: Database session. Flushed. The caller commits.
            row: The call, locked or owned by the caller.
            rewritten: Whether the row itself changed. If not, the preview is
                only derived again when its shared context was ever rewritten.

        Returns:
            True when the preview changed.
        """
        from preloop.services.gateway_call_body import rebuilt_preview

        if row.preview is None:
            return False
        db.flush()
        contexts = db.execute(
            select(Context.body, Context.sha256).where(
                Context.id.in_(
                    [
                        value
                        for value in (row.tools_context_id, row.system_context_id)
                        if value is not None
                    ]
                )
            )
        ).all()
        # A rewritten context has no hash.
        if not rewritten and all(context.sha256 for context in contexts):
            return False
        preview = rebuilt_preview(
            row.preview, row.body, [context.body for context in contexts]
        )
        if preview == row.preview:
            return False
        row.preview = preview
        return True

    def context_ids(self, db: Session, *filters: Any) -> set[uuid.UUID]:
        """Return the shared context the selected calls refer to."""
        rows = db.execute(
            select(Body.tools_context_id, Body.system_context_id)
            .where(*filters)
            .distinct()
        )
        return {value for row in rows for value in row if value is not None}

    def prune_contexts(
        self,
        db: Session,
        *,
        ids: Optional[Iterable[Any]] = None,
        now: Optional[datetime] = None,
        limit: int = 500,
    ) -> int:
        """Delete shared context that no call refers to any more.

        Args:
            db: Database session. The caller commits.
            ids: Only these, at once. Without it, the oldest that have not
                been used for a week.
            now: Clock for the week.
            limit: Most rows to delete without ``ids``.

        Returns:
            Rows deleted.
        """
        unused = (
            ~select(Body.id).where(Body.tools_context_id == Context.id).exists()
            & ~select(Body.id).where(Body.system_context_id == Context.id).exists()
        )
        candidates = select(Context.id).order_by(Context.id)
        if ids is not None:
            candidates = candidates.where(Context.id.in_(list(ids))).with_for_update()
        else:
            cutoff = (now or datetime.now(UTC)) - _CONTEXT_GRACE
            candidates = (
                candidates.where(Context.last_seen < cutoff, unused)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        locked = list(db.execute(candidates).scalars())
        if not locked:
            return 0
        # A second statement: with the rows locked it sees every call that got
        # hold of one of them first.
        result = db.execute(
            delete(Context)
            .where(Context.id.in_(locked), unused)
            .execution_options(synchronize_session=False)
        )
        return int(typed_cast(Any, result).rowcount or 0)


crud_gateway_call_body = CRUDGatewayCallBody()
