"""Agents may use newer releases of the model families they are allowed.

The first half checks the rule on resolved rows. The second half runs it
through the gateway: first use, refusals, audit and the listing endpoints.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from litellm import ModelResponse
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_api_key,
    crud_api_usage,
    crud_audit_log,
    crud_managed_agent_ai_model_binding,
)
from preloop.plugins import account_hooks
from preloop.services import model_gateway_auth, openai_gateway
from preloop.services.model_allowlist import (
    ModelDecision,
    ModelScopePolicy,
    evaluate_scope,
)
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.model_release import parse_release, parse_release_entry
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.subject_governance import (
    get_subject_governance,
    set_account_governance_defaults,
    set_subject_governance,
)

VECTORS = Path(__file__).parents[1] / "fixtures" / "model_release_vectors.json"
OPUS_5_5 = "anthropic/claude-opus-5-5"
SOL_6_1 = "openai/gpt-6.1-sol"
CREDENTIALS = {
    "anthropic": ("oauth_anthropic_claude_code", {"access": "synthetic-token"}),
    "openai-codex": (
        "oauth_openai_codex",
        {"access": "synthetic-token", "account_id": "synthetic-account"},
    ),
}


def _row(
    identifier: str, provider: str = "anthropic", alias: Optional[str] = None
) -> models.AIModel:
    """A stored-looking model row that needs no database."""
    return models.AIModel(
        id=uuid4(),
        name=f"Example {identifier}",
        provider_name=provider,
        model_identifier=identifier,
        meta_data={
            "gateway": {
                "enabled": True,
                "model_alias": alias or f"{provider}/{identifier}",
            }
        },
    )


def _decide(
    model: models.AIModel,
    allowed: list[str],
    denied: tuple[str, ...] = (),
    follow: bool = True,
) -> ModelDecision:
    policy = ModelScopePolicy("managed_agents", tuple(allowed), denied, follow)
    return evaluate_scope(policy, model)


def test_release_vectors() -> None:
    """Python, Go and the console read one list of id shapes."""
    vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
    assert len(vectors) > 30
    for vector in vectors:
        release = parse_release(vector["provider"], vector["id"])
        parsed = (
            (release.family, list(release.version), release.prerelease)
            if release
            else (None, [], False)
        )
        expected = (vector["family"], vector["version"], vector["prerelease"])
        assert parsed == expected, vector["id"]


def test_long_ids_parse_in_linear_time() -> None:
    """A client picks the id, so a crafted one must not stall the gateway."""
    crafted = "a" + "-rc-a" * 50_000 + "\n"
    started = time.perf_counter()
    assert parse_release("openai", crafted) is None
    assert parse_release_entry(crafted) is None
    assert time.perf_counter() - started < 5


def test_other_family_stays_refused() -> None:
    fable = _decide(_row("claude-fable-5-2"), [OPUS_5_5])
    astra = _decide(_row("gpt-6-astra", "openai"), [SOL_6_1])
    assert (fable.allowed, fable.reason) == (False, "not_listed")
    assert (astra.allowed, astra.reason) == (False, "not_listed")


def test_other_provider_stays_refused() -> None:
    assert not _decide(_row("claude-opus-5-6", "bedrock"), [OPUS_5_5]).allowed
    routed = _row("openrouter/anthropic/claude-opus-5-6", "litellm")
    assert not _decide(routed, [OPUS_5_5]).allowed


def test_older_release_stays_refused() -> None:
    assert not _decide(_row("claude-opus-4-8"), [OPUS_5_5]).allowed


def test_dated_build_of_listed_release_admitted() -> None:
    """A snapshot date names a build, in either direction."""
    dated = "claude-opus-5-5-20260915"
    assert _decide(_row(dated), [OPUS_5_5]).reason == "newer_release"
    assert _decide(_row("claude-opus-5-5"), [dated]).allowed
    assert _decide(_row(dated), [], (OPUS_5_5,)).reason == "blocked"


def test_preview_release_not_followed() -> None:
    preview = _row("gemini-3.9-flash-preview-11-2026", "gemini")
    refused = _decide(preview, ["gemini/gemini-3.8-flash"])
    assert (refused.allowed, refused.reason) == (False, "prerelease")
    # Its own entry admits it, and it is never a floor for a release.
    entry = "gemini/gemini-3.9-flash-preview-11-2026"
    assert _decide(preview, [entry]).reason == "listed"
    assert not _decide(_row("gemini-3.9-flash", "gemini"), [entry]).allowed


@pytest.mark.parametrize(
    ("identifier", "provider", "listed"),
    [
        ("gpt-4o-mini", "openai", "openai/gpt-4"),
        ("gpt-6.1-sol-gm", "openai", "openai/gpt-6-sol"),
        ("gpt-6-astra-2", "openai", "openai/gpt-6-astra"),
        ("claude-3-5-sonnet-20241022", "anthropic", "anthropic/claude-sonnet-3"),
        ("deepseek-v4.1-flash-20260910", "deepseek", "deepseek/deepseek-v4-flash"),
    ],
)
def test_unparsed_ids_stay_exact(identifier: str, provider: str, listed: str) -> None:
    assert _decide(_row(identifier, provider), [listed]).reason == "not_listed"
    exact = _decide(_row(identifier, provider), [f"{provider}/{identifier}"])
    assert exact.reason == "listed"


def test_new_family_parses_and_follows_only_itself() -> None:
    nova = _decide(_row("claude-nova-1-1"), ["anthropic/claude-nova-1"])
    assert (nova.reason, nova.via_entry) == ("newer_release", "anthropic/claude-nova-1")
    assert not _decide(_row("claude-opus-5-6"), ["anthropic/claude-nova-1"]).allowed


def test_blocked_model_wins_over_listed_and_followed() -> None:
    model = _row("claude-opus-5-6")
    for spelling in ("anthropic/claude-opus-5-6", str(model.id), model.name):
        for allowed in ([], [OPUS_5_5], ["anthropic/claude-opus-5-6"]):
            assert _decide(model, allowed, (spelling,)).reason == "blocked"


def test_blocked_release_stops_following_past_it() -> None:
    blocked = ("anthropic/claude-opus-5-6",)
    held = _decide(_row("claude-opus-5-7"), [OPUS_5_5], blocked)
    assert (held.allowed, held.reason) == (False, "held_by_block")
    listed = [OPUS_5_5, "anthropic/claude-opus-5-7"]
    assert _decide(_row("claude-opus-5-7"), listed, blocked).reason == "listed"
    assert _decide(_row("claude-opus-5-8"), listed, blocked).allowed
    # Blocking the listed release itself also stops the family.
    assert not _decide(_row("claude-opus-5-6"), [OPUS_5_5], (OPUS_5_5,)).allowed
    # A blocked preview says nothing about the release.
    preview = ("anthropic/claude-opus-5-6-preview",)
    assert _decide(_row("claude-opus-5-6"), [OPUS_5_5], preview).allowed


# -- Through the gateway ----------------------------------------------------


class _World:
    """One account with one onboarded agent."""

    def __init__(self, db: Session, user: models.User) -> None:
        self.db, self.user = db, user

    def model(
        self, identifier: str, provider: str, *, api_key: bool = False
    ) -> models.AIModel:
        """Store a model on a subscription or an API key."""
        prefix = "openai" if provider == "openai-codex" else provider
        kind, payload = CREDENTIALS.get(provider, ("", {}))
        credential: dict[str, Any] = (
            {"api_key": "synthetic-key"}
            if api_key
            else {"credential_type": kind, "credential_payload": payload}
        )
        return crud_ai_model.create_with_account(
            db=self.db,
            account_id=self.user.account_id,
            obj_in={
                "name": f"Example {identifier} {uuid4()}",
                "provider_name": provider,
                "model_identifier": identifier,
                "meta_data": {
                    "gateway": {
                        "enabled": True,
                        "model_alias": f"{prefix}/{identifier}",
                    }
                },
                **credential,
            },
        )

    def agent(self, model: Optional[models.AIModel]) -> models.ManagedAgent:
        """Store an agent and bind the model onboarding chose."""
        now = datetime.now(UTC).replace(tzinfo=None)
        agent = models.ManagedAgent(
            id=uuid4(),
            account_id=self.user.account_id,
            agent_kind="claude_code",
            session_source_type="claude_code",
            session_source_id=f"example-{uuid4().hex[:8]}",
            display_name="Example agent",
            enrolled_via="runtime_session_token",
            lifecycle_state="active",
            lifecycle_updated_at=now,
            last_seen_at=now,
        )
        self.db.add(agent)
        self.db.commit()
        if model is not None:
            crud_managed_agent_ai_model_binding.replace_for_agent(
                self.db,
                account_id=str(self.user.account_id),
                agent_id=str(agent.id),
                bindings=[
                    {
                        "config_key": "primary",
                        "gateway_alias": model.meta_data["gateway"]["model_alias"],
                        "ai_model_id": str(model.id),
                    }
                ],
            )
        return agent

    def service(
        self,
        agent: Optional[models.ManagedAgent],
        context: Optional[dict[str, Any]] = None,
    ) -> OpenAIGatewayService:
        """A gateway request authenticated as the agent."""
        if agent is not None:
            context = {
                "managed_agent_id": str(agent.id),
                "runtime_principal": {
                    "type": agent.session_source_type,
                    "id": agent.session_source_id,
                    "name": agent.display_name,
                },
            }
        key, token = crud_api_key.create_runtime_key(
            self.db,
            name=f"Example {uuid4()}",
            account_id=self.user.account_id,
            user_id=self.user.id,
            context_data=context or {},
        )
        return OpenAIGatewayService(
            self.db, ModelGatewayAuthContext(token=token, user=self.user, api_key=key)
        )

    def govern(self, subject_type: str, subject_id: Any, **config: Any) -> None:
        """Store one subject's rules."""
        account = crud_account.get(self.db, id=self.user.account_id)
        meta = set_subject_governance(
            account.meta_data,
            subject_type=subject_type,
            subject_id=str(subject_id),
            config=config,
        )
        crud_account.update(self.db, db_obj=account, obj_in={"meta_data": meta})

    def account_follow(self, value: Optional[bool]) -> None:
        """Set the account default of the switch."""
        account = crud_account.get(self.db, id=self.user.account_id)
        meta = set_account_governance_defaults(
            account.meta_data, defaults={"follow_new_releases": value}
        )
        crud_account.update(self.db, db_obj=account, obj_in={"meta_data": meta})

    def audits(self, action: str = "ai_model_release_admitted") -> list[Any]:
        """Audit rows of one action."""
        return list(
            crud_audit_log.get_by_account(
                self.db, account_id=self.user.account_id, action=action
            )
        )

    def identifiers(self) -> set[str]:
        """Model ids in the account's catalog."""
        rows = crud_ai_model.get_by_account(self.db, account_id=self.user.account_id)
        return {row.model_identifier for row in rows}

    def bound(self, agent: models.ManagedAgent) -> set[str]:
        """Aliases the agent has an active binding for."""
        rows = crud_managed_agent_ai_model_binding.list_for_agent(
            self.db, account_id=str(self.user.account_id), agent_id=str(agent.id)
        )
        return {row.gateway_alias for row in rows}


