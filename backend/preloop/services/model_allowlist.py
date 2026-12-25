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
   - any gateway alias candidate exactly (including the bare identifier tail),
   - the AIModel id case-insensitively, or
   - the AIModel display name case-insensitively.
   Managed-agent versioned Claude aliases also permit strictly newer releases
   of the same family on Anthropic. IDs, display names and other scopes stay
   exact. Compare the resolved identifier, never an arbitrary alias substring.
3. CLI copy: ``cli/internal/cmd/agents_allowed_models.go``
   (``governanceAllowedModels``, ``allowedModelsCoverSelection``).
4. Console copy: ``frontend/src/utils/model-allowlist.ts``
   (``allowlistEntryMatchesModel``, ``findModelForAllowedEntry``), used by the
   agent and API key pages. The console only rewrites a bare tail to a
   gateway alias when exactly one inventory row matches that tail, so two
   imports of the same upstream model are not silently narrowed.

The gateway preflight and the console endpoints share these helpers so the
policy that is written is the policy that is enforced.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

from preloop.models import models
from preloop.services.model_runtime_resolver import (
    effective_gateway_alias,
    gateway_model_alias_candidates,
)

# How many allowlist entries a denial message spells out before eliding.
MAX_LISTED_ALLOWED_MODELS = 5

# OpenAI-shaped ``error.code`` for an allowlist denial. Distinct from
# ``budget_limit_exceeded`` because the fix is a policy edit, not spend.
MODEL_NOT_ALLOWED_ERROR_CODE = "model_not_allowed"

# A Claude family model id inside any alias spelling: ``anthropic/claude-fable-5-2``,
# ``claude-opus-5-5-20260915``, ``claude-sonnet-5-5[1m]``. Group 1 is the family,
# group 2 the dash-separated version (with an optional snapshot date).
_CLAUDE_FAMILY_ID_RE = re.compile(
    r"(?:anthropic/)?claude-(opus|sonnet|haiku|fable)"
    r"((?:-[0-9]{1,6})+)(?:-[0-9]{8})?(?:\[1m\])?"
)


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


