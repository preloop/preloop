"""Initialize system roles and permissions.

This script creates the default system roles and permissions for the RBAC system.
It should be run during application startup or database initialization.

System Roles:
- owner: Full access including billing, user management, account closure
- admin: Full access except billing management and account closure
- developer: Onboard and manage own agents and devices, report discovery,
  request approvals; no account configuration or other people's agents
- editor: Configure the control plane (agents, tools, policies, models, flows)
- executor: Operate agents, approve requests, execute flows (no config changes)
- tracker_manager: Manage tracker integrations and synced project data
- analyst: Read-only plus compliance, cost, audit, and analysis
- viewer: Read-only access to core resources
"""

import logging
from typing import Dict, List

import dotenv
from sqlalchemy.orm import Session

from preloop.models.models.permission import Permission, Role, RolePermission

logger = logging.getLogger(__name__)
dotenv.load_dotenv()

# Define all system permissions by category.
# Naming convention: verb_resource (underscores). Granular CRUD names are used
# where endpoints enforce create/edit/delete separately; manage_* covers broader
# admin operations on that resource.
SYSTEM_PERMISSIONS: Dict[str, List[Dict[str, str]]] = {
    "device_fleet": [
        {"name": "view_device_fleet", "description": "View device fleet evidence"},
        {
            "name": "manage_device_fleet",
            "description": "Manage device fleet alert rules",
        },
    ],
    "account": [
        {
            "name": "manage_account",
            "description": "Manage account settings and configuration",
        },
        {
            "name": "manage_kill_switch",
            "description": (
                "Activate and lift the account kill switch (emergency halt "
                "of all agent activity)"
            ),
        },
        {"name": "close_account", "description": "Close/delete the account"},
    ],
    "billing": [
        {
            "name": "view_billing",
            "description": "View billing information and invoices",
        },
        {
            "name": "manage_billing",
            "description": "Manage payment methods and billing settings",
        },
    ],
    "ci_identities": [
        {
            "name": "view_ci_identities",
            "description": "View restricted CI identities and safe grant metadata",
        },
        {
            "name": "manage_ci_identities",
            "description": "Manage restricted CI identities, keys, and subscriptions",
        },
    ],
    "users": [
        {"name": "view_users", "description": "View users in the account"},
        {"name": "invite_users", "description": "Invite new users to the account"},
        {"name": "manage_users", "description": "Add, edit, and remove users"},
        {
            "name": "assign_roles",
            "description": "Assign roles and permissions to users",
        },
    ],
    "teams": [
        {"name": "view_teams", "description": "View teams in the account"},
        {"name": "create_teams", "description": "Create new teams"},
        {"name": "edit_teams", "description": "Edit existing teams"},
        {"name": "delete_teams", "description": "Delete teams"},
        {
            "name": "manage_teams",
            "description": "Manage team memberships and team role assignments",
        },
    ],
    "flows": [
        {"name": "view_flows", "description": "View flows in the account"},
        {"name": "create_flows", "description": "Create new flows"},
        {"name": "edit_flows", "description": "Edit existing flows"},
        {"name": "delete_flows", "description": "Delete flows"},
        {"name": "execute_flows", "description": "Execute/run flows"},
    ],
    "tools": [
        {"name": "view_tools", "description": "View tools and tool configurations"},
        {
            "name": "manage_tools",
            "description": "Add, configure, and remove tools and access rules",
        },
        {"name": "execute_tools", "description": "Execute/use tools"},
    ],
    "policies": [
        {
            "name": "view_policies",
            "description": "View policy-as-code versions and diffs",
        },
        {
            "name": "propose_rule_changes",
            "description": "Propose rule changes for any caller for policy manager review",
        },
        {
            "name": "manage_policies",
            "description": "Upload, save, rollback, and prune policy versions",
        },
    ],
    "approvals": [
        {
            "name": "view_approvals",
            "description": "View approval requests and history",
        },
        {
            "name": "decide_approvals",
            "description": "Approve or decline pending approval requests",
        },
        {
            "name": "manage_approval_workflows",
            "description": "Create and configure approval workflows",
        },
    ],
    "mcp_servers": [
        {"name": "view_mcp_servers", "description": "View MCP servers"},
        {"name": "create_mcp_servers", "description": "Create new MCP servers"},
        {
            "name": "manage_own_mcp_servers",
            "description": "Edit, connect, scan and delete servers you created",
        },
        {"name": "edit_mcp_servers", "description": "Edit existing MCP servers"},
        {"name": "delete_mcp_servers", "description": "Delete MCP servers"},
        {
            "name": "manage_mcp_servers",
            "description": "Full management of MCP servers including scanning",
        },
    ],
    "trackers": [
        {"name": "view_trackers", "description": "View tracker configurations"},
        {"name": "create_trackers", "description": "Create new trackers"},
        {"name": "edit_trackers", "description": "Edit existing trackers"},
        {"name": "delete_trackers", "description": "Delete trackers"},
        {
            "name": "manage_trackers",
            "description": "Advanced tracker management operations",
        },
        {"name": "sync_trackers", "description": "Trigger tracker synchronization"},
    ],
    "projects": [
        {"name": "view_projects", "description": "View projects"},
        {"name": "create_projects", "description": "Create new projects"},
        {"name": "edit_projects", "description": "Edit existing projects"},
        {"name": "delete_projects", "description": "Delete projects"},
    ],
    "organizations": [
        {"name": "view_organizations", "description": "View organizations"},
        {"name": "create_organizations", "description": "Create organizations"},
        {"name": "edit_organizations", "description": "Edit organizations"},
        {"name": "delete_organizations", "description": "Delete organizations"},
    ],
    "issues": [
        {"name": "view_issues", "description": "View issues"},
        {"name": "create_issues", "description": "Create new issues"},
        {"name": "edit_issues", "description": "Edit existing issues"},
        {"name": "delete_issues", "description": "Delete issues"},
        {"name": "comment_issues", "description": "Add comments to issues"},
    ],
    "compliance": [
        {
            "name": "view_compliance",
            "description": "View compliance checks and results",
        },
        {
            "name": "run_compliance",
            "description": "Run compliance checks and improve suggestions",
        },
    ],
    "analysis": [
        {
            "name": "detect_duplicates",
            "description": "Run duplicate detection on issues",
        },
        {
            "name": "manage_dependencies",
            "description": "Create and manage issue dependencies",
        },
    ],
    "ai_models": [
        {"name": "view_ai_models", "description": "View AI model configurations"},
        {"name": "create_ai_models", "description": "Create AI model configurations"},
        {"name": "edit_ai_models", "description": "Edit AI model configurations"},
        {"name": "delete_ai_models", "description": "Delete AI model configurations"},
    ],
    "cost": [
        {
            "name": "view_cost",
            "description": "View cost analytics, spend breakdowns, and budgets",
        },
        {
            "name": "manage_budgets",
            "description": "Create and manage budget policies and limits",
        },
        {
            "name": "import_usage",
            "description": (
                "Import externally observed usage/spend into cost analytics"
            ),
        },
    ],
    "agents": [
        {
            "name": "view_agents",
            "description": "View managed agents and their status",
        },
        {
            "name": "manage_agents",
            "description": "Create, configure, enroll, and remove managed agents",
        },
        {
            "name": "control_managed_agent",
            "description": "Send commands and prompts to managed agents",
        },
        # The ownership-scoped half of manage_agents: onboard agents and act
        # on the agents and devices the member owns. Every role that holds
        # manage_agents also holds this, because the per-agent endpoints are
        # gated on it and then apply the ownership rule.
        {
            "name": "manage_own_agents",
            "description": ("Onboard agents and manage the agents and devices you own"),
        },
        # Grantable on its own to a device-scoped API key (scopes
        # ["report_discovery"]) so an MDM job can report without any other
        # reach into the account.
        {
            "name": "report_discovery",
            "description": (
                "Report agent tools found on a workstation by opt-in discovery"
            ),
        },
    ],
    "sessions": [
        {
            "name": "view_runtime_sessions",
            "description": "View runtime sessions and activity timelines",
        },
        {
            "name": "share_session_searches",
            "description": "Share saved session searches with the account",
        },
        {
            "name": "run_session_optimizations",
            "description": "Run and store runtime session optimization analysis",
        },
        # Deliberately separate from view_runtime_sessions, and deliberately
        # absent from _READ_CORE. Opening a session someone pointed you at is
        # not the same act as asking every transcript in the account a
        # question: a content search surfaces prompts, responses, tool calls
        # and operator notes the searcher did not know existed, across teams
        # they were never part of. Adding it to the read bundle would hand
        # that reach to every read role on the next upgrade.
        {
            "name": "search_session_content",
            "description": (
                "Search the content of runtime sessions, including prompt, "
                "response, tool call, and note snippets"
            ),
        },
        # Reach over sessions and flow executions that belong to other
        # members. Only consulted when the account turns off "Members can
        # view other people's sessions and flow executions".
        {
            "name": "view_others_work",
            "description": (
                "View other members' sessions and flow executions even when "
                "the account keeps them private"
            ),
        },
        {
            "name": "manage_runtime_sessions",
            "description": "End, pause, or otherwise control runtime sessions",
        },
    ],
    "audit": [
        {
            "name": "view_audit_logs",
            "description": "View security and compliance audit logs",
        },
    ],
    "admin": [
        {
            "name": "view_admin_dashboard",
            "description": "View instance admin dashboard and telemetry",
        },
    ],
}

