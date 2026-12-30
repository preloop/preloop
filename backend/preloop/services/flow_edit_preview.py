"""Read-only review of an unsaved flow edit: what changes and what it allows.

The flow page's Edit dialog shows this between the fields and Save. Nothing
here writes: the draft is compared with the stored flow, the repositories it
reaches are named, and when its tools change, up to five sample calls are
decided by the same evaluator the gateway preview uses, as a run of the
draft would make them.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, cast
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    access_samples,
    crud_account,
    crud_flow_execution,
    crud_project,
)
from preloop.models.schemas.flow import FLOW_LIMIT_FIELDS, GitCloneConfig
from preloop.services.effective_access import (
    HISTORY_DAYS,
    MAX_SAMPLES,
    resolve_flow_subject,
    Preview,
    SampleReason,
    preview_access,
)

#: Keys whose values never leave the server, at any depth.
SECRET_KEYS = frozenset(
    {
        "webhook_secret",
        "employee_secret",
        "signing_secret",
        "secret",
        "token",
        "api_key",
        "password",
        "private_key",
    }
)
HIDDEN = "(hidden)"
#: Most repositories named; the total is always given.
MAX_REPOSITORIES = 50
#: Tools a reviewing flow uses, in the order the review shows them: read the
#: diff, post the review, propose a change to another flow.
REVIEW_TOOLS = ("get_pull_request", "add_comment", "propose_flow_change")
READ_PREFIXES = ("get_", "search", "list_", "estimate_", "read_")
#: Fields a person cannot see as values on the page.
OPAQUE_FIELDS = frozenset({"custom_commands"})


@dataclass(frozen=True)
class FieldChange:
    """One changed setting, values redacted. ``key`` is dotted for nested."""

    field: str
    before: Any
    after: Any
    kind: str  # "changed" | "added" | "removed"


@dataclass(frozen=True)
class Repository:
    """A repository or project the flow reaches before or after the edit."""

    id: str
    name: str
    change: str  # "kept" | "added" | "removed"


@dataclass(frozen=True)
class FlowSample:
    """One sample call a run of the draft could make, and its decision."""

    tool_id: str
    tool_name: str
    server_name: str
    reason: SampleReason
    read_only: bool
    preview: Preview


@dataclass(frozen=True)
class EditReview:
    """Everything the review step shows. Carries no secret values."""

    revision: int | None
    changes: list[FieldChange]
    repositories: list[Repository]
    repository_total: int
    access_changed: bool
    samples: list[FlowSample]
    unknowns: list[str]


def _redact(value: Any) -> Any:
    """Replace secret-like values at any depth."""
    if isinstance(value, dict):
        return {
            k: (HIDDEN if k in SECRET_KEYS and v else _redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _checkout(value: Any) -> Any:
    """Compare sparse storage and the expanded editor response on equal terms."""
    if value is not None and not isinstance(value, dict):
        return value
    try:
        # Keep unknown stored keys visible if replacement would remove them.
        return {
            **(value or {}),
            **GitCloneConfig.model_validate(value or {}).model_dump(mode="json"),
        }
    except ValidationError:
        # A legacy document may no longer pass today's validation.
        return {**GitCloneConfig().model_dump(mode="json"), **(value or {})}


def _without_reviewed_limits(config: Any, keys: set[str]) -> Any:
    """Leave other config edits visible without counting a limit twice."""
    if not isinstance(config, dict) or not isinstance(config.get("limits"), dict):
        return config
    rest = dict(config)
    limits = {k: v for k, v in rest.pop("limits").items() if k not in keys}
    if limits:
        rest["limits"] = limits
    return rest


def changed_fields(flow: Any, sent: dict[str, Any]) -> list[FieldChange]:
    """Compare sent fields with the stored flow, one level into objects.

    A nested object that is sent replaces the stored one, so a key that the
    draft leaves out is reported as removed (the save would drop it), except
    a webhook secret, which the server keeps.

    Args:
        flow: Stored flow.
        sent: The draft's sent fields, JSON-encoded.

    Returns:
        Changes in field order, nested keys dotted, values redacted.
    """
    changes: list[FieldChange] = []
    limit_keys = {key for field, key in FLOW_LIMIT_FIELDS.items() if field in sent}
    for field in sorted(sent):
        after = sent[field]
        before = jsonable_encoder(getattr(flow, field, None))
        if field in FLOW_LIMIT_FIELDS:
            config = flow.agent_config
            limits = config.get("limits") if isinstance(config, dict) else None
            before = (
                limits.get(FLOW_LIMIT_FIELDS[field])
                if isinstance(limits, dict)
                else None
            )
        elif field == "agent_config" and limit_keys:
            before = _without_reviewed_limits(before or {}, limit_keys)
            after = _without_reviewed_limits(after, limit_keys)
        elif field == "git_clone_config":
            before, after = _checkout(before), _checkout(after)
        if field in OPAQUE_FIELDS:
            if before != after:
                changes.append(FieldChange(field, HIDDEN, HIDDEN, "changed"))
            continue
        if isinstance(before, dict) and isinstance(after, dict):
            for key in sorted(set(before) | set(after)):
                if key in SECRET_KEYS and key not in after:
                    continue  # kept by the server
                old, new = before.get(key), after.get(key)
                if key in before and key not in after:
                    kind = "removed"
                elif key not in before:
                    kind = "added"
                elif old == new:
                    continue
                else:
                    kind = "changed"
                if kind == "added" and new in (None, "", [], {}):
                    continue
                secret = key in SECRET_KEYS
                changes.append(
                    FieldChange(
                        f"{field}.{key}",
                        HIDDEN if secret and old else _redact(old),
                        HIDDEN if secret and new else _redact(new),
                        kind,
                    )
                )
            continue
        if before == after or (before in (None, "", []) and after in (None, "", [])):
            continue
        changes.append(
            FieldChange(
                field,
                _redact(before),
                _redact(after),
                "added" if before in (None, "", []) else "changed",
            )
        )
    return changes


def _project_ids(trigger_ids: Iterable[Any], clone: Any) -> list[str]:
    """Projects named by the trigger and by checkout repositories, in order."""
    ids: list[str] = [str(i) for i in trigger_ids or []]
    for repo in (clone or {}).get("repositories") or []:
        if isinstance(repo, dict) and repo.get("project_id"):
            ids.append(str(repo["project_id"]))
    return list(dict.fromkeys(ids))


def _repo_urls(clone: Any) -> list[str]:
    return [
        str(repo["repository_url"])
        for repo in (clone or {}).get("repositories") or []
        if isinstance(repo, dict) and repo.get("repository_url")
    ]


def affected_repositories(
    db: Session, account_id: UUID, flow: Any, sent: dict[str, Any]
) -> tuple[list[Repository], int]:
    """Name the repositories the flow reaches before and after the edit.

    Projects outside the account are never named; unknown ids keep their id.

    Returns:
        Up to ``MAX_REPOSITORIES`` rows (added, removed, then kept) and the
        total count.
    """
    clone_before = jsonable_encoder(flow.git_clone_config)
    clone_after = sent.get("git_clone_config", clone_before)
    before = _project_ids(flow.trigger_project_ids or [], clone_before)
    after = _project_ids(
        sent.get("trigger_project_ids", flow.trigger_project_ids) or [], clone_after
    )
    url_before, url_after = _repo_urls(clone_before), _repo_urls(clone_after)
    keys = list(dict.fromkeys([*after, *before, *url_after, *url_before]))

    def change(key: str, old: list[str], new: list[str]) -> str:
        if key in new and key not in old:
            return "added"
        if key in old and key not in new:
            return "removed"
        return "kept"

    rows: list[Repository] = []
    order = {"added": 0, "removed": 1, "kept": 2}
    for key in keys:
        if key in url_before or key in url_after:
            rows.append(Repository(key, key, change(key, url_before, url_after)))
            continue
        name = key
        try:
            project = crud_project.get(db, id=UUID(key), account_id=str(account_id))
        except ValueError:
            project = None
        if project is not None:
            name = str(
                getattr(project, "slug", None) or getattr(project, "name", key) or key
            )
        rows.append(Repository(key, name, change(key, before, after)))
    rows.sort(key=lambda r: (order[r.change], r.name.lower()))
    return rows[:MAX_REPOSITORIES], len(rows)


def tool_names(tools: Any) -> list[str]:
    """Names in a stored or draft allow-list, as the gateway reads them."""
    from preloop.services.dynamic_fastmcp import flow_tool_names

    return list(dict.fromkeys(flow_tool_names(tools or [])))


def _tool_ids(tools: Any, builtin: set[str]) -> dict[str, str]:
    """Map each listed tool name to the identifier the evaluator takes."""
    ids: dict[str, str] = {}
    for tool in tools or []:
        if isinstance(tool, str):
            if tool in builtin:
                ids[tool] = f"builtin/{tool}"
            continue
        if not isinstance(tool, dict):
            continue
        name = tool.get("tool_name") or tool.get("name")
        if not name:
            continue
        server = tool.get("server_id")
        if server and tool.get("source") != "builtin":
            ids[str(name)] = f"{server}/{name}"
        elif name in builtin:
            ids[str(name)] = f"builtin/{name}"
    return ids


def _reads(name: str) -> bool:
    return name.startswith(READ_PREFIXES)


def is_reviewing(flow: Any, sent: dict[str, Any]) -> bool:
    """A flow that must publish its review counts as a reviewer."""
    clone = sent.get("git_clone_config", jsonable_encoder(flow.git_clone_config))
    publication = (clone or {}).get("review_publication") or {}
    return bool(isinstance(publication, dict) and publication.get("required"))


def choose_flow_samples(
    *,
    recent: list[str],
    rule_names: list[str],
    before: list[str],
    after: list[str],
    reviewing: bool,
    known: set[str],
    limit: int = MAX_SAMPLES,
) -> list[tuple[str, SampleReason]]:
    """Pick up to ``limit`` tool names in the shared order.

    1. Tools this flow's runs called recently, 2. one per rule that could
    match, 3. a read and a write among the draft's tools (for a reviewer:
    read the diff, post the review, propose a change), 4. one tool outside
    the draft (a removed one first) to show the edge.

    Args:
        recent: Tool names this flow called recently, newest first.
        rule_names: Tool names a rule can hold or refuse, in rule order.
        before: The saved allow-list.
        after: The draft allow-list.
        reviewing: Whether the flow publishes reviews.
        known: Names the evaluator can resolve.
        limit: Most samples.

    Returns:
        ``(tool name, reason)`` pairs in display order.
    """
    chosen: list[tuple[str, SampleReason]] = []
    seen: set[str] = set()
    draft = set(after)

    def add(name: str | None, reason: SampleReason) -> None:
        if name and name in known and name not in seen and len(chosen) < limit:
            seen.add(name)
            chosen.append((name, reason))

    for name in recent:
        if name in draft or name in before:
            add(name, "recent")
    for name in rule_names:
        if name in draft or name in before:
            add(name, "rule")
    if reviewing:
        for name in REVIEW_TOOLS:
            if name in draft or name in before:
                add(name, "read" if _reads(name) else "write")
    add(next((n for n in after if _reads(n) and n not in seen), None), "read")
    add(next((n for n in after if not _reads(n) and n not in seen), None), "write")
    removed = [n for n in before if n not in draft]
    outside = removed or sorted(n for n in known if n not in draft)
    add(next(iter(outside), None), "outside")
    return chosen


def review_edit(
    db: Session,
    *,
    account_id: UUID,
    flow: models.Flow,
    sent: dict[str, Any],
    can_preview: bool,
    can_view_projects: bool,
    now: datetime | None = None,
) -> EditReview:
    """Compare a draft with the stored flow and preview what it allows.

    Args:
        db: Database session. Nothing is added, flushed or committed.
        account_id: The caller's account; the flow belongs to it.
        flow: Stored flow.
        sent: The draft's sent fields, JSON-encoded and already validated.
        can_preview: Whether tool policy samples may be disclosed.
        can_view_projects: Whether project names may be disclosed.
        now: Clock for the recent-calls window.

    Returns:
        The review. ``samples`` is empty when the tools do not change.
    """
    from preloop.api.endpoints.tools import BUILTIN_TOOLS

    now = now or datetime.now(timezone.utc)
    changes = changed_fields(flow, sent)
    repositories, total = (
        affected_repositories(db, account_id, flow, sent)
        if can_view_projects
        else ([], 0)
    )
    stored_tools = jsonable_encoder(flow.allowed_mcp_tools or [])
    draft_tools = sent.get("allowed_mcp_tools", stored_tools)
    before, after = tool_names(stored_tools), tool_names(draft_tools)
    access_changed = any(
        c.field.split(".")[0] in {"allowed_mcp_tools", "allowed_mcp_servers"}
        or c.field
        in {
            "agent_config.target_agent_id",
            "trigger_config.employee_events",
            "git_clone_config.review_publication",
            "agent_config",
            "trigger_config",
            "git_clone_config",
        }
        for c in changes
    )
    unknowns: list[str] = []
    samples: list[FlowSample] = []
    if access_changed and not can_preview:
        unknowns.append("Ask an admin to check the flow’s tool rules.")
    elif access_changed:
        builtin = {str(t["name"]) for t in BUILTIN_TOOLS}
        ids = {
            **{n: f"builtin/{n}" for n in builtin},
            **_tool_ids(stored_tools, builtin),
            **_tool_ids(draft_tools, builtin),
        }
        inventory = {
            f"{t.server_id}/{t.tool_name}": t
            for t in access_samples.inventory(db, account_id)
        }
        account = crud_account.get(db, id=account_id)
        scope = (
            resolve_flow_subject(db, account, flow, changes=sent) if account else None
        )
        if scope is None:
            unknowns.append("The execution identity could not be verified.")
        else:
            principals = crud_flow_execution.recent_ids(
                db,
                flow_id=flow.id,
                account_id=account_id,
                since=now - timedelta(days=HISTORY_DAYS),
            )
            recent = [
                c.exposed_name
                for c in access_samples.recent_calls(
                    db,
                    account_id,
                    principals,
                    now - timedelta(days=HISTORY_DAYS),
                    principal_type="flow_execution",
                )
            ]
            rules = [name for _, name in access_samples.rule_targets(db, account_id)]
            for name, reason in choose_flow_samples(
                recent=recent,
                rule_names=rules,
                before=before,
                after=after,
                reviewing=is_reviewing(flow, sent),
                known=set(ids),
            ):
                tool_id = ids[name]
                server_name = "Preloop"
                read_only = _reads(name)
                if not tool_id.startswith("builtin/"):
                    row = inventory.get(tool_id)
                    server_name = row.server_name if row else ""
                    read_only = bool(row.read_only) if row else read_only
                try:
                    preview = preview_access(
                        db,
                        account_id=account_id,
                        subject_kind="flow",
                        subject_id=str(flow.id),
                        tool_id=tool_id,
                        arguments={},
                        arguments_known=False,
                        flow=scope,
                    )
                except (LookupError, ValueError):
                    continue
                samples.append(
                    FlowSample(
                        tool_id=tool_id,
                        tool_name=name,
                        server_name=server_name,
                        reason=reason,
                        read_only=read_only,
                        preview=preview,
                    )
                )
    return EditReview(
        revision=cast(int | None, getattr(flow, "config_revision", None)),
        changes=changes,
        repositories=repositories,
        repository_total=total,
        access_changed=access_changed,
        samples=samples,
        unknowns=unknowns,
    )
