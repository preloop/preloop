"""Shared fixtures for the agent executor tests."""

from unittest.mock import AsyncMock

import pytest


@pytest.fixture(autouse=True)
def workspace_owner(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skip setting the workspace owner on mocked containers without an image.

    ``test_docker_workspace.py`` covers the real step.
    """
    if request.module.__name__.rsplit(".", 1)[-1] != "test_docker_workspace":
        monkeypatch.setattr(
            "preloop.agents.container.own_workspace", AsyncMock(return_value=False)
        )