# Convenience bundles used when composing role permission lists.
_READ_CORE = [
    "view_users",
    "view_teams",
    "view_flows",
    "view_tools",
    "view_policies",
    "view_approvals",
    "view_mcp_servers",
    "view_trackers",
    "view_projects",
    "view_organizations",
    "view_issues",
    "view_compliance",
    "view_ai_models",
    "view_agents",
    "view_runtime_sessions",
]

_CONFIGURE_CONTROL_PLANE = [
    "create_flows",
    "edit_flows",
    "delete_flows",
    "execute_flows",
    "manage_tools",
    "execute_tools",
    "manage_policies",
    "decide_approvals",
    "manage_approval_workflows",
    "create_mcp_servers",
    "edit_mcp_servers",
    "delete_mcp_servers",
    "manage_mcp_servers",
    "create_trackers",
    "edit_trackers",
    "delete_trackers",
    "manage_trackers",
    "sync_trackers",
    "create_projects",
    "edit_projects",
    "delete_projects",
    "create_organizations",
    "edit_organizations",
    "delete_organizations",
    "create_issues",
    "edit_issues",
    "delete_issues",
    "comment_issues",
    "run_compliance",
    "detect_duplicates",
    "manage_dependencies",
    "create_ai_models",
    "edit_ai_models",
    "delete_ai_models",
    "view_cost",
    "manage_agents",
    "manage_own_agents",
    "control_managed_agent",
    "report_discovery",
    "manage_runtime_sessions",
    "share_session_searches",
    "run_session_optimizations",
]

