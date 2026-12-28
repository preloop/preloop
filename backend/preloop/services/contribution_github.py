"""Publish one approved issue or pull request as the person, then read it back.

Everything here runs inside one request, with a grant that exists only in
memory. Nothing is written before the person's identity, the app the grant
belongs to and, for a pull request, the fork were checked. What was written
is read back and compared with the approved bytes before a link is shown.

Later states are read from GitHub's public data, with no person's token.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from preloop.services import contribution_publisher as public
from preloop.services.contribution_app import App, Grant, reading

logger = logging.getLogger(__name__)

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
PUBLIC_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "preloop-contributions",
}
# Commit messages and branch names are generic and carry no account data.
COMMIT_MESSAGE = "Apply the approved change"
MAX_PAGES = 3

FORK = "fork"
INSTALL = "install"
SYNC = "sync"


class RefusedError(PermissionError):
    """GitHub or a check said no before anything public was written.

    Attributes:
        reason: A fixed word the console turns into a sentence.
        steps: What the person still has to do on GitHub, in order.
    """

    def __init__(self, reason: str, steps: tuple[str, ...] = ()) -> None:
        """Keep only fixed words. No response text is carried along."""
        super().__init__(reason)
        self.reason = reason
        self.steps = steps


class UncertainError(TimeoutError):
    """A write may or may not have happened. It is never sent again."""


class MismatchError(ValueError):
    """Something is public, and it is not exactly what was approved."""


# Called with the number GitHub gave a new issue or pull request, before it
# is read back, so that the place of the post is kept whatever happens next.
Noted = Callable[[int], None]


@dataclass(frozen=True)
class Identity:
    """Who GitHub says the grant belongs to."""

    github_id: int
    login: str


def _call(
    http: httpx.Client,
    method: str,
    path: str,
    grant: Grant | None,
    *,
    write: bool = False,
    **kwargs: Any,
) -> httpx.Response:
    """Send one request. A lost write is uncertain, a lost read is refused.

    The token is put on the request inside the connection. Whatever goes
    wrong while sending is replaced, in this frame, by an error that carries
    no part of the request.
    """
    auth = grant.auth() if grant else None
    response = _send(http, method, API + path, auth, kwargs)
    if response is None or response.status_code >= 500:
        if write:
            raise UncertainError("GitHub did not answer a write.")
        raise RefusedError("github")
    return response


def _send(
    http: httpx.Client,
    method: str,
    url: str,
    auth: httpx.Auth | None,
    kwargs: dict[str, Any],
) -> httpx.Response | None:
    """Send, and let nothing but the answer leave this frame.

    Returns:
        The answer, or None for any failure. The kind of failure is logged
        by its name only.
    """
    try:
        return http.request(method, url, headers=PUBLIC_HEADERS, auth=auth, **kwargs)
    except Exception as exc:  # noqa: BLE001 - an error would carry the request
        logger.warning("A request to GitHub failed: %s", type(exc).__name__)
        return None


def _json(response: httpx.Response) -> Any:
    """Read a body, or nothing when it is not what GitHub documents."""
    try:
        return response.json()
    except ValueError:
        return None


def identify(known: App, grant: Grant, http: httpx.Client) -> Identity:
    """Ask GitHub who the grant belongs to, and refuse another app's grant.

    Raises:
        RefusedError: GitHub does not accept the grant, or it was not issued by
            the contributions app.
    """
    if grant.client_id != known.client_id:
        raise RefusedError("wrong_app")
    response = _call(http, "GET", "/user", grant)
    data = _json(response)
    issued = response.headers.get("x-oauth-client-id")
    if issued and issued != known.client_id:
        raise RefusedError("wrong_app")
    if (
        response.status_code != 200
        or not isinstance(data, dict)
        or type(data.get("id")) is not int
        or not isinstance(data.get("login"), str)
    ):
        raise RefusedError("authorization")
    return Identity(data["id"], data["login"])


def _installations(known: App, grant: Grant, http: httpx.Client) -> list[int]:
    """List where the grant can act, and refuse a grant of any other app.

    Raises:
        RefusedError: An installation of another app is listed, which means the
            grant does not belong to the contributions app.
    """
    response = _call(http, "GET", "/user/installations?per_page=100", grant)
    data = _json(response)
    if response.status_code != 200 or not isinstance(data, dict):
        raise RefusedError("authorization")
    found = []
    for installation in data.get("installations") or []:
        if (
            not isinstance(installation, dict)
            or installation.get("app_id") != known.app_id
            or type(installation.get("id")) is not int
        ):
            raise RefusedError("wrong_app")
        found.append(installation["id"])
    return found


def _installed(known: App, grant: Grant, http: httpx.Client) -> list[dict[str, Any]]:
    """List the repositories the grant can act on, through this app only."""
    repositories: list[dict[str, Any]] = []
    for installation in _installations(known, grant, http):
        for page in range(1, MAX_PAGES + 1):
            listed = _json(
                _call(
                    http,
                    "GET",
                    f"/user/installations/{installation}/repositories"
                    f"?per_page=100&page={page}",
                    grant,
                )
            )
            rows = (listed or {}).get("repositories") or []
            repositories.extend(row for row in rows if isinstance(row, dict))
            if len(rows) < 100:
                break
    return repositories


def _fork(known: App, who: Identity, grant: Grant, http: httpx.Client) -> str:
    """Find the person's fork with the app installed on it.

    Raises:
        RefusedError: The fork or the installation is missing. ``steps`` names
            exactly what is, so the person is asked for nothing twice.
    """
    owned = [
        str(row.get("full_name"))
        for row in _installed(known, grant, http)
        if row.get("fork") is True
        and (row.get("owner") or {}).get("id") == who.github_id
    ]
    name = known.repository.split("/")[1]
    expected = f"{who.login}/{name}"
    # The usual name first. A renamed fork is found among the others.
    for candidate in sorted(owned, key=lambda item: item != expected)[:10]:
        if _parent(candidate, grant, http) == known.repository:
            return candidate
    if _parent(expected, grant, http) == known.repository:
        raise RefusedError("steps", (INSTALL,))
    raise RefusedError("steps", (FORK, INSTALL))


def _parent(repository: str, grant: Grant | None, http: httpx.Client) -> str | None:
    """Return the repository a fork was made from, if it is one."""
    data = _json(_call(http, "GET", f"/repos/{repository}", grant))
    if not isinstance(data, dict) or data.get("fork") is not True:
        return None
    return str((data.get("parent") or {}).get("full_name") or "") or None


def publish(
    known: App,
    grant: Grant,
    who: Identity,
    request: public.PublicRequest,
    files: tuple[tuple[str, str], ...],
    http: httpx.Client,
    noted: Noted | None = None,
) -> public.Opened:
    """Publish once and read back what is now public.

    Args:
        known: The contributions app and the destination.
        grant: The person's authorisation, in memory.
        who: The identity already read with this grant.
        request: The approved title and text.
        files: The approved whole files, empty for an issue.
        http: The connection to GitHub.
        noted: Told the number of what was opened, before it is read back.

    Returns:
        What GitHub shows, checked against the approved bytes.

    Raises:
        RefusedError: Nothing public was written. The reason says why.
        UncertainError: A write may have happened. Read the public state later.
        MismatchError: Something was published that is not the approved bytes.
    """
    if request.repository != known.repository:
        raise RefusedError("destination")
    if request.kind == "issue":
        return _issue(known, grant, who, request, http, noted)
    return _pull(known, grant, who, request, files, http, noted)


def _number(created: Any, noted: Noted | None) -> int:
    """Take the number of what GitHub just opened and have it kept.

    Raises:
        UncertainError: GitHub's answer names no number. Something may be
            public. It is looked for in public data and never sent again.
    """
    number = created.get("number") if isinstance(created, dict) else None
    if type(number) is not int or number <= 0:
        raise UncertainError("GitHub did not name what it opened.")
    if noted:
        noted(number)
    return int(number)


def _issue(
    known: App,
    grant: Grant,
    who: Identity,
    request: public.PublicRequest,
    http: httpx.Client,
    noted: Noted | None = None,
) -> public.Opened:
    """Open the issue and compare what GitHub stored with what was approved."""
    # A grant of another app is refused before anything is written.
    _installations(known, grant, http)
    response = _call(
        http,
        "POST",
        f"/repos/{known.repository}/issues",
        grant,
        write=True,
        json={"title": request.title, "body": request.body},
    )
    created = _json(response)
    if response.status_code != 201:
        raise RefusedError(
            "not_allowed" if response.status_code in {403, 404} else "github"
        )
    number = _number(created, noted)
    try:
        read = _json(
            _call(http, "GET", f"/repos/{known.repository}/issues/{number}", grant)
        )
    except RefusedError:
        # It is public already. It is read back later and never sent again.
        raise UncertainError("The published issue could not be read.") from None
    if not _same_issue(known, who, request, read) or read.get("number") != number:
        raise MismatchError("The published issue is not the approved text.")
    return public.Opened(request, number)


def _same_issue(
    known: App, who: Identity, request: public.PublicRequest, read: Any
) -> bool:
    """Whether a public issue is this person's approved text, through the app."""
    return (
        isinstance(read, dict)
        and type(read.get("number")) is int
        and "pull_request" not in read
        and read.get("title") == request.title
        and (read.get("body") or "") == request.body
        and (read.get("user") or {}).get("id") == who.github_id
        and (read.get("performed_via_github_app") or {}).get("id") == known.app_id
    )


