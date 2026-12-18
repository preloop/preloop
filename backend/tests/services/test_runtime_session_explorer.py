"""Unit tests for the runtime session explorer service."""

import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from preloop.models.crud.agent_control_command import SessionNoteSummary
from preloop.services import runtime_session_explorer as rse_mod
from preloop.services.analytics_history import AnalyticsHistoryWindow
from preloop.services.runtime_session_explorer import (
    INTERACTION_SUMMARY_ATTEMPT_TIMEOUT_SECONDS,
    MAX_TITLES_PER_LIST_REQUEST,
    RuntimeSessionExplorerService,
)


def _make_summary_row(**overrides):
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    row = {
        "id": str(uuid.uuid4()),
        "account_id": str(uuid.uuid4()),
        "session_source_type": "managed_agent",
        "session_source_id": "src-1",
        "session_reference": "ref-1",
        "runtime_principal_type": "user",
        "runtime_principal_id": "p-1",
        "runtime_principal_name": "Alice",
        "title": "My session",
        "summary": None,
        "summary_updated_at": None,
        "summary_failure_reason": None,
        "started_at": now,
        "last_activity_at": now,
        "ended_at": None,
        "flow_id": None,
        "flow_name": None,
        "flow_execution_id": None,
        "latest_model_alias": "gpt-5",
        "latest_provider_name": "openai",
        "is_active_now": False,
        "activity_status": "idle",
        "total_requests": 3,
        "successful_requests": 3,
        "failed_requests": 0,
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
        "estimated_cost": 0.0123,
        "last_request_at": now,
    }
    row.update(overrides)
    return row


def _make_account():
    account = MagicMock()
    account.id = uuid.uuid4()
    return account


@pytest.fixture
def service():
    return RuntimeSessionExplorerService(db=MagicMock())


# --- _normalize_period -----------------------------------------------------


def test_normalize_period_defaults_to_last_30_days():
    start, end = RuntimeSessionExplorerService._normalize_period(None, None)
    assert end.tzinfo == timezone.utc
    assert (end - start).days == 30


def test_normalize_period_adds_utc_to_naive_datetimes():
    naive_start = datetime(2026, 1, 1, 0, 0)
    naive_end = datetime(2026, 1, 10, 0, 0)
    start, end = RuntimeSessionExplorerService._normalize_period(naive_start, naive_end)
    assert start.tzinfo == timezone.utc
    assert end.tzinfo == timezone.utc


# --- _summary_row_to_schema ------------------------------------------------


def test_summary_row_to_schema_maps_token_usage():
    summary = RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())
    assert summary.token_usage.prompt_tokens == 100
    assert summary.token_usage.completion_tokens == 50
    assert summary.token_usage.total_tokens == 150
    assert summary.estimated_cost == pytest.approx(0.0123)
    assert summary.latest_model_alias == "gpt-5"


def test_summary_keeps_an_upstream_cost_refusal() -> None:
    """A later grant cannot restore a refused source amount."""
    summary = RuntimeSessionExplorerService._summary_row_to_schema(
        _make_summary_row(cost_withheld=True)
    ).with_cost_visibility(can_view_cost=True)
    assert summary.cost_withheld and not summary.cost_is_known
    assert summary.estimated_cost is None


def test_summary_row_to_schema_surfaces_the_legal_hold():
    """A held session has to read as held in the API response (#650)."""
    held = RuntimeSessionExplorerService._summary_row_to_schema(
        _make_summary_row(legal_hold=True)
    )
    unheld = RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())

    assert held.legal_hold is True
    assert unheld.legal_hold is False


# --- _message_content_to_text ----------------------------------------------


def test_message_content_to_text_none():
    assert RuntimeSessionExplorerService._message_content_to_text(None) == ""


def test_message_content_to_text_plain_string():
    assert RuntimeSessionExplorerService._message_content_to_text("  hi  ") == "hi"


def test_message_content_to_text_list_of_strings_and_dicts():
    value = ["one", {"text": "two"}, {"content": "three"}, 42]
    result = RuntimeSessionExplorerService._message_content_to_text(value)
    assert "one" in result and "two" in result and "three" in result


def test_message_content_to_text_other_type():
    assert RuntimeSessionExplorerService._message_content_to_text(42) == "42"


# --- _extract_request_messages ---------------------------------------------


def test_extract_request_messages_from_request_messages():
    payload = {
        "request": {
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hello"},
            ]
        }
    }
    messages = RuntimeSessionExplorerService._extract_request_messages(payload)
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[1]["text"] == "hello"


def test_extract_request_messages_falls_back_to_conversation_preview():
    payload = {
        "request": {},
        "conversation_preview": {
            "messages": [
                {"source": "user", "text": "preview text"},
                {"role": "assistant", "text": ""},  # empty, skipped
            ]
        },
    }
    messages = RuntimeSessionExplorerService._extract_request_messages(payload)
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert messages[0]["text"] == "preview text"


