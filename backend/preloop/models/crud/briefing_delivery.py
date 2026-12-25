"""Distinct authorized outputs, publication receipts and window attribution."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import and_, false, func, or_, select, true

from preloop.models import models
from preloop.models.crud import overview_pulse as pulse
from preloop.models.crud.api_usage import missing_price_condition
from preloop.models.crud.briefing_traffic import model_scope, priced
from preloop.models.crud.console_briefing import Read, Result, StalePageError, digest
from preloop.models.crud.spend_visibility import ordinary_usage

LIMIT = pulse.SOURCE_ROW_LIMIT
RUN: Any = models.FlowExecution
FLOW = models.Flow


@dataclass
class Outputs:
    """An object can have several producing executions, each with its own spend."""

    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    producers: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    capped: bool = False

    def add(
        self,
        key: str,
        kind: str,
        stamp: Any,
        subject: str,
        *,
        execution: Any = None,
        session: Any = None,
        flow: Any = None,
        definition: Any = None,
        action: str = "posted",
    ) -> None:
        """Keep first observation and all distinct authorized producers."""
        at = pulse.aware(stamp)
        item = self.items.setdefault(
            key,
            {
                "id": digest(key),
                "kind": kind,
                "at": at,
                "subject": subject,
                "definition_id": definition,
                "action": action,
            },
        )
        item["at"] = min(at, item["at"])
        if kind == "artifact":
            item["artifact_id"] = key.removeprefix("artifact:")
        if session:
            item["session_id"] = str(session)
        if execution:
            item["execution_id"] = str(execution)
            self.producers[key].add("run:" + str(execution))
        elif session:
            self.producers[key].add("session:" + str(session))
        if flow:
            item["flow_id"] = str(flow)


def _flows(read: Read, w: pulse.Window, out: Outputs) -> None:
    receipt, posted = models.ReviewPublicationReceipt, models.PlatformReviewPublication
    stamp: Any = func.coalesce(RUN.end_time, RUN.start_time)
    url: Any = RUN.result["pr_url"].as_string()
    published = read.db.execute(
        select(RUN.id, RUN.flow_id, stamp.label("at"), url.label("url"))
        .join(FLOW, FLOW.id == RUN.flow_id)
        .where(
            read.flows(),
            RUN.status == "SUCCEEDED",
            stamp >= w.since,
            stamp < w.until,
            url.is_not(None),
        )
        .order_by(stamp.desc(), RUN.id.desc())
        .limit(LIMIT)
    ).all()
    out.capped |= len(published) == LIMIT
    for row in published:
        ref = pulse._url_key(row.url)
        if ref and re.fullmatch(r"[\w./-]+[#!]\d+", ref):
            out.add(
                "pull_request:" + ref,
                "merge_request" if "!" in ref else "pull_request",
                row.at,
                ref,
                action="opened",
                execution=row.id,
                flow=row.flow_id,
            )
    for model, time, verified in (
        (receipt, receipt.created_at, true()),
        (
            posted,
            posted.posted_at,
            and_(posted.state == "posted", posted.review_state == "posted"),
        ),
    ):
        rows = read.db.execute(
            select(
                model.execution_id,
                RUN.flow_id,
                time.label("at"),
                model.repository,
                model.pull_request,
            )
            .join(RUN, RUN.id == model.execution_id)
            .join(FLOW, FLOW.id == RUN.flow_id)
            .where(
                read.flows(),
                model.account_id == read.account,
                verified,
                time >= w.since,
                time < w.until,
            )
            .order_by(time.desc(), model.id.desc())
            .limit(LIMIT)
        ).all()
        out.capped |= len(rows) == LIMIT
        for row in rows:
            ref = f"{row.repository.lower()}#{row.pull_request}"
            out.add(
                f"review:{row.execution_id}:{ref}",
                "review",
                row.at,
                ref if re.fullmatch(r"[\w./-]+#\d+", ref) else "Review",
                execution=row.execution_id,
                flow=row.flow_id,
            )


def _collect(read: Read, w: pulse.Window) -> Outputs:
    out = Outputs()
    runs: Any = (
        select(RUN.id).join(FLOW, FLOW.id == RUN.flow_id).where(read.flows())
        if "flows" in read.rights
        else None
    )
    if runs is not None:
        _flows(read, w, out)
    if "sessions" in read.rights:
        s = models.RuntimeSession
        activity, artifact = (
            models.RuntimeSessionActivity,
            models.RuntimeSessionArtifact,
        )
        for reader, source, stamp, condition in (
            (
                pulse._tool_call_outputs,
                activity,
                activity.timestamp,
                and_(
                    activity.activity_type == "tool_call",
                    activity.metadata_.has_key("work_ref"),
                    activity.status.in_(pulse.WORK_REF_STATUSES),
                ),
            ),
            (
                pulse._artifact_outputs,
                artifact,
                artifact.created_at,
                artifact.kind.in_(pulse.PUBLISHED_ARTIFACT_KINDS),
            ),
        ):
            sessions = read.sessions(
                source.runtime_session_id,
                source.account_id == read.account,
                stamp >= w.since_utc,
                stamp < w.until_utc,
                condition,
            )
            items, capped = reader(
                read.db, account_id=read.account, window=w, scope=s.id.in_(sessions)
            )
            out.capped |= capped
            ids = {UUID(i.execution_id) for i in items if i.execution_id}
            allowed = (
                {
                    str(uid): str(fid)
                    for uid, fid in read.db.execute(
                        select(RUN.id, RUN.flow_id).where(
                            RUN.id.in_(ids), RUN.id.in_(runs)
                        )
                    )
                }
                if ids and runs is not None
                else {}
            )
            for item in items:
                subject = (
                    item.subject
                    if re.fullmatch(r"[\w./-]+[#!]\d+", item.subject)
                    else item.kind.replace("_", " ")
                )
                out.add(
                    item.key,
                    item.kind,
                    item.at,
                    subject,
                    action=item.action,
                    session=item.session_id,
                    execution=item.execution_id
                    if item.execution_id in allowed
                    else None,
                    flow=allowed.get(item.execution_id or ""),
                )
    if "audit" in read.rights:
        e, d = models.OutcomeEvent, models.OutcomeDefinition
        sessions = (
            read.sessions(
                e.runtime_session_id,
                e.account_id == read.account,
                e.occurred_at >= w.since_utc,
                e.occurred_at < w.until_utc,
            )
            if "sessions" in read.rights
            else None
        )
        rows = read.db.execute(
            select(
                e.definition_id,
                e.object_key,
                e.occurred_at,
                d.name,
                e.flow_execution_id,
                e.runtime_session_id,
                RUN.flow_id,
            )
            .select_from(e)
            .join(d, d.id == e.definition_id)
            .outerjoin(RUN, RUN.id == e.flow_execution_id)
            .where(
                e.account_id == read.account,
                d.account_id == read.account,
                d.is_enabled.is_(True),
                e.occurred_at >= w.since_utc,
                e.occurred_at < w.until_utc,
                or_(
                    e.flow_execution_id.is_(None),
                    e.flow_execution_id.in_(runs) if runs is not None else false(),
                ),
                or_(
                    e.runtime_session_id.is_(None),
                    e.runtime_session_id.in_(sessions)
                    if sessions is not None
                    else false(),
                ),
                or_(e.flow_execution_id.is_not(None), e.runtime_session_id.is_not(None))
                if read.owner
                else true(),
            )
            .order_by(e.occurred_at.desc(), e.id.desc())
            .limit(LIMIT)
        ).all()
        out.capped |= len(rows) == LIMIT
        for row in rows:
            out.add(
                f"outcome:{row.definition_id}:{row.object_key}",
                "outcome",
                row.occurred_at,
                row.name,
                session=row.runtime_session_id,
                execution=row.flow_execution_id,
                flow=row.flow_id,
                action="recorded",
                definition=str(row.definition_id),
            )
    return out


def has_recorded_outputs(read: Read) -> bool:
    """Check the existing authorized evidence only for an otherwise empty Home."""
    return bool(_collect(read, read.window).items)


def _attribute(read: Read, out: Outputs) -> None:
    """Split each producer once, before filtering by output or definition."""
    u = models.ApiUsage
    produced = Counter(p for producers in out.producers.values() for p in producers)
    costs = {}
    for prefix, column in (
        ("run:", u.flow_execution_id),
        ("session:", u.runtime_session_id),
    ):
        ids = [UUID(p.removeprefix(prefix)) for p in produced if p.startswith(prefix)]
        if not ids:
            continue
        selection = and_(
            model_scope(read, read.window),
            column.in_(ids),
            u.flow_execution_id.is_(None) if prefix == "session:" else true(),
        )
        for uid, total in read.db.execute(
            select(column, func.sum(u.estimated_cost).filter(priced()))
            .where(selection, ordinary_usage(read.account, selection))
            .group_by(column)
            # The Agents page's rule: a call that failed before it used a token
            # costs nothing and does not hide what the rest cost.
            .having(~func.coalesce(func.bool_or(missing_price_condition()), False))
        ):
            producer = prefix + str(uid)
            if total is not None:
                costs[producer] = total / produced[producer]
    for key, producers in out.producers.items():
        if producers and all(p in costs for p in producers):
            out.items[key]["estimated_cost"] = sum(costs[p] for p in producers)


def delivery(read: Read, kind: str | None, outcome_id: UUID | None) -> Result:
    """Page distinct outputs without exposing stored URLs or raw result text."""
    current = _collect(read, read.window)
    prior = _collect(read, read.previous)
    if "cost" in read.rights and not current.capped:
        _attribute(read, current)

    def selected(data: Outputs) -> list[dict[str, Any]]:
        return sorted(
            [
                row
                for row in data.items.values()
                if (not kind or row["kind"] == kind)
                and (not outcome_id or row["definition_id"] == str(outcome_id))
            ],
            key=lambda row: (row["at"], row["id"]),
            reverse=True,
        )

    rows = selected(current)
    result = Result(
        "outputs", len(rows), visible=bool(current.items or kind or outcome_id)
    )
    previous = selected(prior)
    if previous and not current.capped and not prior.capped:
        result.prior = len(previous)
    buckets = Counter(read.window.index(row["at"]) for row in rows)
    result.series = [buckets.get(i) for i in range(len(read.window.starts))]
    result.coverage = {"floor": current.capped, "prior_floor": prior.capped}
    result.details = {
        "counts": Counter(r["kind"] for r in current.items.values()),
        "outcomes": Counter(
            r["definition_id"] for r in current.items.values() if r["definition_id"]
        ),
        "can_view_report": "flows" in read.rights,
    }
    if prior.items and not current.capped and not prior.capped:
        result.details["prior_counts"] = Counter(
            r["kind"] for r in prior.items.values()
        )
        result.details["prior_outcomes"] = Counter(
            r["definition_id"] for r in prior.items.values() if r["definition_id"]
        )
    if "cost" in read.rights:
        known = [row["estimated_cost"] for row in rows if "estimated_cost" in row]
        result.details.update(
            attributed=len(known),
            total=len(rows),
            per_output_usd=sum(known) / len(rows)
            if known and len(known) == len(rows)
            else None,
        )
    if read.anchor is not None:
        for i, row in enumerate(rows):
            if row["id"] == read.anchor:
                read.check(row["id"], row["at"])
                rows = rows[i + 1 :]
                break
        else:
            raise StalePageError
    result.items = rows[: read.limit]
    if len(rows) > read.limit:
        last = result.items[-1]
        result.next_cursor = read.after(last["id"], last["at"])
    return result
