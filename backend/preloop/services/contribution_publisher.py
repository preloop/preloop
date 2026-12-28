"""What may leave for the public repository, and the run that prepares it.

The worker and the publisher are separate. The worker receives only public
input and has no way to publish. A person's GitHub authorisation exists only
while one approved publication runs, in ``contribution_github``.
"""

import difflib
import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

REPOSITORY = "preloop/preloop"
# Where publications go. An operator points a test installation elsewhere.
DESTINATION = "PRELOOP_CONTRIBUTIONS_REPOSITORY"
Kind = Literal["pull", "issue"]

# Every issue and pull request Preloop publishes for a person ends with this.
LINE = "Prepared with the Preloop agent and reviewed by its author."

FILE = re.compile(
    r"(?:backend/preloop|backend/tests|frontend/src|docs)/(?:[\w-]+/)*[\w-]+(?:\.test)?\.(?:py|ts|css|md)"
)
# Never allowed in a published file, whatever the person decides.
_FILE_SECRET = re.compile(
    r"(?i)\b(?:sk-|gh[pousr]_|github_pat_|glpat-)[\w-]{16,}|BEGIN [A-Z ]*PRIVATE KEY"
    r"|(?-i:/Users/|/home/)[\w.-]|\b[a-z]:\\{1,2}Users\\{1,2}[\w.-]"
)
MAX_FILES = 100
# Whole files of one change, together. They are stored until the review ends.
MAX_CHARACTERS = 300_000
# The public hosts a run may reach to fetch source and packages.
PUBLIC_HOSTS = (
    "github.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
    "raw.githubusercontent.com",
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
)
INPUTS = ("body", "commit", "repository", "title")


def destination() -> str:
    """Return the public repository that receives issues and pull requests.

    Returns:
        ``owner/name``. The default is the Preloop repository. A malformed
        setting is ignored rather than trusted.
    """
    chosen = os.getenv(DESTINATION, "").strip()
    if re.fullmatch(r"[A-Za-z0-9][\w.-]{0,38}/[\w.-]{1,100}", chosen):
        return chosen
    return REPOSITORY


def blob_id(content: str) -> str:
    """Name file content the way Git does, to compare it with a published file.

    Args:
        content: The whole file.

    Returns:
        The 40 character Git blob id of these bytes.
    """
    data = content.encode()
    return hashlib.sha1(  # noqa: S324 - Git's content address, not a secret
        b"blob %d\0" % len(data) + data, usedforsecurity=False
    ).hexdigest()