def test_extract_request_messages_empty_payload():
    assert RuntimeSessionExplorerService._extract_request_messages({}) == []


# --- _local_interaction_summary --------------------------------------------


def test_local_interaction_summary_low_risk():
    payload = {
        "model_alias": "gpt-5",
        "endpoint_kind": "responses",
        "outcome": "success",
        "status_code": 200,
        "total_tokens": 10,
        "request": {"messages": [{"role": "user", "content": "do the thing"}]},
    }
    summary = RuntimeSessionExplorerService._local_interaction_summary(
        event_id="e1", payload=payload
    )
    assert summary.risk_level == "low"
    assert summary.generated_by == "local"
    assert any("do the thing" in p for p in summary.key_points)
    assert summary.next_action is None


def test_local_interaction_summary_high_risk_on_error():
    payload = {
        "model_alias": "gpt-5",
        "outcome": "error",
        "status_code": 500,
    }
    summary = RuntimeSessionExplorerService._local_interaction_summary(
        event_id="e2", payload=payload
    )
    assert summary.risk_level == "high"
    assert summary.next_action == "Inspect raw payload."


# --- _to_litellm_model -----------------------------------------------------


def test_to_litellm_model_maps_provider_prefix():
    model = MagicMock()
    model.provider_name = "google"
    model.model_identifier = "gemini-2.0"
    assert RuntimeSessionExplorerService._to_litellm_model(model) == "gemini/gemini-2.0"


def test_to_litellm_model_keeps_slashed_identifier():
    model = MagicMock()
    model.provider_name = "openai"
    model.model_identifier = "openai/gpt-5"
    assert RuntimeSessionExplorerService._to_litellm_model(model) == "openai/gpt-5"


def test_to_litellm_model_unknown_provider_passthrough():
    model = MagicMock()
    model.provider_name = "customcorp"
    model.model_identifier = "model-x"
    model.api_endpoint = ""
    assert (
        RuntimeSessionExplorerService._to_litellm_model(model) == "customcorp/model-x"
    )


def test_to_litellm_model_unknown_provider_with_endpoint_is_openai_compatible():
    # Unknown providers that carry their own endpoint (imported custom
    # OpenAI-compatible providers) route via litellm's generic openai adapter.
    model = MagicMock()
    model.provider_name = "customcorp"
    model.model_identifier = "model-x"
    model.api_endpoint = "https://api.customcorp.example/v1"
    assert RuntimeSessionExplorerService._to_litellm_model(model) == "openai/model-x"


# --- timestamp / scalar parsers --------------------------------------------


def test_parse_timestamp_handles_z_suffix():
    result = RuntimeSessionExplorerService._parse_timestamp("2026-01-01T00:00:00Z")
    assert result.tzinfo is not None


def test_parse_timestamp_invalid_returns_none():
    assert RuntimeSessionExplorerService._parse_timestamp("not-a-date") is None
    assert RuntimeSessionExplorerService._parse_timestamp(None) is None


def test_normalize_timestamp_adds_utc():
    naive = datetime(2026, 1, 1)
    assert RuntimeSessionExplorerService._normalize_timestamp(naive).tzinfo == (
        timezone.utc
    )


def test_parse_optional_int_and_float():
    assert RuntimeSessionExplorerService._parse_optional_int("5") == 5
    assert RuntimeSessionExplorerService._parse_optional_int("") is None
    assert RuntimeSessionExplorerService._parse_optional_int("x") is None
    assert RuntimeSessionExplorerService._parse_optional_float("1.5") == 1.5
    assert RuntimeSessionExplorerService._parse_optional_float(None) is None


def test_parse_bool_variants():
    assert RuntimeSessionExplorerService._parse_bool(True) is True
    assert RuntimeSessionExplorerService._parse_bool("true") is True
    assert RuntimeSessionExplorerService._parse_bool("FALSE") is False
    assert RuntimeSessionExplorerService._parse_bool(1) is True


# --- _session_needs_title --------------------------------------------------


def test_session_needs_title_when_missing():
    assert (
        RuntimeSessionExplorerService._session_needs_title(
            {"title": "", "first_prompt": "Build a parser"}
        )
        is True
    )


def test_session_keeps_title_when_request_count_grows() -> None:
    row = {
        "title": "t",
        "total_requests": 200,
        "title_request_count": 0,
    }
    assert RuntimeSessionExplorerService._session_needs_title(row) is False


def test_session_does_not_need_title_when_fresh():
    row = {"title": "t", "total_requests": 2, "title_request_count": 1}
    assert RuntimeSessionExplorerService._session_needs_title(row) is False


# --- schedule_missing_session_titles ---------------------------------------


def test_schedule_titles_noop_without_background_tasks(service):
    # No background_tasks means the hot path makes no scheduling call.
    service.schedule_missing_session_titles(
        account_id="a", rows=[{"id": "1", "title": ""}], background_tasks=None
    )


