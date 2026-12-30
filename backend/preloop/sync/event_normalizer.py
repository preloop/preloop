"""
Event type normalization for webhook events.

Converts tracker-specific event names (GitHub, GitLab, Jira) to normalized event types
that can be used for flow triggers.

Also extracts filter-relevant fields from webhook payloads to enable
conditional flow triggering based on author, labels, assignee, etc.
"""

from typing import Dict, Any, List, Optional, Tuple

from preloop.models.models.flow_execution import TRIGGER_SUBJECT_KEY
from preloop.utils.azure_devops import AZURE_DEVOPS_EVENT_MAP
from preloop.utils.azure_devops_work_items import state_change as azure_state_change
from preloop.utils.azure_devops_work_items import tag_delta as azure_tag_delta
from preloop.utils.bitbucket_dc_webhooks import BITBUCKET_DC_EVENT_MAP
from preloop.utils.schedule_text import describe_schedule_config

# Older Issue Triage clones stored GitHub-style dotted names while webhook
# normalization emits underscore names. Matching must accept both.
EVENT_TYPE_ALIASES: Dict[str, Tuple[str, ...]] = {
    "issue_opened": ("issue.opened",),
    "issue_updated": ("issue.updated",),
}


# Normalized event types whose payload is about ONE label, not about the
# label set of the object. GitHub sends a separate ``issues.labeled``
# delivery per label (six labels applied at creation is six webhooks), and
# GitLab folds a label edit into an ``Issue Hook`` update that
# ``normalize_event_type`` maps onto the same two names. A ``labels``
# trigger condition on these must be read as "this event carried label X",
# not as "the issue currently has label X"; otherwise every later label on
# an already-qualifying object matches again.
#
# GitHub's ``pull_request.labeled`` has no normalized name of its own today
# (it stays ``pull_request_opened``), so callers also check the raw
# ``action``. The two forward-looking names below cost nothing and stop the
# same defect from reappearing when those actions are normalized.
LABEL_CHANGE_EVENT_TYPES: frozenset = frozenset(
    {
        "issue_labeled",
        "issue_unlabeled",
        "pull_request_labeled",
        "pull_request_unlabeled",
    }
)

# Raw provider actions that carry exactly one label, whatever the normalized
# event type ends up being.
LABEL_CHANGE_ACTIONS: frozenset = frozenset({"labeled", "unlabeled"})

# ``stop_source`` recorded on an execution that was stopped because the pull
# or merge request it works on went away (#1032). Machine-readable, next to
# ``account_halt`` and ``parent_stop``; the sentence a person reads is in
# ``stop_reason``.
PR_STOP_SOURCE_MERGED = "pr_merged"
PR_STOP_SOURCE_CLOSED = "pr_closed"
PR_STOP_SOURCE_SUPERSEDED = "pr_superseded"

# Normalized event types that end a pull or merge request, mapped to the
# ``stop_source`` an execution still working on it is stopped with. GitHub
# ``pull_request.closed``, GitLab ``merge``/``close`` and Bitbucket
# ``pullrequest:fulfilled``/``pullrequest:rejected`` all land here.
PR_CLOSE_STOP_SOURCES: Dict[str, str] = {
    "pull_request_merged": PR_STOP_SOURCE_MERGED,
    "merge_request_merged": PR_STOP_SOURCE_MERGED,
    "pull_request_closed": PR_STOP_SOURCE_CLOSED,
    "merge_request_closed": PR_STOP_SOURCE_CLOSED,
}

# Normalized event types that can carry a new head commit for an open pull or
# merge request (GitHub ``synchronize`` and ``edited``, GitLab ``update``,
# Bitbucket ``pullrequest:updated``). Whether the head actually moved is
# decided by comparing commit SHAs, not by the type.
PR_HEAD_UPDATE_EVENT_TYPES: frozenset = frozenset(
    {"pull_request_updated", "merge_request_updated"}
)


def pr_close_stop_source(event_type: Optional[str]) -> Optional[str]:
    """``stop_source`` for an event that ends a pull request, else None.

    Args:
        event_type: Normalized event type from ``normalize_event_type``.

    Returns:
        ``pr_merged`` or ``pr_closed``, or None when the event does not end
        a pull or merge request.
    """
    return PR_CLOSE_STOP_SOURCES.get(event_type or "")


def matching_event_types(event_type: str) -> Tuple[str, ...]:
    """Return the canonical event type plus legacy aliases that should match.

    Args:
        event_type: Normalized event type from ``normalize_event_type``.

    Returns:
        Canonical name first, then any dotted aliases.
    """
    extra = EVENT_TYPE_ALIASES.get(event_type, ())
    return (event_type, *extra)


# Types a Jira ``jira:issue_updated`` delivery can normalize to.
_JIRA_UPDATE_TYPES = frozenset(
    {"issue_updated", "issue_labeled", "issue_unlabeled", "issue_status_changed"}
)


def secondary_event_types(
    source: Optional[str], event_type: Optional[str], payload: Optional[dict]
) -> Tuple[str, ...]:
    """Extra event types a single delivery should also start flows for.

    Jira folds every edit into one ``jira:issue_updated`` webhook, which
    normalizes to a single type (added label, then status change, then
    removed label, then ``issue_updated``). Flows subscribed to the other
    deltas the same edit carries must still see it, and flows subscribed to
    ``issue_updated`` keep firing on every edit, as they did before label
    and status changes had their own types.

    Args:
        source: Event source (tracker type).
        event_type: Normalized event type.
        payload: Enriched payload (raw payload merged with filter fields).

    Returns:
        Additional normalized event types, possibly empty.
    """
    # Azure Boards folds edits into one workitem.updated the same way.
    if (source or "").lower() not in ("jira", "azure_devops") or not isinstance(
        payload, dict
    ):
        return ()
    if source and source.lower() == "jira" and event_type == "issue_opened":
        return ("issue_labeled",) if payload.get("added_labels") else ()
    if event_type not in _JIRA_UPDATE_TYPES:
        return ()
    extras: List[str] = []
    carried = (
        ("issue_labeled", payload.get("added_labels")),
        ("issue_status_changed", payload.get("status_to")),
        ("issue_unlabeled", payload.get("removed_labels")),
        ("issue_updated", True),
    )
    for extra_type, present in carried:
        if present and extra_type != event_type:
            extras.append(extra_type)
    return tuple(extras)


