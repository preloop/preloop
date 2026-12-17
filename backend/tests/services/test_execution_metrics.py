"""Tests for execution metrics service."""

from datetime import datetime, timezone
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_usage,
    crud_flow,
    crud_flow_execution,
    crud_flow_execution_log,
    crud_runtime_session,
    crud_runtime_session_activity,
)
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services.execution_metrics import (
    ExecutionMetricsService,
    get_execution_totals,
)


@pytest.fixture
def mock_db():
    """Create a mock database session."""
    return MagicMock()


@pytest.fixture
def mock_execution():
    """Create a mock FlowExecution."""
    exec_model = MagicMock()
    exec_model.id = uuid4()
    exec_model.flow_id = uuid4()
    exec_model.start_time = datetime.now(timezone.utc)
    exec_model.end_time = None
    exec_model.mcp_usage_logs = None
    exec_model.execution_logs = None
    exec_model.log_entries = []
    return exec_model


def _execution_for_flow(db: Session, flow: models.Flow) -> models.FlowExecution:
    """Persist a completed execution without recorded usage."""
    return crud_flow_execution.create(
        db,
        FlowExecutionCreate.model_validate({"flow_id": flow.id, "status": "SUCCEEDED"}),
    )


class TestGetExecutionMetrics:
    """Test get_execution_metrics."""

    def test_execution_not_found_raises(self, db_session: Session) -> None:
        """A missing execution must fail before calculating any metrics."""
        execution_id = str(uuid4())
        with pytest.raises(ValueError, match=f"Execution {execution_id} not found"):
            ExecutionMetricsService(db_session).get_execution_metrics(execution_id)

    def test_returns_metrics_structure(
        self, db_session: Session, test_user: models.User
    ) -> None:
        """An existing execution with no usage keeps the empty metrics contract."""
        flow = _metrics_flow(db_session, test_user, "Empty metrics")
        execution = _execution_for_flow(db_session, flow)
        result = ExecutionMetricsService(db_session).get_execution_metrics(
            str(execution.id)
        )

        assert result["tool_calls"] == 0
        assert result["api_requests"] == 0
        assert result["token_usage"] == {
            "total_tokens": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }
        assert result["estimated_cost"] == 0.0
        assert result["has_pricing"] is False
        assert result["unpriced_tokens"] == 0
        assert result["unpriced_requests"] == 0


class TestCountToolCalls:
    """Test _count_tool_calls."""

    def test_from_mcp_usage_logs(self, mock_db, mock_execution):
        """Count from mcp_usage_logs list."""
        mock_execution.mcp_usage_logs = [
            {"tool": "get_issue"},
            {"tool": "create_issue"},
        ]
        mock_execution.log_entries = []
        mock_execution.execution_logs = None

        service = ExecutionMetricsService(mock_db)
        count = service._count_tool_calls(mock_execution)

        assert count == 2

    def test_from_log_entries(self, mock_db, mock_execution):
        """Count from log_entries with tool_call and mcp_call types."""
        mock_execution.mcp_usage_logs = None
        mock_execution.execution_logs = None

        log1 = MagicMock()
        log1.log_type = "tool_call"
        log2 = MagicMock()
        log2.log_type = "mcp_call"
        log3 = MagicMock()
        log3.log_type = "log"
        mock_execution.log_entries = [log1, log2, log3]

        service = ExecutionMetricsService(mock_db)
        count = service._count_tool_calls(mock_execution)

        assert count == 2

    def test_from_legacy_execution_logs(self, mock_db, mock_execution):
        """Count from legacy JSONB execution_logs."""
        mock_execution.mcp_usage_logs = None
        mock_execution.log_entries = []
        mock_execution.execution_logs = [
            {"type": "log", "payload": {}},
            {"type": "tool_call", "payload": {}},
            {"type": "mcp_call", "payload": {}},
        ]

        service = ExecutionMetricsService(mock_db)
        count = service._count_tool_calls(mock_execution)

        assert count == 2

    def test_combined_sources(self, mock_db, mock_execution):
        """Count from multiple sources is additive."""
        mock_execution.mcp_usage_logs = [{"tool": "x"}]
        log1 = MagicMock()
        log1.log_type = "tool_call"
        mock_execution.log_entries = [log1]
        mock_execution.execution_logs = None

        service = ExecutionMetricsService(mock_db)
        count = service._count_tool_calls(mock_execution)

        assert count == 2


