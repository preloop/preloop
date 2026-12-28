"""Consequence checks shared by the management broker and held-call release."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from fastmcp.exceptions import ToolError

from preloop.services.operation_classifier import OperationClass as Kind
from preloop.utils.redaction import SENSITIVE_FIELD_NAMES

_SECRET = re.compile(
    r"password|secret|token|credential|private_?key|api_?key|authorization|"
    r"recovery_code|cookie|passphrase|signature|signed_url|webhook_url",
    re.I,
)
_HUMAN = frozenset(
    "owner owner_id owner_user_id ownership transfer_ownership approval_decision "
    "approve decline decide approval_token sso single_sign_on mfa totp webauthn "
    "passkey recovery_codes delete_account account_deletion kill_switch_deactivate "
    "resume_after_stop preloop_agent agent_rule agent_cap publication_consent "
    "code_apply".split()
)
_PROTECTED = frozenset(
    "access grant grants members membership role roles permissions scope scopes "
    "shared share visibility recipients recipient destination tool tools tool_set "
    "tool_sets assigned_tools allowed_mcp_tools allowed_mcp_servers policy policies "
    "rule rules workflow workflows budget budgets limit limits cap plan account "
    "credential credentials pricing price default_model retention".split()
)


EMAIL_KIND = "an email address"
ADDRESS_KIND = "a web address"
PEOPLE_KIND = "a person, team or role"
MONEY_KIND = "an amount or limit"
CREDENTIAL_KIND = "a credential"
# The only kinds of value a form offer may name. The console holds the same
# list (``WITHHELD_KINDS`` in ``agent-suggestion.ts``) and draws no offer
# that names anything else.
WITHHELD_KINDS = (EMAIL_KIND, ADDRESS_KIND, PEOPLE_KIND, MONEY_KIND, CREDENTIAL_KIND)
# Fields that choose where a call goes or what it is delivered to.
_ADDRESS_FIELDS = frozenset({"host", "url", "uri", "callback", "redirect"})
# Fields that say who is calling or how the call was decided. Never input.
_CONTROL_FIELDS = frozenset(
    {
        "origin",
        "caller",
        "principal",
        "acting_user",
        "account_id",
        "method",
        "proof",
        "consent",
        "apply",
        "policy_outcome",
        "justification",
    }
)


class FormRequiredError(ToolError):
    """The person must make this change themselves, in a console form.

    Raised instead of a plain refusal when the server can name the reason: a
    value the person did not type, an operation reserved for a person, or an
    object the server cannot read first. Nothing was changed.
    """

    def __init__(
        self,
        message: str = "Use the secure console form for this operation.",
        withheld: tuple[str, ...] = (),
    ) -> None:
        """Keep the kinds of value the person has to supply.

        Args:
            message: One sentence for the caller. Never echoes a value.
            withheld: Server-worded kinds of value left for the person.
        """
        super().__init__(message)
        self.withheld = tuple(kind for kind in withheld if kind in WITHHELD_KINDS)


def secret_field(key: str) -> bool:
    """Identify sensitive fields in request schemas, diffs and returned JSON."""
    return key.lower() in SENSITIVE_FIELD_NAMES or bool(_SECRET.search(key))


def _fields(value: Any) -> Iterator[str]:
    """Visit nested keys, including every member of compound operations."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield re.sub(r"(?<=[a-z])(?=[A-Z])", "_", key).lower().replace("-", "_")
            yield from _fields(child)
    elif isinstance(value, list):
        for item in value:
            yield from _fields(item)