def _pull(
    known: App,
    grant: Grant,
    who: Identity,
    request: public.PublicRequest,
    files: tuple[tuple[str, str], ...],
    http: httpx.Client,
    noted: Noted | None = None,
) -> public.Opened:
    """Write the approved files to the person's fork and open the request."""
    branch, commit = request.branch, request.commit
    if not files or not branch or not commit:
        raise RefusedError("change")
    fork = _fork(known, who, grant, http)
    target = _json(_call(http, "GET", f"/repos/{known.repository}", grant))
    base = (target or {}).get("default_branch")
    if not isinstance(base, str) or not base:
        raise RefusedError("github")
    start = _json(_call(http, "GET", f"/repos/{fork}/git/commits/{commit}", grant))
    tree = ((start or {}).get("tree") or {}).get("sha")
    if not tree:
        # The fork does not have the commit the change starts from yet.
        raise RefusedError("steps", (SYNC,))
    head = _commit(fork, branch, commit, tree, files, grant, http)
    head_name = f"{who.login}:{branch}"
    opened = _call(
        http,
        "POST",
        f"/repos/{known.repository}/pulls",
        grant,
        write=True,
        json={
            "title": request.title,
            "body": request.body,
            "head": head_name,
            "base": base,
            "maintainer_can_modify": True,
        },
    )
    if opened.status_code == 201:
        number = _number(_json(opened), noted)
    elif opened.status_code == 422:
        # An earlier attempt of this same operation may have opened it.
        found = _find_pull(known.repository, head_name, grant, http)
        if not found:
            raise RefusedError("not_allowed")
        number = _number({"number": found}, noted)
    else:
        raise RefusedError(
            "not_allowed" if opened.status_code in {403, 404} else "github"
        )
    try:
        receipt = read_pull(known, who, request, files, fork, number, grant, http)
    except RefusedError:
        # It is public already. It is read back later and never sent again.
        raise UncertainError("The published change could not be read.") from None
    if not receipt or receipt.head != head:
        raise MismatchError("The published change is not the approved one.")
    return receipt