class TestParseTokenUsage:
    """Test _parse_token_usage."""

    def test_no_logs_returns_zero(self, mock_db, mock_execution):
        """Empty logs return zero token usage."""
        mock_execution.log_entries = []
        mock_execution.execution_logs = None

        service = ExecutionMetricsService(mock_db)
        result = service._parse_token_usage(mock_execution)

        assert result["total_tokens"] == 0
        assert result["input_tokens"] == 0
        assert result["output_tokens"] == 0

    def test_parses_from_log_entries(self, mock_db, mock_execution):
        """Parse 'tokens used' pattern from log message."""
        log1 = MagicMock()
        log1.message = "tokens used\n1,234"
        log1.metadata_ = None
        mock_execution.log_entries = [log1]
        mock_execution.execution_logs = None

        service = ExecutionMetricsService(mock_db)
        result = service._parse_token_usage(mock_execution)

        assert result["total_tokens"] == 1234

    def test_parses_from_execution_logs_payload(self, mock_db, mock_execution):
        """Parse from legacy execution_logs payload content."""
        mock_execution.log_entries = []
        mock_execution.execution_logs = [
            {
                "payload": {
                    "content": "Summary:\ntokens used\n5,000",
                },
            },
        ]

        service = ExecutionMetricsService(mock_db)
        result = service._parse_token_usage(mock_execution)

        assert result["total_tokens"] == 5000

    def test_sums_multiple_occurrences(self, mock_db, mock_execution):
        """Sum multiple token usage mentions."""
        log1 = MagicMock()
        log1.message = "tokens used\n1,000"
        log1.metadata_ = None
        log2 = MagicMock()
        log2.message = "tokens used\n2,000"
        log2.metadata_ = None
        mock_execution.log_entries = [log1, log2]
        mock_execution.execution_logs = None

        service = ExecutionMetricsService(mock_db)
        result = service._parse_token_usage(mock_execution)

        assert result["total_tokens"] == 3000


class TestCountApiRequests:
    """Test _count_api_requests."""

    def test_no_start_time_returns_zero(self, mock_db, mock_execution):
        """When start_time is None, return 0."""
        mock_execution.start_time = None
        mock_db.query.return_value.filter.return_value.count.return_value = 0

        service = ExecutionMetricsService(mock_db)
        count = service._count_api_requests(mock_execution)

        assert count == 0

    def test_no_flow_returns_zero(self, mock_db, mock_execution):
        """When flow not found, return 0."""
        mock_db.query.return_value.filter.return_value.first.side_effect = [
            MagicMock(flow_id=mock_execution.flow_id, account_id=uuid4()),
            None,  # account not found
        ]
        mock_db.query.return_value.filter.return_value.count.return_value = 0

        service = ExecutionMetricsService(mock_db)
        count = service._count_api_requests(mock_execution)

        assert count == 0

    def test_returns_api_count(self, mock_db, mock_execution):
        """Return count of API requests in timeframe."""
        mock_flow = MagicMock()
        mock_flow.id = mock_execution.flow_id
        mock_flow.account_id = uuid4()

        mock_account = MagicMock()
        mock_account.id = mock_flow.account_id
        mock_account.users = [MagicMock(id=uuid4())]

        mock_db.query.return_value.filter.return_value.first.side_effect = [
            mock_flow,
            mock_account,
        ]
        mock_db.query.return_value.filter.return_value.count.return_value = 42

        service = ExecutionMetricsService(mock_db)
        count = service._count_api_requests(mock_execution)

        assert count == 42


def _priced_execution(
    db: Session,
    user: models.User,
    *,
    meta_data: dict[str, dict[str, float]],
    model_parameters: dict[str, dict[str, float]] | None = None,
) -> models.FlowExecution:
    """Bind the execution to an account model with explicit synthetic rates."""
    model = crud_ai_model.create_with_account(
        db,
        account_id=str(user.account_id),
        obj_in={
            "name": "Example",
            "model_identifier": "example-model",
            "provider_name": "example",
            "meta_data": meta_data,
            "model_parameters": model_parameters,
        },
        commit=False,
    )
    flow = _metrics_flow(db, user, "Priced metrics", ai_model_id=model.id)
    return _execution_for_flow(db, flow)


