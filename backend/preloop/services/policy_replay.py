"""Bounded replay of audit samples through the Policies YAML simulator."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import crud_audit_log
from preloop.services.audit.service import get_audit_service, is_reference_record
from preloop.services.policy.schema import PolicyDocument
from preloop.services.policy_changes import RANK, canonical, inventory_for_review
from preloop.services.policy_simulation import PolicyEvaluationRequest, simulate_policy
from preloop.tools.utils import run_async


def _evaluate(
    db: Session,
    account: UUID,
    user: UUID,
    policy: PolicyDocument,
    request: PolicyEvaluationRequest,
    upstream: str,
    set_name: str | None,
) -> str:
    """Reuse a validated YAML draft across the bounded batch of real samples."""
    if policy.sensitive_data and policy.sensitive_data.classifier_names():
        raise ValueError("Classifier samples unavailable")
    result = run_async(
        simulate_policy(
            request, db=db, account_id=account, user_id=user, validated_draft=policy
        )
    )
    if any(rule.error for rule in result.checked_rules):
        raise ValueError("Unavailable condition context")
    decision: str = result.decision
    if (
        request.server != "builtin"
        and not result.matched_rule
        and decision == "allow"
        and policy.defaults
    ):
        if policy.defaults.require_approval_for_new_tools:
            raise ValueError("Missing discovery state")
        decision = policy.defaults.unknown_tools
    if set_name:
        groups = [g for g in policy.tool_sets or [] if set_name in (g.slug, g.name)]
        if len(groups) != 1 or groups[0].read_only:
            raise ValueError("Missing exact set context")
        group = groups[0]
        if not group.enabled or not (
            (request.server == "builtin" and group.include_builtins)
            or any(
                (m.server or "builtin") == request.server
                and m.tool_name in (None, upstream)
                for m in group.members
            )
        ):
            return "deny"
        for rule in group.rules:
            if (
                rule.server or "builtin"
            ) == request.server and rule.tool_name == upstream:
                decision = max((decision, rule.decision), key=lambda d: RANK.get(d, 0))
    return decision


def replay(
    db: Session,
    account: UUID,
    actor: UUID,
    current: PolicyDocument,
    draft: PolicyDocument | None,
    limit: int = 50,
) -> dict[str, Any]:
    """Compare live to draft, or recorded to live. Never return sample arguments."""
    inventory = inventory_for_review(db, account)
    rows, _ = crud_audit_log.get_grouped_by_correlation(
        db,
        account_id=account,
        event_type_filter=["tool_call"],
        start_date=datetime.now(UTC) - timedelta(days=7),
        limit=limit,
        count_limit=limit,
    )
    skipped: Counter[str] = Counter()
    changes = []
    compared = 0
    for group in rows:
        row = group["primary_event"]
        details = dict(row.details or {})
        for sub in group["sub_events"]:
            if sub.action.startswith("policy_") and sub.details:
                for key in (
                    "decision",
                    "tool_set",
                    "tool_set_decision",
                    "managed_agent_id",
                ):
                    if key in sub.details:
                        details[key] = sub.details[key]
        if (
            details.get("tool_set_decision") in ("deny", "require_approval")
            and details.get("decision") != "deny"
        ):
            details["decision"] = details["tool_set_decision"]
        name = details.get("tool_name") or row.resource_id
        args = details.get("tool_args")
        if not isinstance(args, dict) or not name:
            skipped["missing arguments"] += 1
            continue
        clean = get_audit_service()._sanitize_tool_args(args)
        if (
            is_reference_record(args)
            or clean != args
            or any(
                mark in canonical(clean).lower()
                for mark in (
                    "redacted",
                    "reference-only",
                    "_preloop_reference",
                    "[masked]",
                )
            )
        ):
            skipped["redacted"] += 1
            continue
        routes = [s for s in inventory.servers.values() if name in s.tools]
        if len(routes) != 1:
            skipped["unknown or ambiguous route"] += 1
            continue
        server = routes[0]
        upstream = server.tools[name].upstream_name

        try:
            request = PolicyEvaluationRequest.model_validate(
                {
                    "name": name,
                    "server": server.name,
                    "args": clean,
                    "draft_yaml": "",
                    "context": {
                        k: details[k]
                        for k in (
                            "managed_agent_id",
                            "runtime_session_id",
                            "api_key_id",
                        )
                        if details.get(k)
                    },
                }
            )
            user = row.user_id or actor
            live = _evaluate(
                db, account, user, current, request, upstream, details.get("tool_set")
            )
            before = (
                live
                if draft
                else details.get("policy_decision") or details.get("decision")
            )
            after = (
                _evaluate(
                    db, account, user, draft, request, upstream, details.get("tool_set")
                )
                if draft
                else live
            )
            if before not in RANK:
                skipped["missing recorded decision"] += 1
                continue
        except ValueError:
            skipped["incomplete context"] += 1
            continue
        compared += 1
        if before != after:
            changes.append(
                {
                    "event_id": str(row.id),
                    "tool": name,
                    "before": before,
                    "after": after,
                }
            )
    return {
        "days": 7,
        "sampled": len(rows),
        "compared": compared,
        "changed": len(changes),
        "changes": changes,
        "skipped": dict(skipped),
    }
