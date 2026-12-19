"""Saved monitor views keep their live flow binding."""

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from preloop.models import crud, models
from preloop.services.execution_monitor_config import (
    monitor_config,
    restore_monitor_config,
)
from preloop.services.flow_orchestrator import TimeoutBudget


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("builtin", [False, True, None])
def test_restore_uses_live_flow_visibility(changed: bool, builtin: bool | None) -> None:
    """Only the refreshed flow determines visibility, even after a configuration edit."""
    live = models.Flow(
        id=uuid4(),
        account_id=uuid4(),
        name="Example",
        builtin_agent=builtin,
        config_revision=1,
        agent_config={"native_result": True},
    )
    execution = models.FlowExecution(id=uuid4(), flow_id=live.id)
    launch = SimpleNamespace(
        flow=live,
        execution_log=execution,
        agent_type="example",
        _execution_timeout_budget=lambda: TimeoutBudget(seconds=60, source="flow"),
        _effective_git_clone_config=lambda: None,
        _read_only_admitted_commit=None,
    )
    saved = monitor_config(launch, hosted=True)
    assert "builtin_agent" not in saved
    if changed:
        live.config_revision += 1
        live.agent_config = {"native_result": False}

    peer = SimpleNamespace(db=object(), execution_log=execution, flow=None)
    with patch.object(crud.crud_flow, "get", return_value=live) as read:
        restore_monitor_config(peer, saved)

    read.assert_called_once_with(peer.db, id=execution.flow_id, refresh=True)
    assert isinstance(peer.flow, models.Flow)
    assert peer.flow is not live
    assert peer.flow.builtin_agent is builtin
    assert peer.flow.agent_config == {"native_result": True}
    assert live.agent_config == {"native_result": not changed}
