"""Resolve curated operations and consequences without executing a write."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from jsonschema import Draft202012Validator, FormatChecker
from pydantic import BaseModel, ConfigDict, Field

from preloop.services.action_catalogue import (
    Action,
    ActionAccess,
    ActionBinding,
    ActionCatalogue,
    Schema,
    catalogue_for,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from preloop.services.policy_simulation import PolicyEvaluationRequest


def validate_dialog(catalogue: ActionCatalogue, name: str, inputs: Schema) -> Action:
    """Check a dialog against the caller's projection, including alias constraints.

    Raises:
        PermissionError: The action or alias is unavailable.
        ValueError: A field is invalid. Do not echo submitted values in errors.
    """
    action = catalogue.find(name)
    if action is None:
        raise PermissionError("Action unavailable")
    schema = {**action.inputs, "$defs": catalogue.definitions}
    if not Draft202012Validator(schema, format_checker=FormatChecker()).is_valid(
        inputs
    ):
        raise ValueError("Invalid action inputs")
    if name in {"rule.fromcall", "rule.derive"} and not inputs.get("source_call"):
        raise ValueError("Select a source call")
    return action


def dialog_binding(
    catalogue: ActionCatalogue,
    name: str,
    inputs: Schema,
    *,
    existing_override: bool = False,
) -> ActionBinding | None:
    """Resolve the primary call for a validated dialog, without dispatching it.

    Personal sign-in opens the provider form and has no credential-issuance
    binding. Separate grants still require their own checks and receipts.
    """
    action = validate_dialog(catalogue, name, inputs)
    if action.id == "agent.connect":
        if inputs["auth"] == "signin":
            return None
        if inputs["auth"] == "ci":
            return next(b for b in action.related if "ci.can_manage" in b.requires)
    if action.id == "price.edit" and existing_override:
        if not action.related:
            raise PermissionError("Price update unavailable")
        return action.related[0]
    return action


def action_for_operation(
    catalogue: ActionCatalogue, operation_id: str, effect: Schema
) -> Action | None:
    """Select by installed operation and validated wire effect, never by a hint.

    Args:
        catalogue: The caller's live projection.
        operation_id: Operation resolved by the server.
        effect: Normalized fields of one change, excluding route parameters.

    Returns:
        The exact curated consequence. A missing match needs a generic diff
        and still requires the operation's full authorization and policy checks.
    """
    matches = {a.id: a for a in catalogue.actions if a.operation_id == operation_id}
    if not matches:
        price = catalogue.find("price.edit")
        if price and any(b.operation_id == operation_id for b in price.related):
            return price
        return None
    if "governor.open" in matches or "governor.edit" in matches:
        # Editing stays local. A read can only open the saved settings.
        return matches.get("governor.open")
    if "proposal.accept" in matches or "proposal.reject" in matches:
        if (
            set(effect) != {"decision", "note"}
            or effect["decision"] not in ("accept", "reject")
            or not isinstance(effect["note"], str)
            or not effect["note"].strip()
        ):
            return None
        return matches.get(f"proposal.{effect['decision']}")
    if "flow.create" in matches:
        from preloop.services.platform_review import MODE_OFF, platform_review_mode

        if platform_review_mode(effect.get("git_clone_config")) != MODE_OFF:
            return catalogue.find("review.setup")
        return matches["flow.create"]
    if "credential.issue" in matches:
        # A key issuance alone never proves a personal sign-in or a connection.
        return matches["credential.issue"]
    if "access.give" in matches:
        if set(effect) != {"tool_set_id"}:
            return None
        return matches.get(
            "access.revoke" if effect["tool_set_id"] is None else "access.give"
        )
    if "agent.rename" in matches and set(effect) == {"display_name"}:
        return matches["agent.rename"]
    if "rule.edit" in matches and set(effect) != {"is_enabled"}:
        return matches["rule.edit"]
    selectors = {
        "agent.pause": ("lifecycle_action", "suspend"),
        "agent.resume": ("lifecycle_action", "resume"),
        "rule.disable": ("is_enabled", False),
        "rule.enable": ("is_enabled", True),
        "flow.pause": ("is_enabled", False),
        "flow.resume": ("is_enabled", True),
        "runner.pause": ("paused", True),
        "runner.resume": ("paused", False),
        "model.default": ("is_default", True),
        "run.stop": ("command", "stop"),
    }
    if (
        "flow.update" in matches
        and effect
        and not ({"is_enabled", "is_retired"} & effect.keys())
    ):
        from preloop.models.schemas.flow import FlowUpdate

        if effect.keys() <= FlowUpdate.model_fields.keys():
            return matches["flow.update"]
    if matches.keys() & selectors.keys():
        for name, (field, value) in selectors.items():
            if (
                name in matches
                and set(effect) == {field}
                and type(effect[field]) is type(value)
                and effect[field] == value
            ):
                return matches[name]
        return None
    return next(iter(matches.values())) if len(matches) == 1 else None


class AccessSample(BaseModel):
    """Display-safe output of a page's rule evaluation for one sample call."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    call: str = Field(min_length=1)
    sign_in: str = Field(min_length=1)
    rule: str = Field(min_length=1)
    decider: str = Field(min_length=1)
    decision: Literal[
        "allow", "deny", "require_approval", "notify", "redact", "unknown"
    ]