def test_schedule_titles_adds_bounded_task(service):
    rows = [
        {
            "id": str(i),
            "title": "",
            "first_prompt": "Build a parser",
            "total_requests": 0,
            "title_request_count": None,
        }
        for i in range(MAX_TITLES_PER_LIST_REQUEST + 5)
    ]
    bg = MagicMock()
    service.schedule_missing_session_titles(
        account_id="acct", rows=rows, background_tasks=bg
    )
    bg.add_task.assert_called_once()
    kwargs = bg.add_task.call_args.kwargs
    assert len(kwargs["session_ids"]) == MAX_TITLES_PER_LIST_REQUEST


def test_schedule_titles_skips_when_all_titled(service):
    rows = [{"id": "1", "title": "t", "total_requests": 1, "title_request_count": 1}]
    bg = MagicMock()
    service.schedule_missing_session_titles(
        account_id="acct", rows=rows, background_tasks=bg
    )
    bg.add_task.assert_not_called()


# --- _run_title_generation -------------------------------------------------


def test_run_title_generation_noop_when_service_unavailable():
    # Plugin manager raising must be swallowed.
    with patch("preloop.plugins.base.get_plugin_manager", side_effect=Exception):
        RuntimeSessionExplorerService._run_title_generation(
            account_id="a", session_ids=["s1"]
        )


def test_run_title_generation_only_submits_to_scheduler():
    schedule = MagicMock()
    pm = MagicMock()
    pm.get_service.return_value = schedule
    with (
        patch("preloop.plugins.base.get_plugin_manager", return_value=pm),
        patch("preloop.models.db.session.get_session_factory") as factory,
        patch(
            "preloop.models.crud.session_discovery.reserve_initial_titles",
            return_value=["s1", "s2"],
        ) as reserve,
    ):
        RuntimeSessionExplorerService._run_title_generation(
            account_id="acct", session_ids=["s1", "s2"]
        )
    pm.get_service.assert_called_once_with("session_title_scheduler")
    schedule.assert_called_once_with(account_id="acct", session_ids=["s1", "s2"])
    factory.assert_called_once()
    reserve.assert_called_once()


def test_run_title_generation_skips_old_plugins_without_scheduler():
    pm = MagicMock()
    pm.get_service.return_value = None
    with (
        patch("preloop.plugins.base.get_plugin_manager", return_value=pm),
        patch("preloop.models.db.session.get_session_factory") as factory,
        patch(
            "preloop.models.crud.session_discovery.reserve_initial_titles",
            return_value=["s1", "s2"],
        ) as reserve,
    ):
        RuntimeSessionExplorerService._run_title_generation(
            account_id="a", session_ids=["s"]
        )
    pm.get_service.assert_called_once_with("session_title_scheduler")
    factory.assert_not_called()


def test_run_title_generation_swallows_scheduler_failure():
    pm = MagicMock()
    pm.get_service.return_value.side_effect = RuntimeError("scheduler stopped")
    with patch("preloop.plugins.base.get_plugin_manager", return_value=pm):
        RuntimeSessionExplorerService._run_title_generation(
            account_id="a", session_ids=["s"]
        )


# --- _attach_optimization_badges -------------------------------------------


def test_attach_optimization_badges_sets_scores(service):
    account = _make_account()
    item = RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())
    cached_row = MagicMock()
    cached_row.runtime_session_id = item.id
    cached_row.response = {
        "waste_score": 42,
        "potential_savings_tokens": 1000,
        "potential_savings_usd": 0.5,
    }
    with patch.object(
        rse_mod.crud_runtime_session_optimization_result,
        "list_for_sessions",
        return_value=[cached_row],
    ):
        service._attach_optimization_badges(
            account=account, items=[item], history_window=AnalyticsHistoryWindow(None)
        )
    assert item.optimization_waste_score == 42
    assert item.optimization_potential_savings_tokens == 1000
    assert item.optimization_potential_savings_usd == 0.5


def test_attach_optimization_badges_empty_items_noop(service):
    # Should not touch the DB when there is nothing to badge.
    with patch.object(
        rse_mod.crud_runtime_session_optimization_result, "list_for_sessions"
    ) as lookup:
        service._attach_optimization_badges(
            account=_make_account(),
            items=[],
            history_window=AnalyticsHistoryWindow(None),
        )
    lookup.assert_not_called()


def test_attach_optimization_badges_swallows_db_error(service):
    from sqlalchemy.exc import SQLAlchemyError

    item = RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())
    with patch.object(
        rse_mod.crud_runtime_session_optimization_result,
        "list_for_sessions",
        side_effect=SQLAlchemyError("boom"),
    ):
        service._attach_optimization_badges(
            account=_make_account(),
            items=[item],
            history_window=AnalyticsHistoryWindow(None),
        )
    # No badge applied, no exception raised.
    assert item.optimization_waste_score is None


