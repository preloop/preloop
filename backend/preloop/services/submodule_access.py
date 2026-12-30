"""Decide which submodules a hosted run may fetch, and build the step.

The list is fixed by the control plane before launch. The container only looks
submodule URLs up in it (:mod:`preloop.services.submodule_checkout`).
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import inspect
import json
import logging
import re
import shlex
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from uuid import UUID

import httpx

from preloop.services import submodule_checkout
from preloop.services.publication_credentials import (
    PublicationError,
    mint_repository_lease,
)
from preloop.services.review_context import context_requested
from preloop.services.submodule_checkout import (
    ACCESS_ENV,
    MAX_DEPTH,
    MAX_GITMODULES_BYTES,
    MAX_SUBMODULES,
    resolve_remote,
    safe_path,
)
from preloop.utils.git_credentials import GitCredential, strip_url_credentials

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from preloop.services.trusted_publisher import PublicationLease

logger = logging.getLogger(__name__)

#: Execution context key: ``{"advice": str, "repositories": [{"url", "token",
#: "username"}]}``. It holds repositories the run may use without cloning them
#: on their own; the cloned ones are always allowed.
CONTEXT_KEY = "submodule_access"
#: Connected projects passed to one container.
MAX_CONNECTED_PROJECTS = 500
#: One environment string is limited to 128 KiB by the kernel.
MAX_ACCESS_BYTES = 80 * 1024
LEASE_SECONDS = 45

_SECTION = re.compile(r'\s*\[\s*submodule\s+"([^"\\]+)"\s*\]\s*')
_FIELD = re.compile(r"\s*(path|url)\s*=\s*(.*?)\s*", re.IGNORECASE)


def is_fork_change(trigger: Any) -> bool:
    """Whether the triggering change may come from another repository.

    Args:
        trigger: Trigger event data of the execution.

    Returns:
        False for a trigger that is not a pull or merge request and for one
        whose source and target are the same repository. True for a fork and
        when the payload does not say where the change comes from.
    """

    def child(value: Any, *keys: str) -> Any:
        for key in keys:
            value = value.get(key) if isinstance(value, Mapping) else None
        return value

    payload = child(trigger, "payload") or trigger
    resource = child(payload, "resource", "pullRequest") or child(payload, "resource")
    if child(resource, "pullRequestId") is not None:
        return bool(child(resource, "forkSource"))
    for present, source, target in (
        (
            child(payload, "pull_request"),
            child(payload, "pull_request", "head", "repo", "full_name"),
            child(payload, "pull_request", "base", "repo", "full_name"),
        ),
        (child(payload, "issue", "pull_request"), None, None),
        (
            child(payload, "object_attributes", "source_branch"),
            child(payload, "object_attributes", "source_project_id"),
            child(payload, "object_attributes", "target_project_id"),
        ),
        (
            child(payload, "merge_request"),
            child(payload, "merge_request", "source_project_id"),
            child(payload, "merge_request", "target_project_id"),
        ),
        (
            child(payload, "pullrequest"),
            child(payload, "pullrequest", "source", "repository", "full_name"),
            child(payload, "pullrequest", "destination", "repository", "full_name"),
        ),
    ):
        if present:
            return source is None or source != target
    return False


def access_env(
    cloned: Sequence[tuple[str, GitCredential | None]],
    context: Mapping[str, Any],
) -> dict[str, str]:
    """Render the allowed repositories for the container environment.

    A repository is listed once, with the credential it is cloned with. The
    list is cut before the value reaches ``MAX_ACCESS_BYTES``.

    Args:
        cloned: Credential-free URL and credential of every repository the
            run clones. The checkout step always allows these, so one without
            a credential is left out.
        context: Execution context.

    Returns:
        One variable, which carries tokens, or nothing.
    """
    secrets: list[dict[str, str]] = []
    repositories: list[dict[str, Any]] = []
    seen: set[str] = set()

    def render(value: Any) -> str:
        return json.dumps(value, separators=(",", ":"))

    wanted = [
        (url, credential.username, credential.token)
        for url, credential in cloned
        if credential
    ] + [
        (extra["url"], extra.get("username") or "", extra.get("token"))
        for extra in (context.get(CONTEXT_KEY) or {}).get("repositories") or []
    ]
    size = len(render({"repositories": [], "credentials": []}))
    for raw_url, username, token in wanted:
        url = strip_url_credentials(raw_url)
        if url in seen:
            continue
        entry: dict[str, Any] = {"url": url}
        secret = {"username": username, "token": token} if token else None
        added = 0
        if secret is not None:
            known = secret in secrets
            entry["credential"] = secrets.index(secret) if known else len(secrets)
            added = 0 if known else len(render(secret)) + 1
        added += len(render(entry)) + 1
        if size + added > MAX_ACCESS_BYTES:
            logger.warning("Submodule repository list cut at the size limit")
            break
        size += added
        seen.add(url)
        repositories.append(entry)
        if secret is not None and secret not in secrets:
            secrets.append(secret)
    if not repositories:
        return {}
    return {ACCESS_ENV: render({"repositories": repositories, "credentials": secrets})}


@lru_cache(maxsize=1)
def _payload() -> str:
    """The checkout module, packed: the launch command has a size limit."""
    source = inspect.getsource(submodule_checkout).encode()
    return base64.b64encode(gzip.compress(source, mtime=0)).decode("ascii")


def checkout_shell(
    checkouts: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
    *,
    store: str | None = None,
) -> str:
    """Build the step that checks out submodules after every clone.

    It costs one file test per repository without ``.gitmodules`` and always
    succeeds. ``python3 -I`` keeps modules in the checkout from being imported.

    Args:
        checkouts: ``path``, ``url`` and optional ``base`` per repository.
        context: Execution context.
        store: Credential store path for a run that gets no environment.

    Returns:
        Shell text that can be joined with ``&&``.
    """
    tests = " || ".join(
        f"[ -e {name} ] || [ -L {name} ]"
        for name in (
            shlex.quote(str(item["path"]).rstrip("/") + "/.gitmodules")
            for item in checkouts
        )
    )
    options = {
        "checkouts": list(checkouts),
        "advice": (context.get(CONTEXT_KEY) or {}).get("advice", "list"),
        "store": store,
    }
    loader = (
        f"import base64,gzip;exec(gzip.decompress(base64.b64decode('{_payload()}')))"
    )
    return f"""