@pytest.fixture
def world(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> _World:
    """An account whose Claude ids are confirmed without a provider call."""
    monkeypatch.setattr(
        openai_gateway, "_probe_anthropic_model_identifier", lambda **_kw: "verified"
    )
    openai_gateway._CLAUDE_FAMILY_VERIFY_CACHE.clear()
    return _World(db_session, test_user)


@pytest.fixture
def refuse_release() -> Iterator[list[str]]:
    """An organization rule that refuses the identifiers in the list."""
    refused: list[str] = []

    def decide(_context: Any, action: str, resource: Any) -> account_hooks.Decision:
        denied = (
            action == account_hooks.ACTION_MODEL_INVOKE
            and resource.model_identifier in refused
        )
        return account_hooks.Decision("deny" if denied else "allow")

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(decide)
    yield refused
    account_hooks.register_authorizer(previous)


def _refused(service: OpenAIGatewayService, requested: str, provider: str) -> Any:
    with pytest.raises(ModelGatewayAPIError) as caught:
        model = service._resolve_requested_model(requested, provider=provider)
        result = service._check_budget(model, {"model": requested})
        assert result is not None and result.hard_limit_exceeded, requested
        raise service._preflight_denial_error(
            result, provider, service._budget_denial_detail(result)
        )
    return caught.value


def _served(
    service: OpenAIGatewayService, requested: str, provider: str
) -> models.AIModel:
    model = service._resolve_requested_model(requested, provider=provider)
    result = service._check_budget(model, {"model": requested})
    assert result is not None and not result.hard_limit_exceeded
    return model


@pytest.mark.parametrize("suffix", ["", "[1m]"])
def test_opus_5_6_admitted_for_agent_allowing_opus_5_5(
    world: _World, suffix: str
) -> None:
    agent = world.agent(world.model("claude-opus-5-5", "anthropic"))
    world.govern("managed_agents", agent.id, allowed_models=[OPUS_5_5])
    requested = f"claude-opus-5-6{suffix}"
    model = _served(world.service(agent), requested, "anthropic")
    assert model.model_identifier == "claude-opus-5-6"
    (row,) = world.audits()
    assert row.user_id is None
    assert row.acting_agent_id == str(agent.id)
    assert row.details["via_entry"] == OPUS_5_5
    assert row.details["requested_model"] == requested
    assert row.details["family"] == "opus"
    assert row.details["version"] == [5, 6]
    assert row.details["credential_kind"] == "subscription"
    assert row.details["upstream_verification"] == "verified"
    assert row.details["row_created"] is True


def test_fable_5_2_admitted_for_agent_allowing_fable_5_1(world: _World) -> None:
    agent = world.agent(world.model("claude-fable-5-1", "anthropic"))
    entry = "anthropic/claude-fable-5-1"
    world.govern("managed_agents", agent.id, allowed_models=[entry])
    model = _served(world.service(agent), "claude-fable-5-2", "anthropic")
    assert model.model_identifier == "claude-fable-5-2"


def test_codex_gpt_6_2_sol_admitted_for_agent_allowing_gpt_6_1_sol(
    world: _World,
) -> None:
    pinned = world.model("gpt-6.1-sol", "openai-codex")
    agent = world.agent(pinned)
    world.govern("managed_agents", agent.id, allowed_models=[SOL_6_1])
    model = _served(world.service(agent), "gpt-6.2-sol", "openai")
    assert model.credentials_secret_id == pinned.credentials_secret_id
    assert world.bound(agent) == {SOL_6_1, "openai/gpt-6.2-sol"}
    assert world.audits()[0].details["via_entry"] == SOL_6_1


def test_gemini_3_9_flash_admitted_for_agent_allowing_gemini_3_8_flash(
    world: _World,
) -> None:
    agent = world.agent(world.model("gemini-3.8-flash", "gemini", api_key=True))
    newer = world.model("gemini-3.9-flash", "gemini", api_key=True)
    listed = "gemini/gemini-3.8-flash"
    world.govern("managed_agents", agent.id, allowed_models=[listed])
    model = _served(world.service(agent), "gemini/gemini-3.9-flash", "openai")
    assert model.id == newer.id
    (row,) = world.audits()
    assert row.details["credential_kind"] == "api_key"
    assert row.details["row_created"] is False
    assert "gemini/gemini-3.9-flash" in world.bound(agent)


def test_blocked_only_scope_keeps_configured_models_default(world: _World) -> None:
    """A block is not a list: it must not open the account inventory."""
    configured = world.model("gpt-6.1-sol", "openai", api_key=True)
    world.model("gpt-6-astra", "openai", api_key=True)
    agent = world.agent(configured)
    world.govern("managed_agents", agent.id, denied_models=["openai/gpt-5.2"])
    service = world.service(agent)
    assert [row["id"] for row in service.list_models()["data"]] == [SOL_6_1]
    assert _refused(service, "openai/gpt-6-astra", "openai").status_code == 400


def test_first_use_marker_does_not_restrict_an_unconfigured_agent(
    world: _World,
) -> None:
    """Dating a followed release must not turn into a configured-models list."""
    world.model("gpt-6.1-sol", "openai", api_key=True)
    world.model("gpt-6.2-sol", "openai", api_key=True)
    agent = world.agent(None)
    world.govern("managed_agents", agent.id, allowed_models=[SOL_6_1])
    _served(world.service(agent), "openai/gpt-6.2-sol", "openai")
    world.govern("managed_agents", agent.id, allowed_models=[])
    listed = {row["id"] for row in world.service(agent).list_models()["data"]}
    assert {SOL_6_1, "openai/gpt-6.2-sol"} <= listed


def test_follow_off_makes_list_exact_and_blocks_first_use(world: _World) -> None:
    agent = world.agent(world.model("claude-opus-5-5", "anthropic"))
    off = {"follow_new_releases": False}
    world.govern("managed_agents", agent.id, allowed_models=[OPUS_5_5], **off)
    assert (
        _refused(world.service(agent), "claude-opus-5-6", "anthropic").reason
        == "follow_off"
    )
    # Without a list the agent keeps exactly its configured models.
    world.govern("managed_agents", agent.id, **off)
    error = _refused(world.service(agent), "claude-opus-5-6", "anthropic")
    assert (error.status_code, error.reason) == (403, "follow_off")
    assert world.identifiers() == {"claude-opus-5-5"}
    # Listing the model by name is the admin's own choice, not following.
    listed = ["anthropic/claude-opus-5-6"]
    world.govern("managed_agents", agent.id, allowed_models=listed, **off)
    _served(world.service(agent), "claude-opus-5-6", "anthropic")


def test_account_default_off_is_inherited_and_agent_can_override(
    world: _World,
) -> None:
    agent = world.agent(world.model("claude-opus-5-5", "anthropic"))
    world.govern("managed_agents", agent.id, allowed_models=[OPUS_5_5])
    world.account_follow(False)
    error = _refused(world.service(agent), "claude-opus-5-6", "anthropic")
    assert error.reason == "follow_off"
    world.govern(
        "managed_agents", agent.id, allowed_models=[OPUS_5_5], follow_new_releases=True
    )
    _served(world.service(agent), "claude-opus-5-6", "anthropic")


@pytest.mark.parametrize("scope", ["api_keys", "flows", "gateway_subjects"])
def test_api_key_flow_and_gateway_subject_lists_stay_exact(
    scope: str, world: _World
) -> None:
    from preloop.services.subject_governance import follows_new_releases

    for config, expected in (({}, False), ({"follow_new_releases": True}, True)):
        meta = {"subject_governance": {"account_defaults": {}}}
        assert follows_new_releases(meta, subject_type=scope, config=config) is expected


def test_api_key_scope_follows_when_opted_in(world: _World) -> None:
    agent = world.agent(world.model("claude-opus-5-5", "anthropic"))
    service = world.service(agent)
    key_id = service.auth_context.api_key.id
    world.govern("api_keys", key_id, allowed_models=[OPUS_5_5])
    error = _refused(service, "claude-opus-5-6", "anthropic")
    assert "this API key's allowed models" in error.message
    assert error.reason == "follow_off"
    world.govern(
        "api_keys", key_id, allowed_models=[OPUS_5_5], follow_new_releases=True
    )
    _served(service, "claude-opus-5-6", "anthropic")


def test_shared_owner_list_follows_like_the_owners_agent(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.models.crud.resource_share import crud_resource_share

    agent = world.agent(world.model("claude-opus-5-5", "anthropic"))
    owner = {"allowed_models": [OPUS_5_5], "follow_new_releases": True}
    monkeypatch.setattr(
        crud_resource_share, "shared_agent_governance", lambda *_a, **_kw: owner
    )
    _served(world.service(agent), "claude-opus-5-6", "anthropic")
    owner["follow_new_releases"] = False
    error = _refused(world.service(agent), "claude-opus-5-7", "anthropic")
    assert "the sharing owner's allowed models" in error.message
    assert error.reason == "follow_off"


@pytest.mark.parametrize(
    ("owner_follow", "own_follow"), [(True, True), (False, True), (True, False)]
)
def test_shared_agent_reports_the_switch_that_applies(
    owner_follow: bool,
    own_follow: bool,
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Listing, enforcement and the reported switch agree for both accounts."""
    from preloop.models.crud.resource_share import crud_resource_share
    from preloop.services.model_access import agent_model_access

    old = world.model("gpt-6.1-sol", "openai", api_key=True)
    new = world.model("gpt-6.2-sol", "openai", api_key=True)
    agent = world.agent(old)
    owner = {"allowed_models": [SOL_6_1], "follow_new_releases": owner_follow}
    monkeypatch.setattr(
        crud_resource_share, "shared_agent_governance", lambda *_a, **_kw: owner
    )
    world.govern("managed_agents", agent.id, follow_new_releases=own_follow)
    follow, rows = agent_model_access(
        world.db,
        account=crud_account.get(world.db, id=world.user.account_id),
        agent_id=str(agent.id),
        owner_config=owner,
    )
    expected = owner_follow and own_follow
    assert follow is expected
    assert (str(new.id) in {row.ai_model_id for row in rows}) is expected
    if expected:
        _served(world.service(agent), "openai/gpt-6.2-sol", "openai")
    else:
        error = _refused(world.service(agent), "openai/gpt-6.2-sol", "openai")
        assert error.reason == "follow_off"


@pytest.mark.parametrize("step", ["bind", "audit"])
def test_failed_bookkeeping_leaves_the_session_usable(
    step: str, world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A commit that fails must not poison the rest of the request."""
    from sqlalchemy.exc import OperationalError

    from preloop.services import model_access

    model = world.model("gpt-6.2-sol", "openai", api_key=True)
    agent = world.agent(None)
    context = world.service(agent).auth_context
    rollbacks: list[bool] = []
    rollback = world.db.rollback

    def fail() -> None:
        raise OperationalError("COMMIT", {}, Exception("connection lost"))

    def restore() -> None:
        rollbacks.append(True)
        rollback()

    monkeypatch.setattr(world.db, "commit", fail)
    monkeypatch.setattr(world.db, "rollback", restore)
    if step == "bind":
        assert not model_access.bind_admitted_release(
            world.db, context, agent_id=str(agent.id), ai_model=model
        )
    else:
        model_access.audit_admitted_release(
            world.db,
            context,
            agent_id=str(agent.id),
            ai_model=model,
            requested_model=None,
            via_entry=None,
        )
    assert rollbacks == [True]
    monkeypatch.undo()
    assert world.bound(agent) == set()
    assert world.audits() == []


@pytest.mark.parametrize(
    "rules",
    [
        {"allowed_models": [SOL_6_1]},
        {"denied_models": ["openai/gpt-5.2"]},
    ],
)
def test_session_summary_is_not_bound_by_the_agents_model_rules(
    rules: dict[str, Any], world: _World
) -> None:
    """Preloop's own summary call runs on a model the agent may not use."""
    agent = world.agent(world.model("gpt-6.1-sol", "openai", api_key=True))
    summary_model = world.model("gpt-5.2", "openai", api_key=True)
    world.govern("managed_agents", agent.id, **rules)
    service = world.service(agent)
    service.upstream_backend = MagicMock()
    service.upstream_backend.completion.return_value = ModelResponse(
        choices=[{"message": {"role": "assistant", "content": "Fixed a test"}}],
        usage={"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    )

    summary = service._generate_runtime_session_summary(
        summary_model=summary_model,
        existing_summary=None,
        request_payload=None,
        response_payload=None,
    )

    assert summary == "Fixed a test"
    rows = world.db.query(models.ApiUsage).filter(
        models.ApiUsage.account_id == world.user.account_id
    )
    assert [(row.status_code, row.meta_data["purpose"]) for row in rows] == [
        (200, "session_summary")
    ]
    assert "openai/gpt-5.2" not in world.bound(agent)

    # The agent itself stays bound, whatever its request claims to be.
    result = service._check_budget(
        summary_model,
        {
            "model": "openai/gpt-5.2",
            "purpose": "session_summary",
            "internal_purpose": "session_summary",
            "metadata": {"purpose": "session_summary"},
        },
    )
    assert result is not None
    assert result.enforcement_reason == "subject_model_not_allowed"


@pytest.mark.parametrize(
    ("provider", "protocol", "old", "new"),
    [
        ("anthropic", "anthropic", "claude-opus-5-5", "claude-opus-5-6"),
        ("openai-codex", "openai", "gpt-6.1-sol", "gpt-6.2-sol"),
    ],
)
def test_follow_never_binds_another_agents_subscription(
    world: _World, provider: str, protocol: str, old: str, new: str
) -> None:
    prefix = "openai" if provider == "openai-codex" else provider
    owner_model = world.model(new, provider)
    world.agent(owner_model)
    byok = world.model(
        old, "openai" if protocol == "openai" else provider, api_key=True
    )
    other = world.agent(byok)
    world.govern("managed_agents", other.id, allowed_models=[f"{prefix}/{old}"])
    try:
        served = world.service(other)._resolve_requested_model(new, provider=protocol)
    except ModelGatewayAPIError as error:
        assert "another agent's subscription credentials" in error.message
    else:
        assert served.credentials_secret_id == byok.credentials_secret_id
    bound = crud_managed_agent_ai_model_binding.list_for_agent(
        world.db, account_id=str(world.user.account_id), agent_id=str(other.id)
    )
    assert str(owner_model.id) not in {str(row.ai_model_id) for row in bound}


@pytest.mark.parametrize(
    ("provider", "protocol", "old", "requested"),
    [
        ("anthropic", "anthropic", "claude-opus-5-5", "claude-fable-5-2"),
        ("openai-codex", "openai", "gpt-6.1-sol", "gpt-6-astra"),
    ],
)
def test_refused_request_mints_no_catalog_row(
    world: _World, provider: str, protocol: str, old: str, requested: str
) -> None:
    agent = world.agent(world.model(old, provider))
    prefix = "openai" if provider == "openai-codex" else provider
    world.govern("managed_agents", agent.id, allowed_models=[f"{prefix}/{old}"])
    error = _refused(world.service(agent), requested, protocol)
    assert (error.status_code, error.code) == (403, "model_not_allowed")
    assert world.identifiers() == {old}
    assert world.bound(agent) == {f"{prefix}/{old}"}
    assert world.audits() == []


def test_codex_first_use_runs_account_invoke_rule(
    world: _World, refuse_release: list[str]
) -> None:
    refuse_release.append("gpt-6.2-sol")
    agent = world.agent(world.model("gpt-6.1-sol", "openai-codex"))
    for _ in range(2):
        error = _refused(world.service(agent), "gpt-6.2-sol", "openai")
        assert (error.status_code, error.code) == (403, "model_not_authorized")
        assert "organization access rule" in error.message
    assert world.identifiers() == {"gpt-6.1-sol"}


def test_unpriced_followed_release_warns_and_proceeds(world: _World) -> None:
    from decimal import Decimal

    from preloop.models.crud import crud_budget_policy
    from preloop.services.model_gateway_budget_enforcer import (
        ModelGatewayBudgetEnforcer,
    )

    agent = world.agent(world.model("gpt-6.1-nova", "openai", api_key=True))
    world.model("gpt-6.2-nova", "openai", api_key=True)
    world.govern("managed_agents", agent.id, allowed_models=["openai/gpt-6.1-nova"])
    crud_budget_policy.create(
        world.db,
        obj_in={
            "account_id": world.user.account_id,
            "subject_type": "account",
            "hard_limit_usd": Decimal("1.00"),
            "period": "monthly",
        },
    )
    service = world.service(agent)
    service.budget_enforcer = ModelGatewayBudgetEnforcer()
    _served(service, "openai/gpt-6.2-nova", "openai")
    assert "budget_pricing_unavailable" in str(service.budget_warning)
    assert world.audits()[0].details["price_known"] is False


def test_first_admission_writes_one_audit_row_and_repeat_writes_none(
    world: _World,
) -> None:
    agent = world.agent(world.model("claude-opus-5-5", "anthropic"))
    for _ in range(3):
        _served(world.service(agent), "claude-opus-5-6", "anthropic")
    (row,) = world.audits()
    assert row.details["via_entry"] is None
    # A listed model was chosen by a person, so it is not an admission.
    world.govern("managed_agents", agent.id, allowed_models=[OPUS_5_5])
    _served(world.service(agent), "claude-opus-5-5", "anthropic")
    assert len(world.audits()) == 1


@pytest.mark.parametrize(
    ("rules", "requested", "reason", "sentence"),
    [
        (
            {"allowed_models": [OPUS_5_5]},
            "claude-fable-5-2",
            "not_listed",
            "Fable is not an allowed family for this agent",
        ),
        (
            {"allowed_models": [OPUS_5_5]},
            "claude-opus-4-8",
            "not_listed",
            "It is older than the listed Opus release",
        ),
        (
            {"allowed_models": [OPUS_5_5], "follow_new_releases": False},
            "claude-opus-5-6",
            "follow_off",
            "Automatic newer releases are switched off for this agent",
        ),
        (
            {"allowed_models": [OPUS_5_5]},
            "claude-opus-5-7-preview",
            "prerelease",
            "Preview releases are not added automatically",
        ),
        (
            {"denied_models": ["anthropic/claude-opus-5-6"]},
            "claude-opus-5-6",
            "blocked",
            "is blocked for this agent by an admin",
        ),
        (
            {
                "allowed_models": [OPUS_5_5],
                "denied_models": ["anthropic/claude-opus-5-6"],
            },
            "claude-opus-5-7",
            "held_by_block",
            "An earlier Opus release is blocked for this agent",
        ),
    ],
)
def test_refusal_names_effective_models_scope_and_reason(
    world: _World, rules: dict[str, Any], requested: str, reason: str, sentence: str
) -> None:
    pinned = world.model("claude-opus-5-5", "anthropic")
    agent = world.agent(pinned)
    if "allowed_models" in rules:
        rules = {**rules, "allowed_models": [*rules["allowed_models"], str(pinned.id)]}
    world.govern("managed_agents", agent.id, **rules)
    error = _refused(world.service(agent), requested, "anthropic")
    assert error.reason == reason
    assert f"Model '{requested}'" in error.message
    assert sentence in error.message
    assert f"Allowed now: {OPUS_5_5}." in error.message
    assert str(pinned.id) not in error.message
    assert error.allowed_models == (OPUS_5_5,)


def test_first_use_refusal_reaches_the_client_and_the_records(
    world: _World, client: TestClient
) -> None:
    """The refusal is specific on the wire and recorded with its reason."""
    from preloop.services.run_limits import denied_by

    agent = world.agent(world.model("gpt-6.1-sol", "openai-codex"))
    world.govern("managed_agents", agent.id, allowed_models=[SOL_6_1])
    token = world.service(agent).auth_context.token
    response = client.post(
        "/openai/v1/responses",
        headers={"Authorization": f"Bearer {token}"},
        json={"model": "gpt-6-astra", "input": "Hello"},
    )
    assert response.status_code == 403, response.text
    body = response.json()["error"]
    assert body["code"] == "model_not_allowed"
    assert body["reason"] == "not_listed"
    assert body["allowed_models"] == [SOL_6_1]
    (usage,) = crud_api_usage.list_gateway_rows_in_window(
        world.db,
        account_id=world.user.account_id,
        start=datetime.min,
        end=datetime.max,
    )
    assert usage.meta_data["denial_reason"] == "not_listed"
    assert usage.meta_data["denying_scope"] == "managed_agents"
    (row,) = world.audits("model_gateway_request")
    assert row.status == "budget_denied"
    assert row.details["denial_reason"] == "not_listed"
    assert denied_by(row.details) == "model_not_allowed"


def test_model_list_endpoints_show_followed_and_hide_blocked(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned = world.model("gpt-6.1-sol", "openai-codex")
    agent = world.agent(pinned)
    for version in ("6.2", "6.3"):
        world.model(f"gpt-{version}-sol", "openai", api_key=True)
    blocked = "openai/gpt-6.3-sol"
    world.govern(
        "managed_agents", agent.id, allowed_models=[SOL_6_1], denied_models=[blocked]
    )
    service = world.service(agent)
    expected = {SOL_6_1, "openai/gpt-6.2-sol"}
    assert {row["id"] for row in service.list_models()["data"]} == expected
    assert {row["id"] for row in service.list_anthropic_models()["data"]} == expected
    codex = world.agent(pinned)
    world.govern(
        "managed_agents",
        codex.id,
        allowed_models=[SOL_6_1],
        denied_models=["openai/gpt-6.6-sol"],
    )
    monkeypatch.setattr(
        "preloop.services.codex_discovery.fetch_codex_catalog",
        lambda *_args: [
            {"slug": f"gpt-{slug}"}
            for slug in ("6.1-sol", "6.5-sol", "6.6-sol", "6.7-sol", "6-astra")
        ],
    )
    catalog = world.service(codex).list_models(codex_client_version="0.177.1")
    slugs = [entry["slug"] for entry in catalog["models"]]
    assert slugs == ["gpt-6.1-sol", "gpt-6.5-sol"]


@pytest.fixture
def governance(world: _World, client: TestClient) -> tuple[_World, TestClient, str]:
    """An agent's governance endpoint."""
    agent = world.agent(world.model("claude-opus-5-5", "anthropic"))
    return world, client, f"/api/v1/agents/{agent.id}/governance"


def test_governance_put_from_older_client_keeps_new_fields(
    governance: tuple[_World, TestClient, str],
) -> None:
    _world, client, path = governance
    new = {"denied_models": ["anthropic/claude-opus-5-6"], "follow_new_releases": False}
    assert client.put(path, json=new).status_code == 200
    # An older client replaces the config without knowing the new fields.
    saved = client.put(path, json={"allowed_models": [OPUS_5_5]}).json()
    assert saved["config"]["allowed_models"] == [OPUS_5_5]
    assert {key: saved["config"][key] for key in new} == new
    cleared = {"denied_models": [], "follow_new_releases": None}
    saved = client.put(path, json=cleared).json()
    assert {key: saved["config"][key] for key in cleared} == cleared


def test_model_rules_are_not_saved_over_somebody_elses_change(
    governance: tuple[_World, TestClient, str],
) -> None:
    _world, client, path = governance
    opened = client.put(path, json={"allowed_models": [OPUS_5_5]}).json()
    # One person turns newer releases off while another has the page open.
    switched = client.put(
        path,
        params={"expected_revision": opened["revision"]},
        json={**opened["config"], "follow_new_releases": False},
    )
    assert switched.status_code == 200
    assert switched.json()["revision"] != opened["revision"]
    assert switched.json()["follow_new_releases_effective"] is False

    def save(revision: str, change: dict[str, Any]) -> Response:
        return client.put(path, params={"expected_revision": revision}, json=change)

    for late in (
        {**opened["config"], "native_tool_approvals": "off"},
        {"denied_models": ["anthropic/claude-opus-5-6"]},
        {"follow_new_releases": True},
    ):
        assert save(opened["revision"], late).status_code == 409
    stored = client.get(path).json()
    assert stored["config"] == switched.json()["config"]
    assert stored["revision"] == switched.json()["revision"]
    # Read again, the other change is saved and the switch stays off.
    saved = save(stored["revision"], {"denied_models": [OPUS_5_5]})
    assert saved.status_code == 200
    assert saved.json()["config"]["denied_models"] == [OPUS_5_5]
    assert saved.json()["config"]["follow_new_releases"] is False


def test_governance_reports_model_access(
    governance: tuple[_World, TestClient, str],
) -> None:
    world, client, path = governance
    world.model("claude-opus-5-6", "anthropic", api_key=True)
    world.model("claude-opus-5-7", "anthropic", api_key=True)
    before = client.get(path).json()
    assert before["follow_new_releases_effective"] is True
    assert [row["state"] for row in before["model_access"]] == ["configured"]
    rules = {
        "allowed_models": [OPUS_5_5],
        "denied_models": ["anthropic/claude-opus-5-7"],
    }
    rows = client.put(path, json=rules).json()["model_access"]
    assert {row["alias"]: (row["state"], row["via_entry"]) for row in rows} == {
        OPUS_5_5: ("listed", None),
        "anthropic/claude-opus-5-6": ("newer_release", OPUS_5_5),
        "anthropic/claude-opus-5-7": ("blocked", None),
    }


def test_policy_change_is_audited(
    governance: tuple[_World, TestClient, str],
) -> None:
    world, client, path = governance
    client.put(path, json={"allowed_models": [OPUS_5_5]})
    client.put(path, json={"allowed_models": [OPUS_5_5]})
    defaults = "/api/v1/account/governance-defaults"
    saved = client.put(defaults, json={"follow_new_releases": False}).json()
    assert saved["defaults"]["follow_new_releases"] is False
    changes = [
        row.details
        for row in world.audits("configuration_change")
        if row.details["action"] == "agent_model_policy_changed"
    ]
    assert len(changes) == 2
    by_subject = {row["new_value"]["subject_type"]: row for row in changes}
    assert by_subject["managed_agents"]["new_value"]["allowed_models"] == [OPUS_5_5]
    assert by_subject["account_defaults"]["new_value"]["follow_new_releases"] is False


def test_flow_pinned_model_is_never_moved(world: _World) -> None:
    """A flow's bound row is served even when a newer release exists."""
    pinned = world.model("gpt-6.1-sol", "openai", api_key=True)
    world.model("gpt-6.2-sol", "openai", api_key=True)
    service = world.service(None, {"ai_model_id": str(pinned.id)})
    assert service._resolve_requested_model(None, provider="openai").id == pinned.id
    world.govern("flows", uuid4(), allowed_models=[str(pinned.id)])
    assert _served(service, str(pinned.id), "openai").id == pinned.id


def test_flow_credential_never_registers_a_release(world: _World) -> None:
    world.model("claude-opus-5-5", "anthropic")
    execution = {"flow_id": str(uuid4()), "flow_execution_id": str(uuid4())}
    principal = {"type": "flow_execution", "id": execution["flow_execution_id"]}
    service = world.service(None, {**execution, "runtime_principal": principal})
    with pytest.raises(ModelGatewayAPIError) as caught:
        service._resolve_requested_model("claude-opus-5-6", provider="anthropic")
    assert caught.value.status_code == 404
    assert world.identifiers() == {"claude-opus-5-5"}


def test_stored_lists_are_never_rewritten(world: _World) -> None:
    agent = world.agent(world.model("claude-opus-5-5", "anthropic"))
    world.govern("managed_agents", agent.id, allowed_models=[OPUS_5_5])
    _served(world.service(agent), "claude-opus-5-6", "anthropic")
    account = crud_account.get(world.db, id=world.user.account_id)
    stored = get_subject_governance(
        account.meta_data, subject_type="managed_agents", subject_id=str(agent.id)
    )
    assert stored["allowed_models"] == [OPUS_5_5]
    context = world.service(agent).auth_context
    assert model_gateway_auth.collect_subject_model_policies(world.db, context)
