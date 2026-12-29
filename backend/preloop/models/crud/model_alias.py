"""Read stored model names of a renamed model as one model.

A gateway model keeps the names it had before in
``meta_data.gateway.previous_aliases``. Usage, spend counters and budgets store
the name that was current when they were written, so a rename would otherwise
split each of them in two. The helpers here translate stored names while
reading and never rewrite them.

Every helper is a no-op without a renamed model, so the queries of a deployment
that never renamed one stay as they are.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Collection, Iterable, Optional, Union

from sqlalchemy import String, and_, bindparam, case, event, or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from preloop.models import models

#: How long a process trusts its last answer to "was any model renamed?".
#: Another process, or a direct data change, is noticed within this time.
RENAME_CHECK_SECONDS = 60.0

_rename_check: Optional[tuple[float, bool]] = None

AccountId = Union[uuid.UUID, str]
AccountIds = Union[AccountId, Collection[AccountId], None]


@dataclass(frozen=True)
class AliasRename:
    """One renamed model and the stored rows its previous names refer to.

    Attributes:
        model_id: The renamed model.
        current: The name shown to users.
        previous: Every name it had before.
        open_names: The previous names no other visible model uses now. A
            stored row without a model id, and a budget, mean this model only
            for these.
        sibling_ids: Models of the same owner. A name can have moved between
            them before the rename, so usage of any of them under an open name
            belongs to this model.
    """

    model_id: uuid.UUID
    current: str
    previous: tuple[str, ...]
    open_names: tuple[str, ...]
    sibling_ids: tuple[uuid.UUID, ...]

    def covers(self, alias: Optional[str], model_id: Any) -> bool:
        """Whether a stored name, with the model id beside it, is this model."""
        if alias not in self.previous:
            return False
        if model_id is not None and str(model_id) == str(self.model_id):
            return True
        return alias in self.open_names and (
            model_id is None or str(model_id) in map(str, self.sibling_ids)
        )


def _any_renamed(db: Session) -> bool:
    """Whether any model of the deployment was renamed, asked once a minute.

    Usage reports and budget checks call this on every request, and almost no
    deployment ever renames a model.
    """
    global _rename_check
    now = time.monotonic()
    if _rename_check is not None and now < _rename_check[0]:
        return _rename_check[1]
    model = models.AIModel
    found = (
        db.execute(
            select(model.id)
            .where(model.meta_data["gateway"].has_key("previous_aliases"))
            .limit(1)
        ).first()
        is not None
    )
    _rename_check = (now + RENAME_CHECK_SECONDS, found)
    return found


@event.listens_for(models.AIModel, "after_insert")
@event.listens_for(models.AIModel, "after_update")
def _notice_rename(_mapper: Any, _connection: Any, target: models.AIModel) -> None:
    """Look again after this process wrote a row that carries previous names."""
    global _rename_check
    from preloop.services.model_runtime_resolver import renamed_from

    if renamed_from(target):
        _rename_check = None


def alias_renames(db: Session, account_ids: AccountIds) -> list[AliasRename]:
    """Return the renamed models one or more accounts can see.

    Args:
        db: Database session.
        account_ids: The account, or accounts, whose stored names are read.
            ``None`` reads the deployment-owned models only.

    Returns:
        Own and shared models before deployment-owned ones, as the gateway
        ranks them; empty when no visible model was ever renamed.
    """
    from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, extra_visible_ids
    from preloop.services.model_runtime_resolver import (
        configured_or_default_alias,
        effective_gateway_alias,
        renamed_from,
    )

    if not _any_renamed(db):
        return []
    if account_ids is None:
        accounts = []
    elif isinstance(account_ids, (str, uuid.UUID)):
        accounts = [account_ids]
    else:
        accounts = [*account_ids]
    model = models.AIModel
    columns = (
        model.id,
        model.account_id,
        model.provider_name,
        model.model_identifier,
        model.meta_data,
    )
    shared = {
        shared_id
        for account_id in accounts
        for shared_id in extra_visible_ids(db, account_id, VISIBLE_AI_MODEL)
    }
    visible = or_(
        model.account_id.in_(accounts), model.account_id.is_(None), model.id.in_(shared)
    )
    rows = db.execute(
        select(*columns)
        .where(visible)
        .order_by(model.account_id.is_(None), model.created_at, model.id)
    ).all()
    in_use = {
        row.id: effective_gateway_alias(row)
        for row in rows
        if (row.meta_data or {}).get("retired") is not True
    }
    result = []
    for row in rows:
        previous = renamed_from(row)
        if not previous:
            continue
        taken = {alias for model_id, alias in in_use.items() if model_id != row.id}
        result.append(
            AliasRename(
                model_id=row.id,
                current=configured_or_default_alias(row),
                previous=tuple(previous),
                open_names=tuple(name for name in previous if name not in taken),
                sibling_ids=tuple(
                    other.id for other in rows if other.account_id == row.account_id
                ),
            )
        )
    return result


def current_alias(
    renames: Iterable[AliasRename], alias: Optional[str], model_id: Any = None
) -> Optional[str]:
    """Return the name to show for a stored one."""
    for rename in renames:
        if rename.covers(alias, model_id):
            return rename.current
    return alias


def alias_names(renames: Iterable[AliasRename], alias: str) -> tuple[str, ...]:
    """Return every stored name that means the same model as ``alias``.

    For rows without a model id, such as budgets and spend counters. ``alias``
    itself always comes first.
    """
    renames = list(renames)
    current = current_alias(renames, alias)
    names = [alias]
    for rename in renames:
        if rename.current == current:
            names += [current, *rename.open_names]
    return tuple(dict.fromkeys(name for name in names if name))


def equivalent_aliases(db: Session, account_id: AccountId, alias: str) -> list[str]:
    """Read the renames of one account and return :func:`alias_names`."""
    return list(alias_names(alias_renames(db, account_id), alias))


def _text(value: str) -> Any:
    # Rendered inline: PostgreSQL groups by an expression only when the select
    # list repeats it exactly, which separately bound parameters do not.
    return bindparam(None, value, type_=String, literal_execute=True)


def _uuid(value: uuid.UUID) -> Any:
    return bindparam(
        None, value, type_=models.ApiUsage.ai_model_id.type, literal_execute=True
    )


def _usage_condition(rename: AliasRename, usage: Any) -> Any:
    own = and_(
        usage.ai_model_id == _uuid(rename.model_id),
        usage.model_alias.in_([_text(name) for name in rename.previous]),
    )
    if not rename.open_names:
        return own
    return or_(
        own,
        and_(
            usage.model_alias.in_([_text(name) for name in rename.open_names]),
            or_(
                usage.ai_model_id.is_(None),
                usage.ai_model_id.in_([_uuid(i) for i in rename.sibling_ids]),
            ),
        ),
    )


def _translated(renames: Iterable[AliasRename], usage: Any) -> Any:
    whens = [
        (_usage_condition(rename, usage), _text(rename.current)) for rename in renames
    ]
    return case(*whens, else_=usage.model_alias) if whens else usage.model_alias


def usage_alias(
    db: Session,
    account_ids: AccountIds,
    usage: Any = models.ApiUsage,
) -> Any:
    """Return the SQL expression for the current name of a usage row's model.

    The plain column without a renamed model, so grouping keeps its index.
    Label it when a caller reads ``row.model_alias``.
    """
    return _translated(alias_renames(db, account_ids), usage)


def usage_alias_sql(db: Session, account_id: AccountId) -> str:
    """Return :func:`usage_alias` as SQL text for a ``text()`` query on usage."""
    compiled = usage_alias(db, account_id).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    )
    # ``text()`` doubles percent signs itself and reads ``:name`` as a parameter.
    return str(compiled).replace("%%", "%").replace(":", "\\:")


def usage_alias_is(
    db: Session,
    account_ids: AccountIds,
    alias: str,
    usage: Any = models.ApiUsage,
) -> Any:
    """Return the SQL filter for the usage of one model, by any of its names.

    Selects exactly the rows :func:`usage_alias` shows under that model's name.
    A row of a renamed model stays with it when another model uses its old name.
    """
    renames = alias_renames(db, account_ids)
    if not renames:
        return usage.model_alias == alias
    current = current_alias(renames, alias)
    stored = {current, alias}
    for rename in renames:
        if rename.current == current:
            stored.update(rename.previous)
    return and_(
        usage.model_alias.in_(sorted(name for name in stored if name)),
        _translated(renames, usage) == current,
    )


def named_alias(renames: Iterable[AliasRename], column: Any) -> Any:
    """Return the current name for a column stored without a model id."""
    names: dict[str, str] = {}
    for rename in renames:
        for name in rename.open_names:
            names.setdefault(name, rename.current)
    if not names:
        return column
    return case(
        *((column == _text(old), _text(new)) for old, new in names.items()),
        else_=column,
    )
