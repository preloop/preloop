"""Public-only boundary between an isolated runner and a bot-owned fork.

Adapters supply separate capabilities. The worker has no publishing method or
credentials. The publisher accepts only the fixed repository and a checked set
of public files. No live adapter is installed by the console.
"""

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal, Protocol

REPOSITORY = "preloop/preloop"
FORK = "preloop-bot/preloop"
BOT = "Preloop bot"
Kind = Literal["pull", "issue"]

# Reject rather than rewriting the user's words after consent. Plain text must
# also stay inert when a forge renders Markdown, references and mentions.
PRIVATE = re.compile(
    r"(?i)@|https?:|(?:sk-|gh[pousr]_|github_pat_)[\w-]+|www\.|[\w-]{1,63}\.[a-z]{2,}\b|\b(?:\d{1,3}\.){3}\d{1,3}\b"
    r"|\b(?:localhost|internal|intranet)\b|[/\\]|\b(?:secret|password|token|canary|api[ _-]?key|bearer|trace[ _-]?id)\b"
    r"|\b[\da-f]{8}(?:-?[\da-f]{4}){2}|[\w-]{24,}|[\w-]{0,64}[-_]\d{2,}\b"
    r"|\b\d{6,}\b|[<>\[\]`]|#\d+|&(?:#?\w+);"
    r"|(?:^|\n)\s*(?:>|#|[-*+]\s|\d+\.\s)|\*\*|__|~~"
)
NAME = re.compile(r"\b[A-Z][a-z]+ [A-Z][a-z]+\b")
FILE = re.compile(
    r"(?:backend/preloop|backend/tests|frontend/src|docs)/(?:[\w-]+/)*[\w-]+(?:\.test)?\.(?:py|ts|css|md)"
)
PATCH_PRIVATE = re.compile(
    r"(?i)@|https?:|\b(?:canary|secret|password|bearer|token|internal|localhost)\b"
    r"|\b[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}\b|\b[\w-]+\.(?:local|corp|private|lan)\b"
    r"|(?:sk-|gh[pousr]_|github_pat_)[\w-]+|/Users/|/home/|BEGIN .*PRIVATE KEY"
)


def safe_text(text: str, private: tuple[str, ...] = ()) -> bool:
    """Fail closed on active markup, controls, likely identifiers and identities."""
    normalized = unicodedata.normalize("NFKC", text)
    return bool(
        normalized.strip()
        and not PRIVATE.search(normalized)
        and not NAME.search(
            re.sub(
                r"\b(?:Microsoft Teams|Teams|Slack|Preloop|GitHub)\b",
                "product",
                normalized,
            )
        )
        and not any(unicodedata.category(c).startswith("C") and c != "\n" for c in text)
        and not any(
            name
            and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", normalized, re.I)
            for name in private
        )
    )


@dataclass(frozen=True)
class PublicRequest:
    """The entire allowed outbound request. The key is random and opaque."""

    key: str
    kind: Kind
    title: str
    body: str
    repository: str = REPOSITORY
    bot: str = BOT

    @property
    def branch(self) -> str | None:
        """Never put identity or account data into a branch name."""
        if self.kind != "pull":
            return None
        return "contribution-" + hashlib.sha256(self.key.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class RunReceipt:
    """An authenticated worker result for one idempotent public-source job."""

    key: str
    state: Literal["refused", "running", "private_code", "ready", "failed"]
    files: tuple[tuple[str, str], ...] = ()
    checks_passed: bool = False


class Runner(Protocol):
    """Submit by key in a clean public-only workspace, without bot authority.

    Local adapters must reserve budget before admitting a job and recheck
    emergency stop during execution. Only a proven pre-start failure can
    return refused. A lost response must be discoverable via lookup.
    """

    def start(self, request: PublicRequest) -> RunReceipt: ...
    def lookup(self, key: str) -> RunReceipt | None: ...


@dataclass(frozen=True)
class Opened:
    """A read-back from the authenticated bot, including the actual public text."""

    request: PublicRequest
    number: int
    fork: str | None = None
    branch: str | None = None
    head: str | None = None
    checked_head: str | None = None
    files_digest: str | None = None


class Publisher(Protocol):
    """Open once by key, only after verifying the exact fork head and checks.

    A definitive pre-publication denial raises PermissionError. An uncertain
    outcome raises TimeoutError. Success still requires independent readback.
    """

    repository: str
    bot: str
    fork: str | None

    def open(
        self, request: PublicRequest, files: tuple[tuple[str, str], ...]
    ) -> None: ...


def files_digest(files: tuple[tuple[str, str], ...]) -> str | None:
    """Bind the scanned public files to the independently observed fork diff."""
    if not files:
        return None
    encoded = json.dumps(sorted(files), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def verified(
    request: PublicRequest, receipt: Opened, expected_digest: str | None = None
) -> bool:
    """Require the exact approved words and independently checked public head."""
    pull = request.kind == "pull"
    return (
        receipt.request == request
        and type(receipt.number) is int
        and receipt.number > 0
        and receipt.branch == request.branch
        and receipt.fork == (FORK if pull else None)
        and receipt.files_digest == expected_digest
        and receipt.checked_head == receipt.head
        and (
            bool(expected_digest and re.fullmatch(r"[a-f0-9]{40}", receipt.head or ""))
            if pull
            else receipt.head is None and expected_digest is None
        )
    )


def checked(run: RunReceipt, private: tuple[str, ...]) -> bool:
    """Check structured file replacements. No raw patch headers or symlinks."""
    return (
        run.state == "ready"
        and run.checks_passed is True
        and isinstance(run.files, tuple)
        and 0 < len(run.files) <= 100
        and all(
            isinstance(item, tuple)
            and len(item) == 2
            and all(type(value) is str for value in item)
            for item in run.files
        )
        and len({path for path, _ in run.files}) == len(run.files)
        and sum(len(content) for _, content in run.files) <= 500_000
        and all(
            FILE.fullmatch(path)
            and "/alembic/" not in path
            and not PATCH_PRIVATE.search(path + "\n" + content)
            and "\0" not in content
            and not any(unicodedata.category(c) in {"Cf", "Cs"} for c in content)
            and not any(
                value and value.casefold() in (path + content).casefold()
                for value in private
            )
            for path, content in run.files
        )
    )