def _commit(
    fork: str,
    branch: str,
    commit: str,
    tree: str,
    files: tuple[tuple[str, str], ...],
    grant: Grant,
    http: httpx.Client,
) -> str:
    """Create one commit with the approved files on a new branch of the fork.

    The author is left to GitHub, which sets the person's own identity with
    their email privacy setting.

    Returns:
        The id of the commit the branch points to.
    """
    made = _json(
        _call(
            http,
            "POST",
            f"/repos/{fork}/git/trees",
            grant,
            json={
                "base_tree": tree,
                "tree": [
                    {"path": path, "mode": "100644", "type": "blob", "content": text}
                    for path, text in files
                ],
            },
        )
    )
    new_tree = (made or {}).get("sha")
    if not new_tree or new_tree == tree:
        raise RefusedError("change")
    existing = _json(_call(http, "GET", f"/repos/{fork}/git/ref/heads/{branch}", grant))
    earlier = ((existing or {}).get("object") or {}).get("sha")
    if earlier:
        # Only this operation writes this branch. Reuse it when it holds
        # exactly the approved files on the same starting commit.
        seen = _json(_call(http, "GET", f"/repos/{fork}/git/commits/{earlier}", grant))
        parents = [item.get("sha") for item in (seen or {}).get("parents") or []]
        if ((seen or {}).get("tree") or {}).get("sha") == new_tree and parents == [
            commit
        ]:
            return str(earlier)
        raise RefusedError("branch")
    written = _json(
        _call(
            http,
            "POST",
            f"/repos/{fork}/git/commits",
            grant,
            json={"message": COMMIT_MESSAGE, "tree": new_tree, "parents": [commit]},
        )
    )
    head = (written or {}).get("sha")
    if not head:
        raise RefusedError("github")
    ref = _call(
        http,
        "POST",
        f"/repos/{fork}/git/refs",
        grant,
        write=True,
        json={"ref": f"refs/heads/{branch}", "sha": head},
    )
    if ref.status_code != 201:
        raise RefusedError("not_allowed" if ref.status_code in {403, 404} else "github")
    return str(head)


