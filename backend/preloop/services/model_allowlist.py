"""Resolve subject ``allowed_models`` entries against account AI models.

Operators write allowlists in the console, which historically persisted
whatever the model picker showed (an AI model display name such as
``Alpha Chat``), while the gateway compared those entries only against alias
spellings (``acme/alpha-chat``, ``alpha-chat``). This module accepts every key an
operator may reasonably have stored for one model:

* a gateway alias or any spelling the gateway resolver accepts for the model
  (``gateway_model_alias_candidates``),
* the ``AIModel`` id (uuid string), or
* the ``AIModel`` display name (case-insensitive, trimmed).

Matching contract (source of truth; CLI and console copies must stay aligned):

1. Non-string entries are dropped, not stringified. After dropping, an empty
   list is unrestricted (same as a missing allowlist). Do not coerce
   ``null``/numbers to ``"None"``/``"3"``: that would turn ``[null]`` into a
   deny-all.
2. A remaining string matches a model when, after trim, it equals:
   - any gateway alias candidate exactly (including the bare identifier tail
     and the names the model had before a rename),
   - the AIModel id case-insensitively, or
   - the AIModel display name case-insensitively.
3. A scope that follows new releases (managed agents by default) also permits
   the listed release's newer siblings: same provider group, same family, not
   a preview. ``model_release`` holds the grammar. The resolved row's provider
   and identifier are compared, never an alias. IDs, display names and custom
   aliases stay exact.
4. ``denied_models`` accepts the same spellings and always wins. A blocked
   release also stops the family from following past it until a newer release
   is listed.
5. CLI copy: ``cli/internal/cmd/agents_allowed_models.go``
   (``governanceAllowedModels``, ``allowedModelsCoverSelection``).
6. Console copy: ``frontend/src/utils/model-allowlist.ts``
   (``allowlistEntryMatchesModel``, ``findModelForAllowedEntry``), used by the
   agent and API key pages. The console only rewrites a bare tail to a
   gateway alias when exactly one inventory row matches that tail, so two
   imports of the same upstream model are not silently narrowed.

The gateway preflight and the console endpoints share these helpers so the
policy that is written is the policy that is enforced.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence
from uuid import UUID

from preloop.models import models
from preloop.services.model_release import (
    ModelRelease,
    parse_release,
    parse_release_entry,
)
from preloop.services.model_runtime_resolver import (
    effective_gateway_alias,
    gateway_model_alias_candidates,
)
from preloop.services.subject_governance import (
    SUBJECT_TYPE_API_KEYS,
    SUBJECT_TYPE_FLOWS,
    SUBJECT_TYPE_GATEWAY_SUBJECTS,
    SUBJECT_TYPE_MANAGED_AGENTS,
    SUBJECT_TYPE_MCP_CLIENTS,
    SUBJECT_TYPE_MEMBERS,
)

# How many allowlist entries a denial message spells out before eliding.
MAX_LISTED_ALLOWED_MODELS = 5

# OpenAI-shaped ``error.code`` for an allowlist denial. Distinct from
# ``budget_limit_exceeded`` because the fix is a policy edit, not spend.
MODEL_NOT_ALLOWED_ERROR_CODE = "model_not_allowed"

# The policy of the account that shared the agent a request runs as.
SCOPE_SHARING_OWNER = "sharing_owner"

REASON_NO_LIST = "no_list"
REASON_LISTED = "listed"
REASON_PINNED = "pinned"
REASON_NEWER_RELEASE = "newer_release"
REASON_BLOCKED = "blocked"
REASON_HELD_BY_BLOCK = "held_by_block"
REASON_FOLLOW_OFF = "follow_off"
REASON_PRERELEASE = "prerelease"
REASON_NOT_LISTED = "not_listed"


@dataclass(frozen=True)
class ModelScopePolicy:
    """The model rules one governance scope applies to a request.

    Attributes:
        scope_type: Subject type of the scope, or ``SCOPE_SHARING_OWNER``.
        allowed: Normalized ``allowed_models``; empty means unrestricted.
        denied: Normalized ``denied_models``.
        follow: Whether listed releases also permit newer ones.
    """

    scope_type: str
    allowed: tuple[str, ...] = ()
    denied: tuple[str, ...] = ()
    follow: bool = False


@dataclass(frozen=True)
class ModelDecision:
    """Outcome of the model rules for one request.

    Attributes:
        allowed: Whether the request may proceed.
        reason: One of the ``REASON_*`` values.
        via_entry: The listed entry that admitted the model.
        policy: The scope that decided, when one did.
    """

    allowed: bool
    reason: str
    via_entry: Optional[str] = None
    policy: Optional[ModelScopePolicy] = None


@dataclass(frozen=True)
class ModelDenial:
    """A refusal as clients, usage rows and audit records see it."""

    message: str
    reason: str
    scope_type: str
    allowed_models: tuple[str, ...] = ()


def normalize_allowed_models(entries: Optional[Iterable[object]]) -> list[str]:
    """Return the trimmed, non-empty allowlist entries in their stored order.

    Non-string values are skipped (not ``str()``-coerced) so a JSON ``null``
    cannot become the literal ``"None"`` and fail-close the policy.

    Args:
        entries: The raw ``allowed_models`` value from a governance config.

    Returns:
        Entries with surrounding whitespace removed and blanks dropped;
        duplicates are collapsed to their first occurrence. An empty result
        means unrestricted.
    """
    normalized: list[str] = []
    seen: set[str] = set()
    for item in entries or []:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text and text not in seen:
            normalized.append(text)
            seen.add(text)
    return normalized


def allowlist_entry_matches_model(entry: str, ai_model: models.AIModel) -> bool:
    """True when one stored allowlist entry names ``ai_model`` exactly.

    Aliases compare exactly (they are gateway wire strings); ids and display
    names compare case-insensitively because operators type them by hand.

    Args:
        entry: One stored ``allowed_models`` or ``denied_models`` value.
        ai_model: The account model to test against.

    Returns:
        Whether the entry addresses this model by alias, id, or display name.
    """
    text = str(entry).strip()
    if not text:
        return False
    folded = text.casefold()
    if folded == str(ai_model.id).casefold():
        return True
    name = (ai_model.name or "").strip()
    if name and folded == name.casefold():
        return True
    return text in gateway_model_alias_candidates(ai_model)


def release_floor(release: ModelRelease, entries: Iterable[str]) -> Optional[str]:
    """Find the newest entry that ``release`` is an equal or newer release of.

    Args:
        release: The requested release.
        entries: Allowlist entries or model aliases.

    Returns:
        The entry, or ``None`` when none names an older or equal release of
        the same family. Previews are never a floor.
    """
    best: Optional[tuple[tuple[int, ...], str]] = None
    for entry in entries:
        parsed = parse_release_entry(entry)
        if (
            parsed is None
            or parsed.prerelease
            or not parsed.same_family(release)
            or parsed.version > release.version
        ):
            continue
        if best is None or parsed.version > best[0]:
            best = (parsed.version, entry)
    return best[1] if best is not None else None


def evaluate_scope(
    policy: ModelScopePolicy,
    ai_model: models.AIModel,
    requested_spellings: Optional[Iterable[str]] = None,
) -> ModelDecision:
    """Decide whether one governance scope permits a resolved model.

    Args:
        policy: The scope's lists and switch.
        ai_model: The model the gateway resolved the request to. A row that
            is not stored yet works too.
        requested_spellings: Extra spellings that count as naming the model,
            such as the raw request string.

    Returns:
        The decision with its reason.
    """
    spellings = {str(s).strip() for s in requested_spellings or [] if s}
    release = parse_release(ai_model.provider_name, ai_model.model_identifier)

    def names(entry: str) -> bool:
        return entry in spellings or allowlist_entry_matches_model(entry, ai_model)

    denied = [parse_release_entry(entry) for entry in policy.denied]
    for entry, parsed in zip(policy.denied, denied, strict=True):
        if names(entry) or (
            release is not None
            and parsed is not None
            and parsed.same_family(release)
            and parsed.version == release.version
            # Blocking a preview says nothing about the final release.
            and (release.prerelease or not parsed.prerelease)
        ):
            return ModelDecision(False, REASON_BLOCKED, policy=policy)
    if not policy.allowed:
        return ModelDecision(True, REASON_NO_LIST)
    for entry in policy.allowed:
        if names(entry):
            pinned = entry.casefold() == str(ai_model.id).casefold()
            reason = REASON_PINNED if pinned else REASON_LISTED
            return ModelDecision(True, reason, entry, policy)

    floor = release_floor(release, policy.allowed) if release is not None else None
    if release is None or floor is None:
        return ModelDecision(False, REASON_NOT_LISTED, policy=policy)
    if release.prerelease:
        return ModelDecision(False, REASON_PRERELEASE, policy=policy)
    if not policy.follow:
        return ModelDecision(False, REASON_FOLLOW_OFF, policy=policy)
    # ``floor`` is the newest usable entry, so a block at or above it holds
    # back every older entry too.
    floor_release = parse_release_entry(floor)
    if any(
        parsed is not None
        and not parsed.prerelease
        and parsed.same_family(release)
        and floor_release is not None
        and floor_release.version <= parsed.version <= release.version
        for parsed in denied
    ):
        return ModelDecision(False, REASON_HELD_BY_BLOCK, policy=policy)
    return ModelDecision(True, REASON_NEWER_RELEASE, floor, policy)


def evaluate_policies(
    policies: Sequence[ModelScopePolicy],
    ai_model: models.AIModel,
    requested_spellings: Optional[Iterable[str]] = None,
) -> ModelDecision:
    """Decide a request that every governance scope must permit.

    Args:
        policies: The scopes of the request.
        ai_model: The resolved model.
        requested_spellings: See ``evaluate_scope``.

    Returns:
        The first refusal. Otherwise the admission, reported as a newer
        release when any scope permitted the model only for that reason.
    """
    spellings = list(requested_spellings or [])
    result = ModelDecision(True, REASON_NO_LIST)
    for policy in policies:
        decision = evaluate_scope(policy, ai_model, spellings)
        if not decision.allowed:
            return decision
        if REASON_NEWER_RELEASE == decision.reason or result.reason == REASON_NO_LIST:
            result = decision
    return result


def allowlist_permits_model(
    entries: Optional[Iterable[object]],
    ai_model: models.AIModel,
    *,
    follow: bool = False,
    requested_spellings: Optional[Iterable[str]] = None,
) -> bool:
    """Decide whether one ``allowed_models`` list permits ``ai_model``.

    Args:
        entries: The raw ``allowed_models`` value from a governance config.
        ai_model: The model the gateway resolved the request to.
        follow: Whether listed releases also permit newer ones.
        requested_spellings: Extra spellings that should count as naming the
            model, such as the raw request string.

    Returns:
        True when the request may proceed under this allowlist.
    """
    policy = ModelScopePolicy(
        scope_type=SUBJECT_TYPE_MANAGED_AGENTS,
        allowed=tuple(normalize_allowed_models(entries)),
        follow=follow,
    )
    return evaluate_scope(policy, ai_model, requested_spellings).allowed


def resolve_allowed_model_ids(
    entries: Optional[Iterable[object]],
    account_models: Iterable[models.AIModel],
    *,
    follow: bool = False,
) -> set[str]:
    """Map allowlist entries onto the account inventory.

    Args:
        entries: The raw ``allowed_models`` value from a governance config.
        account_models: The models visible to the account (owned plus system).
        follow: Whether listed releases also permit newer ones.

    Returns:
        The id strings of every inventory model the entries permit. Entries
        that name nothing (typos, models since deleted) resolve to no id.
    """
    normalized = normalize_allowed_models(entries)
    if not normalized:
        return set()
    return {
        str(model.id)
        for model in account_models
        if allowlist_permits_model(normalized, model, follow=follow)
    }


def requested_model_label(ai_model: models.AIModel, requested: object) -> str:
    """Return the spelling to quote back to a client in a denial message.

    Prefers what the client actually sent; falls back to the model's gateway
    alias, then to its identifier or display name.

    Args:
        ai_model: The resolved model.
        requested: The raw ``model`` value from the request payload.

    Returns:
        A non-empty human-readable model label.
    """
    if isinstance(requested, str) and requested.strip():
        return requested.strip()
    alias = effective_gateway_alias(ai_model)
    if alias:
        return alias
    return (ai_model.model_identifier or ai_model.name or "unknown").strip()


# (who the scope is, whose list it is, how to change it)
_SCOPE_WORDS = {
    SUBJECT_TYPE_MANAGED_AGENTS: (
        "for this agent",
        "this agent's",
        "An admin can allow it under Models & spend in the Preloop console.",
    ),
    SUBJECT_TYPE_API_KEYS: (
        "for this API key",
        "this API key's",
        "It can be changed in the key's settings in the Preloop console.",
    ),
    SUBJECT_TYPE_FLOWS: (
        "for this flow",
        "this flow's",
        "An admin can allow it in the flow's settings in the Preloop console.",
    ),
    SUBJECT_TYPE_GATEWAY_SUBJECTS: (
        "for this developer",
        "this developer's",
        "An admin can allow it in the Preloop console.",
    ),
    SUBJECT_TYPE_MEMBERS: (
        "for this member",
        "this member's",
        "An admin can allow it in the Preloop console.",
    ),
    SUBJECT_TYPE_MCP_CLIENTS: (
        "for this MCP client",
        "this MCP client's",
        "An admin can allow it in the Preloop console.",
    ),
    SCOPE_SHARING_OWNER: (
        "by the sharing owner",
        "the sharing owner's",
        "The owner of the shared agent can allow it.",
    ),
}

_NOT_ALLOWED_DETAIL_RE = re.compile(
    r"Model '.*?' is (?:not in [\w' ]{1,40} allowed models|blocked (?:for|by) )",
    re.DOTALL,
)


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _reason_sentence(
    reason: str,
    who: str,
    release: Optional[ModelRelease],
    policy: Optional[ModelScopePolicy],
) -> str:
    """Say why the newer-release rule did not admit the model, if it could."""
    family = release.family_label if release is not None else ""
    if reason == REASON_FOLLOW_OFF:
        return f"Automatic newer releases are switched off {who}. "
    if reason == REASON_PRERELEASE:
        return "Preview releases are not added automatically. "
    if reason == REASON_HELD_BY_BLOCK:
        return (
            f"An earlier {family} release is blocked {who}, so newer {family} "
            "releases need their own entry. "
        )
    if reason != REASON_NOT_LISTED or policy is None or not policy.follow:
        return ""
    if release is None:
        return "Only an exact entry can allow this model. "
    listed = [parse_release_entry(entry) for entry in policy.allowed]
    if any(r is not None and r.same_family(release) for r in listed):
        return (
            f"It is older than the listed {family} release, and only newer "
            "releases are added automatically. "
        )
    return (
        "Newer releases of an allowed family are added automatically; "
        f"{family} is not an allowed family {who}. "
    )


def format_model_not_allowed_detail(
    requested_model: str,
    allowed_models: Optional[Iterable[object]],
    *,
    reason: str = REASON_NOT_LISTED,
    policy: Optional[ModelScopePolicy] = None,
    release: Optional[ModelRelease] = None,
) -> str:
    """Render the client-facing detail for a ``model_not_allowed`` refusal.

    Args:
        requested_model: The spelling to quote (see ``requested_model_label``).
        allowed_models: The models the caller can use now, best first.
        reason: The ``REASON_*`` value of the refusal.
        policy: The scope that refused; an agent's list when unknown.
        release: The requested release, when the id parses.

    Returns:
        The model and scope, at most ``MAX_LISTED_ALLOWED_MODELS`` usable
        models, the reason and the remedy. Never names a model UUID.
    """
    scope_type = policy.scope_type if policy else SUBJECT_TYPE_MANAGED_AGENTS
    who, whose, remedy = _SCOPE_WORDS[scope_type]
    usable = [m for m in normalize_allowed_models(allowed_models) if not _is_uuid(m)]
    listed = ", ".join(usable[:MAX_LISTED_ALLOWED_MODELS]) or "none"
    if len(usable) > MAX_LISTED_ALLOWED_MODELS:
        listed += f" (+{len(usable) - MAX_LISTED_ALLOWED_MODELS} more)"
    if reason == REASON_BLOCKED:
        by = "" if scope_type == SCOPE_SHARING_OWNER else " by an admin"
        return f"Model '{requested_model}' is blocked {who}{by}. Allowed now: {listed}."
    return (
        f"Model '{requested_model}' is not in {whose} allowed models. "
        f"Allowed now: {listed}. "
        f"{_reason_sentence(reason, who, release, policy)}{remedy}"
    )


def is_model_not_allowed_detail(detail: Optional[str]) -> bool:
    """True when a gateway error detail is a ``model_not_allowed`` refusal.

    Prefer a recorded ``denial_reason``. This reads rows that have none.
    """
    return bool(detail) and _NOT_ALLOWED_DETAIL_RE.match(str(detail)) is not None
