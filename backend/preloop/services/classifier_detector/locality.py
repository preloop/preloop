"""Resolve a classifier's model alias and check that it is local (#2760 §2).

A classifier exists to keep text inside the team's network, so its model
must be one for which :func:`uses_local_inference` is true: a
runner-registered model, a local provider default, an allowed private
literal endpoint, or a row with ``meta_data.local_inference = true``. There
is no override in v1.

The check runs at apply, validate and upload, and again before every call
(:mod:`.transport`), because a model row can be edited after a policy was
applied.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.local_model_pricing import uses_local_inference
from preloop.services.model_runtime_resolver import (
    effective_gateway_alias,
    previous_gateway_aliases,
)

#: Reasons a classifier model is not usable.
MODEL_NOT_FOUND = "not_found"
MODEL_NOT_LOCAL = "not_local"


@dataclass(frozen=True)
class ClassifierModelCheck:
    """Outcome of resolving a classifier's ``model`` alias.

    Attributes:
        alias: The alias from the policy.
        model: The resolved model row, when one matched.
        problem: ``None`` when usable, else ``not_found`` or ``not_local``.
    """

    alias: str
    model: Optional[models.AIModel]
    problem: Optional[str]

    @property
    def ok(self) -> bool:
        """True when the alias resolves to a local model."""
        return self.problem is None

    def message(self, field: str) -> str:
        """Operator-facing error naming ``field``.

        Args:
            field: What the message is about, such as the classifier.

        Returns:
            The message; empty when the check passed.
        """
        if self.problem == MODEL_NOT_FOUND:
            return (
                f"{field}: model alias '{self.alias}' does not match a "
                "gateway-enabled model in this account. Register the local "
                "model first (runner or private endpoint)."
            )
        if self.problem == MODEL_NOT_LOCAL:
            return (
                f"{field}: model alias '{self.alias}' is not a local model. A "
                "classifier must run on a runner-registered model, a local "
                "provider, an allowed private endpoint, or a model marked "
                "meta_data.local_inference=true."
            )
        return ""


def resolve_gateway_alias(
    candidates: Iterable[models.AIModel], alias: str
) -> Optional[models.AIModel]:
    """The model a gateway request for ``alias`` would address.

    An exact alias match wins, then a name the model had before a rename; otherwise a bare alias matches the first
    model whose alias ends in ``/<alias>``, in the stable order of
    ``crud_ai_model.get_all_for_account`` (account rows first). This mirrors
    the gateway's resolution order without its per-credential authorization,
    which does not apply to an account-level policy.

    Args:
        candidates: Account model inventory, in inventory order.
        alias: Requested alias.

    Returns:
        The matching model, or ``None``.
    """
    wanted = alias.strip()
    rows = [
        (model, effective_gateway_alias(model))
        for model in candidates
        if effective_gateway_alias(model)
    ]
    for model, model_alias in rows:
        if model_alias == wanted:
            return model
    for model, _ in rows:
        if wanted in previous_gateway_aliases(model):
            return model
    if "/" not in wanted:
        for model, model_alias in rows:
            if str(model_alias).endswith(f"/{wanted}"):
                return model
    return None


def check_model(model: Optional[Any], alias: str) -> ClassifierModelCheck:
    """Locality verdict for an already resolved ``model``.

    Args:
        model: The resolved row, or ``None``.
        alias: The alias from the policy.

    Returns:
        The check outcome.
    """
    if model is None:
        return ClassifierModelCheck(alias=alias, model=None, problem=MODEL_NOT_FOUND)
    if not uses_local_inference(model):
        return ClassifierModelCheck(alias=alias, model=model, problem=MODEL_NOT_LOCAL)
    return ClassifierModelCheck(alias=alias, model=model, problem=None)


def check_classifier_model(
    db: Session, account_id: Any, alias: str
) -> ClassifierModelCheck:
    """Resolve ``alias`` in the account and check that it is local.

    Args:
        db: Database session.
        account_id: Account that owns the policy.
        alias: The classifier's ``model``.

    Returns:
        The check outcome.
    """
    from preloop.models.crud.ai_model import ai_model as crud_ai_model

    inventory = crud_ai_model.get_all_for_account(db, account_id=account_id)
    return check_model(resolve_gateway_alias(inventory, alias), alias)