def _find_pull(
    repository: str, head: str, grant: Grant | None, http: httpx.Client
) -> int | None:
    """Find the request opened from one branch, by its exact head name."""
    listed = _json(
        _call(
            http,
            "GET",
            f"/repos/{repository}/pulls",
            grant,
            params={"head": head, "state": "all", "per_page": 5},
        )
    )
    for row in listed if isinstance(listed, list) else []:
        if isinstance(row, dict) and type(row.get("number")) is int:
            return int(row["number"])
    return None


def read_pull(
    known: App,
    who: Identity,
    request: public.PublicRequest,
    files: tuple[tuple[str, str], ...],
    fork: str,
    number: int,
    grant: Grant,
    http: httpx.Client,
) -> public.Opened | None:
    """Read a pull request and compare every changed file with the approval.

    Args:
        known: The contributions app and the destination.
        who: The person who must be its author.
        request: The approved title and text.
        files: The approved files.
        fork: The fork the branch must be on.
        number: The pull request.
        grant: The person's authorisation.
        http: The connection to GitHub.

    Returns:
        The read-back, or None when anything differs from the approval.
    """
    read = _json(_call(http, "GET", f"/repos/{known.repository}/pulls/{number}", grant))
    sha = _same_pull(known, who, request, fork, number, read)
    if not sha:
        return None
    tip = _json(_call(http, "GET", f"/repos/{fork}/git/commits/{sha}", grant))
    listed = _json(
        _call(
            http,
            "GET",
            f"/repos/{known.repository}/pulls/{number}/files?per_page=100",
            grant,
        )
    )
    if not _same_change(request, tip, listed, blobs(files)):
        return None
    return public.Opened(
        request, number, fork, request.branch, sha, sha, public.files_digest(files)
    )


def blobs(files: tuple[tuple[str, str], ...]) -> dict[str, str]:
    """Name each approved file by its Git blob id, to compare without it."""
    return {path: public.blob_id(text) for path, text in files}


def _same_pull(
    known: App,
    who: Identity,
    request: public.PublicRequest,
    fork: str,
    number: int,
    read: Any,
) -> str | None:
    """Return the head of a pull request that is the approved one, else None."""
    if not isinstance(read, dict) or read.get("number") != number:
        return None
    head = read.get("head") or {}
    if (
        read.get("title") != request.title
        or (read.get("body") or "") != request.body
        or (read.get("user") or {}).get("id") != who.github_id
        or head.get("ref") != request.branch
        or (head.get("repo") or {}).get("full_name") != fork
        or ((read.get("base") or {}).get("repo") or {}).get("full_name")
        != known.repository
    ):
        return None
    return str(head.get("sha") or "") or None


def _same_change(
    request: public.PublicRequest, tip: Any, listed: Any, wanted: Mapping[str, str]
) -> bool:
    """Whether one commit on the starting commit changes exactly these files."""
    return (
        isinstance(tip, dict)
        and [item.get("sha") for item in tip.get("parents") or []] == [request.commit]
        and isinstance(listed, list)
        and {str(row.get("filename")): row.get("sha") for row in listed} == dict(wanted)
    )


# -- Public data, with no person's token --------------------------------------

