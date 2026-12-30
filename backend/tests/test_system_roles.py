"""Tests for seeded system roles and enforced permission names."""

from __future__ import annotations

import ast
import importlib.util
import unicodedata
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import delete, select

from preloop.models import models
from preloop.models.crud.permission import (
    LEGACY_ROUTE_PERMISSION,
    ROUTE_PERMISSION,
    canonical_permission,
)
from preloop.utils import permissions


def _load_system_roles_module():
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "scripts" / "init_system_roles.py",
        here.parents[3] / "preloop" / "scripts" / "init_system_roles.py",
    ]
    module_path = next((path for path in candidates if path.exists()), None)
    assert module_path is not None, "Could not locate init_system_roles.py"
    spec = importlib.util.spec_from_file_location("init_system_roles", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SYSTEM_ROLES_MODULE = _load_system_roles_module()
SYSTEM_PERMISSIONS = SYSTEM_ROLES_MODULE.SYSTEM_PERMISSIONS
SYSTEM_ROLES = SYSTEM_ROLES_MODULE.SYSTEM_ROLES


def _repo_roots() -> list[Path]:
    here = Path(__file__).resolve()
    roots = [here.parents[2]]
    ee_plugins = here.parents[3] / "plugins"
    if ee_plugins.is_dir():
        roots.append(ee_plugins)
    # Path.rglob does not follow a locally linked plugin tree.
    linked = here.parents[1] / "preloop" / "plugins" / "proprietary"
    if linked.is_symlink() and linked.resolve() not in roots:
        roots.append(linked.resolve())
    return roots


def _permission_names() -> set[str]:
    return {
        permission["name"]
        for category_permissions in SYSTEM_PERMISSIONS.values()
        for permission in category_permissions
    }


def _role_permissions(role_name: str) -> set[str]:
    return set(SYSTEM_ROLES[role_name]["permissions"])


def test_recommended_member_access() -> None:
    """The Member display label must remain safe for ordinary tool use."""
    grants = _role_permissions("executor")
    assert {"execute_tools", "decide_approvals", "execute_flows"} <= grants
    assert grants.isdisjoint(
        {
            "manage_tools",
            "manage_account",
            "manage_policies",
            "manage_approval_routes",
            "manage_mcp_servers",
            "create_mcp_servers",
            "edit_mcp_servers",
            "delete_mcp_servers",
        }
    )


def test_system_roles_with_flow_access_can_view_models() -> None:
    """Seeded roles that can view flows can also inspect their models."""
    for name in SYSTEM_ROLES:
        grants = _role_permissions(name)
        if "view_flows" in grants:
            assert "view_ai_models" in grants, name


def test_system_role_matrix_matches_permission_vocabulary() -> None:
    permission_names = _permission_names()

    for role in SYSTEM_ROLES.values():
        assert set(role["permissions"]) <= permission_names

    assert _role_permissions("owner") == permission_names
    assert "propose_rule_changes" in _role_permissions("admin")
    assert "propose_rule_changes" not in _role_permissions("viewer")
    assert "close_account" not in _role_permissions("admin")
    assert "manage_billing" not in _role_permissions("admin")

    viewer_permissions = _role_permissions("viewer")
    disallowed_prefixes = (
        "manage_",
        "create_",
        "edit_",
        "delete_",
        "execute_",
        "decide_",
        "control_",
    )
    assert all(
        not permission.startswith(disallowed_prefixes)
        for permission in viewer_permissions
    )

    assert "create_projects" in _role_permissions("editor")
    assert "manage_projects" not in _role_permissions("editor")
    assert "view_audit_logs" in _role_permissions("analyst")
    assert "view_audit_logs" in _role_permissions("admin")

    for role_name in ("analyst", "executor", "editor", "admin"):
        assert "view_cost" in _role_permissions(role_name)

    assert "manage_budgets" in _role_permissions("admin")
    assert "manage_budgets" in _role_permissions("owner")
    assert "manage_budgets" not in _role_permissions("editor")
    assert "manage_budgets" not in _role_permissions("analyst")

    for role_name in ("executor", "editor", "admin", "owner"):
        assert "decide_approvals" in _role_permissions(role_name)


def test_known_permission_names_are_seeded() -> None:
    permission_names = _permission_names()
    known_required_permissions = {
        "view_ai_models",
        "view_audit_logs",
        "view_admin_dashboard",
        "create_projects",
        "create_trackers",
        "create_teams",
        "manage_budgets",
        "view_cost",
        "view_approvals",
        "decide_approvals",
        "view_agents",
        "view_runtime_sessions",
        "view_policies",
        "manage_policies",
    }

    assert known_required_permissions <= permission_names


def test_session_sharing_and_analysis_grants() -> None:
    names = {"share_session_searches", "run_session_optimizations"}
    assert names <= _permission_names()
    for role_name in SYSTEM_ROLES:
        expected = (
            names if role_name in {"owner", "admin", "editor", "executor"} else set()
        )
        assert _role_permissions(role_name) & names == expected


def test_initializer_updates_existing_session_permission_grants(
    db_session: Any,
) -> None:
    """Re-running the initializer fills missing catalogue entries and grants."""
    names = {"share_session_searches", "run_session_optimizations"}
    db_session.execute(
        delete(models.Permission).where(models.Permission.name.in_(names))
    )
    for _ in range(2):
        db_session.expire_all()
        assert SYSTEM_ROLES_MODULE.initialize_system_roles(db_session)
    grants = db_session.execute(
        select(models.Role.name, models.Permission.name)
        .join(models.RolePermission, models.RolePermission.role_id == models.Role.id)
        .join(
            models.Permission,
            models.Permission.id == models.RolePermission.permission_id,
        )
        .where(models.Permission.name.in_(names), models.Role.is_system_role)
    ).all()
    assert len(grants) == 8
    assert set(grants) == {
        (role, permission)
        for role in ("owner", "admin", "editor", "executor")
        for permission in names
    }


def test_ci_administration_defaults_are_owner_and_admin_only() -> None:
    """Upgrades must not give ordinary read roles CI credential access."""
    ci_permissions = {"view_ci_identities", "manage_ci_identities"}
    assert ci_permissions <= _permission_names()
    for role_name in SYSTEM_ROLES:
        granted = _role_permissions(role_name) & ci_permissions
        assert granted == (ci_permissions if role_name in {"owner", "admin"} else set())


def _enforced_permissions(roots: list[Path]) -> set[str]:
    """Collect the permissions passed to RBAC after decorator normalization."""
    ignored_parts = {"tests", "docs", "guide", "node_modules", "__pycache__"}

    enforced_permissions: set[str] = set()
    for root in roots:
        for path in root.rglob("*.py"):
            relative_parts = set(path.relative_to(root).parts)
            if relative_parts & ignored_parts:
                continue
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                continue

            source = path.read_text()
            # Python normalizes identifiers before the AST sees them. Keep
            # unusual spellings eligible even without a literal name match.
            if "@" not in source or (
                "require_permission" not in source
                and unicodedata.is_normalized("NFKC", source)
            ):
                continue
            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in node.decorator_list:
                    if not isinstance(decorator, ast.Call):
                        continue
                    func = decorator.func
                    is_require_permission = (
                        isinstance(func, ast.Name) and func.id == "require_permission"
                    ) or (
                        isinstance(func, ast.Attribute)
                        and func.attr == "require_permission"
                    )
                    if not is_require_permission or not decorator.args:
                        continue
                    permission_arg = decorator.args[0]
                    if isinstance(permission_arg, ast.Constant) and isinstance(
                        permission_arg.value, str
                    ):
                        enforced_permissions.add(
                            canonical_permission(permission_arg.value)
                        )

    return enforced_permissions


def test_enforced_permission_names_are_seeded() -> None:
    """Every enforced permission must have a corresponding seed."""
    permission_names = _permission_names()
    enforced_permissions = _enforced_permissions(_repo_roots())

    assert enforced_permissions <= permission_names


def test_plugin_permission_aliases(tmp_path: Path) -> None:
    """A legacy plugin uses the route grant and unknown names stay visible."""
    with patch.object(permissions, "_plugin_require_permission") as plugin:
        permissions.require_permission(LEGACY_ROUTE_PERMISSION)(lambda: None)
        plugin.assert_called_once_with(ROUTE_PERMISSION)

    (tmp_path / "plugin.py").write_text(
        f'@require_permission("{LEGACY_ROUTE_PERMISSION}")\n'
        "def configure() -> None: ...\n"
        '@require_permission("unknown_permission")\n'
        "def other() -> None: ...\n"
    )
    assert _enforced_permissions([tmp_path]) == {ROUTE_PERMISSION, "unknown_permission"}
    assert _permission_names() & {LEGACY_ROUTE_PERMISSION, ROUTE_PERMISSION} == {
        ROUTE_PERMISSION
    }


def test_permission_scan_preserves_normalized_decorators(tmp_path: Path) -> None:
    """A plugin may use an attribute or a Unicode spelling of the decorator."""
    (tmp_path / "plugin.py").write_text(
        '@access.\uff52equire_permission("plugin_read")\n'
        "async def read() -> None: ...\n"
        '@\uff52equire_permission("plugin_write")\n'
        "def write() -> None: ...\n",
        encoding="utf-8",
    )
    assert _enforced_permissions([tmp_path]) == {"plugin_read", "plugin_write"}


def test_fleet_permissions_are_admin_only() -> None:
    for name in ("view_device_fleet", "manage_device_fleet"):
        assert name in _permission_names()
        for role in SYSTEM_ROLES:
            assert (name in _role_permissions(role)) == (role in {"owner", "admin"})
