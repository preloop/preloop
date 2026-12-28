"""Load every module that copies a session getter when it is imported.

``from preloop.models.db.session import get_session_factory`` at the top of a
module copies the function that is there at that moment. The app imports most
of its route modules inside ``create_app()``. When a test patches a getter and
then triggers such a first import, the module keeps the patched getter for the
rest of the process, and later tests query a session that is already closed.

Importing these modules once, before any test can patch, removes that window.
"""

from __future__ import annotations

import ast
import importlib
from functools import cache
from pathlib import Path

import preloop

SESSION_MODULE = "preloop.models.db.session"
_SESSION_PACKAGES = (SESSION_MODULE, "preloop.models.db")


def _module_level_getters(source: str) -> dict[str, str]:
    """Return ``{local name: getter}`` for a module's own-level imports.

    Imports inside functions look the getter up on each call, so they are safe.
    ``if`` and ``try`` blocks at module level do run at import.

    Args:
        source: Python source of one module.

    Returns:
        The names the module binds to session getters when it is imported.
    """
    found: dict[str, str] = {}
    pending: list[ast.AST] = list(ast.parse(source).body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module in _SESSION_PACKAGES:
                for alias in node.names:
                    if alias.name.startswith("get_"):
                        found[alias.asname or alias.name] = alias.name
        elif isinstance(node, (ast.If, ast.Try, ast.ExceptHandler)):
            pending.extend(ast.iter_child_nodes(node))
    return found


@cache
def session_getter_bindings() -> dict[str, dict[str, str]]:
    """Map each Preloop module to the session getters it binds at import.

    Returns:
        ``{module name: {local name: getter}}``.
    """
    root = Path(preloop.__file__).parent
    bindings: dict[str, dict[str, str]] = {}
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root.parent)
        # Installed plugins load through the plugin manager, not from here.
        if relative.parts[1:3] == ("plugins", "proprietary"):
            continue
        source = path.read_text(encoding="utf-8")
        if "preloop.models.db" not in source:
            continue
        if getters := _module_level_getters(source):
            parts = relative.with_suffix("").parts
            name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            bindings[name] = getters
    return bindings


def load_session_getter_bindings() -> None:
    """Import every module that binds a session getter, while none is patched."""
    for name in session_getter_bindings():
        importlib.import_module(name)
