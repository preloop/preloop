"""Account-scoped transfer checks for one MCP Code Mode execution."""

from __future__ import annotations

import hmac
import json
import os
from copy import copy
from typing import TYPE_CHECKING, Annotated, Any, Literal, NoReturn

from pydantic import BaseModel, Field, field_validator

from preloop.config import settings

if TYPE_CHECKING:
    from collections.abc import Iterable

    from preloop.services.mcp_code_catalog import CodeEntry

_Label = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
_Budget = Annotated[int, Field(gt=0)]
_Action = Literal["allow", "deny", "approve"]


class _Route(BaseModel, strict=True, extra="forbid"):
    source: _Label
    destination: _Label

    @field_validator("source", "destination")
    @classmethod
    def validate_route_label(cls, label: str) -> str:
        """Prevent route permissions from aliasing gateway boundaries."""
        if label in {"input", "model", "logs", "errors", "review"}:
            raise ValueError("Reserved label")
        return label


class _Rules(BaseModel, strict=True, extra="forbid"):
    routes: dict[str, dict[str, _Route]]
    rules: dict[_Label, dict[_Label, _Action]]
    max_calls: _Budget | None = None
    max_bytes: _Budget | None = None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate policy key")
    return values


class CodePolicy:
    """Track all possible sources, including pending calls, on one event loop.

    Each check is synchronous so that another task cannot interleave between
    authorization and adding the source. Never feed script-supplied route
    metadata here. The gateway resolves entries for the authenticated account.
    """

    def __init__(self, account: str) -> None:
        self._account = account
        self._raw = os.getenv("PRELOOP_CODE_POLICY")
        self._rules: _Rules | None = None
        self._sources = frozenset({"input"})
        self._calls = self._bytes = self._approvals = 0
        self.reason: str | None = None
        if self._raw is not None:
            try:
                config = json.loads(self._raw, object_pairs_hook=_unique)
                self._rules = _Rules.model_validate(config[account])
            except (ValueError, KeyError, TypeError, RecursionError):
                self.reason = "policy_invalid"
        identity = (
            self._rules.model_dump()
            if self._rules is not None
            else self.reason or "unset"
        )
        self.policy_id = hmac.digest(
            settings.security.secret_key.encode(),
            json.dumps(
                ["mcp-code-policy-v1", account, identity], sort_keys=True
            ).encode(),
            "sha256",
        ).hex()

    def _changed(self) -> bool:
        if os.getenv("PRELOOP_CODE_POLICY") == self._raw:
            return False
        current = CodePolicy(self._account)
        if current.policy_id != self.policy_id:
            return True
        self._raw = current._raw
        return False

    def model_allowed(self) -> bool:
        """Check status disclosure without charging bytes or overwriting a refusal."""
        if self.reason in {"policy_invalid", "policy_changed"} or self._changed():
            return False
        return self._rules is None or all(
            self._rules.rules.get(source, {}).get("model") == "allow"
            for source in self._sources
        )

    @property
    def strict(self) -> bool:
        """Whether this account has an explicit, valid transfer policy."""
        return self._rules is not None

    @property
    def usage(self) -> dict[str, int]:
        """Return counters suitable for receipts without labels or payloads."""
        return {
            "policy_calls": self._calls,
            "policy_bytes": self._bytes,
            "policy_approvals": self._approvals,
        }

    def _deny(self, reason: str) -> NoReturn:
        self.reason = reason
        raise PermissionError(reason)

    def _current(self) -> None:
        if self.reason:
            raise PermissionError(self.reason)
        if self._changed():
            self._deny("policy_changed")

    def _transfer(self, destination: str, *, reviewable: bool = False) -> None:
        """Require every source to permit this sink."""
        if self._rules is None:
            return
        actions = {
            self._rules.rules.get(source, {}).get(destination)
            for source in self._sources
        }
        if "deny" in actions:
            self._deny("transfer_denied")
        if None in actions:
            self._deny("transfer_unknown")
        if "approve" in actions and not reviewable:
            self._deny("approval_required")

    def _charge(self, value: object) -> None:
        try:
            size = len(
                json.dumps(
                    value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                ).encode()
            )
        except (ValueError, TypeError, RecursionError):
            self._deny("invalid_payload")
        total = self._bytes + size
        if self._rules and self._rules.max_bytes and total > self._rules.max_bytes:
            self._deny("byte_budget")
        self._bytes = total

    def check(self, entry: CodeEntry, args: dict[str, Any]) -> None:
        """Preflight a proposed call without consuming any budget."""
        self.check_batch([(entry, args)])

    def check_batch(self, calls: Iterable[tuple[CodeEntry, dict[str, Any]]]) -> None:
        """Simulate ordered dispatches, including their cumulative labels and costs."""
        trial = copy(self)
        try:
            trial._current()
            for entry, args in calls:
                trial.dispatch(entry, args, approved=True)
        except PermissionError:
            self.reason = trial.reason
            raise

    def dispatch(
        self, entry: CodeEntry, args: dict[str, Any], *, approved: bool = False
    ) -> None:
        """Reserve one actual outbound call before dispatch, including read queries."""
        self._current()
        write = entry.effect == "write"
        if entry.effect not in {"read", "write"}:
            self._deny("route_unclassified")
        if write and not approved:
            self._deny("approval_required")
        if self._rules:
            if self._rules.max_calls and self._calls >= self._rules.max_calls:
                self._deny("call_budget")
            route = self._rules.routes.get(entry.server_id or "builtin", {}).get(
                entry.upstream
            )
            if route is None:
                self._deny("route_unclassified")
            self._transfer(route.destination, reviewable=write)
            if write:
                self._transfer("review")
            # The next operation can observe even a failed call. Never remove
            # this source, including on cancellation or out-of-order replies.
            self._sources |= {route.source}
            self._transfer("logs")
            self._transfer("errors")
        self._charge(args)
        self._calls += 1
        self._approvals += int(write)

    def receive(self, value: object) -> None:
        """Charge a normalized upstream response before releasing it to the worker."""
        self._current()
        self._charge(value)

    def output(self, result: object) -> None:
        """Gate and charge the worker's final JSON value before model delivery."""
        self._current()
        self._transfer("model")
        self._charge(result)
