"""The per-test RBAC guard restores the process-wide switch."""

import os

import pytest

from preloop.config import settings
from tests.conftest import restore_rbac_switch


def test_restore_puts_back_flag_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that flips RBAC without monkeypatch is undone by the guard."""
    monkeypatch.setattr(settings, "disable_rbac", False)
    monkeypatch.setenv("DISABLE_RBAC", "false")
    snapshot = (settings.disable_rbac, os.environ.get("DISABLE_RBAC"))

    settings.disable_rbac = True
    os.environ["DISABLE_RBAC"] = "true"
    restore_rbac_switch(snapshot)

    assert settings.disable_rbac is False
    assert os.environ["DISABLE_RBAC"] == "false"


def test_restore_unsets_env_that_was_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An environment value that was unset before the test is removed."""
    monkeypatch.delenv("DISABLE_RBAC", raising=False)
    snapshot = (settings.disable_rbac, None)

    os.environ["DISABLE_RBAC"] = "true"
    restore_rbac_switch(snapshot)

    assert "DISABLE_RBAC" not in os.environ
