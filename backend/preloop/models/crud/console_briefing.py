"""Shared scoped reads, half-open periods and stable Home pages."""

import base64
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, lazyload

from preloop.models import models
from preloop.models.crud import briefing_snapshot
from preloop.models.crud import overview_pulse as pulse
from preloop.models.crud.console_inbox import InboxAccess
from preloop.models.crud.session_supervision import _owned_sessions
from preloop.models.crud.spend_visibility import ordinary_sessions
from preloop.plugins import account_hooks

RANGES = {"24h": 1, "7d": 7, "30d": 30, "1y": 365}


class StalePageError(ValueError):
    """The anchor disappeared or its scope, filters or position changed."""


def digest(*parts: Any) -> str:
    """Derive a stable fingerprint without putting identifiers into URLs."""
    return sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class Result:
    """A closed-row measure and the authorized facts behind it."""

    unit: str
    headline: int | float | None = None
    prior: int | float | None = None
    series: list[int | float | None] | None = None
    visible: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)
    items: list[dict[str, Any]] = field(default_factory=list)
    next_cursor: str | None = None


@dataclass
class Read:
    """One authorized request. Never cached across callers or filters."""

    db: Session
    user: models.User
    scope: str
    owner: UUID | None
    rights: set[str]
    inbox: InboxAccess
    period: str
    now: datetime
    limit: int = 6
    filters: dict[str, Any] = field(default_factory=dict)
    cursor: str | None = None
    tools: tuple[tuple[str, str], ...] = ()
    window: pulse.Window = field(init=False)
    previous: pulse.Window = field(init=False)
    key: str = field(init=False)
    anchor: str | None = field(init=False, default=None)
    position: str | None = field(init=False, default=None)
    _resources: dict[str, list[UUID]] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        """Bind the continuation to the original period, selector and caller."""
        self.key = digest(
            self.scope,
            self.owner,
            sorted(self.rights),
            vars(self.inbox),
            self.period,
            self.filters,
        )
        end = self.now
        if self.cursor:
            try:
                raw = json.loads(
                    base64.b64decode(self.cursor, altchars=b"-_", validate=True)
                )
                stamp, anchor, position = raw
                end = datetime.fromisoformat(stamp)
                if (
                    not isinstance(raw, list)
                    or not isinstance(anchor, str)
                    or not isinstance(position, str)
                    or not end.tzinfo
                    or end > self.now
                    or self.now - end > timedelta(minutes=30)
                ):
                    raise StalePageError
                self.anchor, self.position = anchor, position
            except (TypeError, ValueError, OverflowError) as exc:
                raise StalePageError from exc
        span = timedelta(days=RANGES[self.period])
        grain: pulse.Granularity = (
            "hour"
            if self.period == "24h"
            else "month"
            if self.period == "1y"
            else "day"
        )
        self.window = pulse.resolve_window(end - span, end, grain)
        self.previous = pulse.resolve_window(end - span * 2, end - span, grain)

    @property
    def account(self) -> UUID:
        """Account comes exclusively from the active membership."""
        return self.user.account_id

    def _position(self, anchor: str, value: Any) -> str:
        return digest(self.key, self.window.until, anchor, value)

    def check(self, anchor: str, value: Any) -> None:
        """Reject a missing or re-sorted anchor instead of starting over."""
        if self.anchor != anchor or self.position != self._position(anchor, value):
            raise StalePageError

    def after(self, anchor: str, value: Any) -> str:
        """The cursor carries a row identity and digest, never row content."""
        return base64.urlsafe_b64encode(
            json.dumps(
                [
                    self.window.until_utc.isoformat(),
                    anchor,
                    self._position(anchor, value),
                ]
            ).encode()
        ).decode()

    def resource(self, model: Any, kind: str) -> Any:
        """Apply resource policies before aggregates and limits.

        The plugin hook evaluates objects, so stream candidates in batches only
        when a resource authorizer exists. The normal case stays entirely SQL.
        """
        scoped = model.account_id == self.account
        if account_hooks.get_authorizer() is None:
            return scoped
        if kind not in self._resources:
            query = (
                select(model)
                .where(scoped)
                .options(lazyload("*"))
                .execution_options(yield_per=100)
            )
            ids: list[UUID] = []
            for rows in self.db.scalars(query).partitions():
                ids.extend(
                    r.id
                    for r in account_hooks.filter_viewable(
                        self.db, self.user, kind, rows
                    )
                )
            self._resources[kind] = ids
        return scoped & model.id.in_(self._resources[kind])

    def agents(self) -> Any:
        """Visible agent identities in the active work scope."""
        agent = models.ManagedAgent
        condition = self.resource(agent, account_hooks.VISIBLE_MANAGED_AGENT)
        if self.owner:
            condition &= agent.owner_user_id == self.owner
        return condition

    def flows(self) -> Any:
        """Only runs of authorized flows owned in this scope."""
        flow = models.Flow
        condition = self.resource(
            flow, account_hooks.VISIBLE_FLOW
        ) & flow.builtin_agent.is_(False)
        if self.owner:
            condition &= flow.created_by_user_id == self.owner
        return condition

    def sessions(self, column: Any, *conditions: Any, report: bool = False) -> Any:
        """Resolve the aliases in this report's window before counts and limits."""
        candidates = select(column).where(column.is_not(None), *conditions)
        if self.owner:
            candidates = candidates.where(
                column.in_(_owned_sessions(str(self.account), self.owner))
            )
        return ordinary_sessions(self.account, candidates, report=report)

    def history(
        self,
        result: Result,
        metrics: dict[str, int],
        selected: str,
        coverage: Any = None,
    ) -> None:
        """Sample fresh complete counts only. Missing history never hides live facts."""
        if self.cursor or not metrics:
            return
        if account_hooks.get_authorizer() is not None and self._resources:
            # There is no comparable resource-policy revision in the hook.
            return
        key = digest(self.scope, self.owner, sorted(self.rights), self.period, coverage)
        try:
            with self.db.begin_nested():
                for metric, value in sorted(metrics.items()):
                    series = briefing_snapshot.observe(
                        self.db,
                        self.account,
                        key,
                        metric,
                        self.window.until - timedelta(microseconds=1),
                        self.window,
                        value,
                    )
                    if metric == selected and series is not None:
                        result.series = list(series)
            self.db.commit()
        except SQLAlchemyError:
            self.db.rollback()
            result.series = None
            result.coverage["history"] = "unavailable"