# --- _attach_note_badges ---------------------------------------------------


def test_attach_note_badges_sets_count_and_newest_author(service):
    account = _make_account()
    item = RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())
    noted_at = datetime(2026, 1, 1, 12, 30, tzinfo=timezone.utc)
    summary = SessionNoteSummary(
        note_count=3,
        latest_author_display="Reviewer",
        latest_author_auth_method="agent",
        latest_note_at=noted_at,
    )
    with patch.object(
        rse_mod.crud_agent_control_command,
        "note_summaries_for_sessions",
        return_value={item.id: summary},
    ):
        service._attach_note_badges(account=account, items=[item])
    assert item.note_count == 3
    assert item.latest_note_author_display == "Reviewer"
    assert item.latest_note_author_auth_method == "agent"
    assert item.latest_note_at == noted_at


def test_attach_note_badges_leaves_a_session_without_notes_blank(service):
    item = RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())
    with patch.object(
        rse_mod.crud_agent_control_command,
        "note_summaries_for_sessions",
        return_value={},
    ):
        service._attach_note_badges(account=_make_account(), items=[item])
    assert item.note_count == 0
    assert item.latest_note_author_display is None
    assert item.latest_note_author_auth_method is None
    assert item.latest_note_at is None


def test_attach_note_badges_reads_the_whole_page_in_one_query(service):
    """One lookup per page, never one per row: the console renders fifty."""
    items = [
        RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())
        for _ in range(5)
    ]
    with patch.object(
        rse_mod.crud_agent_control_command,
        "note_summaries_for_sessions",
        return_value={},
    ) as lookup:
        service._attach_note_badges(account=_make_account(), items=items)
    assert lookup.call_count == 1
    assert lookup.call_args.kwargs["runtime_session_ids"] == [item.id for item in items]


def test_attach_note_badges_empty_items_noop(service):
    with patch.object(
        rse_mod.crud_agent_control_command, "note_summaries_for_sessions"
    ) as lookup:
        service._attach_note_badges(account=_make_account(), items=[])
    lookup.assert_not_called()


def test_attach_note_badges_swallows_db_error(service):
    from sqlalchemy.exc import SQLAlchemyError

    item = RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())
    with patch.object(
        rse_mod.crud_agent_control_command,
        "note_summaries_for_sessions",
        side_effect=SQLAlchemyError("boom"),
    ):
        service._attach_note_badges(account=_make_account(), items=[item])
    assert item.note_count == 0


# --- get_account_session_detail / 404 paths --------------------------------


def test_get_account_session_detail_raises_404(service):
    with patch.object(
        rse_mod.crud_runtime_session,
        "get_account_session_summary",
        return_value=None,
    ):
        with pytest.raises(HTTPException) as exc:
            service.get_account_session_detail(
                can_view_cost=True,
                account=_make_account(),
                runtime_session_id="missing",
            )
    assert exc.value.status_code == 404


def test_get_account_session_detail_returns_response(service):
    row = _make_summary_row()
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session_summary",
            return_value=row,
        ),
        patch.object(
            rse_mod.crud_api_usage, "get_gateway_usage_by_model", return_value=[]
        ),
    ):
        response = service.get_account_session_detail(
            can_view_cost=True, account=_make_account(), runtime_session_id=row["id"]
        )
    assert response.session.id == row["id"]
    assert response.usage_by_model == []


def test_session_detail_attaches_pending_approvals_like_the_list(service):
    row = _make_summary_row()

    def attach(*, account, items, session_ids):
        assert session_ids == [row["id"]]
        items[0].pending_approval_count = 1

    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session_summary",
            return_value=row,
        ),
        patch.object(
            rse_mod.crud_api_usage, "get_gateway_usage_by_model", return_value=[]
        ),
        patch.object(
            service, "_attach_pending_approval_counts", side_effect=attach
        ) as attached,
    ):
        response = service.get_account_session_detail(
            can_view_cost=True, account=_make_account(), runtime_session_id=row["id"]
        )
    attached.assert_called_once()
    assert response.session.pending_approval_count == 1


def test_get_account_session_interactions_raises_404(service):
    with patch.object(
        rse_mod.crud_runtime_session,
        "get_account_session_summary",
        return_value=None,
    ):
        with pytest.raises(HTTPException) as exc:
            service.get_account_session_interactions(
                can_view_cost=True,
                account=_make_account(),
                runtime_session_id="missing",
            )
    assert exc.value.status_code == 404


# --- get_account_session_summary_insight -----------------------------------


