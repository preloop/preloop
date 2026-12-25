"""Core service code finds an account's place in its tree from the path.

Tree walks go through ``ancestors()`` / ``descendants()`` or read
``hierarchy_path``. A read of ``parent_account_id`` in service, CRUD or
endpoint code ties that code to a single level, so it is refused here, where
the code lives, and not first by a downstream build.
"""

from __future__ import annotations

import ast
from pathlib import Path

CORE = Path(__file__).resolve().parents[2] / "preloop"

#: Owners of a ``parent_account_id`` attribute that is not the account edge:
#: an access grant's issuing account only shares the name.
GRANT_NAMES = {"AccountAccessGrant", "grant", "g"}
#: The only file that may touch the edge, and the helpers in it that set or
#: backfill it. A function of the same name elsewhere gets no exemption.
HIERARCHY = CORE / "models" / "models" / "hierarchy.py"
ALLOWED_FUNCTIONS = {"place_under", "_fill_account"}


def _offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: list[str] = []

    def visit(node: ast.AST, function: str | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Attribute) and node.attr == "parent_account_id":
            owner = node.value
            owner_name = (
                owner.id
                if isinstance(owner, ast.Name)
                else owner.attr
                if isinstance(owner, ast.Attribute)
                else ""
            )
            exempt = path == HIERARCHY and function in ALLOWED_FUNCTIONS
            if owner_name not in GRANT_NAMES and not exempt:
                found.append(f"{path.relative_to(CORE)}:{node.lineno} in {function}")
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, None)
    return found


def test_service_code_never_reads_parent_account_id() -> None:
    sources: list[Path] = []
    for package in ("services", "models/crud", "api"):
        sources.extend((CORE / package).rglob("*.py"))
    sources.append(HIERARCHY)
    assert any(p.name == "provider_subscription.py" for p in sources)
    offences = [o for p in sources for o in _offences(p)]
    assert offences == [], (
        "read hierarchy_path or use ancestors()/descendants():\n" + "\n".join(offences)
    )