_ALL_PERMISSION_NAMES = [
    perm["name"] for perms in SYSTEM_PERMISSIONS.values() for perm in perms
]

# Define system roles with their permissions
SYSTEM_ROLES: Dict[str, Dict[str, any]] = {
    "owner": {
        "description": (
            "Account owner with full access to all features including billing "
            "and account management"
        ),
        "permissions": list(_ALL_PERMISSION_NAMES),
    },
    "admin": {
        "description": (
            "Administrator with full control-plane access except billing "
            "management and account closure"
        ),
        "permissions": [
            name
            for name in _ALL_PERMISSION_NAMES
            if name not in {"close_account", "manage_billing"}
        ],
    },
    "developer": {
        "description": (
            "Onboard and manage your own agents and devices, report "
            "discovery and request approvals; cannot change account "
            "configuration or other people's agents"
        ),
        "permissions": [
            *_READ_CORE,
            "manage_own_agents",
            "report_discovery",
            "execute_tools",
        ],
    },
    "editor": {
        "description": (
            "Configure agents, tools, policies, models, flows, and trackers; "
            "can approve requests and control managed agents"
        ),
        "permissions": sorted(set(_READ_CORE + _CONFIGURE_CONTROL_PLANE)),
    },
    "executor": {
        "description": (
            "Operate the control plane day-to-day: execute flows, decide "
            "approvals, view sessions/cost, and control managed agents"
        ),
        "permissions": [
            "view_flows",
            "execute_flows",
            "view_tools",
            "execute_tools",
            "view_policies",
            "view_approvals",
            "decide_approvals",
            "view_mcp_servers",
            "view_trackers",
            "view_projects",
            "view_organizations",
            "view_issues",
            "create_issues",
            "comment_issues",
            "view_ai_models",
            "view_cost",
            "view_agents",
            "control_managed_agent",
            "view_runtime_sessions",
            "share_session_searches",
            "run_session_optimizations",
        ],
    },
    "tracker_manager": {
        "description": (
            "Specialized role for managing tracker integrations and synced "
            "project/issue data"
        ),
        "permissions": [
            "view_trackers",
            "create_trackers",
            "edit_trackers",
            "delete_trackers",
            "manage_trackers",
            "sync_trackers",
            "view_projects",
            "create_projects",
            "edit_projects",
            "delete_projects",
            "view_organizations",
            "create_organizations",
            "edit_organizations",
            "delete_organizations",
            "view_issues",
            "create_issues",
            "edit_issues",
            "comment_issues",
        ],
    },
    "analyst": {
        "description": (
            "Read-only access plus compliance, cost analytics, audit logs, "
            "and issue analysis"
        ),
        "permissions": [
            *_READ_CORE,
            "view_cost",
            "view_audit_logs",
            # Analyst is the one non-administrative role seeded with session
            # content search: it already carries the compliance and audit
            # reach that makes "find every session that mentions X" part of
            # the job. Editor, executor, tracker_manager and viewer opt in
            # through a custom role or an explicit grant.
            "search_session_content",
            "view_others_work",
            "run_compliance",
            "detect_duplicates",
            "manage_dependencies",
        ],
    },
    "viewer": {
        "description": "Read-only access to core control-plane resources",
        "permissions": [
            "view_flows",
            "view_tools",
            "view_policies",
            "view_mcp_servers",
            "view_trackers",
            "view_projects",
            "view_organizations",
            "view_issues",
            "view_compliance",
            "view_ai_models",
            "view_agents",
            "view_runtime_sessions",
        ],
    },
}