if {tests}; then
    if command -v python3 >/dev/null 2>&1; then
        python3 -I -c {shlex.quote(loader)} {shlex.quote(json.dumps(options))} \\
            || echo "Submodules: the checkout step stopped early; missing ones are empty."
    else
        echo "Submodules: NOT fetched: this image has no python3."
    fi
fi
unset {ACCESS_ENV}
""".strip()


def parse_gitmodules(text: str) -> list[tuple[str, str]]:
    """Read ``(path, url)`` pairs from a ``.gitmodules`` file.

    Only the plain form git itself writes is read. Anything else yields no
    entry, which can only withhold a credential.
    """
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in text.splitlines():
        if line.lstrip().startswith("["):
            current = {} if _SECTION.fullmatch(line) else None
            if current is not None:
                entries.append(current)
        elif current is not None and (match := _FIELD.fullmatch(line)):
            current[match[1].lower()] = match[2].strip('"')
    return [
        (entry["path"], entry["url"])
        for entry in entries
        if entry.get("path") and entry.get("url")
    ]


async def _read_contents(
    client: httpx.AsyncClient, slug: str, path: str, ref: str, token: str, *, raw: bool
) -> httpx.Response | None:
    """Read one path of one commit from the GitHub contents API."""
    response = await client.get(
        f"https://api.github.com/repos/{slug}/contents/{quote(path)}",
        params={"ref": ref},
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github." + ("raw+json" if raw else "json"),
        },
        timeout=15,
        follow_redirects=False,
    )
    if response.status_code != 200 or len(response.content) > MAX_GITMODULES_BYTES:
        return None
    return response


async def _mint_for_base(
    allowed: dict[str, tuple[Any, Any]],
    primary: tuple[str, str, str],
    client: httpx.AsyncClient,
    leases: list[PublicationLease],
) -> None:
    """Walk the base commit's submodules and lease the allowed ones."""
    pending = [(*primary, 1)]
    while pending and allowed:
        slug, commit, token, depth = pending.pop(0)
        response = await _read_contents(
            client, slug, ".gitmodules", commit, token, raw=True
        )
        if response is None:
            continue
        for path, url in parse_gitmodules(response.text)[:MAX_SUBMODULES]:
            remote = resolve_remote(f"https://github.com/{slug}.git", url)
            if remote is None or remote[0] != "github.com" or not safe_path(path):
                continue
            if remote[2] not in allowed:
                continue
            # A section can outlive its submodule. Only the tree says what the
            # base commit uses.
            link = await _read_contents(client, slug, path, commit, token, raw=False)
            body = link.json() if link is not None else None
            if not isinstance(body, dict) or body.get("type") != "submodule":
                continue
            project, tracker = allowed.pop(remote[2])
            identifier = str(project.identifier or "")
            try:
                lease = await mint_repository_lease(
                    tracker,
                    f"https://github.com/{project.slug}.git",
                    write=False,
                    client=client,
                    repository_id=int(identifier) if identifier.isdecimal() else None,
                )
            except PublicationError:
                logger.warning("Could not issue a read lease for a submodule")
                continue
            leases.append(lease)
            if len(leases) >= MAX_SUBMODULES:
                return
            if depth >= MAX_DEPTH or not allowed:
                continue
            pending.append((project.slug, str(body.get("sha")), lease.token, depth + 1))