# Reads without a token are few. After GitHub says stop, wait until it says go.
_quiet_until = 0.0
# Set when GitHub does not accept the operator's read-only token.
_read_token_refused = False
# GitHub's listings can trail a write. Before this many seconds pass, a
# publication that is not listed yet is still pending, not missing.
GRACE = 120
# This server's clock may run ahead of GitHub's. A listing "since" a moment
# starts this much earlier.
MARGIN = timedelta(minutes=10)
# One listing of what changed answers for every publication this long.
LISTING_SECONDS = 240
# A listing starts this much before the moment it is asked for, so that it
# also answers for publications that were last read a little earlier.
EARLIER = timedelta(minutes=15)
# Seconds between two reads of one open publication, by its age in seconds.
REREAD = ((3600, 300), (24 * 3600, 900), (7 * 24 * 3600, 3600))
SETTLED = 6 * 3600
MERGED = 24 * 3600
UNCONFIRMED = 30
# What ``_public`` answers when GitHub says the thing does not exist.
ABSENT: dict[str, Any] = {}


@dataclass(frozen=True)
class _Listing:
    """Everything on the destination that changed after ``since``."""

    repository: str
    since: datetime
    read_at: datetime
    rows: Mapping[int, Mapping[str, Any]]

    def fresh(self, repository: str, now: datetime) -> bool:
        """Whether this listing may still answer for a publication."""
        return (
            self.repository == repository
            and self.read_at + timedelta(seconds=LISTING_SECONDS) > now
        )


_listing: _Listing | None = None


def _public(http: httpx.Client, path: str, **kwargs: Any) -> Any:
    """Read public data, or nothing while GitHub asks this server to wait.

    The operator's read-only token is used when one is set. A person's
    authorisation is never used here.

    Returns:
        The body, ``ABSENT`` when GitHub says there is no such thing, or
        None when nothing can be said now.
    """
    global _quiet_until, _read_token_refused
    if time.time() < _quiet_until:
        return None
    auth = None if _read_token_refused else reading()
    response = _send(http, "GET", API + path, auth, kwargs)
    if response is not None and response.status_code == 401 and auth:
        logger.warning("GitHub did not accept the read-only token. Going on without.")
        _read_token_refused = True
        response = _send(http, "GET", API + path, None, kwargs)
    if response is None:
        return None
    if response.status_code in {403, 429}:
        reset = response.headers.get("x-ratelimit-reset", "")
        _quiet_until = float(reset) if reset.isdigit() else time.time() + 900
        return None
    if response.status_code == 404:
        return ABSENT
    return _json(response) if response.status_code == 200 else None


def head_commit(repository: str, http: httpx.Client) -> str | None:
    """Read the commit a run starts from: the tip of the default branch."""
    data = _public(http, f"/repos/{repository}/commits/HEAD")
    sha = (data or {}).get("sha") if isinstance(data, dict) else None
    return sha if isinstance(sha, str) and len(sha) == 40 else None


def source(repository: str, commit: str, path: str, http: httpx.Client) -> str | None:
    """Read one public file at a commit. None means the file is new.

    Raises:
        OSError: The file could not be read, which is not the same as new.
    """
    try:
        response = http.get(f"{RAW}/{repository}/{commit}/{path}")
    except httpx.HTTPError as exc:
        raise OSError("The public source could not be read.") from exc
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise OSError("The public source could not be read.")
    return response.text


def interval(facts: Mapping[str, Any], now: datetime) -> int:
    """Return the seconds one publication's state stands before it is read again.

    A new publication is read often, an old one seldom: an issue stays open
    for weeks and rarely changes after its first days.
    """
    state = facts.get("forge_state")
    if not state:
        return UNCONFIRMED
    if state == "merged":
        return MERGED
    published = _time(facts.get("published_at"))
    age = (now - published).total_seconds() if published else float("inf")
    wait = next((seconds for limit, seconds in REREAD if age < limit), SETTLED)
    return wait if state == "opened" else max(wait, SETTLED)


def due(repository: str, facts: Mapping[str, Any], now: datetime) -> bool:
    """Whether one publication should be read now.

    A listing that another publication just asked for answers this one too,
    at no cost, so every open publication ends up read at the same moments.
    """
    read = _time(facts.get("observed_at"))
    if not read or read + timedelta(seconds=interval(facts, now)) <= now:
        return True
    held = _listing
    return bool(
        held
        and facts.get("forge_sequence")
        and facts.get("number")
        and held.fresh(repository, now)
        and held.since <= read - MARGIN
        and held.read_at > read
    )