def gitlab_label_delta(payload: Optional[dict]) -> Tuple[List[str], List[str]]:
    """Return (added, removed) label titles from a GitLab issue/MR webhook.

    GitLab does not emit a dedicated labeled event. Label edits arrive as
    ``Issue Hook`` / ``Merge Request Hook`` with ``action=update`` and a
    ``changes.labels`` previous/current pair.

    A single GitLab edit can both add and remove labels. This helper always
    returns both deltas. Callers that need one event type
    (``normalize_event_type``) give additions precedence: if ``added`` is
    non-empty the edit is ``issue_labeled``, even when ``removed`` is also
    set. ``extract_filter_fields`` still exposes both lists so a labeled
    flow can filter on the removed titles.
    """
    if not payload:
        return [], []
    changes = payload.get("changes") or {}
    labels_change = changes.get("labels") or {}
    if not isinstance(labels_change, dict):
        return [], []

    def _titles(entries: Any) -> set[str]:
        titles: set[str] = set()
        for item in entries or []:
            if isinstance(item, dict):
                title = item.get("title")
                if title:
                    titles.add(str(title))
            elif isinstance(item, str) and item.strip():
                titles.add(item)
        return titles

    previous = _titles(labels_change.get("previous"))
    current = _titles(labels_change.get("current"))
    return sorted(current - previous), sorted(previous - current)


def _jira_changelog_items(payload: Optional[dict]) -> List[Dict[str, Any]]:
    """Return the changelog items of a Jira ``jira:issue_updated`` webhook.

    Jira includes ``changelog.items`` only on issue updates. Each item names
    the ``field`` that changed plus ``fromString`` / ``toString`` renderings.
    """
    if not isinstance(payload, dict):
        return []
    changelog = payload.get("changelog")
    if not isinstance(changelog, dict):
        return []
    items = changelog.get("items")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def jira_label_delta(payload: Optional[dict]) -> Tuple[List[str], List[str]]:
    """Return (added, removed) labels from a Jira issue update changelog.

    Jira reports a label edit as one changelog item with ``field`` set to
    ``labels`` and the full before/after label sets as space-separated
    strings (Jira labels cannot contain spaces). As with
    ``gitlab_label_delta``, both deltas are always returned and
    ``normalize_event_type`` gives additions precedence.

    Args:
        payload: Raw Jira webhook payload.

    Returns:
        Sorted added labels and sorted removed labels.
    """
    previous: set[str] = set()
    current: set[str] = set()
    found = False
    for item in _jira_changelog_items(payload):
        if str(item.get("field") or "").lower() != "labels":
            continue
        found = True
        previous.update((item.get("fromString") or "").split())
        current.update((item.get("toString") or "").split())
    if not found:
        return [], []
    return sorted(current - previous), sorted(previous - current)


def jira_status_change(payload: Optional[dict]) -> Optional[Tuple[str, str]]:
    """Return the (from, to) status names of a Jira workflow transition.

    Args:
        payload: Raw Jira webhook payload.

    Returns:
        The previous and new status names, or None when the update did not
        change the status.
    """
    for item in _jira_changelog_items(payload):
        if str(item.get("field") or "").lower() != "status":
            continue
        from_status = str(item.get("fromString") or "")
        to_status = str(item.get("toString") or "")
        if from_status != to_status and to_status:
            return from_status, to_status
    return None


# Mapping of GitLab webhook events to normalized event types
GITLAB_EVENT_MAP: Dict[str, str] = {
    "Issue Hook": "issue_opened",
    "Note Hook": "comment_created",
    "Merge Request Hook": "merge_request_opened",
    "Push Hook": "push",
    "Tag Push Hook": "tag_push",
    "Pipeline Hook": "pipeline",
    "Job Hook": "job",
    "Deployment Hook": "deployment",
    "Release Hook": "release",
}

# Mapping of GitHub webhook events to normalized event types
GITHUB_EVENT_MAP: Dict[str, str] = {
    "issues": "issue_opened",
    "issue_comment": "comment_created",
    "pull_request": "pull_request_opened",
    "push": "push",
    "release": "release",
    "deployment_status": "deployment",
    "check_run": "check_run",
    "check_suite": "check_suite",
    "workflow_run": "workflow_run",
    "pull_request_review": "pull_request_review",
    "pull_request_review_comment": "pull_request_review_comment",
    "status": "status",
}

# Mapping of Jira webhook events to normalized event types
JIRA_EVENT_MAP: Dict[str, str] = {
    "jira:issue_created": "issue_opened",
    "jira:issue_updated": "issue_updated",
    "jira:issue_deleted": "issue_deleted",
    "comment_created": "comment_created",
    "comment_updated": "comment_updated",
    "comment_deleted": "comment_deleted",
}

# Mapping of Bitbucket Cloud webhook event keys (X-Event-Key) to normalized
# event types. Bitbucket sends one key per action, so no payload refinement
# is needed.
BITBUCKET_EVENT_MAP: Dict[str, str] = {
    "pullrequest:created": "pull_request_opened",
    "pullrequest:updated": "pull_request_updated",
    "pullrequest:fulfilled": "pull_request_merged",
    "pullrequest:rejected": "pull_request_closed",
    "pullrequest:approved": "pull_request_approved",
    "pullrequest:unapproved": "pull_request_unapproved",
    "pullrequest:changes_request_created": "pull_request_changes_requested",
    "pullrequest:changes_request_removed": "pull_request_changes_request_removed",
    "pullrequest:comment_created": "comment_created",
    "pullrequest:comment_updated": "comment_updated",
    "pullrequest:comment_deleted": "comment_deleted",
    "repo:push": "push",
}