@dataclass(frozen=True)
class PublicRequest:
    """The entire allowed outbound request. The key is random and opaque.

    A run receives exactly this: the approved public words, the public
    repository and the commit to start from. Nothing of the account.
    """

    key: str
    kind: Kind
    title: str
    body: str
    repository: str = REPOSITORY
    commit: str | None = None

    @property
    def branch(self) -> str | None:
        """Never put identity or account data into a branch name."""
        if self.kind != "pull":
            return None
        return "contribution-" + hashlib.sha256(self.key.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Isolation:
    """What a runner states it gave the run. The server refuses anything more.

    Attributes:
        inputs: The fields of the request the run received, sorted.
        tools: Preloop tools the run could call. Must be empty.
        credentials: Account, forge or Preloop credentials inside the run.
            Must be empty. The model is reached through the runner.
        egress: Every host the run could reach.
    """

    inputs: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    credentials: tuple[str, ...] = ()
    egress: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunReceipt:
    """An authenticated worker result for one idempotent public-source job."""

    key: str
    state: Literal["refused", "running", "private_code", "ready", "failed"]
    files: tuple[tuple[str, str], ...] = ()
    checks_passed: bool = False
    commit: str | None = None
    isolation: Isolation | None = None
    # What the run cost, when the runner measured it.
    cost: Decimal | None = None


class Runner(Protocol):
    """Run the reserved contribution flow in a clean public-only workspace.

    The runner gives the run no Preloop tool and no credential, lets it reach
    only the model and the hosts in ``egress``, and stops it at ``ceiling``.
    Only a proven pre-start failure can return refused. A lost response must
    be discoverable via lookup.
    """

    def start(
        self, request: PublicRequest, *, ceiling: Decimal, egress: tuple[str, ...]
    ) -> RunReceipt: ...
    def lookup(self, key: str) -> RunReceipt | None: ...


@dataclass(frozen=True)
class Opened:
    """A read-back of what is public, including the actual text."""

    request: PublicRequest
    number: int
    fork: str | None = None
    branch: str | None = None
    head: str | None = None
    checked_head: str | None = None
    files_digest: str | None = None


def files_digest(files: tuple[tuple[str, str], ...]) -> str | None:
    """Bind the scanned public files to the independently observed fork diff."""
    if not files:
        return None
    encoded = json.dumps(sorted(files), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def verified(
    request: PublicRequest,
    receipt: Opened,
    expected_digest: str | None = None,
    fork: str | None = None,
) -> bool:
    """Require the exact approved words and independently checked public head.

    Args:
        request: The approved request.
        receipt: What was read back from the public repository.
        expected_digest: The digest of the approved files, for a pull request.
        fork: The person's fork the branch was written to.
    """
    pull = request.kind == "pull"
    return (
        receipt.request == request
        and type(receipt.number) is int
        and receipt.number > 0
        and receipt.branch == request.branch
        and receipt.fork == (fork if pull else None)
        and bool(fork) == pull
        and receipt.files_digest == expected_digest
        and receipt.checked_head == receipt.head
        and (
            bool(expected_digest and re.fullmatch(r"[a-f0-9]{40}", receipt.head or ""))
            if pull
            else receipt.head is None and expected_digest is None
        )
    )


def isolated(run: RunReceipt, request: PublicRequest, egress: tuple[str, ...]) -> bool:
    """Whether the run saw only the public request and reached only its hosts.

    Args:
        run: The result with the runner's statement of what it gave the run.
        request: The request the run was started with.
        egress: The hosts this installation allowed.
    """
    stated = run.isolation
    return (
        isinstance(stated, Isolation)
        and tuple(stated.inputs) == INPUTS
        and not stated.tools
        and not stated.credentials
        and set(stated.egress) <= set(egress)
        and run.commit == request.commit
    )


def added(before: str | None, after: str) -> str:
    """Return the lines a change adds to one file, which is all that is new.

    Args:
        before: The file at the commit the run started from, None if new.
        after: The whole file the run returned.
    """
    if before is None:
        return after
    return "\n".join(
        line[2:]
        for line in difflib.ndiff(before.splitlines(), after.splitlines())
        if line.startswith("+ ")
    )


def unified(path: str, before: str | None, after: str) -> str:
    """Render one file's change the way a person reads it on a forge."""
    return "\n".join(
        difflib.unified_diff(
            (before or "").splitlines(),
            after.splitlines(),
            "a/" + path if before is not None else "/dev/null",
            "b/" + path,
            lineterm="",
        )
    )


def file_findings(
    files: tuple[tuple[str, str], ...],
    before: Mapping[str, str | None],
    names: Mapping[str, str],
) -> list[dict[str, str]]:
    """Name the added words that also name something in the account.

    Args:
        files: The whole changed files.
        before: Each file at the commit the run started from.
        names: What each name of the account is, by the name. Compared here
            and never sent anywhere.

    Returns:
        One entry per name, with the first file that adds it.
    """
    found: dict[str, dict[str, str]] = {}
    new = [(path, path + "\n" + added(before.get(path), text)) for path, text in files]
    for name, kind in names.items():
        wanted = unicodedata.normalize("NFKC", name).strip()
        if len(wanted) < 4:
            continue
        pattern = re.compile(rf"(?<!\w){re.escape(wanted)}(?!\w)", re.I)
        for path, text in new:
            if pattern.search(text):
                found.setdefault(
                    wanted.lower(), {"kind": kind, "text": wanted, "path": path}
                )
                break
    return [found[key] for key in sorted(found)]


def shaped(run: RunReceipt) -> bool:
    """Whether a result is a bounded list of allowed paths with whole files.

    Only source, test and documentation paths pass: no workflow, dependency,
    build or migration file.
    """
    return (
        isinstance(run.files, tuple)
        and 0 < len(run.files) <= MAX_FILES
        and all(
            isinstance(item, tuple)
            and len(item) == 2
            and all(type(value) is str for value in item)
            for item in run.files
        )
        and len({path for path, _ in run.files}) == len(run.files)
        and sum(len(content) for _, content in run.files) <= MAX_CHARACTERS
        and all(
            FILE.fullmatch(path) and "/alembic/" not in path for path, _ in run.files
        )
    )


def checked(
    run: RunReceipt,
    private: tuple[str, ...],
    before: Mapping[str, str | None] | None = None,
) -> bool:
    """Check structured file replacements. No raw patch headers or symlinks.

    A credential, a private path, or a word that identifies the person or the
    account, in a path or in a line the change adds, rejects the whole
    result. Nothing is removed silently.

    Args:
        run: The result of the run.
        private: Words that identify the person and the account.
        before: Each file at the commit the run started from. Without it the
            whole file counts as added.
    """
    base = before or {}
    return (
        run.state == "ready"
        and run.checks_passed is True
        and shaped(run)
        and any(base.get(path) != content for path, content in run.files)
        and all(
            "\0" not in content
            and not any(unicodedata.category(c) in {"Cf", "Cs"} for c in content)
            and not unsafe(path + "\n" + added(base.get(path), content), private)
            for path, content in run.files
        )
    )


def unsafe(text: str, private: tuple[str, ...]) -> bool:
    """Whether new text carries a secret, a private place or an identity."""
    return bool(
        _FILE_SECRET.search(text)
        or any(value and value.casefold() in text.casefold() for value in private)
    )