def test_summary_insight_low_risk(service):
    row = _make_summary_row(failed_requests=0, estimated_cost=0.0)
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session_summary",
            return_value=row,
        ),
        patch.object(
            rse_mod.crud_ai_model, "get_default_active_model", return_value=None
        ),
    ):
        insight = service.get_account_session_summary_insight(
            can_view_cost=True, account=_make_account(), runtime_session_id=row["id"]
        )
    assert insight.risk_level == "low"
    assert insight.generated_by == "local"
    assert insight.fast_model_name is None


def test_summary_insight_high_risk_on_failures(service):
    row = _make_summary_row(failed_requests=2)
    model = MagicMock()
    model.name = "fast-model"
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session_summary",
            return_value=row,
        ),
        patch.object(
            rse_mod.crud_ai_model, "get_default_active_model", return_value=model
        ),
    ):
        insight = service.get_account_session_summary_insight(
            can_view_cost=True, account=_make_account(), runtime_session_id=row["id"]
        )
    assert insight.risk_level == "high"
    assert insight.fast_model_name == "fast-model"
    assert insight.next_action == "Review failed request details."


def test_summary_insight_medium_risk_on_high_cost(service):
    row = _make_summary_row(failed_requests=0, estimated_cost=5.0)
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session_summary",
            return_value=row,
        ),
        patch.object(
            rse_mod.crud_ai_model, "get_default_active_model", return_value=None
        ),
    ):
        insight = service.get_account_session_summary_insight(
            can_view_cost=True, account=_make_account(), runtime_session_id=row["id"]
        )
    assert insight.risk_level == "medium"


def test_summary_insight_raises_404(service):
    with patch.object(
        rse_mod.crud_runtime_session,
        "get_account_session_summary",
        return_value=None,
    ):
        with pytest.raises(HTTPException) as exc:
            service.get_account_session_summary_insight(
                can_view_cost=True,
                account=_make_account(),
                runtime_session_id="missing",
            )
    assert exc.value.status_code == 404


# --- _call_interaction_summary_model ---------------------------------------


def _make_ai_model():
    model = MagicMock()
    model.provider_name = "openai"
    model.model_identifier = "gpt-5"
    model.api_key = "sk-test"
    model.api_endpoint = None
    model.name = "GPT-5"
    return model


def test_call_interaction_summary_model_parses_json(service):
    model = _make_ai_model()
    payload = {"request": {"messages": [{"role": "user", "content": "hi"}]}}
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[
        0
    ].message.content = '{"title": "T", "summary": "S", "risk_level": "low"}'
    with patch.object(rse_mod.litellm, "completion", return_value=completion):
        result = service._call_interaction_summary_model(
            model, {"api_key": "sk-test"}, payload=payload
        )
    assert result["title"] == "T"


def test_call_interaction_summary_model_strips_code_fence(service):
    model = _make_ai_model()
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[
        0
    ].message.content = '```json\n{"title": "T", "summary": "S"}\n```'
    with patch.object(rse_mod.litellm, "completion", return_value=completion):
        result = service._call_interaction_summary_model(
            model, {"api_key": "sk-test"}, payload={}
        )
    assert result["title"] == "T"


def test_call_interaction_summary_model_rejects_non_object(service):
    model = _make_ai_model()
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].message.content = "[1, 2, 3]"
    with patch.object(rse_mod.litellm, "completion", return_value=completion):
        with pytest.raises(ValueError):
            service._call_interaction_summary_model(
                model, {"api_key": "sk-test"}, payload={}
            )


def test_call_interaction_summary_model_bounds_provider_timeout(service):
    model = _make_ai_model()
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].message.content = '{"title": "T", "summary": "S"}'
    with patch.object(
        rse_mod.litellm, "completion", return_value=completion
    ) as mock_completion:
        service._call_interaction_summary_model(
            model, {"api_key": "sk-test"}, payload={}
        )
    kwargs = mock_completion.call_args.kwargs
    assert kwargs["timeout"] == INTERACTION_SUMMARY_ATTEMPT_TIMEOUT_SECONDS
    assert kwargs["num_retries"] == 0


def test_owned_interaction_summary_releases_session_without_preserve(monkeypatch):
    db = MagicMock()
    service = RuntimeSessionExplorerService(db=db, owns_db_session=True)
    model = _make_ai_model()
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].message.content = '{"title": "T", "summary": "S"}'
    reservation = MagicMock()
    reservation.invoke.return_value = completion
    meter = MagicMock()
    meter.applies.return_value = True
    meter.prepare.return_value = reservation
    released: list[tuple] = []

    def _release(session, *args, **kwargs):
        released.append((session, args, kwargs))

    monkeypatch.setattr(
        "preloop.models.db.gateway_session.release_gateway_session", _release
    )
    monkeypatch.setattr(
        "preloop.plugins.get_plugin_manager",
        lambda: MagicMock(get_service=lambda _name: meter),
    )
    monkeypatch.setattr(service, "_to_litellm_model", lambda _model: "openai/gpt-5")
    monkeypatch.setattr(
        rse_mod,
        "build_aux_kwargs",
        lambda _model, _creds, *, call_site_kwargs: dict(call_site_kwargs),
    )
    result = service._call_interaction_summary_model(
        model, {"api_key": "sk-test"}, payload={}, account_id=uuid.uuid4()
    )
    assert result["title"] == "T"
    assert released == [(db, (), {})]
    meter.prepare.assert_called_once()


