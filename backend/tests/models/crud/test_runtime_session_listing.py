"""Runtime session listing preserves attribution while bounding DB results."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Query, Session

from preloop.models import models
from preloop.models.crud.runtime_session import (
    _latest_gateway_usage_for_sessions,
    crud_runtime_session,
)


@pytest.mark.parametrize("field", ["title", "alias", "runtime_principal_name"])
def test_search_finds_unindexed_session_identity(
    db_session: Session, session_listing_data: dict[str, Any], field: str
) -> None:
    """Title, alias and agent matches do not depend on indexed content (#2424)."""
    data = session_listing_data
    session = data["sessions"]["empty"]
    setattr(session, field, "Example identity needle")
    setattr(data["sessions"]["other"], field, "Example identity needle")
    db_session.flush()
    result = crud_runtime_session.list_account_sessions(
        db_session, account_id=str(data["account"].id), query="IDENTITY needle"
    )
    assert [item["id"] for item in result["items"]] == [str(session.id)]


def test_imported_session_usage_is_not_reported_as_zero_gateway_requests(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """Imported tokens and cost reach list/detail without inventing requests (#2425)."""
    data = session_listing_data
    session = data["sessions"]["empty"]
    usage = data["usage"]("empty")
    usage.action_type = "imported_usage"
    usage.usage_source = "imported"
    usage.cost_basis = "estimated"
    db_session.flush()
    listing = crud_runtime_session.list_account_sessions(
        db_session, account_id=str(data["account"].id)
    )
    summary = crud_runtime_session.get_account_session_summary(
        db_session,
        account_id=str(data["account"].id),
        runtime_session_id=str(session.id),
    )
    listed = next(item for item in listing["items"] if item["id"] == str(session.id))
    for item in (listed, summary):
        assert item["total_tokens"] == 15
        assert item["estimated_cost"] == pytest.approx(0.01)
        assert item["usage_source"] == "imported"
        assert item["total_requests"] is None


@pytest.fixture
def session_listing_data(db_session: Session, create_account: Any) -> dict[str, Any]:
    account = create_account()
    other_account = create_account()
    now = datetime.now(UTC).replace(tzinfo=None)
    flow = models.Flow(
        account_id=account.id,
        name="Example flow",
        prompt_template="Example",
        agent_config={},
    )
    db_session.add(flow)
    db_session.flush()
    execution = models.FlowExecution(flow_id=flow.id)
    db_session.add(execution)
    db_session.flush()
    sessions = {}
    for name in ("direct", "legacy", "empty", "other"):
        session = models.RuntimeSession(
            account_id=other_account.id if name == "other" else account.id,
            session_source_type="flow_execution" if name == "legacy" else "custom",
            session_source_id=str(execution.id) if name == "legacy" else name,
            started_at=now - timedelta(hours=2),
            last_activity_at=now - timedelta(hours=1),
        )
        db_session.add(session)
        sessions[name] = session
    db_session.flush()

    def usage(name: str | None, **kwargs: Any) -> models.ApiUsage:
        row = models.ApiUsage(
            account_id=kwargs.pop("account_id", account.id),
            runtime_session_id=sessions[name].id if name else None,
            endpoint="/v1/chat/completions",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            estimated_cost=0.01,
            timestamp=kwargs.pop("timestamp", now - timedelta(minutes=5)),
            **kwargs,
        )
        db_session.add(row)
        return row

    usage("direct", model_alias="z-old", timestamp=now - timedelta(minutes=10))
    usage("direct", model_alias="a-latest", cache_read_tokens=4)
    usage(None, flow_execution_id=execution.id, flow_id=flow.id)
    # Both attribution paths match: this row must only count once.
    usage("legacy", flow_execution_id=execution.id, flow_id=flow.id)
    # Distinct session attribution retains the historical OR-join semantics.
    usage(
        "direct",
        flow_execution_id=execution.id,
        flow_id=flow.id,
        timestamp=now - timedelta(minutes=7),
    )
    usage("direct", meta_data={"purpose": "session_title"})
    usage("direct", meta_data={"purpose": "replay_validation"})
    usage("direct", timestamp=now - timedelta(days=5))
    usage("other", account_id=other_account.id)
    db_session.flush()
    return {
        "account": account,
        "other_account": other_account,
        "now": now,
        "sessions": sessions,
        "usage": usage,
    }


def test_listing_preserves_legacy_attribution_and_pagination(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    data = session_listing_data
    kwargs = {
        "account_id": str(data["account"].id),
        "start_date": data["now"] - timedelta(days=1),
        "end_date": data["now"],
    }
    result = crud_runtime_session.list_account_sessions(db_session, **kwargs)
    items = {item["id"]: item for item in result["items"]}
    assert result["total"] == 3
    direct = items[str(data["sessions"]["direct"].id)]
    legacy = items[str(data["sessions"]["legacy"].id)]
    empty = items[str(data["sessions"]["empty"].id)]
    assert direct["total_requests"] == legacy["total_requests"] == 3
    assert direct["total_tokens"] == legacy["total_tokens"] == 45
    assert direct["cache_read_tokens"] == 4
    assert direct["latest_model_alias"] == "a-latest"
    assert empty["total_requests"] == 0
    # Equal last-request times use descending session IDs as a stable tie-break.
    assert [item["id"] for item in result["items"][:2]] == sorted(
        [direct["id"], legacy["id"]], reverse=True
    )
    page = crud_runtime_session.list_account_sessions(
        db_session, **kwargs, limit=1, offset=2
    )
    assert page["total"] == 3
    assert page["items"][0]["id"] == empty["id"]


def test_principal_ranking_preserves_legacy_requests_and_ties(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """A different principal's newer traffic cannot move the scoped page."""
    data = session_listing_data
    for name in ("direct", "legacy", "empty"):
        session = data["sessions"][name]
        session.runtime_principal_type = "codex"
        session.runtime_principal_id = f"example:{name}"
    other = models.RuntimeSession(
        account_id=data["account"].id,
        session_source_type="custom",
        session_source_id="another-principal",
        runtime_principal_type="codex",
        runtime_principal_id="different-principal",
        started_at=data["now"] - timedelta(minutes=10),
    )
    db_session.add(other)
    db_session.flush()
    latest = data["usage"]("direct", timestamp=data["now"] - timedelta(minutes=1))
    latest.runtime_session_id = other.id
    db_session.flush()
    filters = {
        "account_id": str(data["account"].id),
        "start_date": data["now"] - timedelta(days=1),
        "end_date": data["now"],
        "limit": 1,
    }
    unfiltered = crud_runtime_session.list_account_sessions(db_session, **filters)
    assert unfiltered["items"][0]["id"] == str(other.id)

    scoped = crud_runtime_session.list_account_sessions(
        db_session, principals=[("codex", "example")], offset=1, **filters
    )
    expected = sorted(
        [str(data["sessions"][name].id) for name in ("direct", "legacy")],
        reverse=True,
    )[1]
    assert [row["id"] for row in scoped["items"]] == [expected]
    assert scoped["total"] == 3


def test_listing_does_not_aggregate_usage_owned_by_another_account(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    data = session_listing_data
    data["usage"]("direct", account_id=data["other_account"].id)
    db_session.flush()
    result = crud_runtime_session.list_account_sessions(
        db_session,
        account_id=str(data["account"].id),
        start_date=data["now"] - timedelta(days=1),
        end_date=data["now"],
    )
    direct = next(
        item for item in result["items"] if item["session_source_id"] == "direct"
    )
    assert direct["total_requests"] == 3


def test_latest_lookup_transfers_only_one_row_per_session(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    data = session_listing_data
    timestamp = data["now"] - timedelta(seconds=1)
    for _ in range(50):
        data["usage"]("direct", timestamp=timestamp, model_alias="tied")
    data["usage"](
        "direct",
        id=UUID(int=(1 << 128) - 1),
        timestamp=timestamp,
        model_alias="tie-winner",
    )
    data["usage"](
        "direct",
        timestamp=data["now"],
        model_alias="internal",
        meta_data={"purpose": "session_title"},
    )
    db_session.flush()
    fetched_row_counts = []

    def record_rows(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        fetched_row_counts.append(cursor.rowcount)

    event.listen(db_session.connection(), "after_cursor_execute", record_rows)
    try:
        latest = _latest_gateway_usage_for_sessions(
            db_session,
            account_id=str(data["account"].id),
            runtime_session_ids=[
                str(data["sessions"][name].id) for name in ("direct", "legacy")
            ],
        )
    finally:
        event.remove(db_session.connection(), "after_cursor_execute", record_rows)
    assert len(latest) == 2
    assert fetched_row_counts == [2]

    assert latest[str(data["sessions"]["direct"].id)].model_alias == "tie-winner"


def test_minimum_requests_is_account_scoped(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    data = session_listing_data
    data["usage"]("empty", account_id=data["other_account"].id)
    db_session.flush()
    result = crud_runtime_session.list_account_sessions(
        db_session,
        account_id=str(data["account"].id),
        min_requests=1,
    )
    assert {item["session_source_id"] for item in result["items"]} == {
        data["sessions"]["direct"].session_source_id,
        data["sessions"]["legacy"].session_source_id,
    }


def test_listing_ranks_pages_before_aggregating_usage(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """Each page is picked on last request, then aggregated in full (#1584).

    Only the sessions on the requested page have their usage summed, so the
    order must come from a separate ranking that still sees every attribution
    path (direct and legacy) and the fallback to session activity.
    """
    data = session_listing_data
    kwargs = {
        "account_id": str(data["account"].id),
        "start_date": data["now"] - timedelta(days=1),
        "end_date": data["now"],
    }
    # Make the legacy session the most recent one through its legacy path.
    data["usage"](
        None,
        flow_execution_id=UUID(data["sessions"]["legacy"].session_source_id),
        timestamp=data["now"] - timedelta(minutes=1),
    )
    # Newer than every agent row, and still inside the window. If the narrow
    # ranking forgot to exclude internal usage, direct would take page one.
    data["usage"](
        "direct",
        meta_data={"purpose": "session_title"},
        timestamp=data["now"] - timedelta(seconds=30),
    )
    db_session.flush()

    pages = [
        crud_runtime_session.list_account_sessions(
            db_session, **kwargs, limit=1, offset=offset
        )
        for offset in range(4)
    ]

    assert [page["total"] for page in pages] == [3, 3, 3, 3]
    assert [
        page["items"][0]["session_source_id"] if page["items"] else None
        for page in pages
    ] == [
        data["sessions"]["legacy"].session_source_id,
        "direct",
        "empty",
        None,
    ]
    assert pages[0]["items"][0]["total_requests"] == 4
    assert pages[1]["items"][0]["total_requests"] == 3
    assert pages[2]["items"][0]["total_requests"] == 0


def test_listing_pages_one_model(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """The model detail page ranks only that model's usage (#1584)."""
    data = session_listing_data
    listed = models.AIModel(
        account_id=data["account"].id,
        name="Listed",
        provider_name="openai",
        model_identifier="listed-model",
    )
    other = models.AIModel(
        account_id=data["account"].id,
        name="Other",
        provider_name="openai",
        model_identifier="other-model",
    )
    db_session.add_all([listed, other])
    db_session.flush()
    data["usage"](
        "direct",
        ai_model_id=listed.id,
        timestamp=data["now"] - timedelta(minutes=2),
    )
    data["usage"](
        "legacy",
        ai_model_id=other.id,
        timestamp=data["now"] - timedelta(seconds=20),
    )
    db_session.flush()

    page = crud_runtime_session.list_account_sessions(
        db_session,
        account_id=str(data["account"].id),
        start_date=data["now"] - timedelta(days=1),
        end_date=data["now"],
        ai_model_id=str(listed.id),
        limit=1,
    )
    assert page["total"] == 1
    assert page["items"][0]["session_source_id"] == "direct"


def test_model_page_past_the_end_does_not_invent_a_total(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """An offset past the last session is an empty page, not ``total == offset``."""
    data = session_listing_data
    listed = models.AIModel(
        account_id=data["account"].id,
        name="Listed",
        provider_name="openai",
        model_identifier="listed-model-past-end",
    )
    db_session.add(listed)
    db_session.flush()
    data["usage"](
        "direct",
        ai_model_id=listed.id,
        timestamp=data["now"] - timedelta(minutes=2),
    )
    db_session.flush()

    page = crud_runtime_session.list_account_sessions(
        db_session,
        account_id=str(data["account"].id),
        start_date=data["now"] - timedelta(days=1),
        end_date=data["now"],
        ai_model_id=str(listed.id),
        limit=10,
        offset=20,
    )
    assert page["items"] == []
    assert page["has_more"] is False
    assert page["total"] is None


@pytest.mark.parametrize("small_session_limit", [0, 500])
def test_recent_window_ranking_matches_the_full_history(
    db_session: Session,
    session_listing_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    small_session_limit: int,
) -> None:
    """Ranking from recent usage first must return the full-history page (#1584).

    The shapes that can fool a recent window: a session active just now whose
    last request is days old (its key is that old request, not the activity),
    a request-less session that started recently, and pages that reach past
    the window so the ranking has to fall back.
    """
    from preloop.models.crud import runtime_session as runtime_session_crud

    data = session_listing_data
    now = data["now"]
    account = data["account"]

    def session(name: str, *, started: timedelta, active: timedelta | None):
        row = models.RuntimeSession(
            account_id=account.id,
            session_source_type="custom",
            session_source_id=name,
            started_at=now - started,
            last_activity_at=None if active is None else now - active,
        )
        db_session.add(row)
        db_session.flush()
        data["sessions"][name] = row
        return row

    session("active-old-request", started=timedelta(days=9), active=timedelta(0))
    data["usage"]("active-old-request", timestamp=now - timedelta(days=3))
    session("fresh-no-usage", started=timedelta(minutes=1), active=None)
    session("old-no-usage", started=timedelta(days=20), active=None)
    session("two-days", started=timedelta(days=4), active=timedelta(days=2))
    data["usage"]("two-days", timestamp=now - timedelta(days=2))
    session("ten-days", started=timedelta(days=12), active=timedelta(days=10))
    data["usage"]("ten-days", timestamp=now - timedelta(days=10))
    db_session.flush()

    # The legacy (flow execution) and direct sessions of the fixture are in
    # the account too; a model filter and a date range are separate cases.
    model = models.AIModel(
        account_id=account.id,
        name="Ranked",
        provider_name="openai",
        model_identifier="ranked-model",
    )
    db_session.add(model)
    db_session.flush()
    data["usage"]("two-days", ai_model_id=model.id, timestamp=now - timedelta(days=2))
    data["usage"]("legacy", ai_model_id=model.id, timestamp=now - timedelta(hours=3))
    data["usage"]("ten-days", ai_model_id=model.id, timestamp=now - timedelta(days=10))
    db_session.flush()
    filters = {
        "account": {},
        "model": {"ai_model_id": str(model.id)},
        "range": {
            "start_date": now - timedelta(days=20),
            "end_date": now + timedelta(minutes=1),
        },
    }

    full_ranking = runtime_session_crud.CRUDRuntimeSession._rank_page_from_all_usage
    full_calls: list[tuple[int, int]] = []

    def counted_full(self, db, *, session_query, link_filters, limit, offset):
        full_calls.append((limit, offset))
        return full_ranking(
            self,
            db,
            session_query=session_query,
            link_filters=link_filters,
            limit=limit,
            offset=offset,
        )

    monkeypatch.setattr(
        runtime_session_crud.CRUDRuntimeSession,
        "_rank_page_from_all_usage",
        counted_full,
    )

    def pages_for(**kwargs: Any) -> dict[tuple[int, int], list[str]]:
        return {
            (limit, offset): [
                item["session_source_id"]
                for item in crud_runtime_session.list_account_sessions(
                    db_session,
                    account_id=str(account.id),
                    limit=limit,
                    offset=offset,
                    **kwargs,
                )["items"]
            ]
            for limit in (1, 2, 3, 20)
            for offset in (0, 1, 2, 4, 6)
        }

    windows = runtime_session_crud._RANKING_WINDOWS
    for name, kwargs in filters.items():
        monkeypatch.setattr(
            runtime_session_crud, "_RANKING_SMALL_SESSION_LIMIT", small_session_limit
        )
        monkeypatch.setattr(runtime_session_crud, "_RANKING_WINDOWS", windows)
        full_calls.clear()
        windowed = pages_for(**kwargs)
        fell_back = list(full_calls)
        monkeypatch.setattr(runtime_session_crud, "_RANKING_WINDOWS", ())
        monkeypatch.setattr(runtime_session_crud, "_RANKING_SMALL_SESSION_LIMIT", 0)
        assert pages_for(**kwargs) == windowed, name
        if name == "account" and small_session_limit == 0:
            # The recent windows must actually answer the shallow pages.
            assert len(fell_back) < 20
            assert (1, 0) not in fell_back
    monkeypatch.setattr(runtime_session_crud, "_RANKING_WINDOWS", windows)
    monkeypatch.setattr(
        runtime_session_crud, "_RANKING_SMALL_SESSION_LIMIT", small_session_limit
    )
    windowed = pages_for()
    # The recently active session ranks by its 3-day-old request.
    assert windowed[(20, 0)].index("two-days") < windowed[(20, 0)].index(
        "active-old-request"
    )
    assert windowed[(1, 0)] == ["fresh-no-usage"]


def test_min_requests_counts_each_sessions_own_usage(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """The filter is correlated per session and keeps its old semantics."""
    data = session_listing_data
    kwargs = {"account_id": str(data["account"].id)}
    ids = {name: str(row.id) for name, row in data["sessions"].items()}

    at_least_one = crud_runtime_session.list_account_sessions(
        db_session, **kwargs, min_requests=1
    )
    assert {item["id"] for item in at_least_one["items"]} == {
        ids["direct"],
        ids["legacy"],
    }
    assert at_least_one["total"] == 2

    # "direct" carries six gateway rows of its own, "legacy" one.
    at_least_three = crud_runtime_session.list_account_sessions(
        db_session, **kwargs, min_requests=3
    )
    assert [item["id"] for item in at_least_three["items"]] == [ids["direct"]]
    assert at_least_three["total"] == 1


def test_page_without_flow_sessions_keeps_direct_totals(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """A page with no legacy flow session skips that branch, same numbers."""
    data = session_listing_data
    result = crud_runtime_session.list_account_sessions(
        db_session,
        account_id=str(data["account"].id),
        session_source_type="custom",
        start_date=data["now"] - timedelta(days=1),
        end_date=data["now"],
    )
    direct = next(
        item for item in result["items"] if item["session_source_id"] == "direct"
    )
    assert direct["total_requests"] == 3
    assert direct["total_tokens"] == 45


def test_legacy_session_with_a_non_uuid_source_is_ignored_safely(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    data = session_listing_data
    broken = models.RuntimeSession(
        account_id=data["account"].id,
        session_source_type="flow_execution",
        session_source_id="not-a-uuid",
        started_at=data["now"] - timedelta(hours=1),
        last_activity_at=data["now"] - timedelta(minutes=30),
    )
    db_session.add(broken)
    db_session.flush()
    result = crud_runtime_session.list_account_sessions(
        db_session,
        account_id=str(data["account"].id),
        start_date=data["now"] - timedelta(days=1),
        end_date=data["now"],
    )
    items = {item["id"]: item for item in result["items"]}
    assert items[str(broken.id)]["total_requests"] == 0
    assert items[str(data["sessions"]["legacy"].id)]["total_requests"] == 3


def test_listing_carries_the_hook_reported_cwd(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """The Talk status line reads the session's cwd from the agent detail list."""
    from preloop.services.runtime_session_explorer import (
        RuntimeSessionExplorerService,
    )

    data = session_listing_data
    direct = data["sessions"]["direct"]
    direct.cwd = "/work/example"
    direct.runtime_principal_type = "managed_agent"
    direct.runtime_principal_id = "agent-1"
    db_session.flush()
    result = crud_runtime_session.list_account_sessions(
        db_session,
        account_id=str(data["account"].id),
        runtime_principal_type="managed_agent",
        runtime_principal_id="agent-1",
        min_requests=1,
        status="all",
    )
    assert [item["cwd"] for item in result["items"]] == ["/work/example"]
    schema = RuntimeSessionExplorerService._summary_row_to_schema(result["items"][0])
    assert schema.cwd == "/work/example"
    unscoped = crud_runtime_session.list_account_sessions(
        db_session,
        account_id=str(data["account"].id),
        start_date=data["now"] - timedelta(days=1),
        end_date=data["now"],
    )
    by_id = {item["id"]: item for item in unscoped["items"]}
    assert by_id[str(data["sessions"]["direct"].id)]["cwd"] == "/work/example"
    assert by_id[str(data["sessions"]["empty"].id)]["cwd"] is None


@pytest.mark.parametrize("limit", [1, 20])
def test_sparse_principal_ranking_scopes_usage_before_aggregation(
    db_session: Session,
    session_listing_data: dict[str, Any],
    limit: int,
) -> None:
    """A short principal page must not rank unrelated account usage."""
    data = session_listing_data
    target = data["sessions"]["direct"]
    target.runtime_principal_type = "managed_agent"
    target.runtime_principal_id = "sparse-agent"
    db_session.flush()
    statements: list[str] = []

    def capture(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(db_session.connection(), "before_cursor_execute", capture)
    try:
        result = crud_runtime_session.list_account_sessions(
            db_session,
            account_id=str(data["account"].id),
            runtime_principal_type="managed_agent",
            runtime_principal_id="sparse-agent",
            min_requests=1,
            limit=limit,
        )
    finally:
        event.remove(db_session.connection(), "before_cursor_execute", capture)
    assert result["total"] == 1
    assert result["has_more"] is False
    assert [item["id"] for item in result["items"]] == [str(target.id)]
    assert result["items"][0]["total_requests"] == 4
    ranking_name = "session_recent_request" if limit == 1 else "session_last_request"
    rankings = [sql for sql in statements if ranking_name in sql]
    assert len(rankings) == 1
    assert "api_usage.runtime_session_id IN (" in rankings[0]
    if limit == 20:
        assert not any("session_recent_request" in sql for sql in statements)


def test_empty_principal_skips_usage_ranking(
    db_session: Session,
    session_listing_data: dict[str, Any],
) -> None:
    statements: list[str] = []

    def capture(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(db_session.connection(), "before_cursor_execute", capture)
    try:
        result = crud_runtime_session.list_account_sessions(
            db_session,
            account_id=str(session_listing_data["account"].id),
            runtime_principal_id="missing-agent",
        )
    finally:
        event.remove(db_session.connection(), "before_cursor_execute", capture)
    assert result == {"total": 0, "has_more": False, "items": []}
    assert not any(
        "session_recent_request" in sql or "session_last_request" in sql
        for sql in statements
    )


def test_candidate_growth_falls_back_without_truncating_sessions(
    db_session: Session,
    session_listing_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session arriving after the count must not turn the bound into a cap."""
    from preloop.models.crud import runtime_session as runtime_session_crud

    data = session_listing_data
    monkeypatch.setattr(runtime_session_crud, "_RANKING_SMALL_SESSION_LIMIT", 3)
    original_count = Query.count
    added = False

    def count_then_grow(query: Query) -> int:
        nonlocal added
        total = original_count(query)
        if not added:
            added = True
            db_session.add(
                models.RuntimeSession(
                    account_id=data["account"].id,
                    session_source_type="custom",
                    session_source_id="arrived-after-count",
                    started_at=data["now"],
                )
            )
            db_session.flush()
        return total

    monkeypatch.setattr(Query, "count", count_then_grow)
    statements: list[str] = []

    def capture(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(db_session.connection(), "before_cursor_execute", capture)
    try:
        result = crud_runtime_session.list_account_sessions(
            db_session, account_id=str(data["account"].id), limit=20
        )
    finally:
        event.remove(db_session.connection(), "before_cursor_execute", capture)
    assert result["total"] == 3  # Count predates the new session, as before.
    assert {item["session_source_id"] for item in result["items"]} == {
        data["sessions"][name].session_source_id
        for name in ("direct", "legacy", "empty")
    } | {"arrived-after-count"}
    rankings = [
        sql
        for sql in statements
        if "session_recent_request" in sql or "session_last_request" in sql
    ]
    assert rankings
    assert all("api_usage.runtime_session_id IN (" not in sql for sql in rankings)


def test_mixed_imported_usage_omits_partial_measurements(
    db_session: Session, session_listing_data: dict[str, Any]
) -> None:
    """A partial imported ledger cannot look like a complete gateway total."""
    data = session_listing_data
    for cost in (0.02, None):
        row = data["usage"]("direct")
        row.action_type = "imported_usage"
        row.estimated_cost = cost
    db_session.flush()
    summary = crud_runtime_session.get_account_session_summary(
        db_session,
        account_id=str(data["account"].id),
        runtime_session_id=str(data["sessions"]["direct"].id),
    )
    assert summary["usage_source"] == "mixed"
    assert summary["total_requests"] is None
    assert summary["cost_is_known"] is False


def test_identity_search_without_summary_columns(
    db_session: Session,
    session_listing_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Identity predicates honor the rolling-upgrade column guard."""
    data = session_listing_data
    data["sessions"]["empty"].runtime_principal_name = "Example legacy needle"
    db_session.flush()
    columns = crud_runtime_session._runtime_session_columns(db_session) - {
        "title",
        "alias",
    }
    monkeypatch.setattr(
        crud_runtime_session, "_runtime_session_columns", lambda db: columns
    )
    result = crud_runtime_session.list_account_sessions(
        db_session, account_id=str(data["account"].id), query="legacy needle"
    )
    assert [item["id"] for item in result["items"]] == [
        str(data["sessions"]["empty"].id)
    ]


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("started", ["empty", "legacy", "direct"]),
        ("cost", ["legacy", "direct", "empty"]),
        ("requests", ["direct", "legacy", "empty"]),
    ],
)
def test_sort_applies_before_paging_with_filtered_totals(
    db_session: Session,
    session_listing_data: dict[str, Any],
    sort: str,
    expected: list[str],
) -> None:
    """Sort every eligible session, including legacy usage and empty sessions."""
    data = session_listing_data
    for name, hours in (("direct", 10), ("legacy", 5), ("empty", 1)):
        data["sessions"][name].started_at = data["now"] - timedelta(hours=hours)
    data["usage"]("direct")
    data["usage"]("direct")
    expensive = data["usage"](
        None, flow_execution_id=UUID(data["sessions"]["legacy"].session_source_id)
    )
    expensive.estimated_cost = 10
    db_session.flush()
    actual = []
    for offset in range(3):
        result = crud_runtime_session.list_account_sessions(
            db_session,
            account_id=str(data["account"].id),
            start_date=data["now"] - timedelta(days=1),
            end_date=data["now"],
            sort=sort,
            limit=1,
            offset=offset,
        )
        assert result["total"] == 3
        assert result["has_more"] is (offset < 2)
        actual.extend(item["id"] for item in result["items"])
    assert actual == [str(data["sessions"][name].id) for name in expected]


@pytest.mark.parametrize("sort", ["cost", "requests"])
def test_metric_ranking_uses_only_metric_columns(
    db_session: Session,
    session_listing_data: dict[str, Any],
    sort: str,
) -> None:
    """Keep full-account ranking unions independent of the display projection."""
    statements: list[str] = []

    def capture(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(db_session.connection(), "before_cursor_execute", capture)
    try:
        crud_runtime_session.list_account_sessions(
            db_session,
            account_id=str(session_listing_data["account"].id),
            sort=sort,
            limit=1,
        )
    finally:
        event.remove(db_session.connection(), "before_cursor_execute", capture)
    rankings = [
        sql
        for sql in statements
        if "GROUP BY runtime_session.id ORDER BY" in sql
        and "session_usage_links" in sql
    ]
    assert len(rankings) == 1
    assert "estimated_cost" in rankings[0]
    for display_column in (
        "model_alias",
        "provider_name",
        "prompt_tokens",
        "cache_read_tokens",
    ):
        assert display_column not in rankings[0]
