"""Independent live checks, with explicit period and measurement coverage."""

import logging
from collections.abc import Callable

from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import lazyload

from preloop.models import models
from preloop.models.crud import overview_pulse as pulse
from preloop.models.crud.briefing_traffic import balances
from preloop.models.crud.console_briefing import Read, Result
from preloop.models.crud.discovered_extension import crud_discovered_extension
from preloop.models.crud.extension_approval import approval_join, effective_state_sql
from preloop.plugins import account_hooks

logger = logging.getLogger(__name__)
Check = tuple[int | None, str]
Facts = dict[str, Check]


def _onboarding(read: Read) -> Facts:
    c, d = models.DiscoveredAgentCandidate, models.DiscoveryDevice
    total, pending = read.db.execute(
        select(
            func.count(),
            func.count().filter((c.status == "new") & c.managed_agent_id.is_(None)),
        ).where(c.account_id == read.account, c.status != "ignored")
    ).one()
    reported = total or read.db.scalar(
        select(
            select(d.id)
            .where(d.account_id == read.account, d.reported_at.is_not(None))
            .exists()
        )
    )
    return {
        "not-onboarded": (pending, "measured") if reported else (None, "unmeasured")
    }


def _extensions(read: Read) -> Facts:
    ext, decision = models.DiscoveredExtension, models.ExtensionApproval
    identity = tuple_(ext.agent_kind, ext.extension_kind, ext.extension_id)
    state = effective_state_sql()
    denied, unknown, total = read.db.execute(
        select(
            func.count(func.distinct(identity)).filter(state == "unapproved"),
            func.count().filter(
                state.in_(("unknown", "content_changed", "content_unverified"))
            ),
            func.count(),
        )
        .select_from(ext)
        .outerjoin(decision, approval_join())
        .where(
            ext.account_id == read.account,
            ext.present.is_(True),
            ext.load_state.is_(None),
            ext.enabled != "false",
        )
    ).one()
    coverage = crud_discovered_extension.completeness(read.db, account_id=read.account)
    if not total and coverage != "complete":
        return {"unapproved-extensions": (None, "unmeasured")}
    if unknown or coverage != "complete":
        return {"unapproved-extensions": (denied or None, "partial")}
    return {"unapproved-extensions": (denied, "measured")}


def _runners(read: Read) -> Facts:
    if account_hooks.get_runner_policy_provider() is None:
        return {"outside-runner": (None, "unsupported")}
    member, runner = models.User, models.FlowRunner
    people = read.db.scalars(
        select(member)
        .options(lazyload("*"))
        .where(
            member.account_id == read.account,
            member.is_active.is_(True),
            member.membership_kind == "direct",
        )
    ).all()
    policies = account_hooks.provided_runner_policies(read.db, read.account, people)
    required = {
        person.id
        for person, policy in zip(people, policies, strict=True)
        if policy is not None and policy.get("requirement") == "required"
    }
    if not required:
        return {"outside-runner": (None, "not_configured")}
    seen = set()
    outside = 0
    partial = False
    for uid, inventory in read.db.execute(
        select(runner.registered_by_user_id, runner.harness_inventory).where(
            read.resource(runner, account_hooks.VISIBLE_RUNNER),
            runner.retired_at.is_(None),
            runner.registered_by_user_id.in_(required),
        )
    ):
        entries = inventory.get("entries") if isinstance(inventory, dict) else None
        if not isinstance(entries, list):
            partial = True
            continue
        seen.add(uid)
        for entry in entries:
            state = entry.get("governance") if isinstance(entry, dict) else None
            if state == "ungoverned":
                outside += 1
            elif state != "governed":
                partial = True
    if partial or seen != required:
        return {"outside-runner": (outside or None, "partial")}
    return {"outside-runner": (outside, "measured")}


def _budgets(read: Read) -> Facts:
    rows = balances(read, agents_only=True)
    hard = set()
    soft = set()
    for row in rows:
        spend = row["spend"]
        if spend is None:
            continue
        if (row["hard"] or 0) > 0 and spend >= row["hard"]:
            hard.add(row["subject_id"])
        elif (row["soft"] or 0) > 0 and spend >= row["soft"]:
            soft.add(row["subject_id"])
    facts: Facts = {}
    for key, subjects in (("hard", hard), ("soft", soft - hard)):
        name = f"over-{key}-budget"
        policies = [p for p in rows if (p[key] or 0) > 0]
        if not policies:
            facts[name] = (None, "not_configured")
        elif any(p["spend"] is None for p in policies):
            facts[name] = (len(subjects) or None, "partial")
        else:
            facts[name] = (len(subjects), "measured")
    return facts


def _period(read: Read) -> Facts:
    counts = pulse.governance_counts(
        read.db, account_id=read.account, window=read.window
    )
    rules = (models.ToolAccessRule, models.AccessRule)
    if not counts.policy_blocks and "policies" not in read.rights:
        return {
            "redactions": (counts.redactions, "measured"),
            "policy-blocks": (None, "unmeasured"),
        }
    configured = counts.policy_blocks or read.db.scalar(
        select(
            or_(
                *(
                    select(rule.id)
                    .where(rule.account_id == read.account, rule.is_enabled.is_(True))
                    .exists()
                    for rule in rules
                )
            )
        )
    )
    return {
        "redactions": (counts.redactions, "measured"),
        "policy-blocks": (counts.policy_blocks, "measured")
        if configured
        else (None, "not_configured"),
    }


def compliance(read: Read) -> Result:
    """Count checks with findings once, preserving partial and unavailable states."""
    facts: Facts = {}

    def measure(right: str, reader: Callable[[Read], Facts], *names: str) -> None:
        if right not in read.rights:
            return
        try:
            with read.db.begin_nested():
                facts.update(reader(read))
        except (SQLAlchemyError, ValueError, TypeError, RuntimeError):
            logger.warning("Briefing check unavailable: %s", names)
            facts.update({name: (None, "unavailable") for name in names})

    measure("agents", _onboarding, "not-onboarded")
    measure("runner_policy", _runners, "outside-runner")
    measure("agents", _extensions, "unapproved-extensions")
    if "agents" in read.rights:
        measure("cost", _budgets, "over-hard-budget", "over-soft-budget")
    measure("audit", _period, "redactions", "policy-blocks")
    result = Result("checks")
    targets = {
        "not-onboarded": "agents",
        "outside-runner": "runners",
        "unapproved-extensions": "extensions",
        "over-hard-budget": "budgets",
        "over-soft-budget": "budgets",
        "policy-blocks": "policy_deny",
        "redactions": "redaction_applied",
    }
    for key, (value, state) in facts.items():
        result.items.append(
            {
                "id": key,
                "scope": "period" if key in ("policy-blocks", "redactions") else "now",
                "value": value,
                "state": state,
                "target": targets[key],
            }
        )
    result.visible = any(v is not None for v, _ in facts.values())
    result.coverage = {name: state for name, (_, state) in facts.items()}
    partial = any(
        state in ("partial", "unmeasured", "unavailable", "unsupported")
        for _, state in facts.values()
    )
    findings = sum(bool(value) for value, _ in facts.values())
    result.details = {
        "partial": partial,
        "checked": [k for k, (_, s) in facts.items() if s == "measured"],
    }
    if result.visible and (findings or not partial):
        result.headline = findings
    if result.visible and not partial:
        read.history(result, {"compliance": findings}, "compliance", result.coverage)
    return result