# --- summarize_account_runtime_session_interaction -------------------------


@pytest.mark.asyncio
async def test_summarize_interaction_raises_404_for_missing_session(service):
    with patch.object(
        rse_mod.crud_runtime_session, "get_account_session", return_value=None
    ):
        with pytest.raises(HTTPException) as exc:
            await service.summarize_account_runtime_session_interaction(
                account=_make_account(),
                runtime_session_id="s",
                activity_id="a",
            )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_summarize_interaction_raises_404_for_missing_activity(service):
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session",
            return_value=MagicMock(),
        ),
        patch.object(
            rse_mod.crud_runtime_session_activity,
            "get_model_gateway_call_for_session",
            return_value=None,
        ),
    ):
        with pytest.raises(HTTPException) as exc:
            await service.summarize_account_runtime_session_interaction(
                account=_make_account(),
                runtime_session_id="s",
                activity_id="a",
            )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_summarize_interaction_returns_local_when_no_model(service):
    activity = MagicMock()
    activity.id = uuid.uuid4()
    activity.metadata_ = {"model_alias": "gpt-5", "outcome": "success"}
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session",
            return_value=MagicMock(),
        ),
        patch.object(
            rse_mod.crud_runtime_session_activity,
            "get_model_gateway_call_for_session",
            return_value=activity,
        ),
        patch.object(
            rse_mod.crud_ai_model, "get_default_active_model", return_value=None
        ),
    ):
        result = await service.summarize_account_runtime_session_interaction(
            account=_make_account(),
            runtime_session_id="s",
            activity_id=str(activity.id),
        )
    assert result.generated_by == "local"


@pytest.mark.asyncio
async def test_summarize_interaction_returns_model_summary(service):
    activity = MagicMock()
    activity.id = uuid.uuid4()
    activity.metadata_ = {"model_alias": "gpt-5", "outcome": "success"}
    model = _make_ai_model()
    generated = {
        "title": "Generated title",
        "summary": "Generated summary",
        "key_points": ["a", "b"],
        "risk_level": "low",
        "next_action": "Do nothing",
    }
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session",
            return_value=MagicMock(),
        ),
        patch.object(
            rse_mod.crud_runtime_session_activity,
            "get_model_gateway_call_for_session",
            return_value=activity,
        ),
        patch.object(
            rse_mod.crud_ai_model, "get_default_active_model", return_value=model
        ),
        patch.object(
            service, "_call_interaction_summary_model", return_value=generated
        ),
    ):
        result = await service.summarize_account_runtime_session_interaction(
            account=_make_account(),
            runtime_session_id="s",
            activity_id=str(activity.id),
        )
    assert result.generated_by == "model"
    assert result.title == "Generated title"
    assert result.model_name == "GPT-5"


@pytest.mark.asyncio
async def test_summarize_interaction_falls_back_on_model_error(service):
    activity = MagicMock()
    activity.id = uuid.uuid4()
    activity.metadata_ = {"model_alias": "gpt-5", "outcome": "success"}
    model = _make_ai_model()
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session",
            return_value=MagicMock(),
        ),
        patch.object(
            rse_mod.crud_runtime_session_activity,
            "get_model_gateway_call_for_session",
            return_value=activity,
        ),
        patch.object(
            rse_mod.crud_ai_model, "get_default_active_model", return_value=model
        ),
        patch.object(
            service,
            "_call_interaction_summary_model",
            side_effect=RuntimeError("llm down"),
        ),
    ):
        result = await service.summarize_account_runtime_session_interaction(
            account=_make_account(),
            runtime_session_id="s",
            activity_id=str(activity.id),
        )
    # Falls back to the local summary but records the model name.
    assert result.generated_by == "local"
    assert result.model_name == "GPT-5"


def test_default_activity_title_for_transcript_messages() -> None:
    """Ingested transcript messages are titled by role in the timeline."""
    from types import SimpleNamespace

    from preloop.services.runtime_session_explorer import _default_activity_title

    def activity(activity_type, role=None):
        return SimpleNamespace(
            activity_type=activity_type,
            metadata_={"role": role} if role else None,
        )

    assert (
        _default_activity_title(activity("transcript_message", "user"))
        == "User message"
    )
    assert (
        _default_activity_title(activity("transcript_message", "assistant"))
        == "Assistant message"
    )
    assert (
        _default_activity_title(activity("transcript_message", "tool_use"))
        == "Tool call"
    )
    assert (
        _default_activity_title(activity("transcript_message")) == "Transcript message"
    )
    assert (
        _default_activity_title(activity("agent_control_message")) == "Operator message"
    )
    assert _default_activity_title(activity("tool_call")) == "Tool call"


