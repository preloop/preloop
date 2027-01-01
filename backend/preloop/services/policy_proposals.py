"""Management-tool proposal lifecycle. No machine decision entry point."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_user
from preloop.models.crud import policy_proposal as queue
from preloop.services.policy.loader import PolicyExportOrigins
from preloop.services.proposal_effect import tool_effect, tool_revision
from preloop.schemas.management_tools import Change
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.policy import export_current_policy
from preloop.services.policy.schema import PolicyDocument
from preloop.services.policy_changes import (
    RANK,
    PolicyDraftError,
    base_digest,
    canonical,
    digest,
    prepare,
)
from preloop.services.policy_replay import replay


def review_fields(row: models.PolicyProposal) -> dict[str, Any]:
    """Explain queued tool edits from their frozen evidence, without rereading live rules."""
    review = {k: v for k, v in row.review.items() if k != "tool_revision"}
    effect = review.get("effect") or {}
    if "tool_revision" not in row.review or effect.get("branches"):
        return review
    prior = {
        (group["server"], name): group["before"]
        for group in effect.get("groups", [])
        if group["after"] == "Depends on arguments"
        for name in group["tools"]
    }
    if not prior:
        return review
    try:
        patch = PolicyDocument.model_validate(row.patch)
    except ValidationError:
        return review
    # Only an explicit fallback in the patch is evidence of the old proposal's
    # behavior on a miss. The account defaults may have changed since submission.
    preview = tool_effect(PolicyDocument(metadata=patch.metadata), patch)
    branches = preview.get("branches", [])
    for branch in branches:
        key = (branch["server"], branch["tool"])
        if key not in prior:
            return review
        branch["before"] = prior[key]
    if branches and len(branches) == len(prior):
        review["effect"] = {**effect, "branches": branches}
        if any(
            b["action"] == "Allow" and b["before"].startswith("Ask ") for b in branches
        ):
            review["effect"]["risk"] = "loosens"
            review["summary"] = {**review["summary"], "loosens": True}
    return review


def display(
    row: models.PolicyProposal, *, summary_only: bool = False
) -> dict[str, Any]:
    """Project only the review, never the stored import or session identifier."""
    result = dict(
        id=str(row.id),
        kind="policy_change",
        reviewer_notified=(row.delivery or {}).get("reviewer_notified"),
        status=row.status,
        expires_at=row.expires_at.isoformat(),
        console_url=f"{(settings.preloop_url or '').rstrip('/')}/console/policies?proposal={row.id}",
    )
    if summary_only:
        # The submitter can identify the request without seeing review evidence,
        # previous rule values or replayed calls.
        return dict(
            **result,
            summary=row.review["summary"],
            targets=[change["path"] for change in row.review["diff"]["changes"]],
            submitted_at=row.created_at.replace(tzinfo=UTC).isoformat(),
        )
    return dict(
        **result,
        submitted_at=row.created_at.replace(tzinfo=UTC).isoformat(),
        proposer=row.proposer,
        decided_by=str(row.decided_by) if row.decided_by else None,
        **review_fields(row),
    )


def manage(
    db: Session,
    caller: UserContext,
    name: str,
    args: dict[str, Any],
    *,
    administrator: bool,
) -> Any:
    """Bind history to the user and authenticated machine, never caller input."""
    account = UUID(caller.account_id)
    actor = UUID(str(caller.user_id))
    proposer = {
        key: str(value)
        for key in (
            "user_id",
            "api_key_id",
            "managed_agent_id",
            "oauth_client_id",
            "runtime_principal_id",
            "flow_id",
        )
        if (value := getattr(caller, key, None))
    }
    author = digest(proposer)
    # A credential can see the member's console submissions, never submissions
    # from a different credential. Simulation stays strictly credential-bound.
    console = digest({"user_id": str(actor), "source": "console"})
    authors = (author, console)

    def history(row: models.PolicyProposal) -> dict[str, Any]:
        """Keep detailed machine reviews available only to their original admin."""
        return display(row, summary_only=not administrator or row.author != author)

    if name == "list_policy_proposals":
        return [
            history(row)
            for row in queue.page(
                db,
                account,
                authors=authors,
                offset=args.get("offset", 0),
                limit=args.get("limit", 50),
            )
        ]
    expected_base = None
    if args.get("proposal_id"):
        if (
            name not in ("simulate_policy", "get_policy_proposal")
            or args.get("yaml")
            or args.get("operations")
        ):
            raise PolicyDraftError("Choose only one policy source")
        queue.expire(db, account)
        row = queue.fetch(
            db,
            account,
            UUID(str(args["proposal_id"])),
            authors=authors if name == "get_policy_proposal" else (author,),
        )
        if not row:
            raise ValueError("Proposal unavailable")
        if name == "get_policy_proposal":
            return history(row)
        expected_base = row.base_digest
        args = {**args, "yaml": canonical(row.patch)}
    if name not in ("propose_policy_change", "simulate_policy"):
        raise ValueError("Proposal unavailable")
    origins = PolicyExportOrigins()
    current = export_current_policy(
        db, account_id=account, include_credentials=False, origins=origins
    )
    if expected_base and expected_base != base_digest(current):
        raise ValueError("Policy changed since this proposal. Request a fresh diff.")
    if (
        name == "simulate_policy"
        and args.get("yaml") is None
        and args.get("operations") is None
    ):
        return replay(db, account, actor, current, None, args.get("limit", 50))
    try:
        change = Change.model_validate(
            {k: v for k, v in args.items() if k in ("yaml", "operations")}
        )
    except ValidationError as exc:
        raise PolicyDraftError(str(exc)) from exc
    return review_change(
        db,
        account,
        proposer,
        current,
        change,
        origins=origins,
        simulate=name == "simulate_policy",
        limit=args.get("limit", 50),
    )


def review_change(
    db: Session,
    account: UUID,
    proposer: dict[str, str],
    current: PolicyDocument,
    change: Change,
    *,
    origins: PolicyExportOrigins,
    simulate: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    """Prepare the same immutable review evidence for console and MCP edits."""
    actor = UUID(proposer["user_id"])
    effective, patch, review = prepare(db, account, actor, current, change)
    simulation = replay(db, account, actor, current, effective, limit)
    if simulate:
        return simulation
    if len(change.operations or []) > 1:
        review["bulk"] = True
    review["simulation"] = simulation
    replay_loosens = any(
        RANK[c["before"]] > RANK.get(c["after"], 0) for c in simulation["changes"]
    )
    if replay_loosens:
        review["summary"]["loosens"] = True
    document = patch.model_dump(mode="json", exclude_none=True)
    if patch.tools and not (document.keys() - {"tools", "version", "metadata"}):
        member = crud_user.get(db, id=actor)
        if not member or member.account_id != account:
            raise ValueError("Proposer unavailable")
        review["tool_revision"] = tool_revision(db, member, current, patch, origins)
        review["effect"] = tool_effect(current, patch)
        if review["summary"]["loosens"]:
            review["effect"]["risk"] = "loosens"
        review["summary"]["loosens"] = review["effect"]["risk"] == "loosens"
    row = queue.create(
        db,
        account_id=account,
        proposer=proposer,
        author=digest(proposer),
        base_digest=base_digest(current),
        patch=document,
        review=review,
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    from preloop.services.policy_proposal_delivery import notify

    notify(db, row, display(row)["console_url"])
    return display(row)