def _changes(known: App, wanted: datetime, http: httpx.Client) -> _Listing | None:
    """List what changed on the destination since a moment, once for many.

    GitHub lists issues and pull requests together here, newest change
    first. When more changed than one page holds, the listing only answers
    for what is newer than its oldest row.
    """
    global _listing
    now = datetime.now(UTC)
    held = _listing
    if held and held.fresh(known.repository, now) and held.since <= wanted:
        return held
    wanted -= EARLIER
    listed = _public(
        http,
        f"/repos/{known.repository}/issues",
        params={
            "state": "all",
            "since": _stamp(wanted),
            "sort": "updated",
            "direction": "desc",
            "per_page": 100,
        },
    )
    if not isinstance(listed, list):
        return None
    rows = {
        int(row["number"]): row
        for row in listed
        if isinstance(row, dict) and type(row.get("number")) is int
    }
    since = wanted
    if len(listed) >= 100:
        times = [_time(row.get("updated_at")) for row in rows.values()]
        known_times = [at for at in times if at]
        if len(known_times) != len(times) or not known_times:
            return None
        since = min(known_times) + timedelta(seconds=1)
    _listing = _Listing(known.repository, since, now, rows)
    return _listing


def _standing(
    request: public.PublicRequest, facts: Mapping[str, Any]
) -> dict[str, Any]:
    """Repeat the recorded state of a publication nothing has changed on."""
    head = facts.get("head")
    return dict(
        opened=public.Opened(
            request,
            int(facts["number"]),
            facts.get("fork"),
            request.branch,
            head,
            head,
            facts.get("files_digest"),
        ),
        state=facts["forge_state"],
        change=facts.get("change"),
        merge_sha=facts.get("merge_sha"),
        merged_at=_time(facts.get("merged_at")) if facts.get("merged_at") else None,
    )


def observe(
    known: App,
    request: public.PublicRequest,
    facts: Mapping[str, Any],
    http: httpx.Client,
) -> dict[str, Any] | None:
    """Read what GitHub shows publicly for one confirmed publication.

    Args:
        known: The contributions app and the destination.
        request: The approved request.
        facts: What was recorded when it was published: who, where and,
            once GitHub named it, its number.
        http: The connection to GitHub.

    Returns:
        The read-back and its state, ``{"mismatch": True}`` when what is
        public is not what was approved, ``{"missing": True}`` when nothing
        was found, or None when nothing can be said yet.
    """
    try:
        who = Identity(int(facts["github_id"]), str(facts["login"]))
    except (KeyError, TypeError, ValueError):
        return None
    # Read back once, a publication is this person's. Later they may edit
    # their own words on GitHub.
    confirmed = bool(facts.get("verified") or facts.get("forge_sequence"))
    number = facts.get("number") if confirmed else facts.get("created")
    changed: Mapping[str, Any] | None = None
    seen = _time(facts.get("observed_at"))
    if confirmed and number and seen and facts.get("forge_state"):
        listing = _changes(known, seen - MARGIN, http)
        if listing is None:
            return None
        if listing.since <= seen - MARGIN:
            changed = listing.rows.get(int(number))
            at = _time(changed.get("updated_at")) if changed else None
            if changed is None or (at and at <= seen - MARGIN):
                # Not listed, or listed with a change that was read already.
                return _standing(request, facts)
    if request.kind == "issue":
        found = _observe_issue(
            known, who, request, number, confirmed, facts, changed, http
        )
    else:
        found = _observe_pull(known, who, request, number, confirmed, facts, http)
    if found and found.get("mismatch") and not confirmed and _young(facts):
        # What GitHub shows right after a write can trail the write.
        return None
    return found