@pytest.mark.parametrize(
    "method",
    [
        "list_account_sessions",
        "get_account_session_detail",
        "get_account_session_interactions",
        "get_account_session_activity_timeline",
        "get_account_session_summary_insight",
    ],
)
@pytest.mark.parametrize("first_days", [183, None])
def test_history_policy_is_resolved_once_per_request_and_not_cached(
    service, monkeypatch, method, first_days
):
    from datetime import timedelta
    from types import SimpleNamespace
    from preloop.services import analytics_history

    provider = MagicMock(return_value=first_days)
    monkeypatch.setattr(
        analytics_history,
        "get_plugin_manager",
        lambda: SimpleNamespace(get_service=lambda name: provider),
    )
    now = datetime.now(timezone.utc)
    row = _make_summary_row(started_at=now, last_activity_at=now, last_request_at=now)
    summary = MagicMock(return_value=row)
    badges = MagicMock(return_value=[])
    monkeypatch.setattr(
        rse_mod.crud_runtime_session, "get_account_session_summary", summary
    )
    monkeypatch.setattr(
        rse_mod.crud_runtime_session,
        "list_account_sessions",
        MagicMock(return_value={"items": [row], "total": 1}),
    )
    monkeypatch.setattr(
        rse_mod.crud_runtime_session_optimization_result, "list_for_sessions", badges
    )
    monkeypatch.setattr(
        rse_mod.crud_api_usage, "get_gateway_usage_by_model", MagicMock(return_value=[])
    )
    monkeypatch.setattr(
        rse_mod.crud_gateway_usage_search_document,
        "search_account_documents",
        MagicMock(return_value={"items": [], "total": 0}),
    )
    monkeypatch.setattr(
        rse_mod.crud_ai_model, "get_default_active_model", MagicMock(return_value=None)
    )
    monkeypatch.setattr(service, "schedule_missing_session_titles", MagicMock())
    monkeypatch.setattr(service, "_build_activity_timeline", MagicMock(return_value=[]))
    account = _make_account()
    kwargs = {"account": account}
    if method != "list_account_sessions":
        kwargs["can_view_cost"] = True
        kwargs["runtime_session_id"] = row["id"]
    read = getattr(service, method)

    def read_bracketed() -> tuple[datetime, datetime]:
        """Run one read and return the wall-clock instants just before and after.

        The service derives its cutoff from the real clock during the read, so
        asserting against these bounds holds however slow the runner is.
        """
        before = datetime.now(timezone.utc)
        read(**kwargs)
        return before, datetime.now(timezone.utc)

    before, after = read_bracketed()
    assert provider.call_count == 1
    lookup = badges if method == "list_account_sessions" else summary
    first_cutoff = lookup.call_args.kwargs["start_date"]
    if first_days is None:
        assert first_cutoff is None
    else:
        window = timedelta(days=first_days)
        assert before - window <= first_cutoff <= after - window

    # Reusing the Account and service for a later request must see a plan change.
    provider.return_value = 730
    before, after = read_bracketed()
    assert provider.call_count == 2
    next_cutoff = lookup.call_args.kwargs["start_date"]
    window = timedelta(days=730)
    assert before - window <= next_cutoff <= after - window


def test_session_detail_links_its_managed_principal_and_flow(
    service: RuntimeSessionExplorerService,
) -> None:
    """A managed principal id resolves even without a source-key match."""
    from types import SimpleNamespace

    agent_id = str(uuid.uuid4())
    row = _make_summary_row(
        runtime_principal_type="managed_agent",
        runtime_principal_id=agent_id,
        flow_id=str(uuid.uuid4()),
        flow_name="Review flow",
    )
    agent = SimpleNamespace(
        id=agent_id,
        display_name="Review agent",
        agent_kind="codex",
        runtime_session_id=None,
        session_source_type="codex",
        session_source_id="another-source",
    )
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session_summary",
            return_value=row,
        ),
        patch.object(
            rse_mod.crud_api_usage, "get_gateway_usage_by_model", return_value=[]
        ),
        patch.object(
            service,
            "_account_managed_agents",
            return_value=[
                SimpleNamespace(
                    id=str(uuid.uuid4()),
                    display_name="Legacy agent",
                    agent_kind="codex",
                    runtime_session_id=row["id"],
                    session_source_type="codex",
                    session_source_id="legacy",
                ),
                agent,
            ],
        ),
    ):
        detail = service.get_account_session_detail(
            can_view_cost=True, account=_make_account(), runtime_session_id=row["id"]
        )
    assert detail.session.agent_id == agent_id
    assert detail.session.agent_href == f"/console/agents/{agent_id}"
    assert detail.session.flow_href == f"/console/flows/{row['flow_id']}"


