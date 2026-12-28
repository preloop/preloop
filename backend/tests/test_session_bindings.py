"""A patched session getter must not outlive the test that patched it."""

from __future__ import annotations

import importlib
import sys

import pytest

from preloop.models.db import session as session_module
from tests.session_bindings import _module_level_getters, session_getter_bindings


def test_every_module_that_copies_a_getter_is_loaded_before_tests() -> None:
    """A first import under a patch would keep the patch for later tests."""
    bindings = session_getter_bindings()
    assert "preloop.api.endpoints.agent_items" in bindings
    assert [name for name in bindings if name not in sys.modules] == []


def test_no_module_holds_a_getter_left_by_another_test() -> None:
    stale = [
        f"{name}.{local}"
        for name, getters in session_getter_bindings().items()
        for local, getter in getters.items()
        if getattr(sys.modules.get(name), local, None)
        is not getattr(session_module, getter)
    ]
    assert stale == []


def test_building_the_app_under_a_patch_does_not_keep_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What broke ``POST /agents/items``: a patch, then the first create_app."""
    from preloop.api.app import create_app

    real = session_module.get_session_factory

    def patched() -> None:
        raise AssertionError("a getter another test patched was called")

    with monkeypatch.context() as patch:
        patch.setattr(session_module, "get_session_factory", patched)
        create_app()

    agent_items = importlib.import_module("preloop.api.endpoints.agent_items")
    assert agent_items.get_session_factory is real


def test_only_module_level_imports_are_bindings() -> None:
    source = """
from preloop.models.db.session import get_engine, release_transaction
from preloop.models.db import get_db_session as sessions
try:
    from preloop.models.db.session import get_session_factory
except ImportError:
    from preloop.models.db.session import get_async_engine

def later():
    from preloop.models.db.session import get_auth_db_session
"""
    assert _module_level_getters(source) == {
        "get_engine": "get_engine",
        "sessions": "get_db_session",
        "get_session_factory": "get_session_factory",
        "get_async_engine": "get_async_engine",
    }
