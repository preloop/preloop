"""Unpriced-model gaps: what they are, why, and who has dismissed them.

A *price gap* is every past gateway request for one model alias that has no
estimate. This module reads the gaps, diagnoses why each one has no price
without guessing (no fuzzy alias matching, no invented rates), and stores
per-person dismissals keyed by a stable scoped fingerprint.

Nothing here writes usage rows or prices: repairing history stays with the
existing pricing contracts (the model's price editor, account price
overrides and the reviewed reprice), and a dismissal only changes what one
person is shown.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Iterable, Sequence
from uuid import UUID

from sqlalchemy import String, cast, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.api_usage import (
    exclude_customer_overhead_condition,
    gateway_action_condition,
    unpriced_execution_condition,
)

#: Why a gap has no price. Exactly one cause per gap, most specific first.
CAUSES = (
    "ambiguous",  # several providers or model records answer to the alias
    "id_absent",  # requests carry no model record and no model has the alias
    "unavailable",  # the request's model record is gone or not visible
    "retired",  # a retired model record
    "disabled",  # the model record exists but its gateway is turned off
    "renamed",  # the model record now answers to a different alias
    "built_in",  # a deployment model that only an operator can price
    "priced_since",  # the model has a rate now; past requests predate it
    "unknown_price",  # the model exists and has no rate
)

#: Causes where the existing reprice can re-estimate past requests once an
#: account price override covers the exact alias, provider and period. The
#: reprice skips rows without a model record, so ``id_absent`` and
#: ``unavailable`` can only be explained and dismissed.
OVERRIDE_CAUSES = frozenset({"retired", "disabled", "renamed", "built_in"})

#: The longest window one reviewed reprice accepts.
MAX_REPRICE_DAYS = 92

#: Bound on gaps read per account: one row per alias.
GAP_LIMIT = 500

#: Bound on aliases one targeted read may name.
ALIAS_LIMIT = 50

#: One person's dismissals read per step of their own list. Every dismissal
#: is considered; the step only bounds the memory and the size of each read.
DISMISSAL_CHUNK = 500

#: Decides, for one viewer, whether a model record may be named or edited.
Reader = Callable[[models.AIModel], bool]


def _nothing(_: models.AIModel) -> bool:
    """The default viewer sees no model record."""
    return False


@dataclass
class PriceGap:
    """One alias with unpriced past requests, diagnosed."""

    alias: str
    requests: int
    first_at: datetime
    last_at: datetime
    providers: list[str]
    model_ids: list[str]
    #: Requests of the gap that carry no model id. With one model id beside
    #: them the gap is *mixed*: the id names only part of the requests.
    unattributed_requests: int = 0
    #: Requests of the gap that name no provider.
    unknown_provider_requests: int = 0
    cause: str = "unknown_price"
    ai_model_id: str | None = None
    model_name: str | None = None
    current_alias: str | None = None
    editable: bool = False
    #: The model record is this account's own, not a shared deployment row.
    account_owned: bool = False
    #: The requests themselves carry the model id; not matched by alias.
    attributed: bool = False
    fingerprint: str = ""
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def item_id(self) -> str:
        """The Inbox item id, unchanged from earlier releases."""
        return f"price:{self.alias}"

    @property
    def provider(self) -> str | None:
        """The single provider of every request, or None when unknown or several.

        One named provider beside requests that name none is not a single
        provider: those requests may have gone anywhere.
        """
        if self.unknown_provider_requests or len(self.providers) != 1:
            return None
        return self.providers[0]


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def read_gaps(
    db: Session,
    *,
    account_id: UUID | str,
    end: datetime | None = None,
    limit: int = GAP_LIMIT,
    aliases: Sequence[str] | None = None,
) -> list[PriceGap]:
    """Read every alias with unpriced past requests, most requests first.

    Uses the canonical unpriced condition: a measured zero has a rate,
    requests without tokens are not metered and subscription-covered
    requests are paid for, so none of them is a gap.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        end: Exclusive upper bound, defaults to now.
        limit: Aliases returned.
        aliases: Read only these exact aliases, wherever they rank. Used to
            answer for one alias beyond ``limit`` without reading them all.

    Returns:
        Undiagnosed gaps with their providers and model ids.
    """
    usage = models.ApiUsage
    alias = func.coalesce(usage.model_alias, "unknown")
    query = db.query(
        alias.label("alias"),
        func.array_agg(func.distinct(usage.provider_name)).label("providers"),
        func.array_agg(func.distinct(cast(usage.ai_model_id, String))).label("ids"),
        func.count(usage.id).label("requests"),
        func.count(usage.id).filter(usage.ai_model_id.is_(None)).label("unattributed"),
        func.count(usage.id)
        .filter(func.coalesce(usage.provider_name, "") == "")
        .label("no_provider"),
        func.min(usage.timestamp).label("first_at"),
        func.max(usage.timestamp).label("last_at"),
    ).filter(
        gateway_action_condition(),
        usage.account_id == account_id,
        exclude_customer_overhead_condition(),
        unpriced_execution_condition(),
    )
    if end is not None:
        query = query.filter(usage.timestamp < _naive(end))
    if aliases is not None:
        wanted = sorted(set(aliases))
        if not wanted:
            return []
        query = query.filter(alias.in_(wanted))
        limit = min(limit, len(wanted))
    rows = (
        query.group_by(alias)
        .order_by(func.count(usage.id).desc(), alias.asc())
        .limit(limit)
        .all()
    )
    return [
        PriceGap(
            alias=str(row.alias),
            requests=int(row.requests or 0),
            first_at=_aware(row.first_at),
            last_at=_aware(row.last_at),
            providers=sorted(p for p in (row.providers or []) if p),
            model_ids=sorted(i for i in (row.ids or []) if i),
            unattributed_requests=int(row.unattributed or 0),
            unknown_provider_requests=int(row.no_provider or 0),
        )
        for row in rows
    ]


def _alias_of(model: models.AIModel) -> str:
    """The alias a model answers to, whether or not its gateway is on."""
    from preloop.services.model_runtime_resolver import (
        _build_default_gateway_alias,
    )

    meta = model.meta_data if isinstance(model.meta_data, dict) else {}
    gateway = meta.get("gateway")
    if isinstance(gateway, dict):
        configured = gateway.get("model_alias")
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
    return _build_default_gateway_alias(model)


def _has_rate(model: models.AIModel) -> bool:
    from preloop.services.model_pricing import _get_configured_pricing

    return bool(_get_configured_pricing(model))


def _gateway_on(model: models.AIModel) -> bool:
    meta = model.meta_data if isinstance(model.meta_data, dict) else {}
    gateway = meta.get("gateway")
    return not (isinstance(gateway, dict) and gateway.get("enabled") is False)


def _retired(model: models.AIModel) -> bool:
    meta = model.meta_data if isinstance(model.meta_data, dict) else {}
    return meta.get("retired") is True


def _fingerprint(account_id: UUID | str, gap: PriceGap) -> str:
    """Scoped digest of what the gap is, not of who is looking at it."""
    parts = [
        "price-gap.v1",
        str(account_id),
        gap.alias,
        ",".join(gap.providers),
        ",".join(gap.model_ids),
        gap.cause,
        gap.ai_model_id or "",
    ]
    # A mixed group differs from a fully attributed one: when requests
    # without a model id or provider appear or go, the gap is new again.
    # Only mixed groups get the marker, so other fingerprints are unchanged.
    if gap.model_ids and gap.unattributed_requests:
        parts.append("ids-partial")
    if gap.providers and gap.unknown_provider_requests:
        parts.append("providers-partial")
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def diagnose(
    db: Session,
    *,
    account_id: UUID | str,
    gaps: list[PriceGap],
    readable: Reader = _nothing,
    editable: Reader = _nothing,
) -> list[PriceGap]:
    """Give each gap one cause, the model it belongs to, and its fingerprint.

    Only model records of this account or the deployment are ever read, and
    only those ``readable`` admits for the viewer are named: a record that is
    gone, hidden or another account's is ``unavailable`` with no name, alias
    or id. Matching is exact: a request's own model id first, otherwise the
    one readable model whose alias equals the request alias. Two readable
    candidates are ``ambiguous`` and get no model.

    Args:
        db: Database session.
        account_id: Account the gaps belong to.
        gaps: Gaps from :func:`read_gaps`.
        readable: Whether the viewer may see a model record.
        editable: Whether the viewer may edit a model record's price.

    Returns:
        The same gaps, diagnosed in place.
    """
    if not gaps:
        return gaps
    ai_model = models.AIModel
    in_scope = (ai_model.account_id == account_id) | ai_model.account_id.is_(None)
    ids: list[UUID] = []
    for value in {i for gap in gaps for i in gap.model_ids}:
        try:
            ids.append(UUID(value))
        except ValueError:
            continue
    by_id: dict[str, models.AIModel] = {}
    if ids:
        for model in db.query(ai_model).filter(in_scope, ai_model.id.in_(ids)):
            if readable(model):
                by_id[str(model.id)] = model
    by_alias: dict[str, list[models.AIModel]] = {}
    for model in db.query(ai_model).filter(in_scope):
        if readable(model):
            by_alias.setdefault(_alias_of(model), []).append(model)
    for gap in gaps:
        _diagnose_one(gap, by_id, by_alias, editable)
        gap.fingerprint = _fingerprint(account_id, gap)
    return gaps


def _diagnose_one(
    gap: PriceGap,
    by_id: dict[str, models.AIModel],
    by_alias: dict[str, list[models.AIModel]],
    editable: Reader,
) -> None:
    if len(gap.providers) > 1 or len(gap.model_ids) > 1:
        gap.cause = "ambiguous"
        return
    if gap.model_ids:
        model = by_id.get(gap.model_ids[0])
        if model is None:
            # Gone, hidden or another account's: not proof of deletion.
            gap.cause = "unavailable"
            return
    else:
        candidates = by_alias.get(gap.alias, [])
        # An account row shadows a deployment row with the same alias, as it
        # does in the gateway; two rows on the same level are ambiguous.
        own = [m for m in candidates if m.account_id is not None]
        level = own or candidates
        if len(level) > 1:
            gap.cause = "ambiguous"
            return
        if not level:
            gap.cause = "id_absent"
            return
        model = level[0]
    gap.ai_model_id = str(model.id)
    gap.account_owned = model.account_id is not None
    # Attributed only when every request names this model id; one id beside
    # requests without one may not be theirs.
    gap.attributed = (
        gap.model_ids == [gap.ai_model_id] and gap.unattributed_requests == 0
    )
    gap.model_name = model.name
    gap.current_alias = _alias_of(model)
    # The one-step editor only for a model every request names by id, sent
    # through a named provider: an alias match, a mixed group or requests
    # without a provider leave the target a guess, so they get none.
    gap.editable = (
        gap.attributed and gap.unknown_provider_requests == 0 and editable(model)
    )
    if _retired(model):
        gap.cause = "retired"
    elif not _gateway_on(model):
        gap.cause = "disabled"
    elif gap.current_alias != gap.alias:
        gap.cause = "renamed"
    elif model.account_id is None:
        gap.cause = "built_in"
    elif _has_rate(model):
        gap.cause = "priced_since"
    else:
        gap.cause = "unknown_price"


def diagnosed_gaps(
    db: Session,
    *,
    account_id: UUID | str,
    end: datetime | None = None,
    readable: Reader = _nothing,
    editable: Reader = _nothing,
    aliases: Sequence[str] | None = None,
    limit: int = GAP_LIMIT,
) -> list[PriceGap]:
    """Read and diagnose every gap of an account for one viewer.

    Args:
        db: Database session.
        account_id: Account whose gaps are read.
        end: Exclusive upper bound, defaults to now.
        readable: Whether the viewer may see a model record.
        editable: Whether the viewer may edit a model record's price.
        aliases: Only these exact aliases (see :func:`read_gaps`).
        limit: Aliases read; one above a bound tells the caller it was hit.

    Returns:
        Diagnosed gaps, most unpriced requests first.
    """
    return diagnose(
        db,
        account_id=account_id,
        gaps=read_gaps(
            db, account_id=account_id, end=end, aliases=aliases, limit=limit
        ),
        readable=readable,
        editable=editable,
    )


def repair_window(gap: PriceGap) -> tuple[datetime, datetime]:
    """The exact UTC window of a gap, end exclusive, whole seconds."""
    start = gap.first_at.astimezone(UTC).replace(microsecond=0)
    end = gap.last_at.astimezone(UTC).replace(microsecond=0) + timedelta(seconds=1)
    return start, end


def historical_pricing(
    gap: PriceGap, *, can_edit_prices: bool, can_reprice: bool, overrides: bool
) -> dict[str, Any]:
    """Whether the exact past period of a gap can be priced, and if not why.

    Args:
        gap: A diagnosed gap.
        can_edit_prices: The caller may write model prices.
        can_reprice: The caller may re-estimate past usage.
        overrides: Account price overrides are available here.

    Returns:
        ``available`` with the exact provider, alias and window, or a
        ``reason`` code the console words.
    """
    start, end = repair_window(gap)
    base: dict[str, Any] = {
        "available": False,
        "provider": gap.provider,
        "model_alias": gap.alias,
        "ai_model_id": gap.ai_model_id,
        "start": start.isoformat(),
        "end": end.isoformat(),
    }
    if gap.cause not in OVERRIDE_CAUSES:
        reason = {
            "id_absent": "no_model_record",
            "unavailable": "no_model_record",
            "ambiguous": "ambiguous",
        }.get(gap.cause, "use_editor")
        return {**base, "reason": reason}
    # Account price overrides bind to the account's own model records only;
    # a shared deployment row cannot carry one.
    if not gap.account_owned:
        return {**base, "reason": "shared_model"}
    # Matched by alias alone, the requests' model is not certain enough to
    # price them.
    if not gap.attributed:
        return {**base, "reason": "attribution_uncertain"}
    if gap.provider is None:
        return {**base, "reason": "provider_unknown"}
    if not overrides:
        return {**base, "reason": "overrides_unavailable"}
    if not (can_edit_prices and can_reprice and gap.editable):
        return {**base, "reason": "no_access"}
    if end - start > timedelta(days=MAX_REPRICE_DAYS):
        return {**base, "reason": "window_too_long"}
    return {**base, "available": True, "reason": None}


# --- Per-person dismissals -------------------------------------------------


def dismissals_for(
    db: Session, *, account_id: UUID | str, user_id: UUID | str
) -> dict[str, models.PriceGapDismissal]:
    """One person's dismissals by Inbox item id.

    Args:
        db: Database session.
        account_id: The person's account.
        user_id: The person.

    Returns:
        Dismissal rows by item id.
    """
    row = models.PriceGapDismissal
    return {
        d.item_id: d
        for d in db.query(row)
        .filter(row.account_id == account_id, row.user_id == user_id)
        .all()
    }


def is_dismissed(gap: PriceGap, dismissal: models.PriceGapDismissal | None) -> bool:
    """Whether a dismissal still hides this gap.

    It does while the gap's fingerprint is the one dismissed and no unpriced
    request is newer than the one the person saw.
    """
    if dismissal is None or dismissal.fingerprint != gap.fingerprint:
        return False
    return gap.last_at <= _aware(dismissal.dismissed_through)


def visible_gaps(
    db: Session,
    *,
    account_id: UUID | str,
    user_id: UUID | str,
    gaps: Iterable[PriceGap],
) -> list[PriceGap]:
    """The gaps this person has not dismissed.

    Args:
        db: Database session.
        account_id: The person's account.
        user_id: The person.
        gaps: Diagnosed gaps.

    Returns:
        Gaps still shown to this person, in the given order.
    """
    mine = dismissals_for(db, account_id=account_id, user_id=user_id)
    return [gap for gap in gaps if not is_dismissed(gap, mine.get(gap.item_id))]


def dismissed_page(
    db: Session,
    *,
    account_id: UUID | str,
    user_id: UUID | str,
    readable: Reader = _nothing,
    editable: Reader = _nothing,
    offset: int = 0,
    limit: int = ALIAS_LIMIT,
) -> tuple[list[PriceGap], int]:
    """One page of the gaps this person dismissed and still has hidden.

    Read from the person's own dismissals, not from the account's top gaps,
    so a dismissed alias ranked beyond :data:`GAP_LIMIT` is still listed and
    can be restored. A dismissal whose gap changed, grew or closed is not
    listed: the gap already shows again, or there is nothing to show.

    Every dismissal is considered, however many there are: they are walked
    in chunks of :data:`DISMISSAL_CHUNK` by keyset, newest dismissal first,
    with one grouped read per chunk and nothing read per row. Only the
    requested page is kept, so memory stays bounded and the total is exact.

    Args:
        db: Database session.
        account_id: The person's account.
        user_id: The person.
        readable: Whether the person may see a model record.
        editable: Whether the person may edit a model record's price.
        offset: Rows skipped, most recently dismissed first.
        limit: Rows returned; zero returns only the total.

    Returns:
        The page and the total number of hidden gaps.
    """
    row = models.PriceGapDismissal
    page: list[PriceGap] = []
    total = 0
    after: tuple[datetime, str] | None = None
    while True:
        query = db.query(row).filter(
            row.account_id == account_id,
            row.user_id == user_id,
            row.item_id.startswith("price:", autoescape=True),
        )
        if after is not None:
            moment, item_id = after
            query = query.filter(
                (row.updated_at < moment)
                | ((row.updated_at == moment) & (row.item_id > item_id))
            )
        chunk = (
            query.order_by(row.updated_at.desc(), row.item_id.asc())
            .limit(DISMISSAL_CHUNK)
            .all()
        )
        if not chunk:
            break
        after = (chunk[-1].updated_at, chunk[-1].item_id)
        mine = {d.item_id: d for d in chunk}
        gaps = read_gaps(
            db,
            account_id=account_id,
            aliases=[item_id[len("price:") :] for item_id in mine],
        )
        hidden = {
            gap.item_id: gap
            for gap in diagnose(
                db,
                account_id=account_id,
                gaps=gaps,
                readable=readable,
                editable=editable,
            )
            if is_dismissed(gap, mine.get(gap.item_id))
        }
        # Keep the dismissal order, which the keyset walk already follows.
        for dismissal in chunk:
            gap = hidden.get(dismissal.item_id)
            if gap is None:
                continue
            if offset <= total < offset + limit:
                page.append(gap)
            total += 1
        if len(chunk) < DISMISSAL_CHUNK:
            break
    return page, total


def dismiss(
    db: Session,
    *,
    account_id: UUID | str,
    user_id: UUID | str,
    gap: PriceGap,
    commit: bool = True,
) -> models.PriceGapDismissal:
    """Hide one gap from one person until it changes or grows.

    A single ``INSERT ... ON CONFLICT DO UPDATE`` so a repeated or concurrent
    dismissal of the same gap by the same person is idempotent.

    Args:
        db: Database session.
        account_id: The person's account.
        user_id: The person.
        gap: The diagnosed gap as the server reads it now.
        commit: Commit the write.

    Returns:
        The stored dismissal.
    """
    row = models.PriceGapDismissal
    now = datetime.now(UTC).replace(tzinfo=None)
    statement = (
        pg_insert(row)
        .values(
            account_id=account_id,
            user_id=user_id,
            item_id=gap.item_id,
            fingerprint=gap.fingerprint,
            dismissed_through=gap.last_at,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            constraint="uq_price_gap_dismissal_account_user_item",
            set_={
                "fingerprint": gap.fingerprint,
                "dismissed_through": gap.last_at,
                "updated_at": now,
            },
        )
        .returning(row.id)
    )
    dismissal_id = db.execute(statement).scalar_one()
    if commit:
        db.commit()
    else:
        db.flush()
    stored = db.get(row, dismissal_id, populate_existing=True)
    if stored is None:  # pragma: no cover - the row was just written
        raise RuntimeError("Price gap dismissal vanished on write")
    return stored


def restore(
    db: Session,
    *,
    account_id: UUID | str,
    user_id: UUID | str,
    item_id: str,
    commit: bool = True,
) -> bool:
    """Show a dismissed gap to this person again.

    Args:
        db: Database session.
        account_id: The person's account.
        user_id: The person.
        item_id: The gap's Inbox item id.
        commit: Commit the delete.

    Returns:
        True when a dismissal was removed.
    """
    row = models.PriceGapDismissal
    removed = (
        db.query(row)
        .filter(
            row.account_id == account_id,
            row.user_id == user_id,
            row.item_id == item_id,
        )
        .delete(synchronize_session=False)
    )
    if commit:
        db.commit()
    return bool(removed)


__all__ = [
    "ALIAS_LIMIT",
    "CAUSES",
    "DISMISSAL_CHUNK",
    "GAP_LIMIT",
    "MAX_REPRICE_DAYS",
    "OVERRIDE_CAUSES",
    "PriceGap",
    "diagnose",
    "diagnosed_gaps",
    "dismiss",
    "dismissed_page",
    "dismissals_for",
    "historical_pricing",
    "is_dismissed",
    "read_gaps",
    "repair_window",
    "restore",
    "visible_gaps",
]