# Human-readable labels for normalized event types.
# Mirrors frontend/src/constants/tracker-event-types.ts so the subject rendered
# in the console reads the same as the event picker used to configure the flow.
EVENT_TYPE_LABELS: Dict[str, str] = {
    "ci_failure": "CI Failure",
    "issue_opened": "Issue Opened",
    "issue_updated": "Issue Updated",
    "issue_closed": "Issue Closed",
    "issue_reopened": "Issue Reopened",
    "issue_deleted": "Issue Deleted",
    "issue_labeled": "Issue Labeled",
    "issue_unlabeled": "Issue Unlabeled",
    "issue_status_changed": "Issue Status Changed",
    "issue_assigned": "Issue Assigned",
    "issue_unassigned": "Issue Unassigned",
    "pull_request_opened": "Pull Request Opened",
    "pull_request_updated": "Pull Request Updated",
    "pull_request_closed": "Pull Request Closed",
    "pull_request_merged": "Pull Request Merged",
    "pull_request_reopened": "Pull Request Reopened",
    "pull_request_review_requested": "Pull Request Review Requested",
    "pull_request_ready_for_review": "Pull Request Ready for Review",
    "pull_request_approved": "Pull Request Approved",
    "pull_request_unapproved": "Pull Request Unapproved",
    "pull_request_changes_requested": "Pull Request Changes Requested",
    "pull_request_changes_request_removed": "Pull Request Changes Request Removed",
    "merge_request_opened": "Merge Request Opened",
    "merge_request_updated": "Merge Request Updated",
    "merge_request_closed": "Merge Request Closed",
    "merge_request_merged": "Merge Request Merged",
    "merge_request_approved": "Merge Request Approved",
    "merge_request_reopened": "Merge Request Reopened",
    "comment_created": "Comment Created",
    "comment_updated": "Comment Updated",
    "comment_deleted": "Comment Deleted",
    "push": "Push to Repository",
    "tag_push": "Tag Push",
    "pipeline": "Pipeline Event",
    "release": "Release Published",
    "deployment": "Deployment",
    "job": "Job Event",
    "check_run": "Check Run",
    "check_suite": "Check Suite",
    "workflow_run": "Workflow Run",
    "webhook": "Webhook",
}

# Reserved key under which the compact subject is stored inside
# FlowExecution.trigger_event_details. Leading underscore keeps it clearly
# distinct from raw webhook payload keys. Re-exported from the model so the
# writer here and the reader in the CRUD layer cannot drift apart.
SUBJECT_KEY = TRIGGER_SUBJECT_KEY

# Separator used to join subject parts, matching the console's visual style.
_SUBJECT_SEPARATOR = " · "


def humanize_event_type(event_type: Optional[str]) -> str:
    """Convert a normalized event type into a human-readable label.

    Falls back to title-casing the raw value so unknown or future event types
    still render as something a person can read rather than a bare slug.

    Args:
        event_type: Normalized event type (e.g. 'pull_request_updated').

    Returns:
        Human-readable label (e.g. 'Pull Request Updated'). Empty string if
        no event type was supplied.
    """
    if not event_type:
        return ""
    known = EVENT_TYPE_LABELS.get(event_type)
    if known:
        return known
    return event_type.replace("_", " ").replace("-", " ").title()


def normalize_event_type(
    tracker_type: str, raw_event_type: str, payload: dict = None
) -> str:
    """
    Normalize a tracker-specific event type to a standard event type.

    Args:
        tracker_type: The tracker type (e.g., 'gitlab', 'github', 'jira')
        raw_event_type: The raw event type from the webhook
        payload: Optional webhook payload for additional context

    Returns:
        Normalized event type string
    """
    tracker_type_lower = tracker_type.lower()

    if tracker_type_lower == "gitlab":
        # GitLab events - use the event type from header
        normalized = GITLAB_EVENT_MAP.get(raw_event_type)

        # For GitLab, we can refine based on action in payload
        if normalized == "issue_opened" and payload:
            action = payload.get("object_attributes", {}).get("action")
            if action == "update":
                added, removed = gitlab_label_delta(payload)
                if added:
                    # Added wins: a mixed add+remove edit is issue_labeled,
                    # matching the intake-to-implementation hop. GitHub
                    # emits separate labeled and unlabeled events for the
                    # same edit; GitLab cannot. issue_unlabeled flows do
                    # not fire for mixed edits. Both deltas still land in
                    # filter_fields.
                    normalized = "issue_labeled"
                elif removed:
                    normalized = "issue_unlabeled"
                else:
                    normalized = "issue_updated"
            elif action == "close":
                normalized = "issue_closed"
            elif action == "reopen":
                normalized = "issue_reopened"
        elif normalized == "merge_request_opened" and payload:
            action = payload.get("object_attributes", {}).get("action")
            if action == "update":
                normalized = "merge_request_updated"
            elif action == "close":
                normalized = "merge_request_closed"
            elif action == "reopen":
                normalized = "merge_request_reopened"
            elif action == "merge":
                normalized = "merge_request_merged"
            # Individual votes are distinct from changes to the MR's
            # overall approval state. Only "approved" stamps approval time.
            elif action == "approval":
                normalized = "merge_request_approval"
            elif action == "unapproval":
                normalized = "merge_request_unapproval"
            elif action == "approved":
                normalized = "merge_request_approved"
            elif action == "unapproved":
                normalized = "merge_request_unapproved"

        return normalized or raw_event_type

    elif tracker_type_lower == "github":
        # GitHub events - use the event type from header
        normalized = GITHUB_EVENT_MAP.get(raw_event_type)

        # For GitHub, we can refine based on action in payload
        if normalized and payload:
            action = payload.get("action")
            if action:
                # Map specific actions
                if normalized == "issue_opened":
                    if action == "opened":
                        pass  # Keep as issue_opened
                    elif action == "edited":
                        normalized = "issue_updated"
                    elif action == "closed":
                        normalized = "issue_closed"
                    elif action == "reopened":
                        normalized = "issue_reopened"
                    elif action == "labeled":
                        normalized = "issue_labeled"
                    elif action == "unlabeled":
                        normalized = "issue_unlabeled"
                    elif action == "assigned":
                        normalized = "issue_assigned"
                    elif action == "unassigned":
                        normalized = "issue_unassigned"
                elif normalized == "pull_request_opened":
                    if action == "opened":
                        pass  # Keep as pull_request_opened
                    elif action == "edited":
                        # Title, description, or base branch changed
                        normalized = "pull_request_updated"
                    elif action == "synchronize":
                        # New commits pushed to the PR - also treated as "updated"
                        # This matches user expectation that "PR Updated" includes new commits
                        normalized = "pull_request_updated"
                    elif action == "closed":
                        if payload.get("pull_request", {}).get("merged"):
                            normalized = "pull_request_merged"
                        else:
                            normalized = "pull_request_closed"
                    elif action == "reopened":
                        normalized = "pull_request_reopened"
                    elif action == "review_requested":
                        normalized = "pull_request_review_requested"
                    elif action == "ready_for_review":
                        normalized = "pull_request_ready_for_review"
                elif normalized == "comment_created":
                    if action == "created":
                        pass  # Keep as comment_created
                    elif action == "edited":
                        normalized = "comment_updated"
                    elif action == "deleted":
                        normalized = "comment_deleted"

        return normalized or raw_event_type

    elif tracker_type_lower == "jira":
        normalized = JIRA_EVENT_MAP.get(raw_event_type, raw_event_type)
        if normalized == "issue_updated" and payload:
            # Jira sends every edit as jira:issue_updated; the changelog says
            # what changed. One edit can add labels, remove labels and move
            # the status at once, but only one event type is emitted. Added
            # wins, as for GitLab above: a label added in the same edit as a
            # transition is issue_labeled. A transition beats a removal, and
            # an edit touching neither stays issue_updated. All deltas still
            # land in filter_fields (added_labels, removed_labels,
            # status_from, status_to), and secondary_event_types() lets
            # issue_status_changed flows see the transition of a mixed edit.
            added, removed = jira_label_delta(payload)
            if added:
                normalized = "issue_labeled"
            elif jira_status_change(payload):
                normalized = "issue_status_changed"
            elif removed:
                normalized = "issue_unlabeled"
        return normalized

    elif tracker_type_lower == "bitbucket":
        return BITBUCKET_EVENT_MAP.get(raw_event_type, raw_event_type)

    elif tracker_type_lower == "bitbucket_dc":
        return BITBUCKET_DC_EVENT_MAP.get(raw_event_type, raw_event_type)

    elif tracker_type_lower == "azure_devops":
        normalized = AZURE_DEVOPS_EVENT_MAP.get(raw_event_type, raw_event_type)
        if (
            raw_event_type in {"git.pullrequest.created", "git.pullrequest.updated"}
            and payload
        ):
            status = (payload.get("azure_devops") or {}).get("status")
            if status == "completed":
                return "pull_request_merged"
            if status == "abandoned":
                return "pull_request_closed"
        if normalized == "issue_updated" and payload:
            # Same precedence as Jira: added tag, then state change, then
            # removed tag. The intake stored the changed fields as
            # payload["changes"].
            changes = payload.get("changes") or {}
            added, removed = azure_tag_delta(changes)
            if added:
                normalized = "issue_labeled"
            elif azure_state_change(changes):
                normalized = "issue_status_changed"
            elif removed:
                normalized = "issue_unlabeled"
        return normalized

    # Unknown tracker type - return as-is
    return raw_event_type


