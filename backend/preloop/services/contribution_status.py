"""Authenticated, cumulative delivery evidence. Merge is never availability."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException
from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop import config
from preloop.models import models
from preloop.models.crud import access_request, contribution, governance_review
from preloop.services import (
    contribution_app,
    contribution_github as github,
    contribution_publisher as public,
    contribution_run as runs,
)
from preloop.services.contribution_adapters import (
    MISMATCH,
    NOT_FOUND,
    VERSION,
    Access,
    Adapters,
    Inclusion,
    Running,
    Upstream,
    configured,
)

if TYPE_CHECKING:
    from preloop.models.crud.console_inbox import InboxAccess, InboxCoverage, InboxEntry


class Delivery(BaseModel):
    """Legacy signed signal. Payload claims never establish delivery facts."""

    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: UUID = Field(strict=False)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    sequence: int = Field(gt=0)
    number: int = Field(gt=0)
    change: int | None = Field(default=None, gt=0)
    state: Literal["opened", "closed", "declined", "merged"]
    release: str | None = Field(default=None, pattern=VERSION, max_length=64)
    included_change: int | None = Field(default=None, gt=0)
    rollout_account: UUID | None = Field(default=None, strict=False)
    deployed: bool = False
    enabled: bool = False
    installed: str | None = Field(default=None, pattern=VERSION, max_length=64)
    rolled_back: bool = False


# The existing signed envelope is a wake-up signal. The forge, release and
# runtime each have their own clock. A callback sequence cannot advance them.
FRESHNESS = timedelta(minutes=5)
# With nothing to look at, the background pass waits this long before it
# looks again.
IDLE = 300


def github_forge(
    request: public.PublicRequest, facts: Mapping[str, Any]
) -> Upstream | Literal["mismatch", "not_found"] | None:
    """Read one publication's state from GitHub's public data.

    No person's token is used. How often one publication is read depends on
    its age, and one listing answers for all that are open.

    Args:
        request: The approved request.
        facts: What was recorded when it was published and read since.

    Returns:
        The current state, ``mismatch`` when what is public is not what was
        approved, ``not_found`` when nothing of the kind is public, or None
        when nothing new can be said.
    """
    known = contribution_app.reader()
    if not known or known.repository != request.repository:
        return None
    if not github.due(known.repository, facts, datetime.now(UTC)):
        return None
    with contribution_app.client() as http:
        seen = github.observe(known, request, facts, http)
    if seen is None:
        return None
    if seen.get("mismatch"):
        return MISMATCH
    if seen.get("missing"):
        return NOT_FOUND
    same = all(
        facts.get(key) == value
        for key, value in (
            ("forge_state", seen["state"]),
            ("change", seen["change"]),
            ("merge_sha", seen["merge_sha"]),
        )
    )
    sequence = int(facts.get("forge_sequence") or 0)
    return Upstream(**seen, sequence=sequence if same and sequence else sequence + 1)


# What an older record may carry into its first independent read.
LEGACY = ("dispatched", "started", "files_digest", "number", "fork", "branch")


def _upstream(
    row: models.Contribution, source: Upstream, now: datetime
) -> dict[str, Any]:
    """Validate the operation, immutable public head and change chronology."""
    old = row.result
    if "forge_sequence" not in old:
        # Legacy signed snapshots lack independent merge and release proof.
        # Retain the publication checkpoint and the original number to match.
        if "published_at" not in old:
            old = {key: old[key] for key in LEGACY if key in old}
    request = runs.public_request(row)
    opened = source.opened
    pull = request.kind == "pull"
    change = source.change
    merged = source.state == "merged"
    if (
        not public.verified(
            request, opened, old.get("files_digest"), old.get("fork") or opened.fork
        )
        or old.get("number", opened.number) != opened.number
        or old.get("head", opened.head) != opened.head
        or (pull and (change != opened.number or source.linked_issue is not None))
        or (not pull and change == opened.number)
        or (not pull and source.linked_issue != (opened.number if change else None))
        or (old.get("change") and old["change"] != change)
        or (old.get("merged") and not merged)
        or (merged and not change)
        or merged != bool(source.merge_sha)
        or merged != bool(source.merged_at)
        or (
            source.merged_at
            and not (row.confirmed_at and row.confirmed_at <= source.merged_at <= now)
        )
    ):
        raise ValueError("Unmatched upstream request")
    snapshot = dict(
        number=opened.number,
        fork=opened.fork,
        branch=opened.branch,
        head=opened.head,
        change=change,
        forge_state=source.state,
        forge_sequence=source.sequence,
        merged=merged,
        merge_sha=source.merge_sha,
        merged_at=source.merged_at.astimezone(UTC).isoformat()
        if source.merged_at
        else None,
    )
    if (
        source.sequence < old.get("forge_sequence", 0)
        or (
            old.get("forge_sequence") == source.sequence
            and any(old.get(k) != v for k, v in snapshot.items())
        )
        or (
            old.get("merge_sha")
            and any(old[k] != snapshot[k] for k in ("merge_sha", "merged_at"))
        )
    ):
        raise ValueError("Stale or conflicting forge evidence")
    return {**old, **snapshot}


def _inclusion(
    facts: dict[str, Any], release: Inclusion, now: datetime, repository: str
) -> None:
    """Bind the release to the exact merged commit and immutable build."""
    at = release.released_at.astimezone(UTC)
    version = Version(release.version)
    if (
        release.repository != repository
        or release.change != facts["change"]
        or release.merge_sha != facts["merge_sha"]
        or not datetime.fromisoformat(facts["merged_at"]) <= at <= now
    ):
        raise ValueError("Unmatched release")
    if facts.get("artifact"):
        same = facts["release"] == release.version
        if (
            release.capability != facts["capability"]
            or (
                same
                and (
                    release.artifact != facts["artifact"]
                    or at.isoformat() != facts["released_at"]
                )
            )
            or (
                not same
                and (
                    version <= Version(facts["release"])
                    or at <= datetime.fromisoformat(facts["released_at"])
                )
            )
        ):
            raise ValueError("Conflicting release")
    if facts.get("release") != release.version:
        facts.update(
            available=False,
            installed=None,
            disabled=False,
            rolled_back=False,
            valid_until=None,
        )
    facts.update(
        release=release.version,
        released_at=at.isoformat(),
        artifact=release.artifact,
        capability=release.capability,
    )


def _current(
    facts: dict[str, Any], kind: str, record: Running | Access, now: datetime
) -> bool:
    """Reject expired evidence, time travel and changes at the same instant."""
    at = record.observed_at.astimezone(UTC)
    if at > now or at < datetime.fromisoformat(facts["released_at"]):
        raise ValueError("Invalid observation time")
    observed = record.model_dump(mode="json", exclude={"account_id", "user_id"})
    previous = facts.get(kind)
    if previous:
        prior = datetime.fromisoformat(previous["observed_at"])
        if (
            at < prior
            or record.generation < previous["generation"]
            or (
                record.generation == previous["generation"]
                and any(
                    observed.get(field) != previous.get(field)
                    for field in ("version", "artifact", "rolled_back")
                )
            )
            or (at == prior and previous != observed)
        ):
            raise ValueError("Stale or conflicting observation")
    facts[kind] = observed
    return at + FRESHNESS > now


def _effective(row: models.Contribution, facts: dict[str, Any], host: Adapters) -> None:
    """Require independent evidence of both a running build and effective access."""
    mode = row.review["funding"]["mode"]
    facts.update(
        installed=None,
        available=False,
        disabled=False,
        rolled_back=False,
        valid_until=None,
    )
    current = host.running(row.account_id) if host.running else None
    if current is None:
        return
    if (
        not isinstance(current, Running)
        or current.mode != mode
        or current.account_id != row.account_id
    ):
        raise ValueError("Unmatched deployment")
    if not _current(facts, "deployment", current, datetime.now(UTC)):
        return
    if mode == "self-hosted":
        if current.version.removeprefix("v") != config.SERVER_VERSION:
            return
        facts["installed"] = current.version
    facts["valid_until"] = (current.observed_at + FRESHNESS).isoformat()
    facts["rolled_back"] = current.rolled_back
    if (
        current.rolled_back
        or current.artifact != facts["artifact"]
        or current.version != facts["release"]
    ):
        return
    # Without an access observation neither a positive nor a negative
    # Cloud availability notice is warranted.
    if mode == "cloud":
        facts["valid_until"] = None
    if not host.access:
        return
    flag = host.access(row.account_id, row.user_id, facts["capability"])
    if flag is None:
        return
    if (
        not isinstance(flag, Access)
        or flag.account_id != row.account_id
        or flag.user_id != row.user_id
        or flag.capability != facts["capability"]
        or flag.artifact != current.artifact
        or flag.generation != current.generation
    ):
        raise ValueError("Unmatched effective access")
    if not _current(facts, "feature", flag, datetime.now(UTC)):
        return
    facts.update(
        available=flag.enabled,
        disabled=not flag.enabled,
        valid_until=(
            min(current.observed_at, flag.observed_at) + FRESHNESS
        ).isoformat(),
    )


def _milestones(row: models.Contribution, facts: dict[str, Any], now: datetime) -> None:
    """Keep one merge and one current delivery notice, stable across retries."""
    notices = dict(facts.get("notices", {}))
    notices.setdefault("merged", now.isoformat())
    if facts.get("artifact"):
        cloud = row.review["funding"]["mode"] == "cloud"
        available = facts["available"]
        marker = [facts["release"], available]
        if (
            not cloud
            or available
            or ("delivery" in notices and facts.get("valid_until"))
        ):
            if marker != facts.get("delivery_marker"):
                notices["delivery"] = now.isoformat()
                facts["delivery_marker"] = marker
    facts["notices"] = notices


def reconcile(
    db: Session, request_id: UUID, host: Adapters, event: Delivery | None = None
) -> None:
    """Refresh one confirmed operation from an independent read only."""
    row = contribution.by_operation(db, request_id)
    if row and (
        runs.expire(db, row)
        or runs.lapse(db, row)
        or runs.stalled(db, row, host.resources)
    ):
        return
    if (
        not row
        or row.status not in contribution.OBSERVABLE
        or not (row.result.get("dispatched") or row.result.get("published_at"))
        or row.revision != runs.signature(row)
        or row.review["funding"]["mode"] != governance_review.deployment_mode()
        or (
            event
            and (
                event.request_id != row.id
                or event.revision != row.revision
                or (event.rollout_account and event.rollout_account != row.account_id)
                or (event.release and event.included_change != event.change)
            )
        )
    ):
        raise HTTPException(409, "Unmatched request.")
    try:
        user = access_request.member(db, row.account_id, row.user_id, lock=True)
    except LookupError as exc:
        raise HTTPException(404, runs.MISSING) from exc
    runs.access(db, user, row.conversation_id, lock=True)
    if event and event.sequence <= row.result.get("signal_sequence", 0):
        return
    forge = host.forge or github_forge
    try:
        source = forge(runs.public_request(row), dict(row.result))
        if source in (MISMATCH, NOT_FOUND):
            if event:
                raise HTTPException(409, "Unverified observation.")
            if row.status == runs.PENDING and "forge_sequence" not in row.result:
                # Either what is public is not what was approved, or nothing
                # was found. Each has its own words, and nothing is sent again.
                row.status = "failed"
                result = {**row.result, "refusal": {"reason": source}}
                if source == NOT_FOUND and "created" not in result:
                    # GitHub never named anything it opened, so nothing was
                    # published: it takes no place in the week and is not
                    # the account of the person's last publication.
                    result.pop("published_at", None)
                row.result = result
                contribution.save(db, row)
                runs.audit(db, row, "failed", reason=source)
                db.commit()
            return
        if source is None:
            if event:
                raise HTTPException(503, "Observation unavailable.")
            return
        if not isinstance(source, Upstream):
            raise ValueError("Invalid upstream evidence")
        if event and (
            event.number != source.opened.number or event.change != source.change
        ):
            raise HTTPException(409, "Unmatched request.")
    except (OSError, LookupError, ValueError) as exc:
        if event:
            raise HTTPException(409, "Unverified observation.") from exc
        return
    try:
        record(db, row, source, host, event)
    except ValueError as exc:
        if event:
            raise HTTPException(409, "Unverified observation.") from exc


def record(
    db: Session,
    row: models.Contribution,
    source: Upstream,
    host: Adapters | None = None,
    event: Delivery | None = None,
) -> None:
    """Store one independent read of what is public, and what follows from it.

    Args:
        db: A session that holds the row's lock. This call commits.
        row: The confirmed operation.
        source: What was read back from the public repository.
        host: The installation's release and deployment readers.
        event: The signal that asked for this read, if any.

    Raises:
        ValueError: The read does not match the approved operation.
    """
    host = host or Adapters()
    now = datetime.now(UTC)
    facts = _upstream(row, source, now)
    facts["observed_at"] = now.isoformat()
    status: str = source.state
    if source.merge_sha and source.change:
        # A missing downstream observation must not suppress a verified merge
        # or release. Never renew a lease using a partial or stale snapshot.
        try:
            release = (
                host.release(source.change, source.merge_sha) if host.release else None
            )
            if release is not None:
                if not isinstance(release, Inclusion):
                    raise ValueError("Invalid inclusion")
                _inclusion(facts, release, datetime.now(UTC), row.review["repository"])
            if facts.get("artifact"):
                runtime = dict(facts)
                _effective(row, runtime, host)
                facts = runtime
        except (OSError, LookupError, ValueError):
            # Leave the signal retryable. The monitor can also complete it.
            event = None
        if facts.get("artifact"):
            status = "available" if facts["available"] else "released"
        _milestones(row, facts, now)
    if event:
        facts["signal_sequence"] = event.sequence
    if "forge_sequence" not in row.result and row.result.get("published_at"):
        # The first independent read of what this server published.
        runs.audit(db, row, "success", number=source.opened.number)
    if row.result != facts or row.status != status:
        row.result = facts
        row.status = status
        contribution.save(db, row)
    db.commit()


def _fresh(row: models.Contribution) -> bool:
    """Avoid stale availability after missed checks, upgrades or a hosting change."""
    until = row.result.get("valid_until")
    return bool(
        until
        and datetime.fromisoformat(until) > datetime.now(UTC)
        and governance_review.deployment_mode() == row.review["funding"]["mode"]
        and (
            not row.result.get("installed")
            or row.result["installed"].removeprefix("v") == config.SERVER_VERSION
        )
    )


def current_status(row: models.Contribution) -> str:
    """Expired proof leaves the verified release visible."""
    if row.status in contribution.OBSERVABLE and "forge_sequence" not in row.result:
        return "publication_pending"
    if row.status == "available" and not _fresh(row):
        return "released"
    return row.status


def link(repository: str, number: int, kind: str) -> str:
    """Construct only canonical public links from verified numbers."""
    return (
        f"https://github.com/{repository}/"
        f"{'pull' if kind == 'pull' else 'issues'}/{number}"
    )


def _handover(row: models.Contribution) -> dict[str, Any]:
    """Describe an issue the person submits on GitHub themselves."""
    review = row.review
    if review["funding"].get("path") != runs.BROWSER:
        return {}
    reported = row.result.get("reported")
    return dict(
        handover=runs.handover(row) if row.status == runs.HANDED_OVER else None,
        # Pasted by the person. This server has not read it from GitHub.
        reported_url=link(review["repository"], reported, "issue")
        if reported
        else None,
    )


def _change(row: models.Contribution) -> dict[str, Any] | None:
    """Show the prepared change, file by file, while it waits for approval."""
    change = row.result.get("prepared")
    if not change or "diff" not in change:
        return None
    return dict(
        files=[
            {
                **{key: item[key] for key in ("path", "new", "diff")},
                # What changes in a file without any line's text changing.
                "notes": item.get("notes", []),
            }
            for item in change["diff"]
        ],
        flagged=change["flagged"],
        keep=change["keep"],
    )


def project(
    row: models.Contribution, user: models.User, secret: str | None = None
) -> dict[str, Any]:
    """Expose the exact approved words and verified facts, never a credential.

    The code a person enters on GitHub is shown while it can be entered. The
    device code behind it, and any token, never leave the server.

    Args:
        row: The contribution.
        user: The person who reads it.
        secret: The key of the tab that asks, when it sent one. The answer
            then says whether that tab is the one the authorisation waits for.
    """
    review = row.review
    result = row.result if "forge_sequence" in row.result else {}
    fresh = _fresh(row)
    number = result.get("number")
    change = result.get("change")
    repository = review["repository"]
    known = contribution_app.app()
    waiting = row.status == runs.AUTHORIZING
    # GitHub named what it opened, and it was not read back as approved (yet).
    posted = row.result.get("created") if not number else None
    return dict(
        id=row.id,
        conversation_id=row.conversation_id,
        status=current_status(row),
        revision=row.revision,
        expires_at=row.expires_at,
        title=review["title"],
        description=review["description"],
        body=review["body"],
        kind=review["kind"],
        private_run=review.get("private_run"),
        repository=repository,
        funding=review["funding"],
        path=review["funding"].get("path"),
        prepared_by=review.get("prepared_by", "person"),
        suggested=review.get("suggested"),
        blocked=review.get("blocked", []),
        flagged=review.get("flagged", []),
        keep=review.get("keep", []),
        app=known.slug if known else None,
        change=_change(row),
        authorization=contribution_app.shown(row.result.get("grant"))
        if waiting
        else None,
        # Whether the tab that asks started this authorisation. Another tab
        # cannot go on with it, so it does not show the code either.
        held=contribution_app.opens(row.result.get("grant"), secret)
        if waiting and secret and row.result.get("grant")
        else None,
        refusal=row.result.get("refusal"),
        login=row.result.get("login"),
        # The GitHub account the person said they publish under, and whether
        # it is another one than last time.
        publish_as=review.get("login"),
        account=review.get("account"),
        posted_url=link(repository, posted, review["kind"])
        if type(posted) is int and row.status in (runs.PENDING, "failed")
        else None,
        started=row.result.get("started"),
        number=number,
        url=link(repository, number, review["kind"]) if number else None,
        change_url=link(repository, change, "pull")
        if change and review["kind"] == "issue"
        else None,
        fork=result.get("fork"),
        branch=result.get("branch"),
        release=result.get("release"),
        installed=result.get("installed") if fresh else None,
        rolled_back=fresh and result.get("rolled_back", False),
        disabled=fresh and result.get("disabled", False),
        **_handover(row),
    )


def inbox_entries(
    db: Session, user: models.User, access: InboxAccess, coverage: InboxCoverage | None
) -> list[InboxEntry]:
    """Route milestones through the existing Inbox, only to the current owner."""
    from preloop.models.crud.console_inbox import GROUP_LIMIT, PRIORITY, InboxEntry
    from preloop.models.crud.console_inbox_notices import bounded
    from preloop.services import builtin_conversation as agent

    if (
        not access.view_sessions
        or not agent.instance_enabled()
        or not agent.personal(user)
    ):
        return []
    state = agent.eligibility(db, user)
    if not state["available"]:
        return []
    rows = contribution.notices(db, user, state["flow_id"], GROUP_LIMIT + 1)
    entries = []
    for row in bounded(rows, GROUP_LIMIT, coverage):
        if "forge_sequence" not in row.result:
            continue
        for kind, at in row.result["notices"].items():
            cloud = row.review["funding"]["mode"] == "cloud"
            release = row.result.get("release") if kind == "delivery" else None
            if kind == "merged":
                detail = (
                    "Merged."
                    if row.result.get("release")
                    else "Merged. Waiting for release."
                )
            elif cloud:
                if not _fresh(row):
                    continue
                detail = (
                    "Live for your account."
                    if current_status(row) == "available"
                    else "No longer live for your account."
                )
            else:
                detail = f"Released in {release}. " + (
                    "Installed and enabled."
                    if current_status(row) == "available"
                    else "Check your installation."
                )
            key = f"contribution:{row.id}:{kind}"
            entries.append(
                InboxEntry(
                    id=key,
                    kind="assignments",
                    priority=PRIORITY["assignments"],
                    deadline=None,
                    requested=datetime.fromisoformat(at),
                    revision=at,
                    fingerprint=at,
                    eligible=True,
                    title=row.review["title"],
                    detail=detail,
                    evidence=dict(
                        source="contribution",
                        contribution_id=str(row.id),
                        conversation_id=str(row.conversation_id),
                        release=release,
                    ),
                )
            )
    return entries


def monitor_check(app: FastAPI) -> Callable[[], Awaitable[None]] | None:
    """Attach a bounded read pass to the existing API execution monitor.

    It never starts a run and never publishes. It reads the state of what is
    public and discards prepared changes nobody approved in time.
    """
    from preloop.services.db_executor import run_db_async

    cursor: UUID | None = None
    idle_until = 0.0

    async def check() -> None:
        """Walk all requests, including closed issues and previously live builds."""
        nonlocal cursor, idle_until
        host = configured(app)
        # Reading what is public and discarding what nobody approved go on
        # after publishing is turned off. Only new publications stop.
        if not (host.forge or contribution_app.reader()):
            return
        if time.monotonic() < idle_until:
            # Nothing was there to look at a moment ago.
            return
        first = cursor is None
        batch = await run_db_async(lambda db: contribution.observations(db, cursor, 32))
        if first and not batch:
            idle_until = time.monotonic() + IDLE
            return
        for request_id in batch:
            cursor = request_id
            try:
                await run_db_async(partial(reconcile, request_id=request_id, host=host))
            except HTTPException:
                # A departed owner or a disabled frame must not block other rows.
                continue
        if len(batch) < 32:
            cursor = None

    return check
