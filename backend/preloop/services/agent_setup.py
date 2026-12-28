"""What an account has set up, and what stands in the way of a capability.

Everything is read live as the person who asks: their permissions, the
features of this installation and plan, and how many trackers, models, agents
and so on exist. Counts and states only, never a name or a setting.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy.orm import Session

from preloop.api.endpoints.features import policies_console_enabled
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import account_inventory, agent_guide
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.services import agent_choices, configuration_gating, server_switches
from preloop.services.built_in_models import built_in_models_enabled
from preloop.services.capabilities import Feature
from preloop.services.console_destinations import Destination, opens, registry
from preloop.services.member_scope import own_work_user_id
from preloop.services.sensitive_data.policy_store import load_sensitive_data_config
from preloop.utils.permissions import user_holds_permission

Reason = Literal[
    "not_set_up",
    "no_permission",
    "other_plan",
    "switched_off",
    "newer_version",
    "not_built",
]


@dataclass(frozen=True)
class Fact:
    """One countable part of the setup, who may see it and its form."""

    label: str
    permission: str | None
    destination: Destination


FACTS: Mapping[str, Fact] = {
    "trackers": Fact("Trackers", "view_trackers", "draft.tracker.connect"),
    "github": Fact("GitHub connections", "view_trackers", "draft.github.connect"),
    "models": Fact("Models", "view_ai_models", "draft.model.add"),
    "agents": Fact("Agents", "view_agents", "draft.agent.add"),
    "servers": Fact("MCP servers", "view_mcp_servers", "draft.server.connect"),
    "chat": Fact("Chat connections", None, "draft.chat.connect"),
    "runners": Fact("Runners", "view_flows", "page.runners"),
    "flows": Fact("Flows", "view_flows", "draft.flow.create"),
    "budgets": Fact("Budgets", "view_cost", "draft.budget.set"),
    "rules": Fact("Rules", "view_policies", "draft.rule.create"),
    "classifiers": Fact("Classifiers", "view_policies", "draft.classifier.add"),
}


@dataclass(frozen=True)
class Setup:
    """The live setup of one account, as one person may see it."""

    allowed: Callable[[str], bool]
    features: Mapping[str, bool]
    # None where the person may not see it, which is never read as none.
    counts: Mapping[str, int | None]
    # True on an installation where plans exist, so a gap is named a plan.
    plans: bool
    # Finds a shipped preset by its id, for an offer the server makes itself.
    preset: Callable[[str], agent_choices.Choice | None] = field(
        default=lambda _: None, compare=False
    )
    # The operator's switches by id. One that was not read counts as on.
    switches: Mapping[str, bool] = field(default_factory=dict)

    def opens(self, destination: str) -> bool:
        """Whether the person may open a console destination now."""
        spec = registry().get(destination)
        return spec is not None and opens(spec, self.allowed, self.features)

    def _targets(self, item: Feature) -> list[str]:
        """List the features that the form and the page of a feature need."""
        specs = [registry()[name] for name in (item.start, item.open) if name]
        return [spec.feature for spec in specs if spec.feature]

    def _off(self, item: Feature) -> str | None:
        """Return the operator's switch that keeps a feature off here, if any."""
        if item.switch and self.switches.get(item.switch) is False:
            return item.switch
        return next(
            (
                name
                for name in self._targets(item)
                if name in server_switches.SWITCHES
                and self.features.get(name) is not True
            ),
            None,
        )

    def switched_off(self, item: Feature) -> str | None:
        """Say that a feature exists and is off on this server, or nothing."""
        key = self._off(item)
        return server_switches.off(item.title, key) if key else None

    def reasons(self, item: Feature) -> tuple[Reason, ...]:
        """Name what stands in the way of a feature, from live state only."""
        found: list[Reason] = []
        if item.needs and self.features.get(item.needs.feature) is not True:
            found.append("other_plan")
        elif any(
            self.features.get(name) is not True
            for name in self._targets(item)
            if name not in server_switches.SWITCHES
        ):
            found.append("other_plan")
        if self._off(item):
            # Nobody in the account can set it up or be given access to it.
            return (*found, "switched_off")
        # A capability in use needs its page. Setting it up needs its form.
        unset = item.setup is not None and self.counts.get(item.setup) == 0
        needed = item.start if unset or not item.open else item.open
        if needed and not all(self.allowed(p) for p in registry()[needed].permissions):
            found.append("no_permission")
        if unset:
            found.append("not_set_up")
        return tuple(found)


def permission_check(db: Session, user: models.User) -> Callable[[str], bool]:
    """Combine the person's role with the deployment's own authorization."""
    authority = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    known: dict[str, bool] = {}

    def allowed(permission: str) -> bool:
        if permission not in known:
            known[permission] = bool(
                user_holds_permission(db, user, permission)
                and authorize(authority, permission, None).allowed
            )
        return known[permission]

    return allowed


def features(db: Session, user: models.User) -> dict[str, bool]:
    """Collect the switches of the installation and of the account's plan."""
    manager = get_plugin_manager()
    raw = manager.get_enabled_features()
    found = {name: value is True for name, value in raw["features"].items()}
    # Part of the core, as the features endpoint reports them.
    found.setdefault("chat_connections", True)
    found.update(
        configuration_gating.configuration_capabilities(db, str(user.account_id))
    )
    # An operator can hide the Rules page. Instance admins still see it.
    found["policies_console"] = bool(
        user.is_superuser or found.get("policies_console", policies_console_enabled())
    )
    found["github_app"] = settings.github_app.is_configured and any(
        plugin["name"] == "github_app" for plugin in raw["plugins"]
    )
    return found


def access(db: Session, user: models.User) -> Setup:
    """Read only what this person may open, without counting anything."""
    return Setup(
        allowed=permission_check(db, user),
        features=features(db, user),
        counts={},
        plans=configuration_gating._authorizer is not None,
        switches=server_switches.states(),
    )


def read(db: Session, user: models.User) -> Setup:
    """Read the setup as this person. Nothing here writes or leaves the server."""
    allowed = permission_check(db, user)
    counted = agent_guide.setup_counts(db, user.account_id)
    counted["agents"], counted["flows"] = account_inventory.in_use(
        db, user, own_work_user_id(db, user)
    )
    if built_in_models_enabled():
        # The deployment's own model already serves the account.
        counted["models"] = max(counted["models"], 1)
    counted["classifiers"] = len(
        load_sensitive_data_config(db, user.account_id).classifier_names()
    )
    counts = {
        name: counted[name] if not fact.permission or allowed(fact.permission) else None
        for name, fact in FACTS.items()
    }
    return Setup(
        allowed=allowed,
        features=features(db, user),
        counts=counts,
        plans=configuration_gating._authorizer is not None,
        preset=lambda slug: agent_choices.shipped(db, user, allowed, slug),
        switches=server_switches.states(),
    )
