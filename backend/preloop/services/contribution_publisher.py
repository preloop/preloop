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
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Literal, Protocol

from preloop.services import contribution_text

REPOSITORY = "preloop/preloop"
# Where publications go. An operator points a test installation elsewhere.
DESTINATION = "PRELOOP_CONTRIBUTIONS_REPOSITORY"
Kind = Literal["pull", "issue"]

# Every issue and pull request Preloop publishes for a person ends with this.
LINE = "Prepared with the Preloop agent and reviewed by its author."

# Plain ASCII names only: a letter of another alphabet that looks like a
# Latin one would make a new file read as an edit to an existing one.
FILE = re.compile(
    r"(?:backend/preloop|backend/tests|frontend/src|docs)"
    r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:\.test)?\.(?:py|ts|css|md)"
)
# Files that coding and review agents read as their instructions.
INSTRUCTIONS = frozenset(
    {
        "agents",
        "claude",
        "codex",
        "conventions",
        "copilot-instructions",
        "cursorrules",
        "gemini",
        "jules",
        "llms",
        "qwen",
        "skill",
        "warp",
        "windsurfrules",
    }
)
# Never allowed in a published file, whatever the person decides.
_FILE_SECRET = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:sk-|gh[pousr]_|github_pat_|glpat-)[\w-]{16,}"
    r"|BEGIN [A-Z ]*PRIVATE KEY"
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


@dataclass(frozen=True)
class Compared:
    """One file's change, compared once.

    Attributes:
        path: The file.
        new: Whether the file does not exist at the starting commit.
        diff: The change the way a person reads it on a forge.
        added: The lines the change adds, which is all that is new.
        notes: What changes without any line's text changing, in words: a
            line-by-line view cannot show it.
        visible: Whether the text of at least one line changes.
    """

    path: str
    new: bool
    diff: str
    added: str
    notes: tuple[str, ...] = ()
    visible: bool = True


def _bare(line: str) -> str:
    """Return a line without what ends it."""
    return line.splitlines()[0] if line else ""


def _span(start: int, stop: int) -> str:
    """Write one side of a hunk header the way a unified diff does."""
    length = stop - start
    if length == 1:
        return str(start + 1)
    return f"{start + 1 if length else start},{length}"


def compare(path: str, before: str | None, after: str) -> Compared:
    """Compare one file with the public one, line by line, exactly once.

    Lines are compared whole, with what ends them, and never character by
    character, so the time grows with the size of the file and not with how
    alike its lines are.

    Args:
        path: The file.
        before: The file at the commit the run started from, None if new.
        after: The whole file the run returned.
    """
    old = (before or "").splitlines(keepends=True)
    new = after.splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, old, new)
    added: list[str] = []
    endings = 0
    visible = before is None
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        gone = [_bare(line) for line in old[i1:i2]]
        come = [_bare(line) for line in new[j1:j2]]
        added.extend(come)
        same = sum((Counter(gone) & Counter(come)).values())
        endings += same - sum((Counter(old[i1:i2]) & Counter(new[j1:j2])).values())
        visible = visible or len(gone) > same or len(come) > same
    notes: list[str] = []
    if before is not None and old and new:
        was, now = old[-1] != _bare(old[-1]), new[-1] != _bare(new[-1])
        if was != now:
            if _bare(old[-1]) == _bare(new[-1]):
                # Said in its own words below, not counted with the others.
                endings -= 1
            notes.append(
                "A line break is added at the end of the file."
                if now
                else "The line break at the end of the file is removed."
            )
    if endings > 0:
        notes.append(
            "1 line changes only in how it ends, which the lines shown cannot tell."
            if endings == 1
            else f"{endings} lines change only in how they end, which the lines "
            "shown cannot tell."
        )
    lines = [
        "--- " + ("a/" + path if before is not None else "/dev/null"),
        "+++ b/" + path,
    ]
    for group in matcher.get_grouped_opcodes(3):
        lines.append(
            f"@@ -{_span(group[0][1], group[-1][2])} "
            f"+{_span(group[0][3], group[-1][4])} @@"
        )
        for step, i1, i2, j1, j2 in group:
            if step == "equal":
                lines += [" " + _bare(line) for line in old[i1:i2]]
                continue
            lines += ["-" + _bare(line) for line in old[i1:i2]]
            lines += ["+" + _bare(line) for line in new[j1:j2]]
    return Compared(
        path,
        before is None,
        "\n".join(lines) if len(lines) > 2 else "",
        "\n".join(added),
        tuple(notes),
        visible,
    )


def compared(
    files: tuple[tuple[str, str], ...], before: Mapping[str, str | None]
) -> dict[str, Compared]:
    """Compare every file of a result once, for the checks and the review."""
    return {path: compare(path, before.get(path), text) for path, text in files}