class TestCalculateCost:
    """Test _calculate_cost."""

    def test_zero_tokens_returns_zero(
        self, mock_db: MagicMock, mock_execution: MagicMock
    ) -> None:
        """Zero tokens -> (0.0, False)."""
        service = ExecutionMetricsService(mock_db)
        cost, has_pricing = service._calculate_cost(mock_execution, {"total_tokens": 0})

        assert cost == 0.0
        assert has_pricing is False

    def test_no_flow_returns_zero(self, db_session: Session) -> None:
        """A missing flow provides no price."""
        execution = models.FlowExecution(id=uuid4(), flow_id=uuid4())
        service = ExecutionMetricsService(db_session)
        cost, has_pricing = service._calculate_cost(execution, {"total_tokens": 1000})

        assert cost == 0.0
        assert has_pricing is False

    def test_no_ai_model_returns_zero(
        self, db_session: Session, test_user: models.User
    ) -> None:
        """The internal zero for an unpriced flow is not a public price."""
        flow = _metrics_flow(db_session, test_user, "No model")
        assert flow.ai_model_id is None
        execution = _execution_for_flow(db_session, flow)
        service = ExecutionMetricsService(db_session)
        usage = {"total_tokens": 1000}
        cost, has_pricing = service._calculate_cost(execution, usage)

        assert cost == 0.0
        assert has_pricing is False
        assert service.estimate_token_cost(execution, usage) is None

    def test_with_input_output_pricing(
        self, db_session: Session, test_user: models.User
    ) -> None:
        """Calculate cost from input/output price per 1k."""
        execution = _priced_execution(
            db_session,
            test_user,
            meta_data={
                "pricing": {
                    "input_price_per_1k": 0.01,
                    "output_price_per_1k": 0.03,
                }
            },
        )
        service = ExecutionMetricsService(db_session)
        token_usage = {
            "total_tokens": 2000,
            "input_tokens": 1500,
            "output_tokens": 500,
        }
        cost, has_pricing = service._calculate_cost(execution, token_usage)

        assert has_pricing is True
        # 1.5 * 0.01 + 0.5 * 0.03 = 0.015 + 0.015 = 0.03
        assert abs(cost - 0.03) < 0.0001

    def test_with_price_per_1k_fallback(
        self, db_session: Session, test_user: models.User
    ) -> None:
        """Use price_per_1k when input/output not available."""
        execution = _priced_execution(
            db_session, test_user, meta_data={"pricing": {"price_per_1k": 0.02}}
        )
        service = ExecutionMetricsService(db_session)
        token_usage = {"total_tokens": 1000, "input_tokens": 0, "output_tokens": 0}
        cost, has_pricing = service._calculate_cost(execution, token_usage)

        assert has_pricing is True
        assert abs(cost - 0.02) < 0.0001

    def test_pricing_from_model_parameters(
        self, db_session: Session, test_user: models.User
    ) -> None:
        """Pricing can come from model_parameters when meta_data has none."""
        execution = _priced_execution(
            db_session,
            test_user,
            meta_data={},
            model_parameters={"pricing": {"price_per_1k": 0.01}},
        )
        service = ExecutionMetricsService(db_session)
        cost, has_pricing = service._calculate_cost(execution, {"total_tokens": 1000})

        assert has_pricing is True
        assert abs(cost - 0.01) < 0.0001


def test_get_execution_metrics_prefers_gateway_usage(db_session, test_user):
    """Execution metrics should prefer explicit gateway attribution over log parsing."""
    flow = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name="Gateway Metrics Flow",
            prompt_template="Test",
            trigger_event_source="github",
            trigger_event_types=["test"],
            agent_type="codex",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=test_user.account_id,
        ),
        account_id=test_user.account_id,
    )
    execution = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id,
            status="SUCCEEDED",
            mcp_usage_logs=[{"tool_name": "search"}],
            execution_logs=[
                {
                    "type": "agent_log_line",
                    "payload": {"line": "tokens used\n999"},
                }
            ],
        ),
    )
    crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        flow_id=str(flow.id),
        flow_execution_id=str(execution.id),
        model_alias="openai/gpt-5",
        provider_name="openai",
        prompt_tokens=120,
        completion_tokens=30,
        total_tokens=150,
        cache_read_tokens=90,
        cache_creation_tokens=10,
        estimated_cost=0.42,
    )

    metrics = ExecutionMetricsService(db_session).get_execution_metrics(
        str(execution.id)
    )

    assert metrics["tool_calls"] == 1
    assert metrics["api_requests"] == 1
    assert metrics["token_usage"]["total_tokens"] == 150
    assert metrics["token_usage"]["input_tokens"] == 120
    assert metrics["token_usage"]["output_tokens"] == 30
    assert metrics["token_usage"]["cache_read_tokens"] == 90
    assert metrics["token_usage"]["cache_write_tokens"] == 10
    assert metrics["token_usage"]["uncached_input_tokens"] == 20
    assert metrics["estimated_cost"] == 0.42
    assert metrics["has_pricing"] is True


