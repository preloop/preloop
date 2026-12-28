from fastapi import Response
import uuid
from zoneinfo import ZoneInfo
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from pytest_mock import MockerFixture

from preloop.api.endpoints import flows
from preloop.models import models, schemas
from preloop.models.crud.flow import FlowDeleteBlockers
from preloop.models.models.account import Account

from tests.conftest import maybe_await


@pytest.fixture
def mock_account(mocker: MockerFixture) -> Account:
    """Provides a mock Account object for testing."""
    account = MagicMock(spec=Account)
    account.id = uuid.uuid4()
    account.account_id = uuid.uuid4()
    account.email = "test@example.com"
    return account


@pytest.mark.asyncio
async def test_create_flow(mock_account: Account, mocker: MockerFixture):
    """Tests that a flow is created correctly."""
    # Arrange
    flow_in = schemas.FlowCreate(
        name="Test Flow",
        description="A test flow",
        trigger_event_source="github",
        trigger_event_types=["commit_to_main"],  # Use array field
        prompt_template="Test prompt",
        ai_model_id=uuid.uuid4(),
        agent_type="openhands",
        agent_config={"agent_type": "CodeActAgent"},
        allowed_mcp_servers=[],
        allowed_mcp_tools=[],
    )

    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    # Mock validation methods to return None (no conflicts)
    mock_crud_flow.get_by_name_and_account.return_value = None
    mock_crud_flow.get_global_preset_by_name.return_value = None

    flow_in.account_id = mock_account.id
    mock_crud_flow.create.return_value = schemas.FlowResponse(
        **flow_in.model_dump(),
        id=uuid.uuid4(),
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
    )

    mocker.patch.object(
        flows.crud_ai_model,
        "get",
        return_value=models.AIModel(account_id=mock_account.account_id),
    )

    # Act
    result = await maybe_await(
        flows.create_flow(db=MagicMock(), flow_in=flow_in, current_user=mock_account)
    )

    # Assert
    assert result.name == flow_in.name
    # The creator is recorded as the flow owner (subscription opt-in rule).
    mock_crud_flow.create.assert_called_once_with(
        db=mocker.ANY,
        flow_in=flow_in,
        account_id=mock_account.account_id,
        created_by_user_id=mock_account.id,
    )


@pytest.mark.asyncio
async def test_read_flows(mock_account: Account, mocker: MockerFixture):
    """Tests that flows are read correctly."""
    # Arrange
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get_multi.return_value = []

    # Act
    result = await maybe_await(
        flows.read_flows(response=Response(), db=MagicMock(), current_user=mock_account)
    )

    # Assert
    assert isinstance(result, list)
    mock_crud_flow.get_multi.assert_called_once_with(
        mocker.ANY,
        account_id=mock_account.account_id,
        skip=0,
        limit=100,
        include_shared=True,
        lightweight=False,
        include_retired=False,
    )


@pytest.mark.asyncio
async def test_read_flow(mock_account: Account, mocker: MockerFixture):
    """Tests that a single flow is read correctly."""
    # Arrange
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = schemas.FlowResponse(
        id=flow_id,
        name="Test Flow",
        description="A test flow",
        trigger_event_source="github",
        trigger_event_types=["commit_to_main"],  # Use array field
        prompt_template="Test prompt",
        ai_model_id=uuid.uuid4(),
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
        account_id=mock_account.account_id,
    )
    execution_id = uuid.uuid4()
    skipped = mocker.patch.object(
        flows.crud.crud_event,
        "recent_flow_commit_skips",
        return_value=[
            MagicMock(
                timestamp=datetime.now(ZoneInfo("UTC")),
                event_data={
                    "reason": "execution_already_exists_for_commit",
                    "commit_sha": "abc123",
                    "existing_status": "RUNNING",
                    "existing_execution_id": str(execution_id),
                    "existing_execution_url": f"/console/flows/executions/{execution_id}",
                },
            )
        ],
    )

    # Act
    result = await maybe_await(
        flows.read_flow(db=MagicMock(), flow_id=flow_id, current_user=mock_account)
    )

    # Assert
    assert result.id == flow_id
    skipped.assert_called_once_with(
        mocker.ANY, account_id=mock_account.account_id, flow_id=flow_id
    )
    assert result.recent_commit_trigger_skips[0]["existing_execution_id"] == str(
        execution_id
    )
    mock_crud_flow.get.assert_called_once_with(
        db=mocker.ANY, id=flow_id, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
async def test_update_flow(mock_account: Account, mocker: MockerFixture):
    """Tests that a flow is updated correctly."""
    # Arrange
    flow_id = uuid.uuid4()
    flow_update = schemas.FlowUpdate(name="Updated Name", current_user=mock_account)
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_flow = MagicMock()
    mock_flow.agent_type = "opencode"
    mock_flow.agent_config = {}
    mock_flow.ai_model_id = None
    mock_flow.name = "Original Name"  # Different from update name
    mock_flow.is_preset = False
    mock_crud_flow.get.return_value = mock_flow
    # Mock validation methods to return None (no conflicts)
    mock_crud_flow.get_by_name_and_account.return_value = None
    mock_crud_flow.get_global_preset_by_name.return_value = None

    mock_crud_flow.update.return_value = schemas.FlowResponse(
        id=flow_id,
        name=flow_update.name,
        description="A test flow",
        trigger_event_source="github",
        trigger_event_types=["commit_to_main"],  # Use array field
        prompt_template="Test prompt",
        ai_model_id=uuid.uuid4(),
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
        account_id=mock_account.account_id,
    )

    # Act
    result = await maybe_await(
        flows.update_flow(
            db=MagicMock(),
            flow_id=flow_id,
            flow_in=flow_update,
            current_user=mock_account,
        )
    )

    # Assert
    assert result.name == flow_update.name
    mock_crud_flow.get.assert_called_once_with(
        db=mocker.ANY,
        id=flow_id,
        account_id=mock_account.account_id,
        for_update=True,
    )
    mock_crud_flow.update.assert_called_once_with(
        db=mocker.ANY,
        db_obj=mock_flow,
        flow_in=flow_update,
        account_id=mock_account.account_id,
    )


@pytest.mark.asyncio
async def test_update_flow_merges_run_limits_onto_stored_agent_config(
    mock_account: Account, mocker: MockerFixture
):
    """A spend or iteration limit alone keeps the rest of agent_config.

    The flow form sends max_budget / max_iterations without an agent_config.
    agent_config is replaced whole on update, so the endpoint must merge the
    limits onto the stored configuration instead of writing limits alone.
    """
    flow_id = uuid.uuid4()
    flow_update = schemas.FlowUpdate(max_budget=5, max_iterations=None)
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_flow = MagicMock()
    mock_flow.ai_model_id = None
    mock_flow.name = "Nightly triage"
    mock_flow.is_preset = False
    mock_flow.source_preset_id = None
    mock_flow.agent_type = "openhands"
    mock_flow.agent_config = {
        "agent_type": "CodeActAgent",
        "limits": {"max_total_tokens": 10, "max_turns": 300},
    }
    mock_crud_flow.get.return_value = mock_flow
    mock_crud_flow.update.return_value = schemas.FlowResponse(
        id=flow_id,
        name="Nightly triage",
        prompt_template="Triage new issues.",
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
        account_id=mock_account.account_id,
    )

    await maybe_await(
        flows.update_flow(
            db=MagicMock(),
            flow_id=flow_id,
            flow_in=flow_update,
            current_user=mock_account,
        )
    )

    sent = mock_crud_flow.update.call_args.kwargs["flow_in"]
    assert sent.agent_config == {
        "agent_type": "CodeActAgent",
        "limits": {"max_total_tokens": 10, "max_usd": 5.0},
    }
    assert "agent_config" in sent.model_dump(exclude_unset=True)
    # The stored row's dict is not mutated before crud_flow.update runs.
    assert mock_flow.agent_config["limits"]["max_turns"] == 300


@pytest.mark.asyncio
async def test_delete_flow(mock_account: Account, mocker: MockerFixture):
    """Tests that a flow is deleted correctly."""
    # Arrange
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    # The endpoint and operator maintenance share the delete service.
    mocker.patch("preloop.services.flow_deletion.crud_flow", new=mock_crud_flow)
    mocker.patch(
        "preloop.services.flow_deletion.crud_flow_execution",
        new=mock_crud_flow_execution,
    )
    mock_crud_flow_execution.get_running_by_flow.return_value = []
    mock_flow = schemas.FlowResponse(
        id=flow_id,
        name="Example flow",
        account_id=mock_account.account_id,
        is_preset=False,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    mock_crud_flow.get.return_value = mock_flow
    mock_crud_flow.get_delete_blockers.return_value = FlowDeleteBlockers()

    # Act
    await maybe_await(
        flows.delete_flow(db=MagicMock(), flow_id=flow_id, current_user=mock_account)
    )

    # Assert
    mock_crud_flow.get.assert_called_once_with(
        db=mocker.ANY, id=flow_id, account_id=mock_account.account_id
    )
    mock_crud_flow.remove.assert_called_once_with(
        db=mocker.ANY, id=flow_id, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
async def test_delete_flow_with_active_execution_conflict(
    mock_account: Account, mocker: MockerFixture
):
    """Deleting a flow with a running execution is refused with 409.

    A flow delete cascades to its executions and their logs. If an agent is
    still running, its log stream would reference a deleted execution row
    (foreign key violations in the log persister), so deletion must be
    refused until the executions are stopped.
    """
    # Arrange
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    # The endpoint and operator maintenance share the delete service.
    mocker.patch("preloop.services.flow_deletion.crud_flow", new=mock_crud_flow)
    mocker.patch(
        "preloop.services.flow_deletion.crud_flow_execution",
        new=mock_crud_flow_execution,
    )
    running_execution = MagicMock()
    running_execution.status = "RUNNING"
    mock_crud_flow_execution.get_running_by_flow.return_value = [running_execution]
    mock_flow = MagicMock()
    mock_flow.is_preset = False
    mock_crud_flow.get.return_value = mock_flow

    # Act / Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.delete_flow(
                db=MagicMock(), flow_id=flow_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 409
    assert "active execution" in exc_info.value.detail
    assert "stop" in exc_info.value.detail.lower()
    # The flow must NOT have been removed.
    mock_crud_flow.remove.assert_not_called()
    # The guard checks the account-scoped running executions of this flow.
    mock_crud_flow_execution.get_running_by_flow.assert_called_once_with(
        mocker.ANY, flow_id=mock_flow.id, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
async def test_read_flow_not_found(mock_account: Account, mocker: MockerFixture):
    """Tests that reading a non-existent flow raises HTTPException."""
    # Arrange
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = None

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.read_flow(db=MagicMock(), flow_id=flow_id, current_user=mock_account)
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_get_flow_execution_gateway_events(
    mock_account: Account, mocker: MockerFixture
):
    """Gateway event endpoint should return normalized model gateway log rows."""
    execution_id = uuid.uuid4()
    mock_execution = MagicMock()
    mock_execution.id = execution_id

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_without_workspace.return_value = mock_execution

    row = MagicMock()
    row.execution_id = execution_id
    row.timestamp = datetime.now(ZoneInfo("UTC"))
    row.log_type = "model_gateway_call"
    row.message = None
    row.metadata_ = {
        "outcome": "success",
        "model_alias": "openai/gpt-5",
        "estimated_cost": 0.1,
    }
    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [row]
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    mock_db = MagicMock()
    mock_db.execute.return_value = mock_result

    result = await maybe_await(
        flows.get_flow_execution_gateway_events(
            db=mock_db,
            execution_id=execution_id,
            current_user=mock_account,
        )
    )

    assert result["source"] == "database"
    assert result["logs"][0]["type"] == "model_gateway_call"
    assert result["logs"][0]["payload"]["outcome"] == "success"
    assert result["logs"][0]["payload"]["model_alias"] == "openai/gpt-5"


@pytest.mark.asyncio
async def test_get_flow_execution_gateway_events_not_found(
    mock_account: Account, mocker: MockerFixture
):
    """Gateway event endpoint should raise 404 when execution is missing."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_without_workspace.return_value = None

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.get_flow_execution_gateway_events(
                db=MagicMock(),
                execution_id=execution_id,
                current_user=mock_account,
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_update_flow_not_found(mock_account: Account, mocker: MockerFixture):
    """Tests that updating a non-existent flow raises HTTPException."""
    # Arrange
    flow_id = uuid.uuid4()
    flow_update = schemas.FlowUpdate(name="Updated Name", current_user=mock_account)
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = None

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.update_flow(
                db=MagicMock(),
                flow_id=flow_id,
                flow_in=flow_update,
                current_user=mock_account,
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_delete_flow_not_found(mock_account: Account, mocker: MockerFixture):
    """Tests that deleting a non-existent flow raises HTTPException."""
    # Arrange
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = None

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.delete_flow(
                db=MagicMock(), flow_id=flow_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_read_presets(mock_account: Account, mocker: MockerFixture):
    """Tests that flow presets are read correctly."""
    # Arrange
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    global_preset = MagicMock()
    global_preset.is_preset = True
    global_preset.account_id = None
    account_preset = MagicMock()
    account_preset.is_preset = True
    account_preset.account_id = mock_account.account_id

    # The endpoint now uses get_presets_for_account which returns both
    mock_crud_flow.get_presets_for_account.return_value = [
        global_preset,
        account_preset,
    ]

    # Act
    result = await maybe_await(
        flows.read_presets(db=MagicMock(), current_user=mock_account)
    )

    # Assert
    assert len(result) == 2
    assert result[0] == global_preset
    assert result[1] == account_preset
    mock_crud_flow.get_presets_for_account.assert_called_once_with(
        mocker.ANY, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
async def test_read_presets_carries_the_catalog_slug(
    mock_account: Account, mocker: MockerFixture
):
    """A scripted caller can go from the list to run-preset without a name match.

    ``POST /flows/run-preset`` takes ``preset_slug``. The list used to
    return display names only, so callers had to hard-code "SBOM Verify"
    and hope nobody renamed it (dogfood report 4.5).
    """
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )

    class Row:
        pass

    global_preset = Row()
    global_preset.is_preset = True
    global_preset.account_id = None
    global_preset.name = "SBOM Verify"
    unknown_global = Row()
    unknown_global.is_preset = True
    unknown_global.account_id = None
    unknown_global.name = "Something Not In The Catalog"
    account_copy = Row()
    account_copy.is_preset = True
    account_copy.account_id = mock_account.account_id
    account_copy.name = "SBOM Verify"
    mock_crud_flow.get_presets_for_account.return_value = [
        global_preset,
        unknown_global,
        account_copy,
    ]

    result = await maybe_await(
        flows.read_presets(db=MagicMock(), current_user=mock_account)
    )

    assert result[0].slug == "sbom-verify"
    assert result[1].slug is None
    # A clone's name is user-editable, so it is not catalog identity.
    assert getattr(account_copy, "slug", None) is None


def _make_preset(flow_id: uuid.UUID, ai_model_id=None):
    """Build a preset-like object with __dict__ support (like the ORM row)."""

    class PresetObj:
        pass

    preset = PresetObj()
    preset.account_id = None
    preset.id = flow_id
    preset.name = "Preset Flow"
    preset.description = "A preset"
    preset.is_preset = True
    preset.trigger_event_source = "github"
    preset.trigger_event_types = ["commit"]  # Use array field
    preset.prompt_template = "test"
    preset.ai_model_id = ai_model_id
    preset.agent_type = "codex"
    preset.agent_config = {"agent_type": "CodeActAgent"}
    preset.allowed_mcp_servers = []
    preset.allowed_mcp_tools = []
    return preset


def _make_ai_model(
    account_id,
    *,
    is_default: bool = False,
    provider_name: str = "openai",
    credentials_secret_id=None,
    api_key=None,
    meta_data=None,
    api_endpoint=None,
    created_at=None,
):
    """Build an AI-model-like object for clone binding tests."""
    from datetime import datetime, timezone

    model = MagicMock()
    model.id = uuid.uuid4()
    model.account_id = account_id
    model.is_default = is_default
    model.provider_name = provider_name
    model.credentials_secret_id = credentials_secret_id or (
        uuid.uuid4() if api_key else None
    )
    model.api_key = None
    model.meta_data = meta_data
    model.api_endpoint = api_endpoint
    model.model_kind = "llm"
    model.created_at = created_at or datetime(2026, 1, 1, tzinfo=timezone.utc)
    return model


@pytest.mark.asyncio
async def test_clone_preset(mock_account: Account, mocker: MockerFixture):
    """Cloning a preset binds the account's default AI model at clone time."""
    # Arrange
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.flows.crud_ai_model",
        new_callable=MagicMock,
    )

    preset = _make_preset(flow_id)  # presets ship without a bound model
    preset.trigger_event_source = None
    preset.trigger_project_ids = None
    preset.trigger_event_types = ["pull_request_opened"]
    mock_crud_flow.get.return_value = preset
    # Mock get_by_name_and_account to return None (no existing flow with that name)
    mock_crud_flow.get_by_name_and_account.return_value = None

    account_model = _make_ai_model(
        mock_account.account_id,
        is_default=True,
        credentials_secret_id=uuid.uuid4(),
    )
    mock_crud_ai_model.get_selectable_for_account.return_value = [account_model]

    # Convert mock_account.id to string for validation
    mock_account.id = str(mock_account.id)

    cloned_flow = MagicMock()
    cloned_flow.name = "Copy of Preset Flow"
    mock_crud_flow.create.return_value = cloned_flow

    # Act
    result = await maybe_await(
        flows.clone_preset(db=MagicMock(), flow_id=flow_id, current_user=mock_account)
    )

    # Assert
    assert result == cloned_flow
    mock_crud_flow.create.assert_called_once()
    flow_in = mock_crud_flow.create.call_args.kwargs["flow_in"]
    assert flow_in.ai_model_id == account_model.id
    assert flow_in.is_enabled is False
    assert flow_in.trigger_event_source is None
    assert flow_in.trigger_event_types == ["pull_request_opened"]


@pytest.mark.asyncio
async def test_clone_preset_prefers_default_model(
    mock_account: Account, mocker: MockerFixture
):
    """The account default model wins over newer non-default models."""
    from datetime import datetime, timezone

    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow", new_callable=MagicMock
    )
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.flows.crud_ai_model", new_callable=MagicMock
    )
    mock_crud_flow.get.return_value = _make_preset(flow_id)
    mock_crud_flow.get_by_name_and_account.return_value = None
    mock_account.id = str(mock_account.id)

    newer = _make_ai_model(
        mock_account.account_id,
        api_key="k",
        created_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    default = _make_ai_model(
        mock_account.account_id,
        is_default=True,
        api_key="k",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    mock_crud_ai_model.get_selectable_for_account.return_value = [newer, default]
    mock_crud_flow.create.return_value = MagicMock()

    await maybe_await(
        flows.clone_preset(db=MagicMock(), flow_id=flow_id, current_user=mock_account)
    )

    flow_in = mock_crud_flow.create.call_args.kwargs["flow_in"]
    assert flow_in.ai_model_id == default.id


@pytest.mark.asyncio
async def test_clone_preset_skips_credential_less_models(
    mock_account: Account, mocker: MockerFixture
):
    """A model row with no credential source cannot be bound."""
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow", new_callable=MagicMock
    )
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.flows.crud_ai_model", new_callable=MagicMock
    )
    mock_crud_flow.get.return_value = _make_preset(flow_id)
    mock_crud_flow.get_by_name_and_account.return_value = None
    mock_account.id = str(mock_account.id)

    bare = _make_ai_model(mock_account.account_id, is_default=True)  # no creds
    gateway = _make_ai_model(
        mock_account.account_id, meta_data={"gateway": {"enabled": True}}
    )
    mock_crud_ai_model.get_selectable_for_account.return_value = [bare, gateway]
    mock_crud_flow.create.return_value = MagicMock()

    await maybe_await(
        flows.clone_preset(db=MagicMock(), flow_id=flow_id, current_user=mock_account)
    )

    flow_in = mock_crud_flow.create.call_args.kwargs["flow_in"]
    assert flow_in.ai_model_id == gateway.id


@pytest.mark.asyncio
async def test_clone_preset_no_usable_model_fails_at_clone_time(
    mock_account: Account, mocker: MockerFixture
):
    """No usable account model: fail the CLONE with an actionable message,
    never let the first run die with a raw provider/gateway error."""
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow", new_callable=MagicMock
    )
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.flows.crud_ai_model", new_callable=MagicMock
    )
    mock_crud_flow.get.return_value = _make_preset(flow_id)
    mock_crud_flow.get_by_name_and_account.return_value = None
    mock_crud_ai_model.get_selectable_for_account.return_value = []

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.clone_preset(
                db=MagicMock(), flow_id=flow_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 422
    detail = str(exc_info.value.detail)
    assert "codex" in detail
    assert "Add an AI model" in detail
    mock_crud_flow.create.assert_not_called()


@pytest.mark.asyncio
async def test_clone_preset_keeps_visible_preset_model(
    mock_account: Account, mocker: MockerFixture
):
    """A preset bound to a global model keeps that binding."""
    flow_id = uuid.uuid4()
    preset_model_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow", new_callable=MagicMock
    )
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.flows.crud_ai_model", new_callable=MagicMock
    )
    mock_crud_flow.get.return_value = _make_preset(flow_id, ai_model_id=preset_model_id)
    mock_crud_flow.get_by_name_and_account.return_value = None
    mock_account.id = str(mock_account.id)

    mocker.patch(
        "preloop.api.endpoints.flows.built_in_models_enabled", return_value=True
    )
    global_model = _make_ai_model(
        None,
        api_key="k",
        meta_data={
            "gateway": {
                "enabled": True,
                "model_alias": "qwen/deepseek-v4.1-flash-hosted",
            }
        },
    )
    mock_crud_ai_model.get.return_value = global_model
    mock_crud_flow.create.return_value = MagicMock()

    await maybe_await(
        flows.clone_preset(db=MagicMock(), flow_id=flow_id, current_user=mock_account)
    )

    flow_in = mock_crud_flow.create.call_args.kwargs["flow_in"]
    assert flow_in.ai_model_id == preset_model_id
    mock_crud_ai_model.get_selectable_for_account.assert_not_called()


