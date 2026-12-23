"""Personal access data for the current membership."""

from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, my_access
from preloop.services.subject_governance import (
    SUBJECT_TYPE_MANAGED_AGENTS,
    SUBJECT_TYPE_MCP_CLIENTS,
    SUBJECT_TYPE_MEMBERS,
    normalize_subject_governance_store,
)
from preloop.utils import permissions


def personal_access(db: Session, user: models.User) -> dict[str, Any]:
    """Explain assigned roles and enabled caller rules without directory reads."""
    result = my_access.access_summary(
        db, user, permissions.user_permission_names(db, user)
    )
    result["unrestricted"] = permissions.members_have_full_access()
    account = crud_account.get(db, id=user.account_id)
    store = normalize_subject_governance_store(account.meta_data if account else None)
    callers = [(SUBJECT_TYPE_MEMBERS, str(user.id), "You")]
    if store[SUBJECT_TYPE_MANAGED_AGENTS]:
        callers.extend(
            (SUBJECT_TYPE_MANAGED_AGENTS, key, f"Agent · {name}")
            for key, name in my_access.own_agents(db, user)
        )
    if store[SUBJECT_TYPE_MCP_CLIENTS]:
        callers.extend(
            (SUBJECT_TYPE_MCP_CLIENTS, key, f"Client · {name}")
            for key, name in my_access.own_clients(db, user)
        )
    rules = []
    for bucket, key, label in callers:
        config = store[bucket].get(key)
        tools = config.get("tool_rules") if isinstance(config, dict) else None
        if not isinstance(tools, dict):
            continue
        for tool, rows in tools.items():
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, dict) and row.get("is_enabled", True):
                    rules.append(
                        dict(
                            caller=label,
                            tool=tool,
                            source=row.get("source"),
                            action=row.get("action"),
                            condition=row.get("condition_expression") or "true",
                        )
                    )
    return {**result, "rules": rules}
