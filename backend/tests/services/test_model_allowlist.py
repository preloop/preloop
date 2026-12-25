"""Unit tests for allowlist entry resolution shared by the gateway and console."""

import json
from pathlib import Path

import pytest

from preloop.models.crud import crud_ai_model
from preloop.services.model_allowlist import (
    _SCOPE_WORDS,
    REASON_BLOCKED,
    REASON_NOT_LISTED,
    ModelScopePolicy,
    allowlist_entry_matches_model,
    allowlist_permits_model,
    format_model_not_allowed_detail,
    is_model_not_allowed_detail,
    normalize_allowed_models,
    release_floor,
    requested_model_label,
    resolve_allowed_model_ids,
)
from preloop.services.model_release import parse_release


def _model(db_session, test_user, **overrides):
    obj_in = {
        "name": "Alpha Chat",
        "provider_name": "acme",
        "model_identifier": "alpha-chat",
        "meta_data": {"gateway": {"enabled": True}},
    }
    obj_in.update(overrides)
    return crud_ai_model.create_with_account(
        db=db_session, obj_in=obj_in, account_id=test_user.account_id
    )


def test_normalize_allowed_models_trims_and_dedupes():
    assert normalize_allowed_models([" a ", "", "b", "a"]) == ["a", "b"]
    assert normalize_allowed_models(None) == []


def test_normalize_allowed_models_drops_non_strings():
    """JSON null/numbers must not stringify into deny-all entries."""
    assert normalize_allowed_models([None, 3, "", " a ", "a"]) == ["a"]
    assert normalize_allowed_models([None]) == []


def test_entry_matches_by_name_id_and_every_alias_spelling(db_session, test_user):
    model = _model(db_session, test_user)
    assert allowlist_entry_matches_model("alpha chat", model)
    assert allowlist_entry_matches_model(str(model.id).upper(), model)
    assert allowlist_entry_matches_model("acme/alpha-chat", model)
    assert allowlist_entry_matches_model("alpha-chat", model)
    assert not allowlist_entry_matches_model("Beta Flash", model)
    assert not allowlist_entry_matches_model("", model)


def test_resolve_allowed_model_ids_maps_entries_onto_inventory(db_session, test_user):
    alpha = _model(db_session, test_user)
    beta = _model(
        db_session,
        test_user,
        name="Beta Flash",
        provider_name="other",
        model_identifier="beta-flash",
    )
    other = _model(
        db_session,
        test_user,
        name="Other",
        provider_name="openai",
        model_identifier="gpt-5",
    )
    inventory = [alpha, beta, other]

    resolved = resolve_allowed_model_ids(
        ["Beta Flash", "Alpha Chat", "typo"], inventory
    )

    assert resolved == {str(alpha.id), str(beta.id)}
    assert resolve_allowed_model_ids([], inventory) == set()


def test_allowlist_permits_model_semantics(db_session, test_user):
    model = _model(db_session, test_user)
    assert allowlist_permits_model([], model)
    assert allowlist_permits_model([None], model)
    assert allowlist_permits_model(["Alpha Chat"], model)
    assert allowlist_permits_model(
        ["legacy-spelling"], model, requested_spellings={"legacy-spelling"}
    )
    assert not allowlist_permits_model(["Beta Flash"], model)


def test_requested_model_label_prefers_wire_string_then_alias(db_session, test_user):
    model = _model(db_session, test_user)
    assert requested_model_label(model, " vendor/alpha-chat ") == "vendor/alpha-chat"
    assert requested_model_label(model, None) == "acme/alpha-chat"
    direct = _model(db_session, test_user, name="Direct", meta_data={})
    assert requested_model_label(direct, "") == "alpha-chat"


def test_format_model_not_allowed_detail_lists_at_most_five_entries():
    detail = format_model_not_allowed_detail(
        "vendor/alpha-chat", ["Beta Flash", "Alpha Chat"]
    )
    assert detail == (
        "Model 'vendor/alpha-chat' is not in this agent's allowed models. "
        "Allowed now: Beta Flash, Alpha Chat. An admin can allow it under "
        "Models & spend in the Preloop console."
    )
    assert is_model_not_allowed_detail(detail)
    assert not is_model_not_allowed_detail("Model gateway budget exceeded")
    # Rows recorded before the wording changed still classify.
    assert is_model_not_allowed_detail(
        "Model 'x' is not in this agent's allowed models (a, b). Pick an "
        "allowed model or edit the applicable governance policy."
    )

    long_detail = format_model_not_allowed_detail("x", [f"m{i}" for i in range(7)])
    assert "m0, m1, m2, m3, m4 (+2 more)" in long_detail
    assert "m5" not in long_detail


def test_release_floor_rules() -> None:
    """The newest older-or-equal release of the family is the floor."""
    allowed = [
        "claude-fable-5",
        "anthropic/claude-fable-5-1-20261001",
        "anthropic/claude-opus-5-5",
    ]

    def floor(identifier: str) -> str | None:
        release = parse_release("anthropic", identifier)
        assert release is not None
        return release_floor(release, allowed)

    assert floor("claude-fable-5-2[1m]") == "anthropic/claude-fable-5-1-20261001"
    assert floor("claude-opus-5-5-20261101") == "anthropic/claude-opus-5-5"
    assert floor("claude-opus-5-1") is None
    assert floor("claude-sonnet-5-5") is None


def test_the_console_reads_the_same_refusals():
    """The console tests its own check against this list of texts."""
    path = (
        Path(__file__).parents[3] / "frontend/src/utils/model-refusal-details.test.json"
    )
    if not path.parent.is_dir():
        pytest.skip("The frontend is not part of this checkout.")
    texts = json.loads(path.read_text())
    assert all(is_model_not_allowed_detail(text) for text in texts["refused"])
    assert not any(is_model_not_allowed_detail(text) for text in texts["other"])
    written = {
        format_model_not_allowed_detail(
            "example",
            ["other"],
            reason=reason,
            policy=ModelScopePolicy(scope_type=scope, allowed=("other",)),
        )
        for scope in _SCOPE_WORDS
        for reason in (REASON_BLOCKED, REASON_NOT_LISTED)
    }
    assert written <= set(texts["refused"])