# --- _resolve_agent_filters: owner ------------------------------------------


def _managed_agent_row(owner_user_id, source_id, kind="codex"):
    row = MagicMock()
    row.id = uuid.uuid4()
    row.owner_user_id = owner_user_id
    row.session_source_type = "managed_agent"
    row.session_source_id = source_id
    row.display_name = source_id
    row.agent_kind = kind
    return row


def test_resolve_agent_filters_keeps_only_the_owners_agents(service):
    owner = uuid.uuid4()
    agents = [
        _managed_agent_row(owner, "mine"),
        _managed_agent_row(uuid.uuid4(), "theirs"),
        _managed_agent_row(None, "nobody"),
    ]
    with patch.object(service, "_account_managed_agents", return_value=agents):
        principals, source_types = service._resolve_agent_filters(
            account=_make_account(),
            agent=None,
            agent_kind=None,
            owner_user_id=str(owner),
        )

    assert principals == [
        ("managed_agent", "mine"),
        ("managed_agent", str(agents[0].id)),
    ]
    assert source_types is None


def test_resolve_agent_filters_owner_without_agents_is_empty_not_unfiltered(
    service,
):
    agents = [_managed_agent_row(uuid.uuid4(), "theirs")]
    with patch.object(service, "_account_managed_agents", return_value=agents):
        principals, source_types = service._resolve_agent_filters(
            account=_make_account(),
            agent=None,
            agent_kind=None,
            owner_user_id=str(uuid.uuid4()),
        )

    assert principals == []
    assert source_types is None


def test_resolve_agent_filters_owner_with_kind_never_widens_to_source_type(
    service,
):
    """A kind filter's source-type match must not undo the owner filter."""
    owner = uuid.uuid4()
    agents = [
        _managed_agent_row(owner, "mine", kind="codex"),
        _managed_agent_row(uuid.uuid4(), "theirs", kind="codex"),
    ]
    with patch.object(service, "_account_managed_agents", return_value=agents):
        principals, source_types = service._resolve_agent_filters(
            account=_make_account(),
            agent=None,
            agent_kind="codex",
            owner_user_id=str(owner),
        )

    assert principals == [
        ("managed_agent", "mine"),
        ("managed_agent", str(agents[0].id)),
    ]
    assert source_types is None


def test_summary_insight_omits_unknown_imported_measurements(
    service: RuntimeSessionExplorerService,
) -> None:
    """Unknown requests and cost are omitted instead of rendered as None or zero."""
    row = _make_summary_row(total_requests=None, cost_is_known=False)
    with (
        patch.object(
            rse_mod.crud_runtime_session,
            "get_account_session_summary",
            return_value=row,
        ),
        patch.object(
            rse_mod.crud_ai_model, "get_default_active_model", return_value=None
        ),
    ):
        insight = service.get_account_session_summary_insight(
            can_view_cost=True, account=_make_account(), runtime_session_id=row["id"]
        )
    assert not any("request" in item or "spend" in item for item in insight.highlights)


def test_summary_row_to_schema_keeps_the_start_directory():
    summary = RuntimeSessionExplorerService._summary_row_to_schema(
        _make_summary_row(cwd="/tmp/later", start_directory="/tmp/example")
    )
    assert summary.start_directory == "/tmp/example"
    assert summary.cwd == "/tmp/later"


def test_child_title_falls_back_to_first_prompt() -> None:
    """A captured child prompt supplies a bounded display title."""
    summary = RuntimeSessionExplorerService._summary_row_to_schema(
        _make_summary_row(
            parent_session_id="parent", title=None, first_prompt="Find\nthe example"
        )
    )
    assert summary.title == "Find the example"


def test_native_child_resume_identity() -> None:
    """A Codex child thread has a native resume id. A Claude agent id names a part of its parent."""
    codex = RuntimeSessionExplorerService._summary_row_to_schema(
        _make_summary_row(
            session_source_type="codex",
            session_source_id="child-thread",
            runtime_principal_id="device",
            parent_session_id="parent",
            start_directory="/work/example",
        )
    )
    assert codex.resume_command == "cd /work/example && codex resume child-thread"
    claude = codex.model_copy(
        update={
            "session_source_type": "claude_code",
            "session_source_id": "device:parent:agent",
        }
    )
    assert claude.resume_command is None


def test_summary_failure_reason_reaches_the_response() -> None:
    reason = "output_budget_exhausted"
    failed = RuntimeSessionExplorerService._summary_row_to_schema(
        _make_summary_row(summary="Earlier work", summary_failure_reason=reason)
    )
    assert failed.summary == "Earlier work"
    assert failed.summary_failure_reason == reason
    assert failed.model_dump(mode="json")["summary_failure_reason"] == reason
    ok = RuntimeSessionExplorerService._summary_row_to_schema(_make_summary_row())
    assert ok.summary_failure_reason is None
