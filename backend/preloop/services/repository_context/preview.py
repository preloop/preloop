"""Metadata-only preview. Never mint a lease, read objects or launch inference."""

import os
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services.flow_review_scope import project_visible
from preloop.services.review_context import _repository_identity, context_requested

from . import (
    LEASE_SECONDS,
    MAX_BYTES,
    MAX_CALLS,
    MAX_FILES,
    MAX_RESULT,
    Proposal,
    Repository,
    Resolved,
)
from .authority import blockers


def resolve_projects(db: Session, account_id: UUID, proposal: Proposal) -> Resolved:
    """Use only the selected account's current, visible GitHub App projects."""
    ids = [proposal.primary_id, *(source.project_id for source in proposal.sources)]
    known = crud.crud_ci_administration.active_account_projects(
        db, account_id=account_id, project_ids=ids
    )
    identities = []
    for project_id in ids:
        if str(project_id) not in known or not project_visible(
            db, account_id, project_id
        ):
            raise ValueError("Select an active connected project")
        project, tracker = known[str(project_id)]
        identifier, slug, installation = _repository_identity(
            project, tracker, account_id
        )
        identities.append(
            Repository(
                project_id=project_id,
                tracker_id=tracker.id,
                installation_id=installation,
                repository_id=identifier,
                slug=slug,
            )
        )
    return Resolved(
        proposal=proposal, primary=identities[0], repositories=tuple(identities[1:])
    )


def preview(
    db: Session, actor: models.User, flow: models.Flow, proposal: Proposal
) -> dict[str, Any]:
    """Report blockers on the saved primary without implying object verification."""
    account = actor.account_id
    if flow.account_id != account or str(account) not in {
        item.strip()
        for item in os.getenv("PRELOOP_REPOSITORY_CONTEXT_PREVIEW_ACCOUNTS", "").split(
            ","
        )
    }:
        raise PermissionError("Preview disabled")
    crud.crud_ci_administration.require_review_context_admin(
        db, actor=actor, account_id=account
    )
    resolved = resolve_projects(db, account, proposal)
    config: Any = flow.git_clone_config or {}
    repositories = config.get("repositories") or []
    primary = [
        repo
        for repo in repositories
        if repo.get("project_id") == str(proposal.primary_id)
    ]
    if (
        len(primary) != 1
        or primary[0].get("repository_url")
        or primary[0].get("tracker_id") != str(resolved.primary.tracker_id)
    ):
        raise ValueError("Save the primary project before previewing")
    errors = []
    review = proposal.mode == "event"
    model = flow.ai_model
    route = None
    if (
        not model
        or model.account_id != account
        or not model.credentials_secret
        or model.credentials_secret.account_id != account
        or model.credentials_status != "active"
    ):
        errors.append("Choose an active account model. Platform fallback is disabled.")
    else:
        route = {
            "model": model.model_identifier,
            "provider": model.provider_name,
            "credential_type": model.credential_type,
            "model_id": str(model.id),
        }
    if context_requested(primary[0]):
        errors.append("Remove the existing pinned comparison before requesting access.")
    if (
        flow.runner_pool != "server"
        or config.get("setup_commands")
        or flow.custom_commands
    ):
        errors.append("Select hosted execution and remove setup and custom commands.")
    if review:
        if str(proposal.primary_id) not in (flow.trigger_project_ids or []):
            errors.append("Select this primary in the saved review triggers.")
        if not all(source.required for source in proposal.sources):
            errors.append("Select at least one required file for each review source.")
    elif len(repositories) != 1 or primary[0].get("branch") != proposal.primary_commit:
        errors.append("Select one fixed primary at the requested commit.")
    if proposal.sources:
        errors.extend(
            [
                "Hosted execution cannot isolate tool output from logs, sessions and other tools.",
                "Reader sets are unverified. Owner approval of quoted source is unavailable.",
            ]
        )
    return {
        "selection": resolved.model_dump(mode="json"),
        "revision": flow.config_revision,
        "route": route,
        "audience": "account and primary PR readers" if review else "account",
        "limits": {
            "files": MAX_FILES,
            "bytes": MAX_BYTES,
            "result_bytes": MAX_RESULT,
            "calls": MAX_CALLS,
            "lease_seconds": LEASE_SECONDS,
        },
        "missing_controls": blockers(frozenset()) if proposal.sources else [],
        "blockers": errors if proposal.sources else [],
        "objects_verified": False,
        "preview_only": True,
    }