def allowlist_entry_matches_model(
    entry: str, ai_model: models.AIModel, *, follow_claude: bool = False
) -> bool:
    """True when one stored allowlist entry names ``ai_model``.

    Aliases compare exactly (they are gateway wire strings); ids and display
    names compare case-insensitively because operators type them by hand.

    Args:
        entry: One stored ``allowed_models`` value.
        ai_model: The account model to test against.
        follow_claude: Apply managed-agent release tracking.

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
    if text in gateway_model_alias_candidates(ai_model):
        return True
    return (
        follow_claude
        and (ai_model.provider_name or "").strip().lower() == "anthropic"
        and older_claude_family_sibling(
            (ai_model.model_identifier or "").strip(), [text]
        )
        is not None
    )


def resolve_allowed_model_ids(
    entries: Optional[Iterable[object]],
    account_models: Iterable[models.AIModel],
    *,
    follow_claude: bool = False,
) -> set[str]:
    """Map allowlist entries onto the account inventory.

    Args:
        entries: The raw ``allowed_models`` value from a governance config.
        account_models: The models visible to the account (owned plus system).
        follow_claude: Apply managed-agent release tracking.

    Returns:
        The id strings of every inventory model named by at least one entry.
        Entries that name nothing (typos, models since deleted) resolve to no
        id and are simply absent from the result.
    """
    normalized = normalize_allowed_models(entries)
    if not normalized:
        return set()
    resolved: set[str] = set()
    for model in account_models:
        if any(
            allowlist_entry_matches_model(entry, model, follow_claude=follow_claude)
            for entry in normalized
        ):
            resolved.add(str(model.id))
    return resolved


def allowlist_permits_model(
    entries: Optional[Iterable[object]],
    ai_model: models.AIModel,
    *,
    follow_claude: bool = False,
    requested_spellings: Optional[Iterable[str]] = None,
) -> bool:
    """Decide whether one subject allowlist permits a request for ``ai_model``.

    An empty allowlist permits everything. Otherwise the request passes when
    any entry names the resolved model (alias, id, or display name), or when
    any spelling the caller supplied (typically the raw wire ``model`` string)
    is listed verbatim, which keeps historical allowlists working.

    Because the gateway always resolves a request to a model from the account
    inventory, testing the resolved model directly is equivalent to resolving
    the entries through ``resolve_allowed_model_ids`` and checking membership,
    without an extra inventory query per governed request.

    Args:
        entries: The raw ``allowed_models`` value from a governance config.
        ai_model: The model the gateway resolved the request to.
        follow_claude: Apply managed-agent release tracking.
        requested_spellings: Extra spellings that should count as naming the
            model, such as the raw request string.

    Returns:
        True when the request may proceed under this allowlist.
    """
    normalized = normalize_allowed_models(entries)
    if not normalized:
        return True
    entry_set = set(normalized)
    if any(str(s).strip() in entry_set for s in requested_spellings or [] if s):
        return True
    return any(
        allowlist_entry_matches_model(entry, ai_model, follow_claude=follow_claude)
        for entry in normalized
    )


def agent_list_permits(entries: Optional[Iterable[object]], ai_model: Any) -> bool:
    """Decide as the gateway does when an agent is asked for ``ai_model``.

    Args:
        entries: ``allowed_models`` of a managed agent's governance config.
        ai_model: The model in question.

    Returns:
        True when the agent's own list does not refuse the model.
    """
    return allowlist_permits_model(
        entries,
        ai_model,
        follow_claude=True,
        requested_spellings=gateway_model_alias_candidates(ai_model),
    )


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


def _claude_family_version(value: str) -> Optional[tuple[str, tuple[int, ...]]]:
    """Return ``(family, version)`` for a Claude family model spelling.

    A trailing ``YYYYMMDD`` snapshot date is dropped: it marks a build of the
    same version, not a newer one.

    Args:
        value: Any alias, identifier or allowlist entry.

    Returns:
        The lower-case family and its numeric version, or ``None`` when the
        value names no Claude family model.
    """
    match = _CLAUDE_FAMILY_ID_RE.fullmatch(value or "")
    if match is None:
        return None
    parts = [int(part) for part in match.group(2).split("-") if part]
    while parts and parts[-1] == 0:
        parts.pop()
    return match.group(1).lower(), tuple(parts)


def older_claude_family_sibling(
    requested_model: str, allowed_models: Optional[Iterable[object]]
) -> Optional[str]:
    """Find an allowlist entry that is an older release of the requested family.

    Args:
        requested_model: The requested model spelling.
        allowed_models: The allowlist that denied the request.

    Returns:
        The newest older-sibling entry, or ``None`` when the request is not a
        Claude family model or the allowlist names no older release of it.
    """
    requested = _claude_family_version(requested_model)
    if requested is None:
        return None
    family, version = requested
    best: Optional[tuple[tuple[int, ...], str]] = None
    for entry in normalize_allowed_models(allowed_models):
        parsed = _claude_family_version(entry)
        if parsed is None or parsed[0] != family or parsed[1] >= version:
            continue
        if best is None or parsed[1] > best[0]:
            best = (parsed[1], entry)
    return best[1] if best is not None else None


def format_model_not_allowed_detail(
    requested_model: str, allowed_models: Optional[Iterable[object]]
) -> str:
    """Render the client-facing detail for a ``subject_model_not_allowed`` denial.

    Args:
        requested_model: The spelling to quote (see ``requested_model_label``).
        allowed_models: The allowlist that denied the request.

    Returns:
        One sentence naming the model and the allowlist (at most
        ``MAX_LISTED_ALLOWED_MODELS`` entries, then ``...``) followed by the
        remediation.
    """
    normalized = normalize_allowed_models(allowed_models)
    listed = ", ".join(normalized[:MAX_LISTED_ALLOWED_MODELS])
    if len(normalized) > MAX_LISTED_ALLOWED_MODELS:
        listed += ", ..."
    return (
        f"Model '{requested_model}' is not in this agent's allowed models "
        f"({listed}). Pick an allowed model or edit the applicable governance "
        "policy in the Preloop console."
    )


def is_model_not_allowed_detail(detail: Optional[str]) -> bool:
    """True when a gateway error detail was produced by ``format_model_not_allowed_detail``."""
    return bool(detail) and "is not in this agent's allowed models" in str(detail)