def _observe_pull(
    known: App,
    who: Identity,
    request: public.PublicRequest,
    number: Any,
    confirmed: bool,
    facts: Mapping[str, Any],
    http: httpx.Client,
) -> dict[str, Any] | None:
    """Read a pull request's state, finding it by its branch if need be."""
    fork = str(facts.get("fork") or "")
    if not number:
        listed = _public(
            http,
            f"/repos/{known.repository}/pulls",
            params={
                "head": f"{who.login}:{request.branch}",
                "state": "all",
                "per_page": 5,
            },
        )
        if not isinstance(listed, list):
            return None
        if not listed or type(listed[0].get("number")) is not int:
            return None if _young(facts) else {"missing": True}
        number = listed[0]["number"]
    read = _public(http, f"/repos/{known.repository}/pulls/{int(number)}")
    if read is ABSENT and not confirmed:
        return None if _young(facts) else {"missing": True}
    if not isinstance(read, dict) or not read:
        return None
    if (read.get("user") or {}).get("id") != who.github_id:
        return {"mismatch": True}
    head = facts.get("head")
    if not fork:
        # The answer to the publication was lost before the fork was noted.
        origin = (read.get("head") or {}).get("repo") or {}
        fork = str(origin.get("full_name") or "")
        if not fork or (origin.get("owner") or {}).get("id") != who.github_id:
            return {"mismatch": True}
    if not confirmed:
        # Never shown before: every byte must be the approved one.
        head = _same_pull(known, who, request, fork, int(number), read)
        if not head:
            return {"mismatch": True}
        tip = _public(http, f"/repos/{fork}/git/commits/{head}")
        files = _public(
            http, f"/repos/{known.repository}/pulls/{int(number)}/files?per_page=100"
        )
        if tip is None or files is None:
            return None
        if not _same_change(request, tip, files, facts.get("blobs") or {}):
            return {"mismatch": True}
    # Later the author may edit their own words. The number stays theirs.
    merged = bool(read.get("merged_at"))
    closed = read.get("state") == "closed"
    return dict(
        opened=public.Opened(
            request,
            int(number),
            fork,
            request.branch,
            head,
            head,
            facts.get("files_digest"),
        ),
        state="merged" if merged else "closed" if closed else "opened",
        change=int(number),
        merge_sha=read.get("merge_commit_sha") if merged else None,
        merged_at=_time(read.get("merged_at")) if merged else None,
    )


def _observe_issue(
    known: App,
    who: Identity,
    request: public.PublicRequest,
    number: Any,
    confirmed: bool,
    facts: Mapping[str, Any],
    changed: Mapping[str, Any] | None,
    http: httpx.Client,
) -> dict[str, Any] | None:
    """Read an issue's state, finding it by its exact text if need be."""
    read: Any = changed
    if not number:
        since = _time(facts.get("published_at"))
        listed = _public(
            http,
            f"/repos/{known.repository}/issues",
            params={
                "creator": who.login,
                "state": "all",
                "since": _stamp(since - MARGIN) if since else "",
                "per_page": 30,
            },
        )
        if not isinstance(listed, list):
            return None
        matches = [row for row in listed if _same_issue(known, who, request, row)]
        if len(matches) != 1:
            if matches or any(_candidate(known, who, since, row) for row in listed):
                return {"mismatch": True}
            return None if _young(facts) else {"missing": True}
        read = matches[0]
        number = read["number"]
    elif read is None:
        read = _public(http, f"/repos/{known.repository}/issues/{int(number)}")
    if read is ABSENT and not confirmed:
        return None if _young(facts) else {"missing": True}
    if not isinstance(read, dict) or not read:
        return None
    if not confirmed and (
        not _same_issue(known, who, request, read) or read.get("number") != number
    ):
        return {"mismatch": True}
    if (read.get("user") or {}).get("id") != who.github_id or "pull_request" in read:
        return {"mismatch": True}
    closed = read.get("state") == "closed"
    declined = closed and read.get("state_reason") == "not_planned"
    return dict(
        opened=public.Opened(request, int(number)),
        state="declined" if declined else "closed" if closed else "opened",
        change=None,
        merge_sha=None,
        merged_at=None,
    )


def _candidate(known: App, who: Identity, since: datetime | None, row: Any) -> bool:
    """Whether a listed issue was opened by this person, here, at that time."""
    if not isinstance(row, dict) or "pull_request" in row or not since:
        return False
    created = _time(row.get("created_at"))
    return bool(
        created
        and since - MARGIN <= created <= since + MARGIN
        and (row.get("user") or {}).get("id") == who.github_id
        and (row.get("performed_via_github_app") or {}).get("id") == known.app_id
    )


def _young(facts: Mapping[str, Any]) -> bool:
    """Whether a publication is too recent for a missing listing to mean much."""
    at = _time(facts.get("published_at"))
    return bool(at and at + timedelta(seconds=GRACE) > datetime.now(UTC))


def _time(value: Any) -> datetime | None:
    """Read one of GitHub's timestamps, or one this server recorded."""
    try:
        read = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return read if read.tzinfo else read.replace(tzinfo=UTC)


def _stamp(at: datetime) -> str:
    """Write a moment the way GitHub's listings expect it."""
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
