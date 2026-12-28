"""Publish one approved issue or pull request as the person, then read it back.

Everything here runs inside one request, with a grant that exists only in
memory. Nothing is written before the person's identity, the app the grant
belongs to and, for a pull request, the fork were checked. What was written
is read back and compared with the approved bytes before a link is shown.

Later states are read from GitHub's public data, with no person's token.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from preloop.services import contribution_publisher as public
from preloop.services.contribution_app import App, Grant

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
    """Send one request. A lost write is uncertain, a lost read is refused."""
    headers = grant.headers() if grant else PUBLIC_HEADERS
    try:
        response = http.request(method, API + path, headers=headers, **kwargs)
    except httpx.HTTPError as exc:
        if write:
            raise UncertainError("GitHub did not answer a write.") from exc
        raise RefusedError("github") from exc
    if response.status_code >= 500:
        if write:
            raise UncertainError("GitHub failed during a write.")
        raise RefusedError("github")
    return response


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


def _installed(known: App, grant: Grant, http: httpx.Client) -> list[dict[str, Any]]:
    """List the repositories the grant can act on, through this app only.

    Raises:
        RefusedError: An installation of another app is listed, which means the
            grant does not belong to the contributions app.
    """
    response = _call(http, "GET", "/user/installations?per_page=100", grant)
    data = _json(response)
    if response.status_code != 200 or not isinstance(data, dict):
        raise RefusedError("authorization")
    repositories: list[dict[str, Any]] = []
    for installation in data.get("installations") or []:
        if installation.get("app_id") != known.app_id:
            raise RefusedError("wrong_app")
        for page in range(1, MAX_PAGES + 1):
            listed = _json(
                _call(
                    http,
                    "GET",
                    f"/user/installations/{int(installation['id'])}/repositories"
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
) -> public.Opened:
    """Publish once and read back what is now public.

    Args:
        known: The contributions app and the destination.
        grant: The person's authorisation, in memory.
        who: The identity already read with this grant.
        request: The approved title and text.
        files: The approved whole files, empty for an issue.
        http: The connection to GitHub.

    Returns:
        What GitHub shows, checked against the approved bytes.

    Raises:
        RefusedError: Nothing public was written. The reason says why.
        UncertainError: A write may have happened. Read the public state later.
        ValueError: Something was published that is not the approved bytes.
    """
    if request.repository != known.repository:
        raise RefusedError("destination")
    if request.kind == "issue":
        return _issue(known, grant, who, request, http)
    return _pull(known, grant, who, request, files, http)


def _issue(
    known: App,
    grant: Grant,
    who: Identity,
    request: public.PublicRequest,
    http: httpx.Client,
) -> public.Opened:
    """Open the issue and compare what GitHub stored with what was approved."""
    response = _call(
        http,
        "POST",
        f"/repos/{known.repository}/issues",
        grant,
        write=True,
        json={"title": request.title, "body": request.body},
    )
    created = _json(response)
    if response.status_code != 201 or not isinstance(created, dict):
        raise RefusedError(
            "not_allowed" if response.status_code in {403, 404} else "github"
        )
    number = created.get("number")
    try:
        read = _json(
            _call(http, "GET", f"/repos/{known.repository}/issues/{number}", grant)
        )
    except RefusedError as exc:
        # It is public already. It is read back later and never sent again.
        raise UncertainError("The published issue could not be read.") from exc
    if not _same_issue(known, who, request, read) or read.get("number") != number:
        raise ValueError("The published issue is not the approved text.")
    return public.Opened(request, int(read["number"]))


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
    created = _json(opened)
    if opened.status_code == 201 and isinstance(created, dict):
        number = created.get("number")
    elif opened.status_code == 422:
        # An earlier attempt of this same operation may have opened it.
        number = _find_pull(known.repository, head_name, grant, http)
        if not number:
            raise RefusedError("not_allowed")
    else:
        raise RefusedError(
            "not_allowed" if opened.status_code in {403, 404} else "github"
        )
    try:
        receipt = read_pull(
            known, who, request, files, fork, int(number or 0), grant, http
        )
    except RefusedError as exc:
        # It is public already. It is read back later and never sent again.
        raise UncertainError("The published change could not be read.") from exc
    if not receipt or receipt.head != head:
        raise ValueError("The published change is not the approved one.")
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

# Unauthenticated reads are few. After GitHub says stop, wait until it says go.
_quiet_until = 0.0
# GitHub's listings can trail a write. Before this many seconds pass, a
# publication that is not listed yet is still pending, not missing.
GRACE = 120


def _public(http: httpx.Client, path: str, **kwargs: Any) -> Any:
    """Read public data, or nothing while GitHub asks this server to wait."""
    global _quiet_until
    if time.time() < _quiet_until:
        return None
    try:
        response = http.get(API + path, headers=PUBLIC_HEADERS, **kwargs)
    except httpx.HTTPError:
        return None
    if response.status_code in {403, 429}:
        reset = response.headers.get("x-ratelimit-reset", "")
        _quiet_until = float(reset) if reset.isdigit() else time.time() + 900
        return None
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
            once it was read back, its number.
        http: The connection to GitHub.

    Returns:
        The read-back and its state, or None when nothing can be said yet.
    """
    try:
        who = Identity(int(facts["github_id"]), str(facts["login"]))
    except (KeyError, TypeError, ValueError):
        return None
    number = facts.get("number")
    confirmed = bool(facts.get("verified"))
    if request.kind == "issue":
        return _observe_issue(known, who, request, number, confirmed, facts, http)
    return _observe_pull(known, who, request, number, confirmed, facts, http)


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
            return None if _young(facts) else {"mismatch": True}
        number = listed[0]["number"]
    read = _public(http, f"/repos/{known.repository}/pulls/{int(number)}")
    if not isinstance(read, dict):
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
    http: httpx.Client,
) -> dict[str, Any] | None:
    """Read an issue's state, finding it by its exact text if need be."""
    if not number:
        listed = _public(
            http,
            f"/repos/{known.repository}/issues",
            params={
                "creator": who.login,
                "state": "all",
                "since": str(facts.get("published_at") or ""),
                "per_page": 30,
            },
        )
        matches = [
            row
            for row in (listed if isinstance(listed, list) else [])
            if _same_issue(known, who, request, row)
        ]
        if listed is None:
            return None
        if len(matches) != 1:
            return None if not matches and _young(facts) else {"mismatch": True}
        number = matches[0]["number"]
    read = _public(http, f"/repos/{known.repository}/issues/{int(number)}")
    if not isinstance(read, dict):
        return None
    if not confirmed and not _same_issue(known, who, request, read):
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


def _young(facts: Mapping[str, Any]) -> bool:
    """Whether a publication is too recent for a missing listing to mean much."""
    at = _time(facts.get("published_at"))
    return bool(at and at + timedelta(seconds=GRACE) > datetime.now(UTC))


def _time(value: Any) -> datetime | None:
    """Read one of GitHub's timestamps."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