def added(before: str | None, after: str) -> str:
    """Return the lines a change adds to one file, which is all that is new.

    Args:
        before: The file at the commit the run started from, None if new.
        after: The whole file the run returned.
    """
    return compare("", before, after).added


def unified(path: str, before: str | None, after: str) -> str:
    """Render one file's change the way a person reads it on a forge."""
    return compare(path, before, after).diff


def differing(run: "RunReceipt", before: Mapping[str, str | None]) -> "RunReceipt":
    """Leave out every file a run returned without changing a byte of it.

    GitHub lists only files that differ, so an unchanged file in a result
    would make the published change look unlike the approved one.
    """
    if not isinstance(run.files, tuple) or not all(
        isinstance(item, tuple) and len(item) == 2 for item in run.files
    ):
        return run
    kept = tuple(item for item in run.files if before.get(item[0]) != item[1])
    return replace(run, files=kept)


def file_findings(
    files: tuple[tuple[str, str], ...],
    before: Mapping[str, str | None],
    names: Mapping[str, str],
    changes: Mapping[str, Compared] | None = None,
) -> list[dict[str, str]]:
    """Name the added words that also name something in the account.

    Args:
        files: The whole changed files.
        before: Each file at the commit the run started from.
        names: What each name of the account is, by the name. Compared here
            and never sent anywhere.
        changes: The files already compared, to not compare them again.

    Returns:
        One entry per name, with the first file that adds it.
    """
    changes = changes if changes is not None else compared(files, before)
    found: dict[str, dict[str, str]] = {}
    # Look-alike forms of a letter are brought to the plain one first.
    new = [
        (path, unicodedata.normalize("NFKC", path + "\n" + changes[path].added))
        for path, _ in files
    ]
    lowered = [text.lower() for _, text in new]
    for name, kind in names.items():
        wanted = unicodedata.normalize("NFKC", name).strip()
        if len(wanted) < 4:
            continue
        # A plain search first: a pattern is only built for a name that is
        # there, which keeps a long list of names fast.
        needle = wanted.lower()
        pattern = None
        for (path, text), low in zip(new, lowered, strict=True):
            if needle.isascii() and needle not in low:
                continue
            pattern = pattern or re.compile(rf"(?<!\w){re.escape(wanted)}(?!\w)", re.I)
            if pattern.search(text):
                found.setdefault(
                    wanted.lower(), {"kind": kind, "text": wanted, "path": path}
                )
                break
    return [found[key] for key in sorted(found)]


def allowed(path: str) -> bool:
    """Whether a run may change this path.

    Only source, test and documentation paths in plain ASCII: no workflow,
    dependency, build or migration file, and no file that coding or review
    agents read as their instructions.
    """
    lowered = path.lower()
    name = lowered.rsplit("/", 1)[-1]
    return (
        bool(FILE.fullmatch(path))
        and "/alembic/" not in lowered
        and not (name.endswith(".md") and name[:-3] in INSTRUCTIONS)
    )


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
        and all(allowed(path) for path, _ in run.files)
    )


def checked(
    run: RunReceipt,
    private: tuple[str, ...],
    before: Mapping[str, str | None] | None = None,
    changes: Mapping[str, Compared] | None = None,
) -> bool:
    """Check structured file replacements. No raw patch headers or symlinks.

    A credential, a private place, a hidden character, or a word that
    identifies the person or the account, in a path or in a line the change
    adds, rejects the whole result. So does a file whose lines all read the
    same as before: a change nobody can see is not offered. Nothing is
    removed silently.

    Args:
        run: The result of the run.
        private: Words that identify the person and the account.
        before: Each file at the commit the run started from. Without it the
            whole file counts as added.
        changes: The files already compared, to not compare them again.
    """
    if run.state != "ready" or run.checks_passed is not True or not shaped(run):
        return False
    changes = changes if changes is not None else compared(run.files, before or {})
    return all(
        "\0" not in content
        and changes[path].visible
        and not hidden(changes[path].added)
        and not unsafe(path + "\n" + changes[path].added, private)
        for path, content in run.files
    )


def hidden(text: str) -> bool:
    """Whether text carries a character that is not shown, or half of one."""
    return any(unicodedata.category(char) in {"Cf", "Cs"} for char in text)


def unsafe(text: str, private: tuple[str, ...]) -> bool:
    """Whether new text carries a secret, a private place or an identity."""
    plain = unicodedata.normalize("NFKC", text)
    folded = plain.casefold()
    return bool(
        _FILE_SECRET.search(plain)
        or contribution_text.leaks(plain)
        or any(value and value.casefold() in folded for value in private)
    )