async def lease_review_submodules(
    db: Session,
    flow: Any,
    binding: Any,
    primary: PublicationLease,
    client: httpx.AsyncClient,
) -> tuple[list[PublicationLease], str]:
    """Issue read leases for the submodules a read-only review may fetch.

    A repository qualifies when an administrator put it in the flow's shared
    project list **and** the admitted base commit already uses it as a
    submodule. The change under review can therefore move a submodule to
    another commit, but cannot make the reviewer read a repository that the
    base branch does not depend on. A fork gets none.

    Args:
        db: Database session.
        flow: Read-only review flow.
        binding: Controller-bound pull request.
        primary: Read lease of the reviewed repository.
        client: HTTP client.

    Returns:
        One single-repository ``contents: read`` lease per submodule, and the
        advice code for submodules that stay empty. Never raises: a review
        without submodules is still a review.
    """
    if getattr(binding, "fork_label_event_id", None) is not None:
        return [], "fork"
    leases: list[PublicationLease] = []
    base_sha = getattr(binding, "base_sha", None)
    try:
        listed = [
            UUID(str(repo["project_id"]))
            for repo in (flow.git_clone_config or {}).get("repositories") or []
            if str(repo.get("project_id")) != str(binding.project_id)
            and not repo.get("repository_url")
            and not context_requested(repo)
        ]
        if not listed or not base_sha:
            return leases, "read_only"
        from preloop.models import crud

        known = crud.crud_ci_administration.active_account_projects(
            db, account_id=binding.account_id, project_ids=listed
        )
        allowed = {
            project.slug.lower(): (project, tracker)
            for project, tracker in known.values()
            if project.slug and tracker.tracker_type == "github"
        }
        async with asyncio.timeout(LEASE_SECONDS):
            await _mint_for_base(
                allowed,
                (binding.repository_slug, base_sha, primary.token),
                client,
                leases,
            )
    except Exception as exc:  # noqa: BLE001 - submodules never fail a review
        logger.warning("Could not prepare submodule access: %s", type(exc).__name__)
    return leases, "read_only"
