"""Pure status choices after a monitor handoff."""

from types import SimpleNamespace
from typing import cast

from preloop.models import models
from preloop.services.flow_execution_runner import _preserve_resumed_stop


def test_preserved_stop_overrides_success_and_refusal() -> None:
    """The guarded return takes precedence over local and cached observations."""
    running = cast(models.FlowExecution, SimpleNamespace(status="RUNNING"))
    stopped = cast(models.FlowExecution, SimpleNamespace(status="STOPPED"))
    for reported in ("SUCCEEDED", "FAILED"):
        assert _preserve_resumed_stop(reported, "STOPPED", running) == "STOPPED"
        assert _preserve_resumed_stop(reported, None, stopped) == "STOPPED"
        assert _preserve_resumed_stop(reported, reported, stopped) == reported
        assert _preserve_resumed_stop(reported, None, running) == reported