def _short_sha(sha: Optional[str]) -> Optional[str]:
    """Shorten a commit SHA to the conventional 8-character prefix."""
    if not sha or not isinstance(sha, str):
        return None
    return sha[:8]


def _branch_from_ref(ref: Optional[str]) -> Optional[str]:
    """Turn a git ref like 'refs/heads/main' into a short branch name."""
    if not ref or not isinstance(ref, str):
        return None
    for prefix in ("refs/heads/", "refs/tags/"):
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return ref


def _github_subject(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract subject parts from a GitHub webhook payload."""
    parts: Dict[str, Any] = {}

    repo = payload.get("repository") or {}
    if isinstance(repo, dict) and repo.get("full_name"):
        parts["repo"] = repo["full_name"]

    pr = payload.get("pull_request")
    if isinstance(pr, dict) and pr:
        if pr.get("number"):
            parts["reference"] = f"#{pr['number']}"
        if pr.get("title"):
            parts["title"] = pr["title"]
        if pr.get("html_url"):
            parts["url"] = pr["html_url"]
        head = pr.get("head")
        if isinstance(head, dict):
            parts["commit"] = _short_sha(head.get("sha"))
        return parts

    issue = payload.get("issue")
    if isinstance(issue, dict) and issue:
        if issue.get("number"):
            parts["reference"] = f"#{issue['number']}"
        if issue.get("title"):
            parts["title"] = issue["title"]
        if issue.get("html_url"):
            parts["url"] = issue["html_url"]
        return parts

    # Push event
    if payload.get("head_commit") or payload.get("after"):
        branch = _branch_from_ref(payload.get("ref"))
        if branch:
            parts["reference"] = branch
        head_commit = payload.get("head_commit")
        sha = None
        if isinstance(head_commit, dict):
            sha = head_commit.get("id")
        parts["commit"] = _short_sha(sha or payload.get("after"))
        if payload.get("compare"):
            parts["url"] = payload["compare"]
        return parts

    # Release event
    release = payload.get("release")
    if isinstance(release, dict) and release:
        if release.get("tag_name"):
            parts["reference"] = release["tag_name"]
        if release.get("html_url"):
            parts["url"] = release["html_url"]

    return parts


def _gitlab_subject(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract subject parts from a GitLab webhook payload."""
    parts: Dict[str, Any] = {}

    project = payload.get("project") or {}
    if isinstance(project, dict) and project.get("path_with_namespace"):
        parts["repo"] = project["path_with_namespace"]

    obj_attrs = payload.get("object_attributes")
    if isinstance(obj_attrs, dict) and obj_attrs:
        object_kind = payload.get("object_kind") or ""
        iid = obj_attrs.get("iid")
        if iid:
            # GitLab renders merge requests as !N and issues as #N.
            prefix = "!" if object_kind == "merge_request" else "#"
            parts["reference"] = f"{prefix}{iid}"
        if obj_attrs.get("title"):
            parts["title"] = obj_attrs["title"]
        if obj_attrs.get("url"):
            parts["url"] = obj_attrs["url"]

        last_commit = obj_attrs.get("last_commit")
        sha = None
        if isinstance(last_commit, dict):
            sha = last_commit.get("id")
        parts["commit"] = _short_sha(sha or obj_attrs.get("sha"))
        return parts

    # Push / tag push event
    if payload.get("after") or payload.get("checkout_sha"):
        branch = _branch_from_ref(payload.get("ref"))
        if branch:
            parts["reference"] = branch
        parts["commit"] = _short_sha(
            payload.get("checkout_sha") or payload.get("after")
        )

    return parts


def _bitbucket_subject(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract subject parts from a Bitbucket Cloud webhook payload."""
    parts: Dict[str, Any] = {}

    repo = payload.get("repository") or {}
    if isinstance(repo, dict) and repo.get("full_name"):
        parts["repo"] = repo["full_name"]

    pr = payload.get("pullrequest")
    if isinstance(pr, dict) and pr:
        if pr.get("id"):
            parts["reference"] = f"#{pr['id']}"
        if pr.get("title"):
            parts["title"] = pr["title"]
        html = (pr.get("links") or {}).get("html") or {}
        if isinstance(html, dict) and html.get("href"):
            parts["url"] = html["href"]
        commit = ((pr.get("source") or {}).get("commit")) or {}
        if isinstance(commit, dict):
            parts["commit"] = _short_sha(commit.get("hash"))
        return parts

    push = payload.get("push")
    if isinstance(push, dict):
        changes = push.get("changes") or []
        last = changes[-1] if isinstance(changes, list) and changes else {}
        new = (last or {}).get("new") or {}
        if isinstance(new, dict):
            if new.get("name"):
                parts["reference"] = new["name"]
            target = new.get("target") or {}
            if isinstance(target, dict):
                parts["commit"] = _short_sha(target.get("hash"))

    return parts


def _bitbucket_dc_subject(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract subject parts from a normalized Bitbucket Data Center payload."""
    parts: Dict[str, Any] = {}
    repo = payload.get("repository") or {}
    if isinstance(repo, dict) and repo.get("path"):
        parts["repo"] = repo["path"]
    pr = payload.get("pull_request")
    if isinstance(pr, dict) and pr:
        if pr.get("number"):
            parts["reference"] = f"#{pr['number']}"
        if pr.get("title"):
            parts["title"] = pr["title"]
        if pr.get("html_url"):
            parts["url"] = pr["html_url"]
        head = pr.get("head")
        if isinstance(head, dict):
            parts["commit"] = _short_sha(head.get("sha"))
        return parts
    push = payload.get("push")
    if isinstance(push, dict):
        changes = push.get("changes") or []
        last = changes[-1] if isinstance(changes, list) and changes else {}
        if isinstance(last, dict):
            if last.get("branch"):
                parts["reference"] = last["branch"]
            parts["commit"] = _short_sha(last.get("to_hash"))
    return parts


def _azure_devops_subject(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract subject parts from a normalized Azure DevOps payload."""
    parts: Dict[str, Any] = {}
    repo = payload.get("repository") or {}
    if isinstance(repo, dict) and repo.get("full_name"):
        parts["repo"] = repo["full_name"]
    issue = payload.get("issue")
    if isinstance(issue, dict) and issue.get("key"):
        parts["reference"] = issue["key"]
        if issue.get("title"):
            parts["title"] = issue["title"]
        if issue.get("html_url"):
            parts["url"] = issue["html_url"]
        if issue.get("project"):
            parts["repo"] = issue["project"]
        return parts
    pr = payload.get("pull_request")
    if isinstance(pr, dict) and pr:
        if pr.get("number"):
            parts["reference"] = f"!{pr['number']}"
        if pr.get("title"):
            parts["title"] = pr["title"]
        if pr.get("html_url"):
            parts["url"] = pr["html_url"]
        head = pr.get("head")
        if isinstance(head, dict):
            parts["commit"] = _short_sha(head.get("sha"))
    return parts


def _jira_subject(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract subject parts from a Jira webhook payload."""
    parts: Dict[str, Any] = {}

    issue = payload.get("issue")
    if isinstance(issue, dict) and issue:
        if issue.get("key"):
            parts["reference"] = issue["key"]
        fields = issue.get("fields")
        if isinstance(fields, dict):
            project = fields.get("project")
            if isinstance(project, dict) and project.get("key"):
                parts["repo"] = project["key"]
            if fields.get("summary"):
                parts["title"] = fields["summary"]

    return parts


def describe_schedule(schedule: Any) -> Optional[str]:
    """Render a stored schedule config as the phrase the flow editor shows.

    The scheduler persists ``schedule_config.model_dump()`` in the trigger
    payload, so this reads the plain dict. The words themselves come from
    ``preloop.utils.schedule_text``, the same renderer
    ``ScheduleConfig.describe()`` uses, so a new or changed schedule form
    cannot read one way in the editor and another in the executions list.
    That module is a leaf: reading the dict here does not have to import
    ``preloop.models.schemas.flow`` (which pulls in the models package and
    would make this module part of an import cycle).

    Args:
        schedule: The stored schedule config dict (any of the four forms), or
            the legacy ``{"cron": ...}`` shape.

    Returns:
        A phrase such as "Daily at 09:00 (Europe/Berlin)", or None when the
        config is missing or in a shape this function does not know.
    """
    return describe_schedule_config(schedule)


def _manual_subject(event_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Subject for a run a person started, rather than an event.

    A manual run has no repo and no reference, so the identifying fact is
    who started it. Without a name the subject is the label alone, which is
    still better than the execution id the console would otherwise show.
    """
    who = event_data.get("triggered_by")
    who = str(who).strip() if who else ""
    label = "Manual Test Run" if event_data.get("test_mode") else "Manual Run"
    parts: Dict[str, Any] = {"event": label}
    if who:
        parts["actor"] = who
        parts["text"] = f"{label} by {who}"
    else:
        parts["text"] = label
    return parts


# Human-readable names for the CI providers a CI-dispatched trigger may
# declare in its ``ci`` block. Anything unknown falls back to title-casing,
# so a future provider still renders readably rather than as a raw slug.
_CI_PROVIDER_LABELS: Dict[str, str] = {
    "github-actions": "GitHub Actions",
    "gitlab": "GitLab CI",
    "gitlab-ci": "GitLab CI",
    "gitlab-ci-cd": "GitLab CI",
    "jenkins": "Jenkins",
    "circleci": "CircleCI",
    "circle-ci": "CircleCI",
    "buildkite": "Buildkite",
    "bitbucket": "Bitbucket Pipelines",
    "bitbucket-pipelines": "Bitbucket Pipelines",
    "azure-pipelines": "Azure Pipelines",
    "azure-devops": "Azure DevOps",
    "teamcity": "TeamCity",
    "travis": "Travis CI",
    "travis-ci": "Travis CI",
}


def _ci_provenance(ci: Any) -> Dict[str, str]:
    """Read the ``ci`` provenance block a CI-dispatched trigger carries.

    A CI job that calls ``preloop flow trigger`` with a full tracker payload
    marks where it came from with a top-level ``ci`` block
    (``{"provider": "github-actions", "run_url": ...}``). The provider lets
    the subject say who dispatched it; the run URL links back to the job.

    Args:
        ci: The ``ci`` object from the trigger body, or anything else.

    Returns:
        ``{"label": "<human provider>", "url": "<run url>"}`` when a provider
        was declared, else ``{}``. ``url`` is omitted when absent or not a
        non-empty string.
    """
    if not isinstance(ci, dict):
        return {}
    provider = str(ci.get("provider") or "").strip()
    if not provider:
        return {}
    label = _CI_PROVIDER_LABELS.get(provider.lower())
    if not label:
        label = provider.replace("-", " ").replace("_", " ").title()
    parts: Dict[str, str] = {"label": label}
    run_url = ci.get("run_url")
    if isinstance(run_url, str) and run_url.strip():
        parts["url"] = run_url.strip()
    return parts


def extract_trigger_subject(event_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build a compact, human-readable subject for a flow execution.

    The subject makes an execution identifiable at a glance in the console
    list without having to open it and read the raw trigger payload. It is
    computed once, when the execution is created, and stored denormalized on
    the execution row so list queries stay cheap.

    For a tracker-triggered review the subject reads like:
        'preloop/preloop #78 · Pull Request Updated · 5167595c'

    For trigger types that carry less identity the subject degrades
    gracefully, falling back to the event label alone.

    Args:
        event_data: The standardized event envelope, with 'source', 'type'
            and 'payload' keys, as stored in
            FlowExecution.trigger_event_details.

    Returns:
        A dict with a rendered 'text' key plus whichever of 'repo',
        'reference', 'title', 'event', 'commit' and 'url' could be
        determined, or None if nothing identifying could be extracted.
    """
    if not isinstance(event_data, dict):
        return None

    source = str(event_data.get("source") or "").lower()
    event_type = event_data.get("type")
    payload = event_data.get("payload")
    if not isinstance(payload, dict):
        payload = {}

    # A CI-dispatched run declares where it came from up front, so read the
    # provenance before the early returns below. Those returns handle runs a
    # person (or the scheduler) started; a run carrying a ``ci`` block is not
    # one of those and must keep its real event label and CI hint.
    chat = event_data.get("_chat_origin")
    if isinstance(chat, dict) and source == "chat":
        name = str(event_data.get("triggered_by") or "user")
        return {
            "text": f"Chat run by {name}",
            "event": "Chat question",
            "ci": str(chat.get("connection_name") or "Chat"),
        }
    ci = _ci_provenance(event_data.get("ci"))

    # A scheduled run and a manual run carry no repo and no reference, so
    # they render their own line: the label plus the one fact that tells two
    # runs of the same flow apart (which schedule, or which person).
    if source == "schedule":
        described = describe_schedule(payload.get("schedule"))
        parts = {"event": "Scheduled"}
        if described:
            parts["schedule"] = described
            parts["text"] = f"Scheduled · {described}"
        else:
            parts["text"] = "Scheduled"
        return parts

    if not ci and (
        source in ("manual", "api", "console")
        or (
            not source
            and (event_data.get("test_mode") or event_data.get("triggered_by"))
        )
    ):
        return _manual_subject(event_data)

    if source == "github":
        parts = _github_subject(payload)
    elif source == "gitlab":
        parts = _gitlab_subject(payload)
    elif source == "jira":
        parts = _jira_subject(payload)
    elif source == "bitbucket":
        parts = _bitbucket_subject(payload)
    elif source == "bitbucket_dc":
        parts = _bitbucket_dc_subject(payload)
    elif source == "azure_devops":
        parts = _azure_devops_subject(payload)
    elif source == "webhook":
        parts = _webhook_subject(payload)
    else:
        parts = {}

    # Drop keys that resolved to None so the stored blob stays compact.
    parts = {key: value for key, value in parts.items() if value}

    label = humanize_event_type(event_type)
    # A run a person started from the console or CLI reads "Manual Test Run".
    # A CI-dispatched run carries its own provenance block, so it keeps the
    # real event label (e.g. "Pull Request Updated") and names the CI instead.
    if event_data.get("test_mode") and not ci:
        label = "Manual Test Run"
    if label:
        parts["event"] = label

    # Render the display string: repo · reference · event · commit.
    # Repo and reference are joined by a space because they read as one
    # identifier ('preloop/preloop #78').
    identifier = " ".join(
        value for value in (parts.get("repo"), parts.get("reference")) if value
    )
    segments = [
        segment
        for segment in (
            identifier,
            parts.get("event"),
            parts.get("job"),
            parts.get("commit"),
        )
        if segment
    ]
    if not segments:
        return None

    parts["text"] = _SUBJECT_SEPARATOR.join(segments)
    if ci:
        parts["ci"] = ci["label"]
        if ci.get("url"):
            parts["ci_url"] = ci["url"]
    return parts


def _webhook_subject(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract subject parts from the facts a CI failure event carries.

    A flow webhook accepts any body, so only plain strings under the names the
    CI events use are read. Without them the subject is the event label.
    """

    def text(*names: str) -> Optional[str]:
        for name in names:
            value = payload.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
        return None

    parts: Dict[str, Any] = {
        "repo": text("repository_slug", "head_repository", "repository"),
        "reference": _branch_from_ref(text("branch", "ref")),
        "commit": _short_sha(text("commit", "sha")),
        "url": text("run_url"),
    }
    jobs = payload.get("jobs")
    names = [
        job["name"].strip()[:80]
        for job in (jobs if isinstance(jobs, list) else [])
        if isinstance(job, dict)
        and isinstance(job.get("name"), str)
        and job["name"].strip()
    ]
    if names:
        more = f" and {len(names) - 1} more" if len(names) > 1 else ""
        parts["job"] = names[0] + more
    return parts


def attach_trigger_subject(
    trigger_details: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Compute the execution subject and store it on the trigger snapshot.

    Called at execution-creation time so the console list never has to parse
    the full trigger payload to label a row. Mutates and returns the same
    dict for convenience; a snapshot with no extractable subject is left
    untouched.

    Args:
        trigger_details: The trigger event snapshot about to be persisted.

    Returns:
        The same object, with the subject stored under SUBJECT_KEY when one
        could be derived.
    """
    if not isinstance(trigger_details, dict):
        return trigger_details
    subject = extract_trigger_subject(trigger_details)
    if subject:
        trigger_details[SUBJECT_KEY] = subject
    return trigger_details


def extract_filter_fields(
    tracker_type: str, raw_event_type: str, payload: dict
) -> Dict[str, Any]:
    """
    Extract filter-relevant fields from webhook payload.

    Returns a dictionary with standardized fields that can be used in trigger_config:
    - author: Username of the person who created the issue/PR
    - assignee: Username of the assigned person (or list of usernames)
    - reviewer: Username of requested reviewer (or list of usernames) for PRs/MRs
    - labels: List of label names
    - milestone: Milestone name
    - priority: Priority level (for Jira)
    - state: Current state/status
    - action: Specific action that triggered the event

    Args:
        tracker_type: The tracker type (e.g., 'gitlab', 'github', 'jira')
        raw_event_type: The raw event type from the webhook
        payload: The webhook payload

    Returns:
        Dictionary with extracted filter fields
    """
    tracker_type_lower = tracker_type.lower()
    filter_fields: Dict[str, Any] = {}

    if tracker_type_lower == "gitlab":
        # Extract from object_attributes for issues/MRs
        obj_attrs = payload.get("object_attributes", {})
        user = payload.get("user", {})

        # Author
        filter_fields["author"] = user.get("username")

        # Assignees (can be multiple in GitLab)
        assignees = payload.get("assignees", [])
        if assignees:
            filter_fields["assignee"] = [a.get("username") for a in assignees]
        elif obj_attrs.get("assignee_id"):
            # Single assignee fallback
            assignee = payload.get("assignee")
            if assignee:
                filter_fields["assignee"] = assignee.get("username")

        # Labels
        labels = payload.get("labels", [])
        if labels:
            filter_fields["labels"] = [label.get("title") for label in labels]

        added_labels, removed_labels = gitlab_label_delta(payload)
        if added_labels:
            filter_fields["added_labels"] = added_labels
        if removed_labels:
            filter_fields["removed_labels"] = removed_labels

        # Milestone
        milestone = obj_attrs.get("milestone")
        if milestone:
            filter_fields["milestone"] = milestone.get("title")

        # State and action
        filter_fields["state"] = obj_attrs.get("state")
        filter_fields["action"] = obj_attrs.get("action")

        # Merge Request specific fields
        if "merge_request" in payload.get("object_kind", ""):
            # Reviewers (for merge requests)
            reviewers = payload.get("reviewers", [])
            if reviewers:
                filter_fields["reviewer"] = [r.get("username") for r in reviewers]

            # Check if MR is merged
            filter_fields["merged"] = (
                obj_attrs.get("merge_status") == "merged"
                or obj_attrs.get("state") == "merged"
            )

            # Draft status (work_in_progress)
            filter_fields["draft"] = obj_attrs.get(
                "work_in_progress", False
            ) or obj_attrs.get("draft", False)

            # Merge status (can_merge, cannot_merge, etc.)
            filter_fields["merge_status"] = obj_attrs.get("merge_status")

            # Detailed state includes info about approval
            filter_fields["detailed_merge_status"] = obj_attrs.get(
                "detailed_merge_status"
            )

        if payload.get("object_kind") == "build" or payload.get("build_name"):
            if payload.get("build_name"):
                filter_fields["build_name"] = payload.get("build_name")
            if payload.get("build_status"):
                filter_fields["build_status"] = payload.get("build_status")
            if payload.get("build_stage"):
                filter_fields["build_stage"] = payload.get("build_stage")
            if payload.get("ref"):
                filter_fields["ref"] = payload.get("ref")

    elif tracker_type_lower == "github":
        # GitHub structure varies by event type
        action = payload.get("action")
        filter_fields["action"] = action

        label_obj = payload.get("label")
        label_name = None
        if isinstance(label_obj, dict):
            label_name = label_obj.get("name")
        elif isinstance(label_obj, str):
            label_name = label_obj
        if label_name:
            if action == "labeled":
                filter_fields["added_labels"] = [label_name]
            elif action == "unlabeled":
                filter_fields["removed_labels"] = [label_name]

        # Extract from issue object
        if "issue" in payload:
            issue = payload["issue"]

            # Author
            user = issue.get("user", {})
            filter_fields["author"] = user.get("login")

            # Assignees (can be multiple in GitHub)
            assignees = issue.get("assignees", [])
            if assignees:
                filter_fields["assignee"] = [a.get("login") for a in assignees]

            # Labels
            labels = issue.get("labels", [])
            if labels:
                filter_fields["labels"] = [label.get("name") for label in labels]

            # Milestone
            milestone = issue.get("milestone")
            if milestone:
                filter_fields["milestone"] = milestone.get("title")

            # State
            filter_fields["state"] = issue.get("state")
            if issue.get("state_reason"):
                filter_fields["state_reason"] = issue.get("state_reason")

        # Extract from pull_request object
        elif "pull_request" in payload:
            pr = payload["pull_request"]

            # Author
            user = pr.get("user", {})
            filter_fields["author"] = user.get("login")

            # Assignees
            assignees = pr.get("assignees", [])
            if assignees:
                filter_fields["assignee"] = [a.get("login") for a in assignees]

            # Reviewers (requested reviewers for pull requests)
            requested_reviewers = pr.get("requested_reviewers", [])
            if requested_reviewers:
                filter_fields["reviewer"] = [
                    r.get("login") for r in requested_reviewers
                ]

            # For review_requested action, also check top-level requested_reviewer
            # This is the specific reviewer that was just added (not in the PR object)
            if action == "review_requested":
                top_level_reviewer = payload.get("requested_reviewer", {})
                if top_level_reviewer:
                    reviewer_login = top_level_reviewer.get("login")
                    if reviewer_login:
                        # Ensure reviewer list includes the just-added reviewer
                        if "reviewer" not in filter_fields:
                            filter_fields["reviewer"] = []
                        if reviewer_login not in filter_fields["reviewer"]:
                            filter_fields["reviewer"].append(reviewer_login)

            # Labels
            labels = pr.get("labels", [])
            if labels:
                filter_fields["labels"] = [label.get("name") for label in labels]

            # Milestone
            milestone = pr.get("milestone")
            if milestone:
                filter_fields["milestone"] = milestone.get("title")

            # State
            filter_fields["state"] = pr.get("state")

            # Pull Request specific fields
            # Merged status
            filter_fields["merged"] = pr.get("merged", False)

            # Draft status
            filter_fields["draft"] = pr.get("draft", False)

            # Mergeable status (can be merged)
            filter_fields["mergeable"] = pr.get("mergeable")

            # Merge state status (clean, dirty, unstable, blocked, etc.)
            filter_fields["mergeable_state"] = pr.get("mergeable_state")

        # Sender (who triggered the event)
        sender = payload.get("sender", {})
        filter_fields["sender"] = sender.get("login")

        deployment = payload.get("deployment") or {}
        deployment_status = payload.get("deployment_status") or {}
        if deployment or deployment_status:
            environment = deployment_status.get("environment") or deployment.get(
                "environment"
            )
            if environment:
                filter_fields["environment"] = environment
            dep_state = deployment_status.get("state")
            if dep_state:
                filter_fields["state"] = dep_state

    elif tracker_type_lower == "jira":
        # Jira webhook structure
        issue = payload.get("issue", {})
        fields = issue.get("fields", {})
        user = payload.get("user", {})

        # Author/Creator
        creator = fields.get("creator", {})
        filter_fields["author"] = creator.get("displayName") or creator.get("accountId")

        # Reporter
        reporter = fields.get("reporter", {})
        filter_fields["reporter"] = reporter.get("displayName") or reporter.get(
            "accountId"
        )

        # Assignee
        assignee = fields.get("assignee")
        if assignee:
            filter_fields["assignee"] = assignee.get("displayName") or assignee.get(
                "accountId"
            )

        # Labels
        labels = fields.get("labels", [])
        if labels:
            filter_fields["labels"] = labels

        # Priority
        priority = fields.get("priority")
        if priority:
            filter_fields["priority"] = priority.get("name")

        # Status
        status = fields.get("status")
        if status:
            filter_fields["state"] = status.get("name")

        # Issue type
        issue_type = fields.get("issuetype")
        if issue_type:
            filter_fields["issue_type"] = issue_type.get("name")

        # A creation carries the initial labels in fields, without a changelog.
        if raw_event_type == "jira:issue_created":
            added_labels = (
                [label for label in labels if isinstance(label, str) and label]
                if isinstance(labels, list)
                else []
            )
            removed_labels = []
        else:
            added_labels, removed_labels = jira_label_delta(payload)
        if added_labels:
            filter_fields["added_labels"] = added_labels
        if removed_labels:
            filter_fields["removed_labels"] = removed_labels
        status_change = jira_status_change(payload)
        if status_change:
            filter_fields["status_from"], filter_fields["status_to"] = status_change

        # User who triggered the event
        filter_fields["event_user"] = user.get("displayName") or user.get("accountId")

    elif tracker_type_lower == "bitbucket":
        actor = payload.get("actor") or {}
        filter_fields["sender"] = _bitbucket_user(actor)
        filter_fields["action"] = raw_event_type.split(":", 1)[-1]
        pr = payload.get("pullrequest")
        if isinstance(pr, dict) and pr:
            filter_fields["author"] = _bitbucket_user(pr.get("author"))
            reviewers = [
                _bitbucket_user(reviewer) for reviewer in pr.get("reviewers") or []
            ]
            reviewers = [name for name in reviewers if name]
            if reviewers:
                filter_fields["reviewer"] = reviewers
            state = str(pr.get("state") or "").lower()
            filter_fields["state"] = state or None
            filter_fields["merged"] = state == "merged"
            filter_fields["draft"] = bool(pr.get("draft", False))
            source_branch = ((pr.get("source") or {}).get("branch") or {}).get("name")
            target_branch = ((pr.get("destination") or {}).get("branch") or {}).get(
                "name"
            )
            if source_branch:
                filter_fields["source_branch"] = source_branch
            if target_branch:
                filter_fields["target_branch"] = target_branch
        push = payload.get("push")
        if isinstance(push, dict):
            changes = push.get("changes") or []
            last = changes[-1] if isinstance(changes, list) and changes else {}
            new = (last or {}).get("new") or {}
            if isinstance(new, dict) and new.get("name"):
                filter_fields["ref"] = new["name"]

    elif tracker_type_lower == "bitbucket_dc":
        # The intake already normalized the payload (see
        # preloop.utils.bitbucket_dc_webhooks.normalize_delivery).
        dc = payload.get("bitbucket_dc") or {}
        filter_fields["sender"] = dc.get("actor")
        filter_fields["action"] = raw_event_type.split(":")[-1]
        pr = payload.get("pull_request")
        if isinstance(pr, dict) and pr:
            filter_fields["author"] = pr.get("author")
            if pr.get("reviewers"):
                filter_fields["reviewer"] = list(pr["reviewers"])
            filter_fields["state"] = pr.get("state")
            filter_fields["merged"] = pr.get("state") == "merged"
            filter_fields["draft"] = bool(pr.get("draft", False))
            head = pr.get("head") or {}
            base = pr.get("base") or {}
            if head.get("ref"):
                filter_fields["source_branch"] = head["ref"]
            if base.get("ref"):
                filter_fields["target_branch"] = base["ref"]
            filter_fields["head_changed"] = bool(dc.get("head_changed"))
        if dc.get("participant_status"):
            filter_fields["review_state"] = dc["participant_status"]
        push = payload.get("push")
        if isinstance(push, dict):
            changes = push.get("changes") or []
            last = changes[-1] if isinstance(changes, list) and changes else {}
            if isinstance(last, dict) and last.get("branch"):
                filter_fields["ref"] = last["branch"]

    elif tracker_type_lower == "azure_devops" and raw_event_type.startswith(
        "workitem."
    ):
        # Normalized by preloop.utils.azure_devops_work_items at intake.
        issue = payload.get("issue") or {}
        filter_fields["action"] = raw_event_type.rsplit(".", 1)[-1]
        filter_fields["author"] = (issue.get("author") or {}).get("name")
        assignee = issue.get("assignee") or {}
        if assignee.get("name"):
            filter_fields["assignee"] = assignee["name"]
        if issue.get("labels"):
            filter_fields["labels"] = list(issue["labels"])
        priority = issue.get("priority") or {}
        if priority.get("name"):
            filter_fields["priority"] = priority["name"]
        filter_fields["state"] = issue.get("state_name")
        filter_fields["issue_type"] = issue.get("work_item_type")
        changes = payload.get("changes") or {}
        added_tags, removed_tags = azure_tag_delta(changes)
        if added_tags:
            filter_fields["added_labels"] = added_tags
        if removed_tags:
            filter_fields["removed_labels"] = removed_tags
        moved = azure_state_change(changes)
        if moved:
            filter_fields["status_from"], filter_fields["status_to"] = moved
        filter_fields["event_user"] = (payload.get("sender") or {}).get("login")
        filter_fields["sender"] = filter_fields["event_user"]

    elif tracker_type_lower == "azure_devops":
        # The intake already normalized the payload (see
        # preloop.utils.azure_devops.normalize_delivery).
        pr = payload.get("pull_request")
        filter_fields["action"] = raw_event_type.rsplit(".", 1)[-1]
        if isinstance(pr, dict) and pr:
            filter_fields["author"] = (pr.get("user") or {}).get("login")
            filter_fields["state"] = pr.get("state")
            filter_fields["merged"] = pr.get("state") == "merged"
            filter_fields["draft"] = bool(pr.get("draft", False))
            head = pr.get("head") or {}
            base = pr.get("base") or {}
            if head.get("ref"):
                filter_fields["source_branch"] = head["ref"]
            if base.get("ref"):
                filter_fields["target_branch"] = base["ref"]

    return filter_fields


def _bitbucket_user(user: Any) -> Optional[str]:
    """Return the nickname (or display name) of a Bitbucket user object."""
    if not isinstance(user, dict):
        return None
    return user.get("nickname") or user.get("display_name")