@pytest.mark.asyncio
async def test_clone_preset_codex_needs_endpoint_for_custom_provider(
    mock_account: Account, mocker: MockerFixture
):
    """codex + non-OpenAI provider without endpoint/gateway is not usable."""
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow", new_callable=MagicMock
    )
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.flows.crud_ai_model", new_callable=MagicMock
    )
    mock_crud_flow.get.return_value = _make_preset(flow_id)
    mock_crud_flow.get_by_name_and_account.return_value = None

    endpointless = _make_ai_model(
        mock_account.account_id, provider_name="acme", api_key="k"
    )
    mock_crud_ai_model.get_selectable_for_account.return_value = [endpointless]

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.clone_preset(
                db=MagicMock(), flow_id=flow_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_clone_preset_not_found(mock_account: Account, mocker: MockerFixture):
    """Tests that cloning a non-existent preset raises HTTPException."""
    # Arrange
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = None

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.clone_preset(
                db=MagicMock(), flow_id=flow_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_clone_preset_not_a_preset(mock_account: Account, mocker: MockerFixture):
    """Tests that cloning a non-preset flow raises HTTPException."""
    # Arrange
    flow_id = uuid.uuid4()
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )

    flow = MagicMock()
    flow.is_preset = False
    mock_crud_flow.get.return_value = flow

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.clone_preset(
                db=MagicMock(), flow_id=flow_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_read_flow_executions(mock_account: Account, mocker: MockerFixture):
    """Tests that flow executions are read correctly."""
    # Arrange
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_multi.return_value = []

    # Act
    result = await maybe_await(
        flows.read_flow_executions(db=MagicMock(), current_user=mock_account)
    )

    # Assert
    assert isinstance(result, list)
    mock_crud_flow_execution.get_multi.assert_called_once_with(
        mocker.ANY,
        account_id=mock_account.account_id,
        owner_user_id=None,
        skip=0,
        limit=25,
        flow_id=None,
        statuses=None,
        exclude_statuses=None,
        search=None,
        started_after=None,
        eager_load=True,
        lightweight=True,
    )


def test_flow_execution_list_schema_excludes_detail_payloads():
    """List rows do not serialize heavy detail/log payloads."""
    fields = set(schemas.FlowExecutionListResponse.model_fields)

    assert "resolved_input_prompt" not in fields
    assert "actions_taken_summary" not in fields
    assert "mcp_usage_logs" not in fields
    assert "execution_logs" not in fields
    assert "result" not in fields


def test_flow_execution_schemas_expose_failure_category():
    """Failures must be groupable from the list view, not only readable.

    The category is the only field that lets a console (or an operator with
    curl) answer "what is breaking?" without parsing a hundred free-text
    error messages, so it has to be on the lightweight list row too.
    """
    assert "failure_category" in schemas.FlowExecutionListResponse.model_fields
    assert "failure_category" in schemas.FlowExecutionResponse.model_fields
    assert "runner" in schemas.FlowExecutionListResponse.model_fields
    assert "runner" in schemas.FlowExecutionResponse.model_fields


def test_lightweight_execution_list_loads_the_failure_category():
    """The column must be in load_only, or the list lazy-loads it per row."""
    import inspect

    from preloop.models.crud.flow_execution import CRUDFlowExecution

    source = inspect.getsource(CRUDFlowExecution.get_multi)
    assert "FlowExecution.failure_category" in source
    assert "FlowExecution.runner_id" in source
    assert "FlowExecution.agent_session_reference" in source


@pytest.mark.asyncio
async def test_read_flow_executions_filters_and_caps_limit(
    mock_account: Account, mocker: MockerFixture
):
    """Flow execution lists are bounded and filtered server-side."""
    flow_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_multi.return_value = []

    result = await maybe_await(
        flows.read_flow_executions(
            db=MagicMock(),
            skip=5,
            limit=500,
            flow_id=flow_id,
            status=["running,failed", "pending"],
            current_user=mock_account,
        )
    )

    assert result == []
    mock_crud_flow_execution.get_multi.assert_called_once_with(
        mocker.ANY,
        account_id=mock_account.account_id,
        owner_user_id=None,
        skip=5,
        limit=100,
        flow_id=flow_id,
        statuses=["RUNNING", "FAILED", "PENDING"],
        exclude_statuses=None,
        search=None,
        started_after=None,
        eager_load=True,
        lightweight=True,
    )


@pytest.mark.asyncio
async def test_read_flow_executions_search_range_and_total_count(
    mock_account: Account, mocker: MockerFixture
):
    """The collection bar filters server-side and the count is the real one.

    The console prints "25 of N executions" over a page of 25, so the search
    term and the range have to narrow the query the server runs, and N comes
    back on `X-Total-Count` rather than being guessed from the page.
    """
    started_after = datetime(2026, 9, 1, tzinfo=timezone.utc)
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_multi.return_value = []
    mock_crud_flow_execution.count.return_value = 1412
    response = Response()

    await maybe_await(
        flows.read_flow_executions(
            response=response,
            db=MagicMock(),
            search="  preloop/preloop #138  ",
            started_after=started_after,
            current_user=mock_account,
        )
    )

    assert response.headers["X-Total-Count"] == "1412"
    assert mock_crud_flow_execution.get_multi.call_args.kwargs["search"] == (
        "preloop/preloop #138"
    )
    assert (
        mock_crud_flow_execution.get_multi.call_args.kwargs["started_after"]
        == started_after
    )
    mock_crud_flow_execution.count.assert_called_once_with(
        mocker.ANY,
        account_id=mock_account.account_id,
        owner_user_id=None,
        flow_id=None,
        statuses=None,
        exclude_statuses=None,
        search="preloop/preloop #138",
        started_after=started_after,
    )


@pytest.mark.asyncio
async def test_read_flow_execution(mock_account: Account, mocker: MockerFixture):
    """Tests that reading a single flow execution works correctly."""
    # Arrange
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_activity = mocker.patch(
        "preloop.api.endpoints.flows.crud_runtime_session_activity",
        new_callable=MagicMock,
    )
    mock_crud_activity.list_tool_calls_for_flow_execution.return_value = []

    execution = MagicMock()
    execution.id = execution_id
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    # Act
    result = await maybe_await(
        flows.read_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    # Assert
    assert result == execution
    mock_crud_flow_execution.get_without_workspace.assert_called_once_with(
        db=mocker.ANY, id=execution_id, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
async def test_read_flow_execution_hydrates_mcp_usage_logs_from_activity(
    mock_account: Account, mocker: MockerFixture
):
    """When mcp_usage_logs is empty, tool calls are loaded via activity CRUD."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_activity = mocker.patch(
        "preloop.api.endpoints.flows.crud_runtime_session_activity",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.mcp_usage_logs = None
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    row = MagicMock()
    row.timestamp = datetime.now(ZoneInfo("UTC"))
    row.tool_name = "t"
    row.server_name = "s"
    row.status = "success"
    row.summary = None
    row.metadata_ = {}
    mock_crud_activity.list_tool_calls_for_flow_execution.return_value = [row]

    db = MagicMock()
    result = await maybe_await(
        flows.read_flow_execution(
            db=db, execution_id=execution_id, current_user=mock_account
        )
    )

    assert result is execution
    mock_crud_activity.list_tool_calls_for_flow_execution.assert_called_once_with(
        db,
        account_id=mock_account.account_id,
        flow_execution_id=execution_id,
    )
    assert execution.mcp_usage_logs is not None
    assert len(execution.mcp_usage_logs) == 1
    assert execution.mcp_usage_logs[0]["tool_name"] == "t"


@pytest.mark.asyncio
async def test_read_flow_execution_surfaces_recorded_outcome_over_detected(
    mock_account: Account, mocker: MockerFixture
):
    """A refused call keeps its refusal string, not a bare "detected" (#793).

    Both the parsed marker and the gateway's recorded refusal exist for the
    same call; the API must show the outcome and never the argument payload.
    """
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_activity = mocker.patch(
        "preloop.api.endpoints.flows.crud_runtime_session_activity",
        new_callable=MagicMock,
    )

    refusal = "Unsupported item key 'severity'; allowed keys are id, label."
    execution = MagicMock()
    execution.id = execution_id
    execution.mcp_usage_logs = [
        {
            "timestamp": "2026-09-18T10:18:00+00:00",
            "tool_name": "ask_user",
            "server_name": "preloop",
            "status": "detected",
            "arguments": {},
            "error": None,
            "result_summary": None,
        }
    ]
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    row = MagicMock()
    row.timestamp = datetime(2026, 9, 18, 10, 18, tzinfo=ZoneInfo("UTC"))
    row.tool_name = "ask_user"
    row.server_name = "preloop-mcp"
    row.status = "refused"
    row.summary = refusal
    row.metadata_ = {
        "correlation_id": "corr-793",
        "arguments_summary": {"items": 42},
    }
    mock_crud_activity.list_tool_calls_for_flow_execution.return_value = [row]

    result = await maybe_await(
        flows.read_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    assert result.mcp_usage_logs == [
        {
            "timestamp": "2026-09-18T10:18:00+00:00",
            "tool_name": "ask_user",
            "server_name": "preloop-mcp",
            "status": "refused",
            "summary": refusal,
            "result_summary": None,
            "error": refusal,
            "correlation_id": "corr-793",
            "arguments_summary": {"items": 42},
        }
    ]
    # The raw payload key never reaches the usage row.
    assert "arguments" not in result.mcp_usage_logs[0]


@pytest.mark.asyncio
async def test_read_flow_execution_marks_a_successful_outcome(
    mock_account: Account, mocker: MockerFixture
):
    """A successful call is one row whose summary is a result, not an error."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_activity = mocker.patch(
        "preloop.api.endpoints.flows.crud_runtime_session_activity",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.mcp_usage_logs = None
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    row = MagicMock()
    row.timestamp = datetime(2026, 9, 18, 10, 19, tzinfo=ZoneInfo("UTC"))
    row.tool_name = "get_issue"
    row.server_name = "preloop-mcp"
    row.status = "succeeded"
    row.summary = None
    row.metadata_ = {"arguments_summary": {"issue": 7}}
    mock_crud_activity.list_tool_calls_for_flow_execution.return_value = [row]

    result = await maybe_await(
        flows.read_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    assert len(result.mcp_usage_logs) == 1
    entry = result.mcp_usage_logs[0]
    assert entry["status"] == "succeeded"
    assert entry["error"] is None
    assert entry["result_summary"] is None
    assert entry["arguments_summary"] == {"issue": 7}


@pytest.mark.asyncio
async def test_read_flow_execution_matches_one_recorded_to_one_parsed(
    mock_account: Account, mocker: MockerFixture
):
    """One recorded call retires one parsed marker, not the tool's whole history."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_activity = mocker.patch(
        "preloop.api.endpoints.flows.crud_runtime_session_activity",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.mcp_usage_logs = [
        {
            "timestamp": "2026-09-18T10:18:00+00:00",
            "tool_name": "get_pr",
            "server_name": "github",
            "status": "detected",
            "correlation_id": "corr-a",
        },
        {
            "timestamp": "2026-09-18T10:18:05+00:00",
            "tool_name": "get_pr",
            "server_name": "github",
            "status": "detected",
            "correlation_id": "corr-b",
        },
        {
            "timestamp": "2026-09-18T10:19:00+00:00",
            "tool_name": "ungoverned_tool",
            "server_name": "other",
            "status": "detected",
        },
    ]
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    row = MagicMock()
    row.timestamp = datetime(2026, 9, 18, 10, 18, tzinfo=ZoneInfo("UTC"))
    row.tool_name = "get_pr"
    row.server_name = "github"
    row.status = "succeeded"
    row.summary = None
    row.metadata_ = {"correlation_id": "corr-a", "arguments_summary": {"pr": 3}}
    mock_crud_activity.list_tool_calls_for_flow_execution.return_value = [row]

    result = await maybe_await(
        flows.read_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    tool_names = [log["tool_name"] for log in result.mcp_usage_logs]
    assert tool_names.count("get_pr") == 2  # one recorded + one unmatched parsed
    assert "ungoverned_tool" in tool_names
    recorded = next(
        log for log in result.mcp_usage_logs if log["status"] == "succeeded"
    )
    assert recorded["correlation_id"] == "corr-a"
    leftover = next(
        log for log in result.mcp_usage_logs if log.get("correlation_id") == "corr-b"
    )
    assert leftover["status"] == "detected"


@pytest.mark.asyncio
async def test_read_flow_execution_matches_marker_across_a_long_call(
    mock_account: Account, mocker: MockerFixture
):
    """A marker at call start still matches a row written at call end."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_activity = mocker.patch(
        "preloop.api.endpoints.flows.crud_runtime_session_activity",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.mcp_usage_logs = [
        {
            "timestamp": "2026-09-18T10:18:20+00:00",
            "tool_name": "get_pr",
            "server_name": "github",
            "status": "detected",
        }
    ]
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    row = MagicMock()
    row.timestamp = datetime(2026, 9, 18, 10, 19, tzinfo=ZoneInfo("UTC"))
    row.tool_name = "get_pr"
    row.server_name = "github"
    row.status = "refused"
    row.summary = "Denied by human approver"
    row.metadata_ = {"started_at": "2026-09-18T10:18:20+00:00"}
    mock_crud_activity.list_tool_calls_for_flow_execution.return_value = [row]

    result = await maybe_await(
        flows.read_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    assert len(result.mcp_usage_logs) == 1
    assert result.mcp_usage_logs[0]["status"] == "refused"
    assert result.mcp_usage_logs[0]["error"] == "Denied by human approver"


@pytest.mark.asyncio
async def test_read_flow_execution_not_found(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that reading a non-existent flow execution raises HTTPException."""
    # Arrange
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_without_workspace.return_value = None

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.read_flow_execution(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


def test_get_flow_execution_metrics_includes_limits_and_limit_status(
    mock_account: Account, mocker: MockerFixture
):
    """Pins limits and limit_status on the execution metrics response."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    execution = MagicMock()
    execution.id = execution_id
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    mock_metrics_service = mocker.patch(
        "preloop.services.execution_metrics.ExecutionMetricsService"
    )
    mock_metrics_service.return_value.get_execution_metrics.return_value = {
        "tool_calls": 0,
        "api_requests": 1,
        "token_usage": {"total_tokens": 250, "input_tokens": 200, "output_tokens": 50},
        "estimated_cost": 1.5,
        "has_pricing": True,
        "cost_is_partial": False,
        "unpriced_requests": 0,
        "unpriced_tokens": 0,
    }

    from preloop.services.flow_execution_limits import ExecutionLimits, ExecutionUsage

    mocker.patch(
        "preloop.services.flow_execution_limits.describe_execution_limits",
        return_value=(
            ExecutionLimits(max_total_tokens=1000, max_usd=5.0, max_turns=10),
            ExecutionUsage(total_tokens=250, cost_usd=1.5, turns=3),
        ),
    )

    result = flows.get_flow_execution_metrics(
        db=MagicMock(), execution_id=execution_id, current_user=mock_account
    )

    assert "limits" in result
    assert "limit_status" in result
    assert result["limits"] == {
        "max_total_tokens": 1000,
        "max_usd": 5.0,
        "max_turns": 10,
    }
    assert result["limit_status"] == {
        "total_tokens": 250,
        "estimated_cost_usd": 1.5,
        "turns": 3,
        "api_equivalent_cost_usd": None,
    }


@pytest.mark.asyncio
async def test_get_flow_execution_result(mock_account: Account, mocker: MockerFixture):
    """Tests that the structured result artifact is returned when present."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.status = "SUCCEEDED"
    execution.result = {
        "schema": "preloop.eval.result/v1",
        "status": "pass",
        "summary": "All checks passed",
        "metrics": {"latency_ms": 42},
    }
    execution.startup_receipt = {
        "commit": "a" * 40,
        "diff_unavailable_reason": "receipt_too_large",
        "_private": "hidden",
    }
    execution.evidence_receipt = None
    execution.evidence_archive = None
    mock_crud_flow_execution.get_without_workspace.return_value = execution
    # No bound receipt: the poll asks the download's question (#2189), and
    # here no evidence row exists either.
    latest = mocker.patch(
        "preloop.services.flow_artifacts.crud.latest", return_value=None
    )

    result = await maybe_await(
        flows.get_flow_execution_result(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    assert result["diff_unavailable_reason"] == "receipt_too_large"
    assert "startup_receipt" not in result
    latest.assert_called_once()
    assert result["execution_id"] == str(execution_id)
    assert result["status"] == "SUCCEEDED"
    assert result["result"] == execution.result
    assert result["evidence"]["status"] == "missing"
    assert result["evidence"]["kind"] == "evidence"
    assert result["evidence"]["integrity_verified"] is False
    mock_crud_flow_execution.get_without_workspace.assert_called_once_with(
        db=mocker.ANY, id=execution_id, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (None, None),
        (
            {
                "valid": False,
                "errors": [
                    {"path": "$.verdict", "message": "'verdict' is a required property"}
                ],
                "error_count": 1,
            },
            {
                "valid": False,
                "errors": [
                    {"path": "$.verdict", "message": "'verdict' is a required property"}
                ],
                "error_count": 1,
            },
        ),
        (
            {"valid": True, "errors": [], "error_count": 0},
            {"valid": True, "errors": [], "error_count": 0},
        ),
    ],
)
async def test_get_flow_execution_result_reports_schema_validation(
    mock_account: Account, mocker: MockerFixture, stored, expected
):
    """#868: the result endpoint says whether the document matched the schema."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    execution = MagicMock()
    execution.id = execution_id
    execution.status = "FAILED" if stored and not stored["valid"] else "SUCCEEDED"
    execution.result = {"status": "success"}
    execution.evidence_receipt = None
    execution.evidence_archive = None
    execution.result_schema_validation = stored
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    result = await maybe_await(
        flows.get_flow_execution_result(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    assert result["result"] == {"status": "success"}
    assert result["schema_validation"] == expected


@pytest.mark.asyncio
async def test_get_flow_execution_result_uses_persisted_receipt_not_inspect(
    mock_account: Account, mocker: MockerFixture
):
    """Frequent CI polls of /result must not inspect/decrypt evidence blobs."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    artifact_id = uuid.uuid4()
    execution = MagicMock()
    execution.id = execution_id
    execution.status = "FAILED"
    execution.result = {"schema": "preloop.cra.vulnscan/v1", "verdict": "fail"}
    execution.evidence_archive = None
    execution.evidence_receipt = {
        "status": "available",
        "kind": "evidence",
        "transport": "direct",
        "sha256": "abc",
        "artifact_id": str(artifact_id),
    }
    mock_crud_flow_execution.get_without_workspace.return_value = execution
    inspect = mocker.patch("preloop.services.flow_artifacts.inspect_evidence")
    load = mocker.patch("preloop.api.endpoints.flows.load_evidence")

    result = await maybe_await(
        flows.get_flow_execution_result(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    inspect.assert_not_called()
    load.assert_not_called()
    assert result["status"] == "FAILED"
    assert result["evidence"]["status"] == "available"
    assert result["evidence"]["integrity_verified"] is False
    assert result["evidence"]["artifact_id"] == str(artifact_id)


@pytest.mark.asyncio
async def test_get_flow_execution_result_no_artifact(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that 404 is raised when the execution reported no result."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.result = None
    # A finished execution without a result; an unfinished one answers 409.
    execution.status = "FAILED"
    mock_crud_flow_execution.get_without_workspace.return_value = execution

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.get_flow_execution_result(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "result" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_get_flow_execution_evidence_status_uses_persisted_receipt(
    mock_account: Account, mocker: MockerFixture
):
    """Status polls read the execution receipt only — no live artifact query."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    execution = MagicMock()
    execution.id = execution_id
    execution.evidence_archive = None
    execution.evidence_receipt = {
        "status": "available",
        "kind": "evidence",
        "transport": "direct",
        "sha256": "abc",
        "artifact_id": str(uuid.uuid4()),
    }
    mock_crud_flow_execution.get_without_workspace.return_value = execution
    inspect = mocker.patch("preloop.services.flow_artifacts.inspect_evidence")

    status = await maybe_await(
        flows.get_flow_execution_evidence_status(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    inspect.assert_not_called()
    assert status["status"] == "available"
    assert status["kind"] == "evidence"
    assert status["integrity_verified"] is False
    mock_crud_flow_execution.get_without_workspace.assert_called_once_with(
        db=mocker.ANY, id=execution_id, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
async def test_get_flow_execution_evidence(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that the captured evidence pack is served as a tar.gz download."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.evidence_archive = b"\x1f\x8b-fake-gzip-bytes"
    mock_crud_flow_execution.get_without_workspace.return_value = execution
    mocker.patch(
        "preloop.api.endpoints.flows.load_evidence",
        return_value=(
            b"\x1f\x8b-fake-gzip-bytes",
            {
                "status": "available",
                "sha256": "abc",
                "transport": "legacy",
                "kind": "evidence",
                "integrity_verified": True,
            },
        ),
    )

    response = await maybe_await(
        flows.get_flow_execution_evidence(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    assert response.body == b"\x1f\x8b-fake-gzip-bytes"
    assert response.media_type == "application/gzip"
    assert (
        response.headers["content-disposition"]
        == f'attachment; filename="evidence-{execution_id}.tar.gz"'
    )
    assert response.headers["x-preloop-evidence-status"] == "available"
    assert response.headers["x-preloop-evidence-kind"] == "evidence"
    assert response.headers["x-preloop-evidence-integrity"] == "verified"
    mock_crud_flow_execution.get_without_workspace.assert_called_once_with(
        db=mocker.ANY, id=execution_id, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
async def test_get_flow_execution_evidence_none_captured(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that 404 is raised when no evidence pack was captured."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.evidence_archive = None
    mock_crud_flow_execution.get_without_workspace.return_value = execution
    mocker.patch(
        "preloop.api.endpoints.flows.load_evidence",
        side_effect=flows.EvidenceUnavailableError(
            "missing", {"status": "missing", "execution_id": str(execution_id)}
        ),
    )

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.get_flow_execution_evidence(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "evidence" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_get_flow_execution_evidence_execution_not_found(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that 404 is raised for a non-existent execution."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_without_workspace.return_value = None

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.get_flow_execution_evidence(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_get_flow_execution_workspace(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that the captured workspace snapshot is served as a tar.gz download."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.workspace_snapshot = b"\x1f\x8b-fake-workspace-gzip"
    mock_crud_flow_execution.get.return_value = execution

    response = await maybe_await(
        flows.get_flow_execution_workspace(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    assert response.body == b"\x1f\x8b-fake-workspace-gzip"
    assert response.media_type == "application/gzip"
    assert (
        response.headers["content-disposition"]
        == f'attachment; filename="workspace-{execution_id}.tar.gz"'
    )
    mock_crud_flow_execution.get.assert_called_once_with(
        db=mocker.ANY, id=execution_id, account_id=mock_account.account_id
    )


@pytest.mark.asyncio
async def test_get_flow_execution_workspace_none_captured(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that 404 is raised when no workspace snapshot was captured."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )

    execution = MagicMock()
    execution.id = execution_id
    execution.workspace_snapshot = None
    mock_crud_flow_execution.get.return_value = execution

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.get_flow_execution_workspace(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "workspace" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_get_flow_execution_workspace_execution_not_found(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that 404 is raised for a non-existent execution."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = None

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.get_flow_execution_workspace(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_get_flow_execution_result_execution_not_found(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that 404 is raised for a non-existent execution."""
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_without_workspace.return_value = None

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.get_flow_execution_result(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_send_execution_command_execution_not_found(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that sending a command to non-existent execution raises HTTPException."""
    # Arrange
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = None

    # Mock get_nats_client
    mocker.patch(
        "preloop.sync.services.event_bus.get_nats_client",
        return_value=MagicMock(),
    )

    command_data = schemas.FlowExecutionCommand(
        command="stop",
        payload={},
    )

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.send_execution_command(
                db=MagicMock(),
                execution_id=execution_id,
                command_data=command_data,
                current_user=mock_account,
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_send_execution_command_stop_success(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that sending a stop command works correctly."""
    # Arrange
    execution_id = uuid.uuid4()
    flow_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = flow_id
    mock_execution.status = "RUNNING"
    mock_execution.agent_session_reference = "test-session-123"

    mock_flow = MagicMock()
    mock_flow.agent_type = "codex"

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    # The stop itself runs in the shared service (#1032).
    mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow_execution",
        mock_crud_flow_execution,
    )
    mock_crud_flow_execution.get.return_value = mock_execution
    mock_crud_flow_execution.update.return_value = mock_execution

    mock_crud_flow = mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = mock_flow

    log_crud = mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow_execution_log",
        new_callable=MagicMock,
    )

    # Mock get_nats_client
    mock_nats_client = MagicMock()
    mock_get_nats_client = mocker.patch(
        "preloop.sync.services.event_bus.get_nats_client",
        return_value=mock_nats_client,
    )

    # Mock CodexAgent
    mock_agent = MagicMock()
    mock_agent.get_logs = mocker.AsyncMock(return_value=["log line 1", "log line 2"])
    mock_agent.stop = mocker.AsyncMock()
    mocker.patch(
        "preloop.agents.codex.CodexAgent",
        return_value=mock_agent,
    )

    # Mock FlowExecutionOrchestrator.send_command
    mock_send_command = mocker.patch(
        "preloop.services.flow_orchestrator.FlowExecutionOrchestrator.send_command",
        new=mocker.AsyncMock(),
    )

    command_data = schemas.FlowExecutionCommand(
        command="stop",
        payload={},
    )

    # Act
    result = await maybe_await(
        flows.send_execution_command(
            db=MagicMock(),
            execution_id=execution_id,
            command_data=command_data,
            current_user=mock_account,
        )
    )

    # Assert
    assert result == {"status": "stopped"}
    mock_get_nats_client.assert_called_once()
    mock_agent.stop.assert_called_once_with("test-session-123")

    # One conditional status write. The container's lines are stored at once.
    assert mock_crud_flow_execution.mark_stopped.call_count == 1
    [batch] = [call.args[1] for call in log_crud.append_logs.call_args_list]
    assert [entry["payload"]["line"] for _, entry in batch] == [
        "log line 1",
        "log line 2",
    ]

    # An operator's stop records no automatic reason.
    final_call = mock_crud_flow_execution.mark_stopped.call_args
    assert final_call.kwargs["execution_id"] == execution_id
    assert final_call.kwargs["error_message"] == "Manually stopped by user"
    assert final_call.kwargs["stop_reason"] is None
    assert final_call.kwargs["stop_source"] is None

    # Verify send_command was called with nats_client
    mock_send_command.assert_called_once()
    call_kwargs = mock_send_command.call_args.kwargs
    assert call_kwargs["execution_id"] == str(execution_id)
    assert call_kwargs["command"] == "stop"
    assert call_kwargs["nats_client"] == mock_nats_client


@pytest.mark.asyncio
async def test_send_execution_command_stop_runner_backed_halts_runner(
    mock_account: Account, mocker: MockerFixture
):
    """Stopping a runner-leased execution flags the runner halt and never
    builds a container executor (the lease reference is not a Job name)."""
    # Arrange
    execution_id = uuid.uuid4()
    runner_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = uuid.uuid4()
    mock_execution.status = "RUNNING"
    mock_execution.agent_session_reference = f"runner:{runner_id}:{execution_id}"

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    # The stop itself runs in the shared service (#1032).
    mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow_execution",
        mock_crud_flow_execution,
    )
    mock_crud_flow_execution.get.return_value = mock_execution
    mock_crud_flow_execution.update.return_value = mock_execution

    mock_crud_flow_runner = mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow_runner",
        new_callable=MagicMock,
    )
    mock_crud_flow_runner.request_halt.return_value = True

    mock_nats_client = MagicMock()
    mocker.patch(
        "preloop.sync.services.event_bus.get_nats_client",
        return_value=mock_nats_client,
    )
    mock_codex_agent = mocker.patch("preloop.agents.codex.CodexAgent")
    mock_container_executor = mocker.patch(
        "preloop.agents.container.ContainerAgentExecutor"
    )
    mocker.patch(
        "preloop.services.flow_orchestrator.FlowExecutionOrchestrator.send_command",
        new=mocker.AsyncMock(),
    )

    command_data = schemas.FlowExecutionCommand(command="stop", payload={})

    # Act
    result = await maybe_await(
        flows.send_execution_command(
            db=MagicMock(),
            execution_id=execution_id,
            command_data=command_data,
            current_user=mock_account,
        )
    )

    # Assert
    assert result == {"status": "stopped"}
    mock_crud_flow_runner.request_halt.assert_called_once()
    halt_call = mock_crud_flow_runner.request_halt.call_args
    assert halt_call.kwargs["runner_id"] == runner_id
    # Halt names the execution, so the runner's other jobs keep running.
    assert halt_call.kwargs["execution_id"] == execution_id
    mock_codex_agent.assert_not_called()
    mock_container_executor.assert_not_called()
    mock_crud_flow_execution.mark_stopped.assert_called_once()


@pytest.mark.asyncio
async def test_send_execution_command_stop_queued_runner_touches_nothing(
    mock_account: Account, mocker: MockerFixture
):
    """Stopping a queued (not yet leased) execution skips both the runner
    halt and the container path; the status update alone releases it."""
    # Arrange
    execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = uuid.uuid4()
    mock_execution.status = "RUNNING"
    mock_execution.agent_session_reference = f"runner:queued:default:{execution_id}"

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    # The stop itself runs in the shared service (#1032).
    mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow_execution",
        mock_crud_flow_execution,
    )
    mock_crud_flow_execution.get.return_value = mock_execution
    mock_crud_flow_execution.update.return_value = mock_execution

    mock_crud_flow_runner = mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow_runner",
        new_callable=MagicMock,
    )

    mock_nats_client = MagicMock()
    mocker.patch(
        "preloop.sync.services.event_bus.get_nats_client",
        return_value=mock_nats_client,
    )
    mock_codex_agent = mocker.patch("preloop.agents.codex.CodexAgent")
    mock_container_executor = mocker.patch(
        "preloop.agents.container.ContainerAgentExecutor"
    )
    mocker.patch(
        "preloop.services.flow_orchestrator.FlowExecutionOrchestrator.send_command",
        new=mocker.AsyncMock(),
    )

    command_data = schemas.FlowExecutionCommand(command="stop", payload={})

    # Act
    result = await maybe_await(
        flows.send_execution_command(
            db=MagicMock(),
            execution_id=execution_id,
            command_data=command_data,
            current_user=mock_account,
        )
    )

    # Assert
    assert result == {"status": "stopped"}
    mock_crud_flow_runner.get.assert_not_called()
    mock_codex_agent.assert_not_called()
    mock_container_executor.assert_not_called()
    mock_crud_flow_execution.mark_stopped.assert_called_once()


@pytest.mark.asyncio
async def test_send_execution_command_stop_pending_execution(
    mock_account: Account, mocker: MockerFixture
):
    """A run still queued can be stopped, and the status write is the whole
    stop: PENDING is in the stoppable set, there is no session reference, so
    no runner and no container executor are reached for a run that never
    started. The console offers Stop on these rows on the strength of this."""
    # Arrange
    execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = uuid.uuid4()
    mock_execution.status = "PENDING"
    mock_execution.agent_session_reference = None

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    # The stop itself runs in the shared service (#1032).
    mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow_execution",
        mock_crud_flow_execution,
    )
    mock_crud_flow_execution.get.return_value = mock_execution
    mock_crud_flow_execution.update.return_value = mock_execution

    mock_crud_flow_runner = mocker.patch(
        "preloop.services.flow_execution_stop.crud_flow_runner",
        new_callable=MagicMock,
    )

    mock_nats_client = MagicMock()
    mocker.patch(
        "preloop.sync.services.event_bus.get_nats_client",
        return_value=mock_nats_client,
    )
    mock_codex_agent = mocker.patch("preloop.agents.codex.CodexAgent")
    mock_container_executor = mocker.patch(
        "preloop.agents.container.ContainerAgentExecutor"
    )
    mocker.patch(
        "preloop.services.flow_orchestrator.FlowExecutionOrchestrator.send_command",
        new=mocker.AsyncMock(),
    )

    command_data = schemas.FlowExecutionCommand(command="stop", payload={})

    # Act
    result = await maybe_await(
        flows.send_execution_command(
            db=MagicMock(),
            execution_id=execution_id,
            command_data=command_data,
            current_user=mock_account,
        )
    )

    # Assert
    assert result == {"status": "stopped"}
    mock_crud_flow_runner.get.assert_not_called()
    mock_codex_agent.assert_not_called()
    mock_container_executor.assert_not_called()
    assert mock_crud_flow_execution.append_log.call_count == 0
    final_call = mock_crud_flow_execution.mark_stopped.call_args
    assert final_call.kwargs["error_message"] == "Manually stopped by user"


def _mock_execution_log_row(execution_id: uuid.UUID, message: str) -> MagicMock:
    row = MagicMock()
    row.id = uuid.uuid4()
    row.execution_id = execution_id
    row.timestamp = datetime(2026, 9, 5, 12, 0, 0)
    row.log_type = "agent_log_line"
    row.metadata_ = {}
    row.message = message
    return row


@pytest.mark.asyncio
async def test_get_flow_execution_logs_runner_backed_reads_database(
    mock_account: Account, mocker: MockerFixture
):
    """A running execution leased to a private runner reads logs from the
    database (streamed over the runner WebSocket), never from Kubernetes."""
    # Arrange
    execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.status = "RUNNING"
    mock_execution.agent_session_reference = f"runner:{uuid.uuid4()}:{execution_id}"
    mock_execution.execution_logs = None

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_without_workspace.return_value = mock_execution

    mock_log_crud = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution_log",
        new_callable=MagicMock,
    )
    mock_log_crud.get_by_execution_id.return_value = [
        _mock_execution_log_row(execution_id, "line one"),
        _mock_execution_log_row(execution_id, "line two"),
    ]

    mock_create_executor = mocker.patch("preloop.agents.create_agent_executor")

    # Act
    result = await maybe_await(
        flows.get_flow_execution_logs(
            db=MagicMock(),
            execution_id=execution_id,
            current_user=mock_account,
        )
    )

    # Assert
    assert result["source"] == "database"
    assert [entry["payload"]["message"] for entry in result["logs"]] == [
        "line one",
        "line two",
    ]
    assert [entry["log_id"] for entry in result["logs"]] == [
        str(row.id) for row in mock_log_crud.get_by_execution_id.return_value
    ]
    mock_create_executor.assert_not_called()


@pytest.mark.asyncio
async def test_get_flow_execution_logs_queued_runner_reads_database(
    mock_account: Account, mocker: MockerFixture
):
    """A queued execution (no runner yet) also skips the container path, so
    the queue-status entries in the database stay visible."""
    # Arrange
    execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.status = "RUNNING"
    mock_execution.agent_session_reference = f"runner:queued:default:{execution_id}"
    mock_execution.execution_logs = None

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get_without_workspace.return_value = mock_execution

    mock_log_crud = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution_log",
        new_callable=MagicMock,
    )
    mock_log_crud.get_by_execution_id.return_value = [
        _mock_execution_log_row(execution_id, "agent_status"),
    ]

    mock_create_executor = mocker.patch("preloop.agents.create_agent_executor")

    # Act
    result = await maybe_await(
        flows.get_flow_execution_logs(
            db=MagicMock(),
            execution_id=execution_id,
            current_user=mock_account,
        )
    )

    # Assert
    assert result["source"] == "database"
    assert len(result["logs"]) == 1
    mock_create_executor.assert_not_called()


@pytest.mark.asyncio
async def test_send_execution_command_other_command_success(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that sending a non-stop command works correctly via NATS."""
    # Arrange
    execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = mock_execution

    # Mock get_nats_client
    mock_nats_client = MagicMock()
    mock_get_nats_client = mocker.patch(
        "preloop.sync.services.event_bus.get_nats_client",
        return_value=mock_nats_client,
    )

    # Mock FlowExecutionOrchestrator.send_command
    mock_send_command = mocker.patch(
        "preloop.services.flow_orchestrator.FlowExecutionOrchestrator.send_command",
        new=mocker.AsyncMock(),
    )

    command_data = schemas.FlowExecutionCommand(
        command="send_message",
        payload={"message": "test message"},
    )

    # Act
    result = await maybe_await(
        flows.send_execution_command(
            db=MagicMock(),
            execution_id=execution_id,
            command_data=command_data,
            current_user=mock_account,
        )
    )

    # Assert
    assert result == {"status": "command_sent"}
    mock_get_nats_client.assert_called_once()

    # Verify send_command was called with nats_client
    mock_send_command.assert_called_once()
    call_kwargs = mock_send_command.call_args.kwargs
    assert call_kwargs["execution_id"] == str(execution_id)
    assert call_kwargs["command"] == "send_message"
    assert call_kwargs["payload"] == {"message": "test message"}
    assert call_kwargs["nats_client"] == mock_nats_client


@pytest.mark.asyncio
async def test_send_execution_command_nats_failure(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that command sending fails gracefully when NATS is unavailable."""
    # Arrange
    execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = mock_execution

    # Mock get_nats_client to raise an exception
    mocker.patch(
        "preloop.sync.services.event_bus.get_nats_client",
        side_effect=Exception("NATS connection failed"),
    )

    # Mock FlowExecutionOrchestrator.send_command to raise an exception
    mocker.patch(
        "preloop.services.flow_orchestrator.FlowExecutionOrchestrator.send_command",
        new=mocker.AsyncMock(side_effect=RuntimeError("NATS client not available")),
    )

    command_data = schemas.FlowExecutionCommand(
        command="send_message",
        payload={"message": "test message"},
    )

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.send_execution_command(
                db=MagicMock(),
                execution_id=execution_id,
                command_data=command_data,
                current_user=mock_account,
            )
        )

    assert exc_info.value.status_code == 500
    assert "Failed to send command" in str(exc_info.value.detail)


# ============================================================================
# Retry Flow Execution Tests
# ============================================================================


@pytest.mark.asyncio
async def test_retry_flow_execution_not_found(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that retrying a non-existent execution raises 404."""
    # Arrange
    execution_id = uuid.uuid4()
    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = None

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.retry_flow_execution(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "not found" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["PENDING", "INITIALIZING", "STARTING", "RUNNING"])
async def test_retry_flow_execution_non_retryable_status(
    mock_account: Account, mocker: MockerFixture, status: str
) -> None:
    """In-flight work must finish before it can be repeated."""
    # Arrange
    execution_id = uuid.uuid4()
    flow_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = flow_id
    mock_execution.status = status

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = mock_execution

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.retry_flow_execution(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 400
    assert "still running" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["_answers", "_children"])
async def test_retry_flow_execution_points_park_resumes_to_the_original(
    mock_account: Account, mocker: MockerFixture, key: str
) -> None:
    """A completed continuation points the operator back to the parked run."""
    parked_id, execution_id, flow_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    mocker.patch.object(
        flows.crud_flow_execution,
        "get",
        return_value=MagicMock(
            id=execution_id,
            flow_id=flow_id,
            status="SUCCEEDED",
            trigger_event_details={key: {"resumed_from_execution_id": str(parked_id)}},
        ),
    )
    mocker.patch.object(flows.crud_flow, "get", return_value=MagicMock(id=flow_id))
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.retry_flow_execution(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 409
    assert f"Retry the original execution {parked_id}" in exc_info.value.detail


@pytest.mark.asyncio
async def test_retry_flow_execution_flow_deleted(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that retrying an execution whose flow was deleted raises 404."""
    # Arrange
    execution_id = uuid.uuid4()
    flow_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = flow_id
    mock_execution.status = "FAILED"  # Retryable

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = mock_execution

    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = None  # Flow no longer exists

    # Act & Assert
    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.retry_flow_execution(
                db=MagicMock(), execution_id=execution_id, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 404
    assert "no longer exists" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_trigger_flow_execution_records_who_ran_it(
    mock_account: Account, mocker: MockerFixture
):
    """A manual run carries the operator's name into the execution subject.

    Without it the console can only say "Manual Test Run" for every run of
    every flow, which is exactly the row that wave 4 set out to fix.
    """
    # Arrange
    flow_id = uuid.uuid4()
    execution_id = uuid.uuid4()

    mock_flow = MagicMock()
    mock_flow.id = flow_id
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = mock_flow

    mock_trigger_service = MagicMock()
    mock_trigger_service.trigger_flow = mocker.AsyncMock(
        return_value={"id": str(execution_id), "status": "PENDING"}
    )
    mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService",
        return_value=mock_trigger_service,
    )

    # Act
    await maybe_await(
        flows.trigger_flow_execution(
            db=MagicMock(),
            flow_id=flow_id,
            current_user=mock_account,
            trigger_event_data={"issue": 7},
        )
    )

    # Assert
    call_kwargs = mock_trigger_service.trigger_flow.call_args.kwargs
    assert call_kwargs["test_mode"] is True
    assert call_kwargs["triggered_by"] == mock_account.email


def test_display_name_prefers_the_person_over_the_login():
    """The row should read like a person, not like a database column."""
    user = MagicMock()
    user.full_name = "Jane Doe"
    user.username = "jdoe"
    user.email = "jane.doe@example.com"
    assert flows._display_name(user) == "Jane Doe"

    user.full_name = "   "
    assert flows._display_name(user) == "jdoe"

    user.username = None
    assert flows._display_name(user) == "jane.doe@example.com"


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["manual", "matrix", "retry"])
@pytest.mark.parametrize("expected_conflict", [True, False])
async def test_triage_entry_conflicts_are_client_errors_without_hiding_bugs(
    mock_account: Account,
    mocker: MockerFixture,
    entry: str,
    expected_conflict: bool,
) -> None:
    """Only explicit controller rejection becomes a reviewable HTTP conflict."""
    from preloop.services.issue_triage_controller import TriageControllerError

    flow_id, execution_id = uuid.uuid4(), uuid.uuid4()
    mocker.patch.object(flows.crud_flow, "get", return_value=MagicMock(id=flow_id))
    mocker.patch.object(
        flows.crud_flow_execution,
        "get",
        return_value=MagicMock(
            id=execution_id,
            flow_id=flow_id,
            status="FAILED",
            trigger_event_details={},
        ),
    )
    mocker.patch.object(flows, "_validate_matrix", return_value=[{}])
    rejection = (
        TriageControllerError("triage_context_changed")
        if expected_conflict
        else ValueError("unexpected_internal_bug")
    )
    trigger = MagicMock()
    trigger.trigger_flow = mocker.AsyncMock(side_effect=rejection)
    trigger.trigger_flow_matrix = mocker.AsyncMock(side_effect=rejection)
    mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService",
        return_value=trigger,
    )
    with pytest.raises(HTTPException if expected_conflict else ValueError) as caught:
        if entry == "retry":
            await maybe_await(
                flows.retry_flow_execution(
                    db=MagicMock(),
                    execution_id=execution_id,
                    current_user=mock_account,
                )
            )
        else:
            await maybe_await(
                flows.trigger_flow_execution(
                    db=MagicMock(),
                    flow_id=flow_id,
                    current_user=mock_account,
                    trigger_event_data={"matrix": [{}]} if entry == "matrix" else {},
                )
            )
    if expected_conflict:
        assert caught.value.status_code == 409
        assert caught.value.detail == "triage_context_changed"
    else:
        assert str(caught.value) == "unexpected_internal_bug"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [
        "FAILED",
        "SUCCEEDED",
        "SKIPPED",
        "TIMED_OUT",
        "ABORTED",
        "CANCELED",
        "COMPLETED",
        "ERROR",
    ],
)
async def test_retry_flow_execution_success_finished(
    mock_account: Account, mocker: MockerFixture, status: str
) -> None:
    """A finished run repeats its trigger and records the requesting user."""
    # Arrange
    execution_id = uuid.uuid4()
    flow_id = uuid.uuid4()
    new_execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = flow_id
    mock_execution.status = status
    mock_execution.trigger_event_details = {"event": "test", "data": {"pr": 123}}

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = mock_execution

    mock_flow = MagicMock()
    mock_flow.id = flow_id
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = mock_flow

    # Mock the FlowTriggerService - patch at the source since it's imported inside the function
    mock_trigger_service = MagicMock()
    mock_trigger_service.trigger_flow = mocker.AsyncMock(
        return_value={
            "id": str(new_execution_id),
            "status": "PENDING",
            "flow_id": str(flow_id),
        }
    )
    mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService",
        return_value=mock_trigger_service,
    )
    audit = mocker.patch.object(flows, "log_config_change")

    # Act
    result = await maybe_await(
        flows.retry_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    # Assert - backend returns { id, status, flow_id }
    assert result["id"] == str(new_execution_id)
    assert result["status"] == "PENDING"

    # Verify trigger_flow was called with correct parameters
    mock_trigger_service.trigger_flow.assert_called_once()
    call_kwargs = mock_trigger_service.trigger_flow.call_args.kwargs
    assert call_kwargs["flow_id"] == flow_id
    assert call_kwargs["test_mode"] is False
    assert call_kwargs["trigger_event_data"] == mock_execution.trigger_event_details
    assert call_kwargs["retry_of_execution_id"] == execution_id
    # A retry is attributed to whoever pressed retry, not to the original run.
    assert call_kwargs["triggered_by"] == mock_account.email
    assert audit.call_args.kwargs["user"] is mock_account
    assert audit.call_args.kwargs["new_value"]["retry_of_execution_id"] == str(
        execution_id
    )


@pytest.mark.asyncio
async def test_retry_flow_execution_success_stopped(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that retrying a stopped execution works correctly."""
    # Arrange
    execution_id = uuid.uuid4()
    flow_id = uuid.uuid4()
    new_execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = flow_id
    mock_execution.status = "STOPPED"
    mock_execution.trigger_event_details = {"event": "push"}

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = mock_execution

    mock_flow = MagicMock()
    mock_flow.id = flow_id
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = mock_flow

    # Mock the FlowTriggerService - patch at the source since it's imported inside the function
    mock_trigger_service = MagicMock()
    mock_trigger_service.trigger_flow = mocker.AsyncMock(
        return_value={
            "id": str(new_execution_id),
            "status": "PENDING",
            "flow_id": str(flow_id),
        }
    )
    mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService",
        return_value=mock_trigger_service,
    )

    # Act
    result = await maybe_await(
        flows.retry_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    # Assert - backend returns { id, status, flow_id }
    assert result["id"] == str(new_execution_id)

    # Verify retry_of_execution_id is passed
    call_kwargs = mock_trigger_service.trigger_flow.call_args.kwargs
    assert call_kwargs["retry_of_execution_id"] == execution_id


@pytest.mark.asyncio
async def test_retry_flow_execution_success_timeout(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that retrying a timed-out execution works correctly."""
    # Arrange
    execution_id = uuid.uuid4()
    flow_id = uuid.uuid4()
    new_execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = flow_id
    mock_execution.status = "TIMEOUT"
    mock_execution.trigger_event_details = {}

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = mock_execution

    mock_flow = MagicMock()
    mock_flow.id = flow_id
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = mock_flow

    # Mock the FlowTriggerService - patch at the source since it's imported inside the function
    mock_trigger_service = MagicMock()
    mock_trigger_service.trigger_flow = mocker.AsyncMock(
        return_value={
            "id": str(new_execution_id),
            "status": "PENDING",
            "flow_id": str(flow_id),
        }
    )
    mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService",
        return_value=mock_trigger_service,
    )

    # Act
    result = await maybe_await(
        flows.retry_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    # Assert - backend returns { id, status, flow_id }
    assert result["id"] == str(new_execution_id)


@pytest.mark.asyncio
async def test_retry_flow_execution_success_cancelled(
    mock_account: Account, mocker: MockerFixture
):
    """Tests that retrying a cancelled execution works correctly."""
    # Arrange
    execution_id = uuid.uuid4()
    flow_id = uuid.uuid4()
    new_execution_id = uuid.uuid4()

    mock_execution = MagicMock()
    mock_execution.id = execution_id
    mock_execution.flow_id = flow_id
    mock_execution.status = "CANCELLED"
    mock_execution.trigger_event_details = {
        "pr_url": "https://github.com/org/repo/pull/1"
    }

    mock_crud_flow_execution = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow_execution",
        new_callable=MagicMock,
    )
    mock_crud_flow_execution.get.return_value = mock_execution

    mock_flow = MagicMock()
    mock_flow.id = flow_id
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    mock_crud_flow.get.return_value = mock_flow

    # Mock the FlowTriggerService - patch at the source since it's imported inside the function
    mock_trigger_service = MagicMock()
    mock_trigger_service.trigger_flow = mocker.AsyncMock(
        return_value={
            "id": str(new_execution_id),
            "status": "PENDING",
            "flow_id": str(flow_id),
        }
    )
    mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService",
        return_value=mock_trigger_service,
    )

    # Act
    result = await maybe_await(
        flows.retry_flow_execution(
            db=MagicMock(), execution_id=execution_id, current_user=mock_account
        )
    )

    # Assert - backend returns { id, status, flow_id }
    assert result["id"] == str(new_execution_id)

    # Verify trigger_event_data is preserved from original execution
    call_kwargs = mock_trigger_service.trigger_flow.call_args.kwargs
    assert call_kwargs["trigger_event_data"] == mock_execution.trigger_event_details


# ---------------------------------------------------------------------------
# Schedule (cron) trigger endpoint guards
# ---------------------------------------------------------------------------

from preloop.models.schemas.flow import (  # noqa: E402
    CronSchedule,
    DailySchedule,
    IntervalSchedule,
    WeeklySchedule,
)


def _schedule_flow_create(**overrides) -> schemas.FlowCreate:
    """Build a FlowCreate payload for a schedule-triggered flow."""
    payload = dict(
        name="Nightly Scan",
        prompt_template="Run the nightly scan",
        agent_type="openhands",
        agent_config={},
        trigger_event_source="schedule",
        schedule_config=CronSchedule(expr="0 2 * * *", timezone="UTC"),
    )
    payload.update(overrides)
    return schemas.FlowCreate(**payload)


def _mock_crud_flow_no_conflicts(mocker: MockerFixture) -> MagicMock:
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow", new_callable=MagicMock
    )
    mock_crud_flow.get_by_name_and_account.return_value = None
    mock_crud_flow.get_global_preset_by_name.return_value = None
    return mock_crud_flow


@pytest.mark.asyncio
async def test_create_schedule_flow_without_config_rejected(
    mock_account: Account, mocker: MockerFixture
):
    """trigger_event_source='schedule' without schedule_config is a 400."""
    _mock_crud_flow_no_conflicts(mocker)
    flow_in = _schedule_flow_create(schedule_config=None)

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.create_flow(
                db=MagicMock(), flow_in=flow_in, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 400
    assert "schedule_config" in exc_info.value.detail


NEVER_FIRES = "0 0 31 2 *"


@pytest.mark.asyncio
async def test_create_flow_with_schedule_that_never_fires_rejected(
    mock_account: Account, mocker: MockerFixture
) -> None:
    """31 February parses as cron, but such a flow would never run."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    flow_in = _schedule_flow_create(schedule_config=CronSchedule(expr=NEVER_FIRES))

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.create_flow(
                db=MagicMock(), flow_in=flow_in, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 422
    assert "never fires" in exc_info.value.detail
    mock_crud_flow.create.assert_not_called()


@pytest.mark.parametrize(
    ("source", "stored", "update", "refused"),
    [
        (
            "schedule",
            {"type": "cron", "expr": "0 2 * * *", "timezone": "UTC"},
            {"schedule_config": {"type": "cron", "expr": NEVER_FIRES}},
            True,
        ),
        (
            "webhook",
            {"type": "cron", "expr": NEVER_FIRES, "timezone": "UTC"},
            {"trigger_event_source": "schedule"},
            True,
        ),
        # A flow saved before this check stays editable, in either stored shape.
        (
            "schedule",
            {"cron": NEVER_FIRES, "timezone": "UTC"},
            {"description": "Renamed"},
            False,
        ),
        (
            "schedule",
            {"cron": NEVER_FIRES, "timezone": "UTC"},
            {"schedule_config": {"type": "cron", "expr": NEVER_FIRES}},
            False,
        ),
        (
            "schedule",
            {"cron": NEVER_FIRES, "timezone": "UTC"},
            {"schedule_config": {"type": "cron", "expr": "0 2 * * *"}},
            False,
        ),
    ],
)
def test_update_refuses_only_a_changed_schedule_that_never_fires(
    mock_account: Account,
    mocker: MockerFixture,
    source: str,
    stored: dict,
    update: dict,
    refused: bool,
) -> None:
    """A new or changed schedule needs a run time; an unchanged one is kept."""
    _mock_crud_flow_no_conflicts(mocker)
    flow = MagicMock(
        agent_type="opencode",
        agent_config={},
        trigger_event_source=source,
        trigger_config=None,
        schedule_config=stored,
        source_preset_id=None,
        ai_model_id=None,
    )
    flow_in = schemas.FlowUpdate(**update)

    def prepare() -> None:
        flows.prepare_flow_update(
            db=MagicMock(), flow=flow, flow_in=flow_in, current_user=mock_account
        )

    if not refused:
        prepare()
        return
    with pytest.raises(HTTPException) as exc_info:
        prepare()
    assert exc_info.value.status_code == 422
    assert "never fires" in exc_info.value.detail


@pytest.mark.asyncio
async def test_create_flow_with_schedule_config_defaults_source(
    mock_account: Account, mocker: MockerFixture
):
    """schedule_config alone implies a schedule trigger (like webhook does).

    The source is defaulted, trigger_event_types is forced to ['schedule'],
    no webhook secret is generated, and the response carries schedule_state.
    """
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    flow_in = _schedule_flow_create(
        trigger_event_source=None, trigger_event_types=["schedule"]
    )

    def fake_create(db, flow_in, account_id, created_by_user_id=None):
        return schemas.FlowResponse(
            **flow_in.model_dump(),
            id=uuid.uuid4(),
            created_at=datetime.now(ZoneInfo("UTC")),
            updated_at=datetime.now(ZoneInfo("UTC")),
        )

    mock_crud_flow.create.side_effect = fake_create

    result = await maybe_await(
        flows.create_flow(db=MagicMock(), flow_in=flow_in, current_user=mock_account)
    )

    assert flow_in.trigger_event_source == "schedule"
    assert flow_in.trigger_event_types == ["schedule"]
    assert flow_in.webhook_config is None
    assert result.schedule_state is not None
    assert result.schedule_state["active"] is True
    assert result.schedule_state["cron"] == "0 2 * * *"
    assert result.schedule_state["timezone"] == "UTC"
    assert result.schedule_state["next_run_at"] is not None


@pytest.mark.asyncio
async def test_create_flow_forces_schedule_event_types(
    mock_account: Account, mocker: MockerFixture
):
    """Client-supplied trigger_event_types are overridden for schedules."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    flow_in = _schedule_flow_create(trigger_event_types=["pull_request_created"])
    mock_crud_flow.create.return_value = schemas.FlowResponse(
        **flow_in.model_dump(exclude={"trigger_event_types"}),
        trigger_event_types=["schedule"],
        id=uuid.uuid4(),
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
    )

    await maybe_await(
        flows.create_flow(db=MagicMock(), flow_in=flow_in, current_user=mock_account)
    )

    assert flow_in.trigger_event_types == ["schedule"]
    mock_crud_flow.create.assert_called_once()


@pytest.mark.asyncio
async def test_create_flow_schedule_config_with_other_source_rejected(
    mock_account: Account, mocker: MockerFixture
):
    """schedule_config on a non-schedule trigger source is a 400, not inert."""
    _mock_crud_flow_no_conflicts(mocker)
    flow_in = _schedule_flow_create(
        trigger_event_source="github", trigger_event_types=["commit_to_main"]
    )

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.create_flow(
                db=MagicMock(), flow_in=flow_in, current_user=mock_account
            )
        )

    assert exc_info.value.status_code == 400
    assert "trigger_event_source" in exc_info.value.detail


@pytest.mark.asyncio
async def test_update_schedule_flow_cannot_clear_config(
    mock_account: Account, mocker: MockerFixture
):
    """Explicitly clearing schedule_config on a schedule flow is a 400."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    mock_flow = MagicMock()
    mock_flow.agent_type = "opencode"
    mock_flow.agent_config = {}
    mock_flow.name = "Nightly Scan"
    mock_flow.trigger_event_source = "schedule"
    mock_flow.schedule_config = {"cron": "0 2 * * *", "timezone": "UTC"}
    mock_flow.source_preset_id = None
    mock_crud_flow.get.return_value = mock_flow

    flow_update = schemas.FlowUpdate(schedule_config=None)

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.update_flow(
                db=MagicMock(),
                flow_id=uuid.uuid4(),
                flow_in=flow_update,
                current_user=mock_account,
            )
        )

    assert exc_info.value.status_code == 400
    assert "schedule_config" in exc_info.value.detail
    mock_crud_flow.update.assert_not_called()


@pytest.mark.asyncio
async def test_update_flow_to_schedule_source_requires_config(
    mock_account: Account, mocker: MockerFixture
):
    """Switching a flow to schedule without a stored/sent config is a 400."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    mock_flow = MagicMock()
    mock_flow.agent_type = "opencode"
    mock_flow.agent_config = {}
    mock_flow.name = "Webhook Flow"
    mock_flow.trigger_event_source = "webhook"
    mock_flow.schedule_config = None
    mock_flow.source_preset_id = None
    mock_crud_flow.get.return_value = mock_flow

    flow_update = schemas.FlowUpdate(trigger_event_source="schedule")

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.update_flow(
                db=MagicMock(),
                flow_id=uuid.uuid4(),
                flow_in=flow_update,
                current_user=mock_account,
            )
        )

    assert exc_info.value.status_code == 400
    assert "schedule_config" in exc_info.value.detail
    mock_crud_flow.update.assert_not_called()


@pytest.mark.asyncio
async def test_update_flow_schedule_config_on_webhook_flow_rejected(
    mock_account: Account, mocker: MockerFixture
):
    """Sending schedule_config to a webhook flow (source unchanged) is a 400."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    mock_flow = MagicMock()
    mock_flow.agent_type = "opencode"
    mock_flow.agent_config = {}
    mock_flow.name = "Webhook Flow"
    mock_flow.trigger_event_source = "webhook"
    mock_flow.schedule_config = None
    mock_flow.source_preset_id = None
    mock_crud_flow.get.return_value = mock_flow

    flow_update = schemas.FlowUpdate(
        schedule_config=CronSchedule(expr="0 2 * * *", timezone="UTC")
    )

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            flows.update_flow(
                db=MagicMock(),
                flow_id=uuid.uuid4(),
                flow_in=flow_update,
                current_user=mock_account,
            )
        )

    assert exc_info.value.status_code == 400
    assert "trigger_event_source" in exc_info.value.detail
    mock_crud_flow.update.assert_not_called()


@pytest.mark.asyncio
async def test_update_flow_switch_to_webhook_generates_secret(
    mock_account: Account, mocker: MockerFixture
):
    """Switching a flow with no webhook_config to a webhook trigger
    auto-generates a webhook secret (mirrors the create path; cloned
    presets start with trigger_event_source=None and no secret)."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    flow_id = uuid.uuid4()
    mock_flow = MagicMock()
    mock_flow.agent_type = "opencode"
    mock_flow.agent_config = {}
    mock_flow.ai_model_id = None
    mock_flow.name = "Cloned Preset Flow"
    mock_flow.trigger_event_source = None
    mock_flow.webhook_config = None
    mock_flow.schedule_config = None
    mock_flow.source_preset_id = None
    mock_flow.is_enabled = True
    mock_crud_flow.get.return_value = mock_flow

    flow_update = schemas.FlowUpdate(
        trigger_event_source="webhook",
        trigger_event_types=["webhook"],
    )
    mock_crud_flow.update.return_value = schemas.FlowResponse(
        id=flow_id,
        name="Cloned Preset Flow",
        trigger_event_source="webhook",
        trigger_event_types=["webhook"],
        prompt_template="p",
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
    )

    await maybe_await(
        flows.update_flow(
            db=MagicMock(),
            flow_id=flow_id,
            flow_in=flow_update,
            current_user=mock_account,
        )
    )

    assert flow_update.webhook_config is not None
    assert flow_update.webhook_config.webhook_secret
    assert len(flow_update.webhook_config.webhook_secret) >= 32


@pytest.mark.asyncio
async def test_update_flow_webhook_keeps_existing_secret(
    mock_account: Account, mocker: MockerFixture
):
    """Updating a webhook flow that already has a secret does not
    overwrite it."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    flow_id = uuid.uuid4()
    mock_flow = MagicMock()
    mock_flow.agent_type = "opencode"
    mock_flow.agent_config = {}
    mock_flow.ai_model_id = None
    mock_flow.name = "Webhook Flow"
    mock_flow.trigger_event_source = "webhook"
    mock_flow.webhook_config = {"webhook_secret": "existing-secret"}
    mock_flow.schedule_config = None
    mock_flow.source_preset_id = None
    mock_flow.is_enabled = True
    mock_crud_flow.get.return_value = mock_flow

    flow_update = schemas.FlowUpdate(name="Renamed Webhook Flow")
    mock_crud_flow.update.return_value = schemas.FlowResponse(
        id=flow_id,
        name="Renamed Webhook Flow",
        trigger_event_source="webhook",
        trigger_event_types=["webhook"],
        prompt_template="p",
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
    )

    await maybe_await(
        flows.update_flow(
            db=MagicMock(),
            flow_id=flow_id,
            flow_in=flow_update,
            current_user=mock_account,
        )
    )

    assert flow_update.webhook_config is None


def _webhook_update_flow(mocker, *, source, webhook_config):
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    mock_flow = MagicMock()
    mock_flow.agent_type = "opencode"
    mock_flow.agent_config = {}
    mock_flow.ai_model_id = None
    mock_flow.name = "Reviewer"
    mock_flow.trigger_event_source = source
    mock_flow.webhook_config = webhook_config
    mock_flow.schedule_config = None
    mock_flow.source_preset_id = None
    mock_flow.is_enabled = True
    mock_crud_flow.get.return_value = mock_flow
    mock_crud_flow.update.return_value = schemas.FlowResponse(
        id=uuid.uuid4(),
        name="Reviewer",
        trigger_event_source=source,
        trigger_event_types=["webhook"],
        prompt_template="p",
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
    )
    return mock_crud_flow


@pytest.mark.asyncio
async def test_update_flow_setting_supersede_keeps_the_webhook_secret(
    mock_account: Account, mocker: MockerFixture
):
    """Turning on supersede_on_update does not need, or lose, the secret."""
    _webhook_update_flow(
        mocker, source="webhook", webhook_config={"webhook_secret": "existing-secret"}
    )
    flow_update = schemas.FlowUpdate(
        webhook_config=schemas.WebhookConfig(supersede_on_update=True)
    )

    await maybe_await(
        flows.update_flow(
            db=MagicMock(),
            flow_id=uuid.uuid4(),
            flow_in=flow_update,
            current_user=mock_account,
        )
    )

    assert flow_update.webhook_config.webhook_secret == "existing-secret"
    assert flow_update.webhook_config.supersede_on_update is True


@pytest.mark.asyncio
async def test_update_flow_switch_to_webhook_keeps_supersede_flag(
    mock_account: Account, mocker: MockerFixture
):
    """A tracker flow with only the flag gets a secret added, flag intact."""
    _webhook_update_flow(
        mocker, source=None, webhook_config={"supersede_on_update": True}
    )
    flow_update = schemas.FlowUpdate(
        trigger_event_source="webhook", trigger_event_types=["webhook"]
    )

    await maybe_await(
        flows.update_flow(
            db=MagicMock(),
            flow_id=uuid.uuid4(),
            flow_in=flow_update,
            current_user=mock_account,
        )
    )

    assert len(flow_update.webhook_config.webhook_secret) >= 32
    assert flow_update.webhook_config.supersede_on_update is True


@pytest.mark.asyncio
async def test_create_webhook_flow_keeps_supersede_flag(
    mock_account: Account, mocker: MockerFixture
):
    """The generated secret is added to, not substituted for, the config."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    mock_crud_flow.create.side_effect = lambda db, flow_in, account_id, **_: (
        schemas.FlowResponse(
            **flow_in.model_dump(),
            id=uuid.uuid4(),
            created_at=datetime.now(ZoneInfo("UTC")),
            updated_at=datetime.now(ZoneInfo("UTC")),
        )
    )
    flow_in = schemas.FlowCreate(
        name="Webhook reviewer",
        prompt_template="p",
        agent_type="codex",
        agent_config={},
        trigger_event_source="webhook",
        webhook_config=schemas.WebhookConfig(
            supersede_on_update=True, dedupe_path="data.id"
        ),
    )

    await maybe_await(
        flows.create_flow(db=MagicMock(), flow_in=flow_in, current_user=mock_account)
    )

    assert len(flow_in.webhook_config.webhook_secret) >= 32
    assert flow_in.webhook_config.supersede_on_update is True
    assert flow_in.webhook_config.dedupe_path == "data.id"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("supplied_config", "trigger_source", "expected_supersede"),
    [
        (None, "github", True),
        (None, "webhook", True),
        ({}, "github", False),
        ({"supersede_on_update": False}, "github", False),
    ],
)
async def test_create_from_preset_inherits_only_omitted_webhook_config(
    mock_account: Account,
    mocker: MockerFixture,
    supplied_config: dict | None,
    trigger_source: str,
    expected_supersede: bool,
):
    """Preset defaults apply only when the caller leaves the config unspecified."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    preset_id = uuid.uuid4()
    mock_crud_flow.get.return_value = MagicMock(
        id=preset_id,
        is_preset=True,
        account_id=None,
        name="Pull Request Reviewer",
        prompt_template="Review this pull request.",
        allowed_mcp_tools=[],
        webhook_config={
            "supersede_on_update": True,
            "webhook_secret": "preset-secret-must-not-be-copied",
        },
    )
    payload = {
        "name": "Reviewer from preset",
        "prompt_template": "Review this pull request.",
        "agent_type": "codex",
        "agent_config": {},
        "trigger_event_source": trigger_source,
        "trigger_event_types": ["pull_request_opened"],
        "source_preset_id": preset_id,
    }
    if supplied_config is not None:
        payload["webhook_config"] = supplied_config
    flow_in = schemas.FlowCreate(**payload)

    await maybe_await(
        flows.create_flow(db=MagicMock(), flow_in=flow_in, current_user=mock_account)
    )

    assert flow_in.webhook_config is not None
    assert flow_in.webhook_config.supersede_on_update is expected_supersede
    if trigger_source == "webhook":
        assert flow_in.webhook_config.webhook_secret
        assert (
            flow_in.webhook_config.webhook_secret != "preset-secret-must-not-be-copied"
        )
    else:
        assert flow_in.webhook_config.webhook_secret is None


def test_webhook_config_defaults_to_no_supersede():
    """Off unless a flow opts in (#1032); a secret is no longer required."""
    config = schemas.WebhookConfig()
    assert config.supersede_on_update is False
    assert config.webhook_secret is None


@pytest.mark.asyncio
async def test_update_flow_switch_to_schedule_forces_event_types(
    mock_account: Account, mocker: MockerFixture
):
    """Switching source to schedule with a config forces trigger_event_types."""
    mock_crud_flow = _mock_crud_flow_no_conflicts(mocker)
    flow_id = uuid.uuid4()
    mock_flow = MagicMock()
    mock_flow.agent_type = "opencode"
    mock_flow.agent_config = {}
    mock_flow.ai_model_id = None
    mock_flow.name = "Webhook Flow"
    mock_flow.trigger_event_source = "webhook"
    mock_flow.schedule_config = None
    mock_flow.source_preset_id = None
    mock_flow.is_enabled = True
    mock_crud_flow.get.return_value = mock_flow

    flow_update = schemas.FlowUpdate(
        trigger_event_source="schedule",
        schedule_config=CronSchedule(expr="*/30 * * * *", timezone="UTC"),
    )
    mock_crud_flow.update.return_value = schemas.FlowResponse(
        id=flow_id,
        name="Webhook Flow",
        trigger_event_source="schedule",
        trigger_event_types=["schedule"],
        schedule_config=CronSchedule(expr="*/30 * * * *", timezone="UTC"),
        prompt_template="p",
        created_at=datetime.now(ZoneInfo("UTC")),
        updated_at=datetime.now(ZoneInfo("UTC")),
    )

    result = await maybe_await(
        flows.update_flow(
            db=MagicMock(),
            flow_id=flow_id,
            flow_in=flow_update,
            current_user=mock_account,
        )
    )

    assert flow_update.trigger_event_types == ["schedule"]
    mock_crud_flow.update.assert_called_once_with(
        db=mocker.ANY,
        db_obj=mock_flow,
        flow_in=flow_update,
        account_id=mock_account.account_id,
    )
    assert result.schedule_state is not None
    assert result.schedule_state["cron"] == "*/30 * * * *"


# ---------------------------------------------------------------------------
# Schedule preview endpoint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preview_schedule_daily(mock_account: Account):
    """Preview returns a description and the next 3 run times."""
    preview_in = schemas.SchedulePreviewRequest(
        schedule_config=DailySchedule(at="06:30", timezone="Europe/Athens")
    )

    result = await maybe_await(
        flows.preview_flow_schedule(
            db=MagicMock(), preview_in=preview_in, current_user=mock_account
        )
    )

    assert result.type == "daily"
    assert result.description == "Daily at 06:30 (Europe/Athens)"
    assert result.timezone == "Europe/Athens"
    assert len(result.next_run_times) == 3
    # Consecutive daily runs are 24h apart (mod DST)
    gap = result.next_run_times[1] - result.next_run_times[0]
    assert 23 * 3600 <= gap.total_seconds() <= 25 * 3600


@pytest.mark.asyncio
async def test_preview_schedule_interval(mock_account: Account):
    preview_in = schemas.SchedulePreviewRequest(
        schedule_config=IntervalSchedule(every=6, unit="hours")
    )

    result = await maybe_await(
        flows.preview_flow_schedule(
            db=MagicMock(), preview_in=preview_in, current_user=mock_account
        )
    )

    assert result.type == "interval"
    assert result.description == "Every 6 hours"
    assert len(result.next_run_times) == 3
    gap = result.next_run_times[1] - result.next_run_times[0]
    assert gap.total_seconds() == 6 * 3600


@pytest.mark.asyncio
async def test_preview_schedule_weekly_and_cron(mock_account: Account):
    weekly = await maybe_await(
        flows.preview_flow_schedule(
            db=MagicMock(),
            preview_in=schemas.SchedulePreviewRequest(
                schedule_config=WeeklySchedule(days=["fri", "mon"], at="09:00")
            ),
            current_user=mock_account,
        )
    )
    assert weekly.description == "Weekly on Mon, Fri at 09:00 (UTC)"
    assert len(weekly.next_run_times) == 3

    cron = await maybe_await(
        flows.preview_flow_schedule(
            db=MagicMock(),
            preview_in=schemas.SchedulePreviewRequest(
                schedule_config=CronSchedule(expr="0 2 * * *")
            ),
            current_user=mock_account,
        )
    )
    assert cron.type == "cron"
    assert len(cron.next_run_times) == 3


def test_preview_request_rejects_invalid_config():
    """Invalid schedule configs fail schema validation (FastAPI 422 path)."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        schemas.SchedulePreviewRequest(
            schedule_config={"type": "interval", "every": 1, "unit": "minutes"}
        )
    with pytest.raises(ValidationError):
        schemas.SchedulePreviewRequest(schedule_config={"type": "daily", "at": "24:99"})
    # Absurd `every` must fail as a pydantic ValidationError (-> 422), not
    # leak the underlying timedelta OverflowError as an HTTP 500.
    with pytest.raises(ValidationError, match="maximum"):
        schemas.SchedulePreviewRequest(
            schedule_config={
                "type": "interval",
                "every": 1_000_000_000_000,
                "unit": "days",
            }
        )


def test_preview_request_accepts_legacy_cron_shape():
    req = schemas.SchedulePreviewRequest(
        schedule_config={"cron": "0 2 * * *", "timezone": "UTC"}
    )
    assert req.schedule_config.type == "cron"
    assert req.schedule_config.expr == "0 2 * * *"


def _run_preset_body(
    issue_id: uuid.UUID,
    *,
    confirm_create: bool = False,
    slug: str = "automated-issue-implementation",
):
    return schemas.RunPresetRequest(
        preset_slug=slug,
        target=schemas.RunPresetTarget(kind="issue", issue_id=issue_id),
        confirm_create=confirm_create,
    )


def test_run_preset_409_when_flow_missing_without_confirm(
    mock_account: Account, mocker: MockerFixture
):
    from preloop.services.preset_runner import PresetRunnerError

    issue_id = uuid.uuid4()
    mocker.patch(
        "preloop.services.preset_runner._load_visible_issue",
        return_value=(MagicMock(), MagicMock(), MagicMock()),
    )
    mocker.patch(
        "preloop.services.preset_runner.resolve_or_create_flow",
        side_effect=PresetRunnerError(
            409,
            {"code": "flow_missing", "flow_name": "Automated Issue Implementation"},
        ),
    )

    with pytest.raises(HTTPException) as exc_info:
        flows.run_preset(
            db=MagicMock(),
            current_user=mock_account,
            body=_run_preset_body(issue_id),
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "flow_missing"
    assert exc_info.value.detail["flow_name"] == "Automated Issue Implementation"


def test_run_preset_creates_and_triggers(mock_account: Account, mocker: MockerFixture):
    issue_id = uuid.uuid4()
    flow_id = uuid.uuid4()
    execution_id = uuid.uuid4()
    flow = MagicMock()
    flow.id = flow_id
    flow.name = "Automated Issue Implementation"

    mocker.patch(
        "preloop.services.preset_runner._load_visible_issue",
        return_value=(MagicMock(), MagicMock(), MagicMock()),
    )
    mocker.patch(
        "preloop.services.preset_runner.resolve_or_create_flow",
        return_value=(flow, True),
    )
    mocker.patch(
        "preloop.services.preset_runner.build_issue_trigger_payload",
        return_value={"type": "issue_run", "source": "github", "payload": {}},
    )
    trigger = mocker.AsyncMock(
        return_value={
            "id": str(execution_id),
            "status": "PENDING",
            "flow_id": str(flow_id),
        }
    )
    mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService.trigger_flow",
        trigger,
    )

    result = flows.run_preset(
        db=MagicMock(),
        current_user=mock_account,
        body=_run_preset_body(issue_id, confirm_create=True),
    )

    assert result.flow_created is True
    assert result.flow_id == str(flow_id)
    assert result.execution_id == str(execution_id)
    assert result.execution_url == f"/console/flows/executions/{execution_id}"
    trigger.assert_awaited_once()
    assert trigger.await_args.kwargs["test_mode"] is False


def test_run_preset_requires_create_flows_to_create(
    mock_account: Account, mocker: MockerFixture
):
    from preloop.services.preset_runner import PresetRunnerError

    issue_id = uuid.uuid4()
    mocker.patch(
        "preloop.services.preset_runner._load_visible_issue",
        return_value=(MagicMock(), MagicMock(), MagicMock()),
    )
    mocker.patch(
        "preloop.services.preset_runner.resolve_or_create_flow",
        side_effect=PresetRunnerError(
            403,
            "You can run flows but not create them. Ask an admin to add the "
            "Automated Issue Implementation flow.",
        ),
    )

    with pytest.raises(HTTPException) as exc_info:
        flows.run_preset(
            db=MagicMock(),
            current_user=mock_account,
            body=_run_preset_body(issue_id, confirm_create=True),
        )

    assert exc_info.value.status_code == 403
    assert "not create them" in str(exc_info.value.detail)


def test_run_preset_unknown_slug_404(mock_account: Account, mocker: MockerFixture):
    issue_id = uuid.uuid4()

    with pytest.raises(HTTPException) as exc_info:
        flows.run_preset(
            db=MagicMock(),
            current_user=mock_account,
            body=_run_preset_body(issue_id, slug="not-a-real-preset"),
        )

    assert exc_info.value.status_code == 404
    assert "Preset not found" in str(exc_info.value.detail)


def test_run_preset_pull_request_target_400(
    mock_account: Account, mocker: MockerFixture
):
    body = schemas.RunPresetRequest(
        preset_slug="automated-issue-implementation",
        target=schemas.RunPresetTarget(
            kind="pull_request",
            project_id=uuid.uuid4(),
            number=12,
        ),
        confirm_create=True,
    )

    with pytest.raises(HTTPException) as exc_info:
        flows.run_preset(db=MagicMock(), current_user=mock_account, body=body)

    assert exc_info.value.status_code == 400
    assert "pull request" in str(exc_info.value.detail).lower()


def test_run_preset_reviewer_on_issue_400(mock_account: Account, mocker: MockerFixture):
    issue_id = uuid.uuid4()
    mocker.patch(
        "preloop.services.preset_runner._load_visible_issue",
        return_value=(MagicMock(), MagicMock(), MagicMock()),
    )

    with pytest.raises(HTTPException) as exc_info:
        flows.run_preset(
            db=MagicMock(),
            current_user=mock_account,
            body=_run_preset_body(issue_id, slug="pull-request-reviewer"),
        )

    assert exc_info.value.status_code == 400
    assert "issue" in str(exc_info.value.detail).lower()


def test_run_preset_triage_batch_forwards_targets(
    mock_account: Account, mocker: MockerFixture
):
    first = uuid.uuid4()
    second = uuid.uuid4()
    flow_id = uuid.uuid4()
    mocker.patch(
        "preloop.services.preset_runner.run_preset_on_target",
        new=mocker.AsyncMock(
            return_value={
                "execution_id": "exec-1",
                "flow_id": str(flow_id),
                "flow_name": "Issue Triage Assistant",
                "flow_created": False,
                "execution_url": "/console/flows/executions/exec-1",
                "results": [
                    {"issue_id": str(first), "execution_id": "exec-1"},
                    {"issue_id": str(second), "error": "Issue not found"},
                ],
            }
        ),
    )
    body = schemas.RunPresetRequest(
        preset_slug="issue-triage-assistant",
        targets=[
            schemas.RunPresetTarget(kind="issue", issue_id=first),
            schemas.RunPresetTarget(kind="issue", issue_id=second),
        ],
        confirm_create=True,
    )
    result = flows.run_preset(db=MagicMock(), current_user=mock_account, body=body)
    assert result.flow_name == "Issue Triage Assistant"
    assert result.results is not None
    assert len(result.results) == 2
    assert result.results[1].error == "Issue not found"


@pytest.mark.parametrize("agent_type", ["codex", "openhands"])
def test_clone_binds_builtin_without_account_models(
    mocker: MockerFixture, agent_type: str
) -> None:
    """Cloud accounts can clone presets without supplying provider keys."""
    mocker.patch(
        "preloop.api.endpoints.flows.built_in_models_enabled", return_value=True
    )
    crud = mocker.patch("preloop.api.endpoints.flows.crud_ai_model")
    built_in = _make_ai_model(
        None,
        provider_name="qwen",
        meta_data={
            "gateway": {
                "enabled": True,
                "model_alias": "qwen/deepseek-v4.1-flash-hosted",
            }
        },
    )
    crud.get_selectable_for_account.return_value = [built_in]
    preset = _make_preset(uuid.uuid4())
    preset.agent_type = agent_type
    assert (
        flows._resolve_clone_model_binding(MagicMock(), preset, uuid.uuid4())
        == built_in.id
    )
    assert crud.get_selectable_for_account.call_args.kwargs["include_built_in"] is True


def test_clone_prefers_account_model_over_builtin(mocker: MockerFixture) -> None:
    mocker.patch(
        "preloop.api.endpoints.flows.built_in_models_enabled", return_value=True
    )
    crud = mocker.patch("preloop.api.endpoints.flows.crud_ai_model")
    account_id = uuid.uuid4()
    own = _make_ai_model(account_id, api_key="own-key")
    built_in = _make_ai_model(
        None, is_default=True, meta_data={"gateway": {"enabled": True}}
    )
    crud.get_selectable_for_account.return_value = [built_in, own]
    assert (
        flows._resolve_clone_model_binding(
            MagicMock(), _make_preset(uuid.uuid4()), account_id
        )
        == own.id
    )


def test_clone_does_not_bind_unpriced_builtin(mocker: MockerFixture) -> None:
    mocker.patch(
        "preloop.api.endpoints.flows.built_in_models_enabled", return_value=True
    )
    mocker.patch(
        "preloop.api.endpoints.flows.hosted_model_selectable", return_value=False
    )
    crud = mocker.patch("preloop.api.endpoints.flows.crud_ai_model")
    built_in = _make_ai_model(
        None,
        meta_data={
            "gateway": {
                "enabled": True,
                "model_alias": "qwen/deepseek-v4.1-flash-hosted",
            }
        },
    )
    crud.get.return_value = built_in
    crud.get_selectable_for_account.return_value = [built_in]
    preset = _make_preset(uuid.uuid4(), ai_model_id=built_in.id)
    with pytest.raises(HTTPException) as exc:
        flows._resolve_clone_model_binding(MagicMock(), preset, uuid.uuid4())
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_retry_failed_repair_uses_controller_and_surfaces_conflicts(
    mock_account: Account, mocker: MockerFixture
) -> None:
    from preloop.models.crud.flow_feedback import RepairRetryConflictError

    original = MagicMock(id=uuid.uuid4(), status="FAILED", flow_id=uuid.uuid4())
    original.trigger_event_details = {
        "type": "implementation_feedback",
        "_resume": {"thread_id": str(uuid.uuid4()), "resume_root": str(uuid.uuid4())},
    }
    mocker.patch.object(flows.crud_flow_execution, "get", return_value=original)
    mocker.patch.object(flows.crud_flow, "get", return_value=MagicMock())
    trigger = mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService.trigger_flow",
        side_effect=RepairRetryConflictError("Head changed"),
    )
    with pytest.raises(HTTPException) as error:
        await maybe_await(
            flows.retry_flow_execution(
                db=MagicMock(), execution_id=original.id, current_user=mock_account
            )
        )
    assert error.value.status_code == 409 and error.value.detail == "Head changed"
    assert trigger.call_args.kwargs["manual_repair"] is True
    assert trigger.call_args.kwargs["retry_of_execution_id"] == original.id


@pytest.mark.asyncio
async def test_retry_native_continuation_refuses_before_creating_run(
    mock_account: Account, mocker: MockerFixture
) -> None:
    original = MagicMock(status="FAILED", flow_id=uuid.uuid4())
    source = str(uuid.uuid4())
    original.trigger_event_details = {
        "_resume": {"thread_id": str(uuid.uuid4()), "execution_id": source}
    }
    mocker.patch.object(flows.crud_flow_execution, "get", return_value=original)
    mocker.patch.object(flows.crud_flow, "get", return_value=MagicMock())
    trigger = mocker.patch("preloop.services.flow_trigger_service.FlowTriggerService")
    with pytest.raises(HTTPException) as error:
        await maybe_await(
            flows.retry_flow_execution(
                db=MagicMock(), execution_id=uuid.uuid4(), current_user=mock_account
            )
        )
    assert error.value.status_code == 409
    assert source in error.value.detail
    assert "follow-up preview" in error.value.detail
    trigger.assert_not_called()


@pytest.mark.asyncio
async def test_retry_conversation_continuation_explains_how_to_continue(
    mock_account: Account, mocker: MockerFixture
) -> None:
    original = MagicMock(status="SUCCEEDED", flow_id=uuid.uuid4())
    original.trigger_event_details = {"_resume": {"resume_root": str(uuid.uuid4())}}
    mocker.patch.object(flows.crud_flow_execution, "get", return_value=original)
    mocker.patch.object(flows.crud_flow, "get", return_value=MagicMock())
    trigger = mocker.patch("preloop.services.flow_trigger_service.FlowTriggerService")
    with pytest.raises(HTTPException) as error:
        await maybe_await(
            flows.retry_flow_execution(
                db=MagicMock(), execution_id=uuid.uuid4(), current_user=mock_account
            )
        )
    assert error.value.status_code == 409
    assert "Open the conversation" in error.value.detail
    trigger.assert_not_called()


@pytest.mark.asyncio
async def test_control_execution_logs_use_bound_executor(mock_account, mocker) -> None:
    execution_id = uuid.uuid4()
    execution = MagicMock()
    execution.status = "RUNNING"
    execution.agent_session_reference = f"control:{uuid.uuid4()}:example-command"
    mocker.patch.object(
        flows.crud_flow_execution, "get_without_workspace", return_value=execution
    )
    executor_class = mocker.patch("preloop.agents.agent_control.AgentControlExecutor")
    executor_class.return_value.get_logs = AsyncMock(
        return_value=["[agent_control] Read file"]
    )
    container_factory = mocker.patch("preloop.agents.create_agent_executor")
    db = MagicMock()
    result = await maybe_await(
        flows.get_flow_execution_logs(
            db=db, execution_id=execution_id, current_user=mock_account
        )
    )
    assert result["source"] == "agent_control"
    assert result["logs"][0]["payload"]["line"] == "[agent_control] Read file"
    assert executor_class.call_args.kwargs["db"] is db
    assert executor_class.call_args.kwargs["execution"] is execution
    container_factory.assert_not_called()


@pytest.mark.asyncio
async def test_control_execution_log_tail_pagination_has_no_overlap(
    mock_account, mocker
) -> None:
    execution_id = uuid.uuid4()
    execution = MagicMock()
    execution.status = "RUNNING"
    execution.agent_session_reference = f"control:{uuid.uuid4()}:example-command"
    mocker.patch.object(
        flows.crud_flow_execution, "get_without_workspace", return_value=execution
    )
    executor_class = mocker.patch("preloop.agents.agent_control.AgentControlExecutor")
    lines = [f"line-{index}" for index in range(450)]
    executor_class.return_value.get_logs = AsyncMock(return_value=lines)
    common = {
        "db": MagicMock(),
        "execution_id": execution_id,
        "current_user": mock_account,
    }
    recent = await maybe_await(flows.get_flow_execution_logs(**common, tail=200))
    older = await maybe_await(
        flows.get_flow_execution_logs(**common, tail=500, skip=200)
    )
    assert recent["has_more"] is True
    assert older["has_more"] is False
    combined = older["logs"] + recent["logs"]
    assert [row["payload"]["line"] for row in combined] == lines
    assert len({row["payload"]["line"] for row in combined}) == len(lines)
    executor_class.return_value.get_logs.assert_called_with(
        execution.agent_session_reference
    )


@pytest.mark.asyncio
async def test_update_flow_disable_only_validates_against_stored_codex_flow(
    mock_account: Account, mocker: MockerFixture
):
    """A one-field body disabling a Codex flow succeeds and changes nothing else.

    FlowUpdate used to inherit ``agent_type="openhands"`` from FlowBase, so a
    partial update was validated as an OpenHands flow carrying the stored
    Codex host profile and rejected with 400.
    """
    flow_id = uuid.uuid4()
    flow_update = schemas.FlowUpdate.model_validate({"is_enabled": False})
    assert flow_update.agent_type is None
    mock_crud_flow = mocker.patch(
        "preloop.api.endpoints.flows.crud_flow",
        new_callable=MagicMock,
    )
    seen: dict = {}

    def fake_host_exec_flow_error(**kwargs):
        seen.update(kwargs)
        return None if kwargs["agent_type"] == "codex" else "wrong harness"

    mocker.patch(
        "preloop.api.endpoints.flows.host_exec_flow_error",
        side_effect=fake_host_exec_flow_error,
    )
    mocker.patch("preloop.api.endpoints.flows._validate_flow_model_binding")
    mocker.patch("preloop.api.endpoints.flows.log_config_change")
    mock_flow = MagicMock()
    mock_flow.ai_model_id = None
    mock_flow.name = "PR review"
    mock_flow.is_preset = False
    mock_flow.is_enabled = True
    mock_flow.source_preset_id = None
    mock_flow.agent_type = "codex"
    mock_flow.agent_config = {"host_exec_profile": "codex-review"}
    mock_flow.runner_pool = "review-pool"
    mock_flow.git_clone_config = {"enabled": True, "publication_mode": "read_only"}
    mock_flow.custom_commands = None
    mock_flow.allowed_mcp_tools = []
    mock_flow.allowed_mcp_servers = []
    mock_flow.trigger_event_source = None
    mock_flow.webhook_config = None
    mock_crud_flow.get.return_value = mock_flow
    mock_crud_flow.update.return_value = mock_flow

    await maybe_await(
        flows.update_flow(
            db=MagicMock(),
            flow_id=flow_id,
            flow_in=flow_update,
            current_user=mock_account,
        )
    )

    assert seen["agent_type"] == "codex"
    assert seen["agent_config"] == {"host_exec_profile": "codex-review"}
    sent = mock_crud_flow.update.call_args.kwargs["flow_in"]
    assert sent.model_dump(exclude_unset=True) == {
        "is_enabled": False,
        "source_preset_id": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("schema,validate", [(None, True), ({"type": "object"}, False)])
async def test_create_rejects_native_result_without_enabled_schema(
    mock_account: Account, mocker: MockerFixture, schema: dict | None, validate: bool
) -> None:
    """An impossible native result configuration never reaches persistence."""
    mocker.patch.object(flows, "_validate_flow_model_binding")
    crud = mocker.patch.object(flows, "crud_flow")
    crud.get_by_name_and_account.return_value = None
    crud.get_global_preset_by_name.return_value = None
    payload = schemas.FlowCreate(
        name="Native result flow",
        prompt_template="Review the change",
        agent_type="codex",
        agent_config={"native_result": True},
        result_schema=schema,
        validate_result=validate,
    )
    with pytest.raises(HTTPException) as error:
        await maybe_await(
            flows.create_flow(
                db=MagicMock(), flow_in=payload, current_user=mock_account
            )
        )
    assert error.value.status_code == 422
    assert "native_result requires an enabled result_schema" in error.value.detail
    crud.create.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"result_schema": None},
        {"validate_result": False},
        {"name": "Updated flow"},
    ],
)
async def test_update_checks_merged_native_result_configuration(
    mock_account: Account, mocker: MockerFixture, changes: dict
) -> None:
    """Partial edits cannot remove validation or hide a broken existing config."""
    flow_id = uuid.uuid4()
    stored = models.Flow(
        id=flow_id,
        name="Native result flow",
        account_id=mock_account.account_id,
        agent_type="codex",
        agent_config={"native_result": True},
        result_schema=None if "name" in changes else {"type": "object"},
        validate_result=True,
        trigger_event_source="webhook",
        webhook_config={"webhook_secret": "test-placeholder"},
    )
    crud = mocker.patch.object(flows, "crud_flow")
    crud.get.return_value = stored
    crud.get_by_name_and_account.return_value = None
    crud.get_global_preset_by_name.return_value = None
    with pytest.raises(HTTPException) as error:
        await maybe_await(
            flows.update_flow(
                db=MagicMock(),
                flow_id=flow_id,
                flow_in=schemas.FlowUpdate(**changes),
                current_user=mock_account,
            )
        )
    assert error.value.status_code == 422
    assert "native_result requires an enabled result_schema" in error.value.detail
    crud.update.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["jira", "bitbucket"])
async def test_tracker_type_rejected_as_trigger_source(
    mock_account: Account, mocker: MockerFixture, source: str
) -> None:
    """A saved trigger must identify the account's tracker."""
    tracker = models.Tracker(id=uuid.uuid4(), name="Example tracker")
    mocker.patch("preloop.models.crud.crud_tracker.get_by_type", return_value=[tracker])
    mocker.patch.object(flows.crud_flow, "get_by_name_and_account", return_value=None)
    flow_in = schemas.FlowCreate(
        name="Pilot",
        agent_config={},
        prompt_template="Review the event.",
        trigger_event_source=source,
        trigger_event_types=["issue_opened"],
    )
    with pytest.raises(HTTPException) as rejected:
        await maybe_await(
            flows.create_flow(
                db=MagicMock(), flow_in=flow_in, current_user=mock_account
            )
        )
    assert rejected.value.status_code == 422
    assert str(tracker.id) in rejected.value.detail
    assert tracker.name in rejected.value.detail

    existing = MagicMock(is_preset=False, trigger_event_source=source)
    existing.name = "Existing pilot"
    existing.account_id = mock_account.account_id
    existing.agent_config = {}
    existing.ai_model_id = None
    existing.agent_type = "opencode"
    mocker.patch.object(flows.crud_flow, "get", return_value=existing)
    with pytest.raises(HTTPException) as rejected_update:
        await maybe_await(
            flows.update_flow(
                db=MagicMock(),
                flow_id=uuid.uuid4(),
                flow_in=schemas.FlowUpdate(trigger_event_source=source),
                current_user=mock_account,
            )
        )
    assert rejected_update.value.status_code == 422
    assert str(tracker.id) in rejected_update.value.detail


def test_existing_tracker_type_trigger_has_config_warning(
    mock_account: Account, mocker: MockerFixture
) -> None:
    """Reading a legacy flow tells the operator how to restore delivery."""
    from preloop.services.flow_config_warnings import flow_config_warnings

    tracker = models.Tracker(id=uuid.uuid4(), name="Example Jira")
    mocker.patch("preloop.models.crud.crud_tracker.get_by_type", return_value=[tracker])
    flow = models.Flow(
        account_id=mock_account.account_id,
        trigger_event_source="jira",
        trigger_event_types=["issue_opened"],
    )
    eligibility = MagicMock(eligible=True)
    warnings = flow_config_warnings(
        MagicMock(),
        flow,
        account_id=mock_account.account_id,
        executor_eligibility=eligibility,
    )
    assert any(
        warning["code"] == "invalid_tracker_trigger_source"
        and str(tracker.id) in warning["message"]
        for warning in warnings
    )


@pytest.mark.asyncio
async def test_read_preset_summaries(
    mock_account: Account, mocker: MockerFixture
) -> None:
    """Expose picker metadata without prompt, tool settings or clone paths."""
    crud = mocker.patch.object(flows, "crud_flow")
    row = MagicMock(
        id=uuid.uuid4(),
        account_id=None,
        source_preset_id=None,
        description="Review changes",
        icon="gear",
        prompt_template="Do a review",
        trigger_event_source=None,
        trigger_event_types=["issue_opened"],
        allowed_mcp_tools=[{"name": "search_artifacts", "settings": {"limit": 5}}],
        git_clone_config={
            "enabled": True,
            "repositories": [{"clone_path": "/workspace"}],
            "create_pull_request": None,
        },
    )
    row.name = "Review"
    crud.get_presets_for_account.return_value = [row]
    result = await maybe_await(
        flows.read_preset_summaries(db=MagicMock(), current_user=mock_account)
    )
    summary = result[0].model_dump()
    assert "prompt_template" not in summary
    assert summary["allowed_mcp_tools"] == ["search_artifacts"]
    assert summary["git_clone_config"] == {
        "enabled": True,
        "create_pull_request": False,
    }
    crud.get_presets_for_account.assert_called_once_with(
        mocker.ANY, account_id=mock_account.account_id, summary=True
    )


@pytest.mark.asyncio
async def test_read_preset_visibility(
    mock_account: Account, mocker: MockerFixture
) -> None:
    """Global and own presets are selectable. Other flows stay private."""
    crud = mocker.patch.object(flows, "crud_flow")
    row = MagicMock(id=uuid.uuid4(), is_preset=True)
    row.name = "SBOM Verify"
    row.source_preset_id = None
    supports = mocker.patch(
        "preloop.flow_presets.supports_persistent_for_slug", return_value=True
    )
    crud.get.return_value = row
    for account_id in (None, mock_account.account_id):
        row.account_id = account_id
        assert (
            await maybe_await(
                flows.read_preset(
                    preset_id=row.id, db=MagicMock(), current_user=mock_account
                )
            )
            is row
        )
        assert row.supports_persistent is True
        supports.assert_called_with("sbom-verify")
        if account_id is None:
            assert row.slug == "sbom-verify"
    for account_id, is_preset in (
        (uuid.uuid4(), True),
        (mock_account.account_id, False),
    ):
        row.account_id = account_id
        row.is_preset = is_preset
        with pytest.raises(HTTPException) as exc:
            await maybe_await(
                flows.read_preset(
                    preset_id=row.id, db=MagicMock(), current_user=mock_account
                )
            )
        assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_read_preset_renamed_copy(
    mock_account: Account, mocker: MockerFixture
) -> None:
    """A renamed copy inherits compatibility without gaining a catalog slug."""
    crud = mocker.patch.object(flows, "crud_flow")
    source = MagicMock(id=uuid.uuid4(), is_preset=True, account_id=None)
    source.name = "SBOM Verify"
    copy = MagicMock(
        id=uuid.uuid4(),
        is_preset=True,
        account_id=mock_account.account_id,
        source_preset_id=source.id,
        slug=None,
    )
    copy.name = "Custom scan"
    crud.get.side_effect = [copy, source]
    mocker.patch(
        "preloop.flow_presets.supports_persistent_for_slug",
        side_effect=lambda slug: slug == "sbom-verify",
    )
    result = await maybe_await(
        flows.read_preset(preset_id=copy.id, db=MagicMock(), current_user=mock_account)
    )
    assert result.supports_persistent is True
    assert result.slug is None