async def evaluate_access_sample(
    request: PolicyEvaluationRequest,
    *,
    db: Session,
    account_id: UUID,
    user_id: UUID,
    sign_in: str,
    decider: str,
) -> AccessSample:
    """Evaluate an authorized tool sample without recording or dispatching it.

    Args:
        request: The page's scoped sample with its proposed or stored rules.
        db: Current membership's database session.
        account_id: Account in which the call would run.
        user_id: Effective person making the call.
        sign_in: Display name of the credential source.
        decider: Authorized label for the deciding workflow or person.

    Returns:
        Only the decision and display facts. Arguments and credentials stay local.
    """
    from preloop.services.policy_simulation import simulate_policy

    if request.model_text is not None:
        raise ValueError("Expected a tool call sample")
    result = await simulate_policy(
        request, db=db, account_id=account_id, user_id=user_id
    )
    return AccessSample.model_validate(
        {
            "call": request.name,
            "sign_in": sign_in,
            "rule": result.matched_rule or result.fallback_source or "Default",
            "decider": decider,
            "decision": result.decision,
        }
    )


class Consequence(BaseModel):
    """Text and evaluated calls shared by every action surface."""

    sentence: str
    samples: tuple[AccessSample, ...] = Field(max_length=5)


def preview_action(
    action: Action,
    resolved: Mapping[str, str | int | float],
    samples: tuple[AccessSample, ...] = (),
) -> Consequence:
    """Render authorized projections only, with no model or domain calls.

    Args:
        action: Visible action selected by the server.
        resolved: Normalized display values from the authorized target.
        samples: Redacted policy results supplied by the granting dialog.

    Raises:
        ValueError: An unresolved fact or missing evaluation prevents review.
    """

    def replace(match: re.Match[str]) -> str:
        field = match[1]
        value = resolved.get(field)
        if value is None or not str(value).strip():
            raise ValueError(f"Unresolved preview field {field}")
        return str(value)

    if action.preview.what_this_allows and not samples:
        raise ValueError("Missing access evaluation")
    sentence = re.sub(r"{(\w+)}", replace, action.preview.sentence)
    return Consequence(sentence=sentence, samples=samples)


@dataclass(frozen=True)
class InverseReceipt:
    """Server-recorded change and the specific inverse it made eligible."""

    account_id: str
    user_id: str
    action_id: str
    inverse: str
    target_id: str
    version: str
    changed_at: datetime


def resolve_inverse(
    receipt: InverseReceipt,
    *,
    now: datetime,
    current_version: str,
    access: ActionAccess,
    openapi: Schema,
    reauthorize: Callable[[ActionBinding, str], bool],
    invitation_pending: bool = False,
) -> ActionBinding | None:
    """Check a stored inverse before preview and again immediately before use.

    Args:
        receipt: Trusted change record, including the eligible inverse.
        now: Current server time.
        current_version: Fresh target revision.
        access: Current membership and permissions.
        openapi: Current API schema.
        reauthorize: Live target visibility, rule and proof checks.
        invitation_pending: Whether the invitation can still be accepted.

    Returns:
        The authorized inverse, or None when only details should be offered.
    """
    if (
        receipt.account_id != access.account_id
        or receipt.user_id != access.user_id
        or receipt.version != current_version
        or receipt.changed_at > now
    ):
        return None
    catalogue = catalogue_for(openapi, access)
    action = catalogue.find(receipt.action_id)
    if action is None:
        return None
    for inverse in action.undo:
        if inverse.target != receipt.inverse:
            continue
        if inverse.until_accepted:
            if not invitation_pending:
                return None
        elif not inverse.seconds or now >= receipt.changed_at + timedelta(
            seconds=inverse.seconds
        ):
            return None
        binding = catalogue.find(inverse.target) or next(
            (b for b in action.related if b.apply == inverse.target), None
        )
        if binding and reauthorize(binding, receipt.target_id):
            return binding
    return None