def test_get_execution_metrics_falls_back_to_log_parsing_without_gateway_usage(
    db_session, test_user
):
    """Execution metrics should keep legacy parsing for non-gateway executions."""
    flow = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name="Legacy Metrics Flow",
            prompt_template="Test",
            trigger_event_source="github",
            trigger_event_types=["test"],
            agent_type="codex",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=test_user.account_id,
        ),
        account_id=test_user.account_id,
    )
    execution = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id,
            status="SUCCEEDED",
            mcp_usage_logs=[{"tool_name": "search"}, {"tool_name": "read"}],
        ),
    )
    execution.execution_logs = [
        {
            "type": "agent_log_line",
            "payload": {"line": "tokens used\n1,234"},
        }
    ]
    db_session.add(execution)
    db_session.commit()

    metrics = ExecutionMetricsService(db_session).get_execution_metrics(
        str(execution.id)
    )

    assert metrics["tool_calls"] == 2
    assert metrics["api_requests"] == 0
    assert metrics["token_usage"]["total_tokens"] == 1234
    # 1234 tokens were spent with no resolvable price. Reporting 0.0 here is
    # what made real spend look free; the volume is surfaced instead.
    assert metrics["estimated_cost"] is None
    assert metrics["has_pricing"] is False
    assert metrics["unpriced_tokens"] == 1234


def _runtime_tool_call(db_session, test_user, execution, *, tool_name):
    """One tool call as the Preloop MCP server recorded it."""
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="flow_execution",
        session_source_id=str(execution.id),
        session_reference=f"metrics-{execution.id}",
        last_activity_at=datetime.now(timezone.utc),
    )
    crud_runtime_session_activity.log_tool_call(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        flow_execution_id=execution.id,
        server_name="preloop",
        tool_name=tool_name,
        status="success",
        commit=False,
    )
    db_session.flush()


def _metrics_flow(
    db_session: Session,
    test_user: models.User,
    name: str,
    *,
    ai_model_id: UUID | None = None,
) -> models.Flow:
    """Create an ordinary flow in the reader's account."""
    return crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=name,
            ai_model_id=ai_model_id,
            prompt_template="Test",
            trigger_event_source="github",
            trigger_event_types=["test"],
            agent_type="codex",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=test_user.account_id,
        ),
        account_id=test_user.account_id,
    )


def test_metrics_count_the_mcp_calls_the_server_recorded(db_session, test_user):
    """An MCP call the log parser missed is still a tool call.

    The CRA rerun's release audit called preloop/ask_user and
    preloop/resolve_sbom_upstreams and the metrics endpoint reported 0 tool
    calls, because it read only the parsed agent output. The MCP server had
    the calls in its own activity table the whole time.
    """
    flow = _metrics_flow(db_session, test_user, "Activity Metrics Flow")
    execution = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(flow_id=flow.id, status="SUCCEEDED"),
    )
    execution.tool_calls_count = 0
    db_session.flush()

    _runtime_tool_call(db_session, test_user, execution, tool_name="ask_user")

    metrics = ExecutionMetricsService(db_session).get_execution_metrics(
        str(execution.id)
    )

    assert metrics["tool_calls"] == 1


def test_metrics_count_one_mcp_call_and_one_shell_tool(db_session, test_user):
    """One MCP call plus one shell tool is two, on the page and in the list."""
    flow = _metrics_flow(db_session, test_user, "Mixed Tool Metrics Flow")
    execution = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id,
            status="SUCCEEDED",
            mcp_usage_logs=[{"server_name": "preloop", "tool_name": "ask_user"}],
        ),
    )
    execution.tool_calls_count = 0
    db_session.flush()

    # The shell tool the agent ran, normalized out of the log blob.
    crud_flow_execution_log.append_log(
        db_session,
        str(execution.id),
        {"type": "tool_call", "message": "shell: sha256sum evidence.tar.gz"},
        commit=False,
    )
    # The MCP call, recorded a second time by the server that served it. It is
    # the same call, so it must not be counted twice.
    _runtime_tool_call(db_session, test_user, execution, tool_name="ask_user")

    metrics = ExecutionMetricsService(db_session).get_execution_metrics(
        str(execution.id)
    )
    totals = get_execution_totals(db_session, [execution.id])

    assert metrics["tool_calls"] == 2
    assert totals[str(execution.id)]["tool_calls"] == 2


def test_metrics_do_not_fall_below_the_stored_rollup(db_session, test_user):
    """The rollup the orchestrator wrote is a floor, never a ceiling."""
    flow = _metrics_flow(db_session, test_user, "Rollup Floor Flow")
    execution = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(flow_id=flow.id, status="SUCCEEDED"),
    )
    execution.tool_calls_count = 7
    db_session.flush()

    metrics = ExecutionMetricsService(db_session).get_execution_metrics(
        str(execution.id)
    )

    assert metrics["tool_calls"] == 7