def validate_input(value: Any) -> None:
    """Keep control data, destination selection and secrets outside tool inputs.

    Raises:
        FormRequiredError: A field carries a secret, an address or control
            data. It names the kinds of value the person supplies in the
            console, from the list the console knows, and none for control
            data.
    """
    kinds: list[str] = []
    refused = False
    for key in _fields(value):
        if secret_field(key) or key == "headers":
            kind: str | None = CREDENTIAL_KIND
        elif key.endswith(("_url", "_uri")) or key in _ADDRESS_FIELDS:
            kind = ADDRESS_KIND
        elif key.startswith("_") or key in _CONTROL_FIELDS:
            kind = None
        else:
            continue
        refused = True
        if kind and kind not in kinds:
            kinds.append(kind)
    if refused:
        raise FormRequiredError(withheld=tuple(kinds))


def redact(value: Any) -> Any:
    """Mask sensitive keys at every depth without changing the source document."""
    if isinstance(value, dict):
        return {
            key: "Hidden" if secret_field(key) else redact(child)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [redact(child) for child in value]
    return value


@dataclass(frozen=True)
class Effect:
    """Server-resolved targets, including the result of aliases and delegation.

    A governance comparison covers inherited grants, policy restores, workflow
    routing, pricing and redirects through other identities. Missing evidence
    must never be treated as an unchanged effective policy.
    """

    targets: frozenset[str]
    governance_before: str
    governance_after: str
    kind: Kind = Kind.WRITE
    children: tuple["Effect", ...] = ()

    def evidence(self) -> dict[str, Any]:
        """Bind decision evidence and all delegated targets into the hold."""
        return {
            "targets": sorted(self.targets),
            "before": self.governance_before,
            "after": self.governance_after,
            "kind": self.kind.value,
            "children": [child.evidence() for child in self.children],
        }


def effective_class(
    kind: Kind, fields: Any, effects: tuple[Effect, ...], reserved: frozenset[str]
) -> Kind:
    """Raise the minimum class for embedded grants and protected targets."""
    if kind == Kind.PERSON_ONLY:
        return kind
    if not effects or not reserved:
        raise ToolError("Cannot verify the affected resources.")
    pending = list(effects)
    while pending:
        effect = pending.pop()
        if (
            effect.kind == Kind.PERSON_ONLY
            or effect.targets.intersection(reserved)
            or effect.governance_before != effect.governance_after
        ):
            return Kind.PERSON_ONLY
        if not effect.targets or not effect.governance_before:
            raise ToolError("Cannot verify the effective policy.")
        if effect.kind == Kind.PROTECTED:
            kind = Kind.PROTECTED
        pending.extend(effect.children)
    for name in _fields(fields):
        if name in _HUMAN:
            return Kind.PERSON_ONLY
        if (
            secret_field(name)
            or name in _PROTECTED
            or set(name.split("_")).intersection(_PROTECTED)
        ):
            kind = Kind.PROTECTED
    return kind


def _flatten(value: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Flatten objects, treating arrays as replacements and masking whole secrets."""
    result: dict[str, Any] = {}
    for key, item in value.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(item, dict) and item and not secret_field(key):
            result.update(_flatten(item, name))
        else:
            result[name] = item
    return result


@dataclass(frozen=True)
class Change:
    """One authorized object and its fully projected state, after defaults."""

    target_id: str
    name: str
    version: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None

    def preview(self) -> dict[str, Any] | None:
        """Show explicit additions, removals and masked rotations. Skip no-ops."""
        if not self.target_id or not self.name or not self.version:
            raise ToolError("Cannot verify the affected object.")
        old, new = _flatten(self.before or {}), _flatten(self.after or {})
        changes = []
        for field in sorted(old.keys() | new.keys()):
            if field in old and field in new and old[field] == new[field]:
                continue
            before = redact(old.get(field, "Absent"))
            after = redact(new.get(field, "Absent"))
            if secret_field(field):
                before = "Hidden" if field in old else "Absent"
                after = (
                    ("Replaced" if field in old else "Set")
                    if field in new
                    else "Removed"
                )
            changes.append({"field": field, "before": before, "after": after})
        if not changes:
            return None
        return {
            "id": self.target_id,
            "target": self.name,
            "version": self.version,
            "changes": changes,
        }