def create_permissions(db: Session) -> Dict[str, Permission]:
    """Create all system permissions.

    Args:
        db: Database session

    Returns:
        Dictionary mapping permission names to Permission objects
    """
    permissions = {}

    for category, perms in SYSTEM_PERMISSIONS.items():
        for perm_data in perms:
            # Check if permission already exists
            existing = (
                db.query(Permission)
                .filter(Permission.name == perm_data["name"])
                .first()
            )

            if existing:
                # Keep description/category current for system permissions
                if existing.description != perm_data["description"]:
                    existing.description = perm_data["description"]
                if existing.category != category:
                    existing.category = category
                logger.info(f"Permission '{perm_data['name']}' already exists")
                permissions[perm_data["name"]] = existing
            else:
                # Create new permission
                permission = Permission(
                    name=perm_data["name"],
                    description=perm_data["description"],
                    category=category,
                    is_active=True,
                )
                db.add(permission)
                db.flush()  # Flush to get the ID
                permissions[perm_data["name"]] = permission
                logger.info(f"Created permission: {perm_data['name']}")

    db.commit()
    return permissions


def create_system_roles(
    db: Session, permissions: Dict[str, Permission]
) -> Dict[str, Role]:
    """Create all system roles and assign permissions.

    Args:
        db: Database session
        permissions: Dictionary of permission names to Permission objects

    Returns:
        Dictionary mapping role names to Role objects
    """
    roles = {}

    for role_name, role_data in SYSTEM_ROLES.items():
        # Check if role already exists
        existing = (
            db.query(Role).filter(Role.name == role_name, Role.is_system_role).first()
        )

        if existing:
            logger.info(f"System role '{role_name}' already exists")
            role = existing

            # Update description if changed
            if role.description != role_data["description"]:
                role.description = role_data["description"]
                logger.info(f"Updated description for role: {role_name}")

            # Get existing permissions for this role
            existing_perms = {rp.permission.name for rp in role.role_permissions}
            required_perms = set(role_data["permissions"])

            # Add missing permissions
            missing_perms = required_perms - existing_perms
            for perm_name in missing_perms:
                if perm_name in permissions:
                    role_perm = RolePermission(
                        role_id=role.id, permission_id=permissions[perm_name].id
                    )
                    db.add(role_perm)
                    logger.info(f"Added permission '{perm_name}' to role '{role_name}'")

            # Remove extra permissions
            extra_perms = existing_perms - required_perms
            for perm_name in extra_perms:
                role_perm = (
                    db.query(RolePermission)
                    .join(Permission)
                    .filter(
                        RolePermission.role_id == role.id,
                        Permission.name == perm_name,
                    )
                    .first()
                )
                if role_perm:
                    db.delete(role_perm)
                    logger.info(
                        f"Removed permission '{perm_name}' from role '{role_name}'"
                    )

        else:
            # Create new role
            role = Role(
                name=role_name,
                description=role_data["description"],
                is_system_role=True,
                account_id=None,  # System roles are not account-specific
            )
            db.add(role)
            db.flush()  # Flush to get the ID

            # Add permissions to role
            for perm_name in role_data["permissions"]:
                if perm_name in permissions:
                    role_perm = RolePermission(
                        role_id=role.id, permission_id=permissions[perm_name].id
                    )
                    db.add(role_perm)
                else:
                    logger.warning(
                        f"Permission '{perm_name}' not found for role '{role_name}'"
                    )

            logger.info(
                f"Created system role: {role_name} with "
                f"{len(role_data['permissions'])} permissions"
            )

        roles[role_name] = role

    db.commit()
    return roles


def initialize_system_roles(db: Session) -> bool:
    """Initialize system roles and permissions.

    This is the main entry point for initializing the RBAC system.

    Args:
        db: Database session

    Returns:
        True if successful, False otherwise
    """
    try:
        logger.info("Initializing system permissions...")
        permissions = create_permissions(db)
        logger.info(f"Created/verified {len(permissions)} permissions")

        logger.info("Initializing system roles...")
        roles = create_system_roles(db, permissions)
        logger.info(f"Created/verified {len(roles)} system roles")

        logger.info("System roles and permissions initialization complete!")
        return True

    except Exception as e:
        logger.error(f"Error initializing system roles: {e}", exc_info=True)
        db.rollback()
        return False


def main():
    """Main entry point for running the script standalone."""
    import sys

    from preloop.models.db.session import get_db_session

    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    # Get database session
    db_gen = get_db_session()
    db = next(db_gen)

    try:
        success = initialize_system_roles(db)
        sys.exit(0 if success else 1)
    finally:
        db.close()


if __name__ == "__main__":
    main()
