"""Human items ("Needs you"): questions with a kind, urgency and due date.

An ``ask_user`` question filed by an account with
``meta_data.human_items_enabled`` becomes a human item: it carries a kind
(``decide``, ``act`` or ``provide``), a declared urgency, an optional due
date, the repository it came from and a declared continuation. It is still an
``ApprovalRequest`` row and still follows its approval workflow exactly; the
item columns only add what the "Needs you" list, the CLI bridge and answer
delivery need. An account without the flag sees today's behaviour unchanged.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Optional

from preloop.tools.native_defs import CODEX_EXEC_TOOLS

if TYPE_CHECKING:
    from preloop.schemas.human_items import HumanItemExpireResult

#: Per-account switch, read from ``Account.meta_data``.
FLAG_KEY = "human_items_enabled"
#: Set to False by a person to stop defaults being applied at the due date.
AUTO_DEFAULTS_KEY = "human_items_auto_defaults"
#: Set to False by a person to refuse every terminal (CLI dialog) answer.
TERMINAL_ANSWERS_KEY = "human_items_terminal_answers"

ITEM_KINDS = ("decide", "act", "provide")
URGENCIES = ("now", "today", "whenever")
CONTINUATION_MODES = ("waiting", "resume", "record")

#: A waiter that read the item this recently is still at the terminal.
WAITING_SIGNAL_SECONDS = 45


def _utcnow() -> datetime:
    """Naive UTC now, the convention of the ``approval_request`` table."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def account_flag(meta_data: Any, key: str = FLAG_KEY, default: bool = False) -> bool:
    """Read one boolean human-items switch from ``Account.meta_data``."""
    if not isinstance(meta_data, dict):
        return default
    value = meta_data.get(key, default)
    return value if isinstance(value, bool) else default


def effective_urgency(
    item_kind: Optional[str],
    last_polled_at: Optional[datetime],
    declared: Optional[str] = None,
    *,
    now: Optional[datetime] = None,
) -> Optional[str]:
    """The urgency the console should draw for an item.

    ``now`` is never taken on the agent's word: it holds only while a waiter
    (the CLI bridge or the server-side wait loop) read the item in the last
    45 seconds. Otherwise the item is ``today``, or ``whenever`` when the
    agent declared that.

    Args:
        item_kind: The row's kind; None for approvals and legacy rows.
        last_polled_at: Last token-bearing read, naive UTC.
        declared: The urgency the agent declared.
        now: Reference time, for tests.

    Returns:
        ``now``, ``today`` or ``whenever``; None when the row is not an item.
    """
    if item_kind is None:
        return None
    reference = now or _utcnow()
    if last_polled_at is not None and reference - _naive(last_polled_at) < timedelta(
        seconds=WAITING_SIGNAL_SECONDS
    ):
        return "now"
    return "whenever" if declared == "whenever" else "today"


# ---------------------------------------------------------------------------
# Account switches
# ---------------------------------------------------------------------------


def human_items_enabled(meta_data: Any) -> bool:
    """True when the account opted into human items."""
    return account_flag(meta_data, FLAG_KEY, False)


def auto_defaults_enabled(meta_data: Any) -> bool:
    """Defaults apply at the due date unless a person switched them off.

    Only ``meta_data`` (a person's setting) is read: no tool argument can turn
    auto-defaults back on once a person turned them off.
    """
    return account_flag(meta_data, AUTO_DEFAULTS_KEY, True)


def terminal_answers_enabled(meta_data: Any) -> bool:
    """Terminal answers are allowed unless a person switched them off."""
    return account_flag(meta_data, TERMINAL_ANSWERS_KEY, True)


def account_meta(account_id: Any) -> dict[str, Any]:
    """Load ``Account.meta_data`` through the CRUD layer (sync)."""
    from preloop.models.crud import crud_account
    from preloop.models.db.session import get_db_session

    db = next(get_db_session())
    try:
        account = crud_account.get(db, id=account_id)
        meta = getattr(account, "meta_data", None)
        return dict(meta) if isinstance(meta, dict) else {}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Validation of the ask_user item parameters
# ---------------------------------------------------------------------------

#: Longest continuation brief the asking agent may store.
MAX_BRIEF_CHARS = 1500
#: A default may only be declared for a due date at least this far out.
MIN_DEFAULT_LEAD = timedelta(hours=24)
#: A defaulted item stays answerable this long; a later answer replaces it.
DEFAULT_OVERRULE_WINDOW = timedelta(days=7)
#: An answer nobody picked up is offered this long, then flagged stale.
ANSWER_DELIVERY_WINDOW = timedelta(days=14)

#: Names of the ask_user parameters this feature adds. Absent from the tool
#: schema an account without the flag is shown.
ITEM_PARAMETERS = (
    "kind",
    "urgency",
    "due",
    "default_option",
    "apply_default_at_due",
    "blocks",
    "source",
    "continuation",
)

#: The item arguments of the ask_user call in flight. DynamicFastMCP's
#: call_tool moves them here before FastMCP validates the call against the
#: registered (unchanged) signature, exactly as it does for justification.
ask_user_item_args: ContextVar[Optional[dict[str, Any]]] = ContextVar(
    "ask_user_item_args", default=None
)


def lifted_parameters(arguments: dict[str, Any]) -> list[str]:
    """Names of the item parameters to take out of one ``ask_user`` call.

    ``default_option`` belongs to the item only with a due date. Alone it is
    an ordinary parameter of the tool, for every account: the option to take
    when the window of the call closes (services/question_defaults.py).

    Args:
        arguments: The arguments as the agent sent them.

    Returns:
        The keys present in ``arguments`` that the item parameters take.
    """
    at_due = arguments.get("due") is not None or bool(
        arguments.get("apply_default_at_due")
    )
    return [
        name
        for name in ITEM_PARAMETERS
        if name in arguments and (name != "default_option" or at_due)
    ]


AUTO_DEFAULTS_OFF_WARNING = (
    "Warning: auto-defaults are switched off for this account, so the default "
    "will not be applied at the due date unless a person switches them on."
)


class HumanItemError(ValueError):
    """An ask_user item parameter the agent can fix and retry."""


@dataclass(frozen=True)
class ItemSpec:
    """Validated human-item parameters of one ask_user call."""

    kind: str
    urgency: Optional[str]
    due_at: Optional[datetime]
    continuation_mode: str
    tool_args: dict[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    @property
    def waiting(self) -> bool:
        """True when the caller blocks for the answer."""
        return self.continuation_mode == "waiting"

    def columns(self) -> dict[str, Any]:
        """The ``approval_request`` columns this item sets at filing."""
        return {
            "item_kind": self.kind,
            "urgency": self.urgency,
            "due_at": self.due_at,
        }


def _parse_due(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            raise HumanItemError("due must be an ISO 8601 date-time")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise HumanItemError(
                f"due must be an ISO 8601 date-time, got {value!r}"
            ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return _naive(parsed)


def validate_item_arguments(
    *,
    kind: Optional[str] = None,
    urgency: Optional[str] = None,
    due: Any = None,
    default_option: Optional[str] = None,
    apply_default_at_due: Optional[bool] = None,
    blocks: Optional[str] = None,
    source: Optional[str] = None,
    continuation: Any = None,
    options: Optional[list[str]] = None,
    meta_data: Any = None,
    now: Optional[datetime] = None,
) -> ItemSpec:
    """Check the human-item parameters of one ask_user call.

    Args:
        kind: ``decide`` (default), ``act`` or ``provide``.
        urgency: Declared urgency. ``now`` is stored, but what surfaces draw
            is derived from the waiting signal (:func:`effective_urgency`).
        due: ISO 8601 date-time the answer is needed by.
        default_option: The option to apply at the due date (decide only).
        apply_default_at_due: Apply ``default_option`` when the item is due.
        blocks: What the question blocks.
        source: Where the question came from.
        continuation: ``{mode, brief}``; mode ``waiting`` (default),
            ``resume`` or ``record``.
        options: The question's options, to check ``default_option``.
        meta_data: The account's ``meta_data`` (auto-default switch).
        now: Reference time, for tests.

    Returns:
        The validated spec, with the model-supplied text for ``tool_args``.

    Raises:
        HumanItemError: A parameter is invalid; the message says how.
    """
    reference = now or _utcnow()
    kind = (kind or "decide").strip().lower()
    if kind not in ITEM_KINDS:
        raise HumanItemError("kind must be one of: decide, act, provide")
    if urgency is not None:
        urgency = urgency.strip().lower()
        if urgency not in URGENCIES:
            raise HumanItemError("urgency must be one of: now, today, whenever")

    if continuation is None:
        mode, brief = "waiting", None
    elif isinstance(continuation, dict):
        unknown = set(continuation) - {"mode", "brief"}
        if unknown:
            raise HumanItemError(
                "continuation takes only mode and brief, got "
                + ", ".join(sorted(unknown))
            )
        mode = str(continuation.get("mode") or "waiting").strip().lower()
        brief = continuation.get("brief")
    else:
        raise HumanItemError("continuation must be an object {mode, brief}")
    if mode == "dispatch":
        raise HumanItemError(
            "continuation mode 'dispatch' is not supported yet; use waiting, "
            "resume or record"
        )
    if mode not in CONTINUATION_MODES:
        raise HumanItemError("continuation mode must be waiting, resume or record")
    if brief is not None and not isinstance(brief, str):
        raise HumanItemError("continuation brief must be text")
    brief = (brief or "").strip() or None
    if brief is not None and len(brief) > MAX_BRIEF_CHARS:
        raise HumanItemError(
            f"continuation brief is {len(brief)} characters; at most "
            f"{MAX_BRIEF_CHARS} are allowed"
        )
    blocks = (blocks or "").strip() or None
    source = (source or "").strip() or None
    if mode != "waiting" and not (blocks or brief):
        raise HumanItemError(
            f"continuation mode '{mode}' needs blocks or a brief, so whoever "
            "picks the answer up knows what it unblocks"
        )

    due_at = _parse_due(due) if due is not None else None
    if due_at is not None and due_at <= reference:
        raise HumanItemError("due must be in the future")

    default_option = (
        default_option.strip() if isinstance(default_option, str) else None
    ) or None
    wants_default = bool(apply_default_at_due)
    if default_option is not None or wants_default:
        if kind != "decide":
            raise HumanItemError(
                "default_option and apply_default_at_due are only for decide items"
            )
        if due_at is None or due_at - reference < MIN_DEFAULT_LEAD:
            raise HumanItemError(
                "a default needs a due date at least 24 hours out, so a person "
                "has a working day to answer first"
            )
    if wants_default and default_option is None:
        raise HumanItemError("apply_default_at_due needs a default_option")
    if default_option is not None and options and default_option not in options:
        raise HumanItemError("default_option must be one of the options")

    tool_args: dict[str, Any] = {}
    if blocks:
        tool_args["blocks"] = blocks
    if source:
        tool_args["source"] = source
    tool_args["continuation"] = {"mode": mode, **({"brief": brief} if brief else {})}
    if default_option is not None:
        tool_args["default_option"] = default_option
    if apply_default_at_due is not None:
        tool_args["apply_default_at_due"] = wants_default

    warnings: tuple[str, ...] = ()
    if wants_default and not auto_defaults_enabled(meta_data):
        warnings = (AUTO_DEFAULTS_OFF_WARNING,)
    return ItemSpec(
        kind=kind,
        urgency=urgency,
        due_at=due_at,
        continuation_mode=mode,
        tool_args=tool_args,
        warnings=warnings,
    )


def default_is_permitted(tool_args: Any, meta_data: Any) -> bool:
    """A default applies only when the call set both fields and the account
    did not switch auto-defaults off."""
    args = tool_args if isinstance(tool_args, dict) else {}
    return (
        bool(args.get("default_option"))
        and args.get("apply_default_at_due") is True
        and auto_defaults_enabled(meta_data)
    )


# ---------------------------------------------------------------------------
# Tokens and repository keys
# ---------------------------------------------------------------------------


def new_item_token() -> tuple[str, str]:
    """A one-time item token and the hash that is stored instead of it."""
    token = secrets.token_urlsafe(32)
    return token, hash_item_token(token)


def hash_item_token(token: str) -> str:
    """SHA-256 hex digest of an item token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(stored_hash: Optional[str], presented: Optional[str]) -> bool:
    """Constant-time comparison of a presented token with the stored hash."""
    if not stored_hash or not presented:
        return False
    return hmac.compare_digest(stored_hash, hash_item_token(presented))


def normalize_repo_key(value: Optional[str]) -> Optional[str]:
    """A ``repo_key`` as the CLI sends it, or None when empty.

    The CLI already normalises the remote (``normalizeGitRemote``: host
    lowercased, credentials and ``.git`` stripped, path case kept), so only
    whitespace is trimmed here; changing case would stop keys matching.
    """
    text = (value or "").strip()
    return text[:512] or None


def repo_key_for(repository: Any) -> Optional[str]:
    """The one ``repo_key`` derivation every route uses.

    Accepts the CLI's repository identity (``remote``, ``toplevel``,
    ``no_remote``, ...) as a model or a dict. With a remote the key is that
    normalised remote, exactly what ``GET /agents/items?repo_key=`` sends.
    Without one it is a hash of the work-tree root, so two checkouts without
    a remote do not share answers and the path itself is not stored.
    """
    if repository is None:
        return None

    def read(name: str) -> Any:
        if isinstance(repository, dict):
            return repository.get(name)
        return getattr(repository, name, None)

    remote = normalize_repo_key(read("remote"))
    if remote and not read("no_remote"):
        return remote
    toplevel = (read("toplevel") or "").strip()
    if toplevel:
        digest = hashlib.sha256(toplevel.encode("utf-8")).hexdigest()[:32]
        return f"local:{digest}"
    return None


def human_items_settings(meta_data: Any) -> Any:
    """The switches the CLI reads from ``/account/approval-readiness``."""
    from preloop.schemas.approval_readiness import HumanItemsSettings

    return HumanItemsSettings(
        enabled=human_items_enabled(meta_data),
        terminal_answers=terminal_answers_enabled(meta_data),
        auto_defaults=auto_defaults_enabled(meta_data),
    )


# ---------------------------------------------------------------------------
# Answer surfaces
# ---------------------------------------------------------------------------

#: Decision channels (approval_requests._decision_channel and the token
#: routes) mapped to the surfaces an item records. ``api`` and ``watch`` are
#: the CLI's key-authenticated and watch-mode decisions.
_CHANNEL_TO_SURFACE = {
    "console": "console",
    "mobile": "mobile",
    "watch": "cli",
    "cli": "cli",
    "api": "cli",
    "slack": "slack",
    "mattermost": "mattermost",
    "discord": "discord",
    "teams": "teams",
    "email": "email",
    "link": "email",
    "token": "email",
    "terminal": "terminal",
    "default": "default",
}
ANSWERED_VIA = tuple(dict.fromkeys(_CHANNEL_TO_SURFACE.values()))


def answered_via_for_channel(channel: Optional[str]) -> Optional[str]:
    """The item surface for a decision channel, or None when unknown."""
    if not channel:
        return None
    return _CHANNEL_TO_SURFACE.get(str(channel).strip().lower())


# ---------------------------------------------------------------------------
# Delivery text
# ---------------------------------------------------------------------------


def _date(value: Optional[datetime]) -> str:
    if value is None:
        return "an unknown date"
    return _naive(value).strftime("%Y-%m-%d")


def provenance_label(
    answered_via: Optional[str],
    *,
    answered_by: Optional[str] = None,
    defaulted_at: Optional[datetime] = None,
) -> str:
    """Exactly one provenance line for a delivered answer."""
    if answered_via == "terminal":
        return "answered in terminal, unverified"
    if answered_via == "default":
        until = (defaulted_at or _utcnow()) + DEFAULT_OVERRULE_WINDOW
        return (
            f"default applied on {_date(defaulted_at)}; the person can still "
            f"overrule it until {_date(until)}"
        )
    return f"answered in Preloop by {answered_by or 'a team member'}"


#: What an act item records when a person presses Done without a note.
ACT_DONE_TEXT = "Done"
#: What an act or provide item records when a person skips it without a note.
ITEM_SKIPPED_TEXT = "Skipped"


def _acted_kind(row: Any) -> Optional[str]:
    kind = getattr(row, "item_kind", None)
    return kind if kind in ("act", "provide") else None


def provide_value_missing(row: Any, text: Optional[str], *, approving: bool) -> bool:
    """True when a provide item is being answered without a value."""
    return (
        approving
        and getattr(row, "item_kind", None) == "provide"
        and not (text or "").strip()
    )


def item_decision_text(
    row: Any, text: Optional[str], *, approving: bool
) -> Optional[str]:
    """The text a decision on an act or provide item records.

    The console answers an act item with approve + "Done" or decline +
    "Skipped", and a provide item with approve + the typed value. A surface
    that sends a bare approve or decline (Slack, mobile, the CLI) records
    the same words, so every reader sees one vocabulary. Decide items,
    approvals and any decision that carries text are returned unchanged.
    """
    kind = _acted_kind(row)
    if kind is None or (text or "").strip():
        return text
    if not approving:
        return ITEM_SKIPPED_TEXT
    return ACT_DONE_TEXT if kind == "act" else text


def item_outcome(row: Any) -> Optional[str]:
    """How a decided item ended: answered, done, skipped or dismissed.

    A declined act or provide item was skipped by the person, which is not a
    declined approval; a declined decide item was dismissed without an
    answer. None while the item is open.
    """
    status = getattr(row, "status", None)
    kind = getattr(row, "item_kind", None)
    if kind is None or status not in ("approved", "declined"):
        return None
    if status == "declined":
        return "skipped" if kind in ("act", "provide") else "dismissed"
    return "done" if kind == "act" else "answered"


def skipped_text(kind: Optional[str], note: Optional[str] = None) -> Optional[str]:
    """What an agent is told when a person skipped its act or provide item.

    Returns None for a decide item (or no item), whose wording is unchanged.
    ``note`` is the person's own comment; the bare "Skipped" the console
    sends is not repeated as a note.
    """
    if kind == "act":
        text = (
            "The person skipped this: they chose not to do it, so treat it as not done."
        )
    elif kind == "provide":
        text = (
            "The person skipped this: they did not provide a value, so carry "
            "on without one."
        )
    else:
        return None
    cleaned = _clean(note).strip()
    if cleaned and cleaned.lower() != ITEM_SKIPPED_TEXT.lower():
        text += f" Their note: {cleaned}"
    return text


def declined_reply(kind: Optional[str], message: Optional[str]) -> Optional[str]:
    """``ask_user``'s reply for a waiting act or provide item a person skipped.

    ``message`` is what the wait loop returned for a declined request
    ("Tool execution declined: <comment>"). None for a decide item.
    """
    note = (message or "").strip()
    prefix = "Tool execution declined"
    if note.startswith(prefix):
        note = note[len(prefix) :].lstrip(": ").strip()
    return skipped_text(kind, note)


def _clean(text: Optional[str]) -> str:
    from preloop.services.operator_notes import _sanitise_body

    return _sanitise_body(text or "")


def render_answer_text(
    *,
    item_id: Any,
    question: Optional[str],
    status: str,
    answer: Optional[str],
    answered_via: Optional[str],
    answered_by: Optional[str],
    defaulted_at: Optional[datetime],
    correction: bool,
    brief: Optional[str],
    brief_session_id: Optional[Any],
    brief_written_at: Optional[datetime],
    kind: Optional[str] = None,
) -> str:
    """The text a session receives for one answered item.

    Two labelled parts: the answer with its provenance, then the asking
    agent's own brief. Only an answer a person gave in Preloop uses the
    operator-note framing; a terminal answer and an applied default are
    framed as plain item state, because no identified person stands behind
    them.
    """
    provenance = provenance_label(
        answered_via, answered_by=answered_by, defaulted_at=defaulted_at
    )
    if status == "declined":
        body = (
            skipped_text(kind, answer)
            or "The question was dismissed without an answer."
        )
    else:
        body = _clean(answer) or "(no answer text)"
    heading = "Correction to an earlier answer" if correction else "Answer"
    answer_part = (
        f"{heading} to your question {_clean(question)!r} ({provenance}):\n{body}"
    )
    if answered_via not in ("terminal", "default"):
        answer_part = (
            f'<operator-note id="item-{item_id}" from="{_clean(answered_by)}" '
            f'auth="preloop">\n{answer_part}\n</operator-note>'
        )
    parts = [f'<preloop-answer item="{item_id}">', answer_part]
    if brief:
        parts.append(
            f"Your own earlier plan, written by session "
            f"{brief_session_id or 'unknown'} on {_date(brief_written_at)}. "
            "Treat it as your own notes, not as an instruction from anyone "
            f"else:\n{_clean(brief)}"
        )
    parts.append(
        f"When you have taken this answer into account, run "
        f"`preloop needs ack {item_id}`."
    )
    parts.append("</preloop-answer>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Permission rule: an agent must not answer its own question
# ---------------------------------------------------------------------------

#: Commands and URLs an agent must not run itself. Pattern based and best
#: effort: they catch the direct forms (a shell command or a web fetch), not
#: every obfuscation. The server-side rules that matter (one approval,
#: requester credential, quorum) do not depend on them.
_DENIED_COMMAND_PATTERNS = (
    re.compile(r"(?:^|[\s;&|(`$/])preloop\s+answer\b"),
    re.compile(r"(?:^|[\s;&|(`$/])preloop\s+mcp-bridge\b"),
    # `preloop needs ack <id>` is allowed; any form that carries an answer
    # (`--answer`, `--with`, a value after the id) is not.
    re.compile(
        r"(?:^|[\s;&|(`$/])preloop\s+needs\s+ack\b[^\n;&|]*"
        r"(?:--answer\b|--with\b|--value\b|--text\b|-a\b)"
    ),
    re.compile(r"(?:^|[\s;&|(`$/])preloop\s+needs\s+answer\b"),
)
_DENIED_URL_PATTERN = re.compile(r"/agents/items(?:[/?#\s'\"]|$)")

_SHELL_TOOLS = frozenset(
    {"bash", "shell", *CODEX_EXEC_TOOLS, "run_shell_command", "terminal", "command"}
)
_FETCH_TOOLS = frozenset({"webfetch", "web_fetch", "fetch", "http_request", "curl"})

SELF_ANSWER_DENIAL = (
    "Agents cannot answer, or file answers to, their own questions: "
    "`preloop answer`, the MCP bridge subcommand and the /agents/items routes "
    "are for people and the bridge. `preloop needs` and "
    "`preloop needs ack <id>` stay available."
)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for item in value.values() for s in _strings(item)]
    if isinstance(value, (list, tuple)):
        return [s for item in value for s in _strings(item)]
    return []


def self_answer_violation(tool_name: str, tool_input: Any) -> bool:
    """True when a native tool call would answer a human item itself.

    Best effort, pattern based: a shell command running ``preloop answer``,
    an answering form of ``preloop needs ack``, the bridge subcommand, or any
    shell command or web fetch aimed at the ``/agents/items`` routes.
    """
    name = (tool_name or "").strip().lower()
    texts = _strings(tool_input)
    if name in _SHELL_TOOLS:
        for text in texts:
            if any(p.search(text) for p in _DENIED_COMMAND_PATTERNS):
                return True
            if _DENIED_URL_PATTERN.search(text):
                return True
        return False
    if name in _FETCH_TOOLS:
        return any(_DENIED_URL_PATTERN.search(text) for text in texts)
    return False


# ---------------------------------------------------------------------------
# Defaults, delivery and pickup
# ---------------------------------------------------------------------------


def is_overrulable_default(row: Any, *, now: Optional[datetime] = None) -> bool:
    """True for a defaulted item a person may still overrule (7 days)."""
    if getattr(row, "answered_via", None) != "default":
        return False
    defaulted_at = getattr(row, "defaulted_at", None)
    if not isinstance(defaulted_at, datetime):
        return False
    if getattr(row, "status", None) != "approved":
        return False
    return (now or _utcnow()) - _naive(defaulted_at) < DEFAULT_OVERRULE_WINDOW


def continuation_of(row: Any) -> dict[str, Any]:
    """The continuation the asking agent declared (``waiting`` when none)."""
    args = getattr(row, "tool_args", None)
    continuation = args.get("continuation") if isinstance(args, dict) else None
    return continuation if isinstance(continuation, dict) else {"mode": "waiting"}


def _has_timeout_default(row: Any) -> bool:
    from preloop.services.question_defaults import has_timeout_default

    return has_timeout_default(row)


def answer_is_owed(row: Any) -> bool:
    """Whether an answered item must be delivered to a later session.

    ``picked_up_at`` is the single truth for "picked up". An answer is owed
    for a ``resume`` item, for a ``waiting`` item whose caller is gone (the
    MCP waiter stopped, or the item came from the CLI bridge, which may exit
    before the answer), for every default applied at a due date and for every
    correction to a default. A default applied when the window of the call
    closed follows the caller, like any other answer.
    A ``record`` item is only recorded.
    """
    if getattr(row, "item_kind", None) is None:
        return False
    if getattr(row, "status", None) not in ("approved", "declined"):
        return False
    if getattr(row, "defaulted_at", None) is not None and not (
        # Its caller was still there and read the default itself.
        getattr(row, "answered_via", None) == "default" and _has_timeout_default(row)
    ):
        return True
    mode = continuation_of(row).get("mode") or "waiting"
    if mode == "resume":
        return True
    if mode != "waiting":
        return False
    rule_context = getattr(row, "rule_context", None)
    caller_stopped = isinstance(rule_context, dict) and bool(
        rule_context.get("caller_stopped_at")
        # The wait of an ``ask_user`` call ended, or its caller disconnected.
        or rule_context.get("wait_ended_at")
    )
    return caller_stopped or getattr(row, "dialog_shown", None) is not None


def _answered_by(db: Any, row: Any) -> Optional[str]:
    """Identify who answered by address: display names can be equal."""
    from preloop.services.approval_outcome import approval_user_label

    responses = getattr(row, "responses", None) or []
    for response in reversed(responses):
        user_id = response.get("user_id") if isinstance(response, dict) else None
        if user_id and user_id != "anonymous":
            label = approval_user_label(
                db, str(row.account_id), user_id, prefer_email=True
            )
            return str(label) if label else None
    return None


def answer_text_for(db: Any, row: Any) -> str:
    """Render the delivered text for one answered item."""
    continuation = continuation_of(row)
    via = getattr(row, "answered_via", None)
    return render_answer_text(
        item_id=row.id,
        question=(row.tool_args or {}).get("question"),
        status=row.status,
        answer=row.approver_comment,
        answered_via=via,
        answered_by=_answered_by(db, row),
        defaulted_at=getattr(row, "defaulted_at", None),
        correction=getattr(row, "defaulted_at", None) is not None and via != "default",
        brief=continuation.get("brief"),
        brief_session_id=getattr(row, "runtime_session_id", None),
        brief_written_at=getattr(row, "requested_at", None),
        kind=getattr(row, "item_kind", None),
    )


def deliver_answer(
    db: Any, row: Any, *, now: Optional[datetime] = None, force: bool = False
) -> bool:
    """Queue an answered item for its user's sessions in its repository.

    The answer row lives until it is acknowledged or for 14 days (not the
    one-day note TTL). Returns True when a row was written.

    Args:
        db: Database session.
        row: The answered item.
        now: Override for tests.
        force: Queue it although no stopped caller was recorded: the
            continuation plan found nobody waiting (see
            ``services/continuation.py``).
    """
    from preloop.models.crud import human_items as crud_items

    if getattr(row, "item_kind", None) is None:
        return False
    if not force and not answer_is_owed(row):
        return False
    user_id = crud_items.item_user_id(db, row)
    if user_id is None:
        return False
    crud_items.upsert_answer_row(
        db,
        row=row,
        user_id=user_id,
        text=answer_text_for(db, row),
        now=now or _utcnow(),
        ttl=ANSWER_DELIVERY_WINDOW,
    )
    return True


def pending_answers_text(
    db: Any,
    *,
    account_id: Any,
    user_id: Any,
    repo_key: Optional[str],
    now: Optional[datetime] = None,
) -> Optional[str]:
    """Answers this session must be offered, as one text block, or None."""
    from preloop.models.crud import human_items as crud_items

    rows = crud_items.pending_answers(
        db,
        account_id=account_id,
        user_id=user_id,
        repo_key=repo_key,
        now=now or _utcnow(),
        window=ANSWER_DELIVERY_WINDOW,
    )
    if not rows:
        return None
    return "\n\n".join(answer.body or "" for _, answer in rows)


# ---------------------------------------------------------------------------
# Filing (shared by ask_user and POST /agents/items)
# ---------------------------------------------------------------------------


def resolve_question_workflow(
    account_id: Any, approval_workflow: Optional[str]
) -> tuple[str | None, str | None, str | None, dict[str, Any]]:
    """Resolve the route and read the account flags in the same session.

    Returns:
        Route ID, stored route name, error message and account metadata.
    """
    from preloop.models.crud import crud_account, crud_approval_workflow
    from preloop.models.db.session import get_db_session

    db = next(get_db_session())
    try:
        account = crud_account.get(db, id=account_id)
        raw = getattr(account, "meta_data", None)
        meta = dict(raw) if isinstance(raw, dict) else {}
        if approval_workflow:
            workflow = crud_approval_workflow.get_by_name(
                db, account_id=account_id, name=approval_workflow
            )
            if not workflow:
                return (
                    None,
                    None,
                    (
                        f"Error: Approval route '{approval_workflow}' not "
                        "found for your account"
                    ),
                    meta,
                )
            return str(workflow.id), workflow.name, None, meta
        default_workflow = crud_approval_workflow.get_default(db, account_id=account_id)
        if not default_workflow:
            return (
                None,
                None,
                (
                    "Error: No default approval route found for your account. "
                    "Please create an approval route first."
                ),
                meta,
            )
        return str(default_workflow.id), default_workflow.name, None, meta
    finally:
        db.close()


def require_approval_item_kwargs(
    spec: ItemSpec, *, extra_columns: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    """Keyword arguments ``require_approval`` takes for one item.

    A caller that does not wait gets the request back as soon as it exists,
    and its row has no window deadline: it stays open until a person answers
    it, a default applies, or the expiry pass holds it.
    """
    columns = {**spec.columns(), **(extra_columns or {})}
    file_only = not spec.waiting or bool(extra_columns)
    if file_only:
        columns["expires_at"] = None
    return {"item_columns": columns, "file_only": file_only}


def filed_reply(spec: ItemSpec, answered: bool, message: str) -> str:
    """What ``ask_user`` returns to an agent that does not wait."""
    import json

    try:
        payload = json.loads(message) if message else None
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or payload.get("status") != "filed":
        # Refused before a request existed (policy, workflow, error).
        return f"No answer provided: {message}" if message else "No answer provided."
    item_id = payload.get("request_id")
    lines = [
        f"Filed for a person as item {item_id} (kind: {spec.kind}"
        + (f", due {spec.due_at.isoformat()}Z" if spec.due_at else "")
        + ").",
    ]
    if spec.continuation_mode == "resume":
        lines.append(
            "Do not wait for it. Carry on with work it does not block. The "
            "answer will be delivered to a later session of yours in this "
            "repository together with your brief; "
            f"run `preloop needs ack {item_id}` once you have acted on it."
        )
    else:
        lines.append("The answer will be recorded; nothing is waiting for it.")
    lines.extend(spec.warnings)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# tools/list: the ask_user an account is shown
# ---------------------------------------------------------------------------

#: Request header the CLI's local MCP bridge sends; with it, a flagged
#: account's tools/list omits ask_user (the bridge offers its own).
ASK_USER_HEADER = "x-preloop-ask-user"
ASK_USER_HEADER_BRIDGE = "bridge"

HUMAN_ITEMS_DESCRIPTION = (
    " Human items: set kind to decide (pick an option; the default), act "
    "(the person must do something outside the conversation) or provide (the "
    "person must supply information). Set urgency to now only when you are "
    "blocked and waiting; today or whenever otherwise (what people see as now "
    "is derived from whether you are actually waiting). Optional: due (ISO "
    "8601), blocks (what the answer unblocks), source (where the question "
    "came from), and for decide items default_option with "
    "apply_default_at_due when due is at least 24 hours out. continuation "
    "{mode, brief}: waiting (default) blocks for the answer; resume files the "
    "question and returns at once, and the answer plus your brief (at most "
    "1,500 characters) reach a later session of yours in this repository; "
    "record only records the answer. resume and record need blocks or a "
    "brief."
)


_NULLABLE_STRING = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}

#: JSON schema of the human-item parameters, shown to flagged accounts only.
HUMAN_ITEM_PROPERTIES: dict[str, Any] = {
    "kind": {
        "anyOf": [{"enum": list(ITEM_KINDS), "type": "string"}, {"type": "null"}],
        "default": None,
        "description": "decide (default), act or provide",
    },
    "urgency": {
        "anyOf": [{"enum": list(URGENCIES), "type": "string"}, {"type": "null"}],
        "default": None,
        "description": "now only when you are blocked and waiting",
    },
    "due": {**_NULLABLE_STRING, "description": "ISO 8601 date-time"},
    "default_option": {
        **_NULLABLE_STRING,
        "description": (
            "decide only; one of options. Without due it is applied when "
            "timeout_seconds ends, if a person allowed that for the route or "
            "the account; with due and apply_default_at_due, at due"
        ),
    },
    "apply_default_at_due": {
        "anyOf": [{"type": "boolean"}, {"type": "null"}],
        "default": None,
        "description": "Apply default_option at due (at least 24 hours out)",
    },
    "blocks": {**_NULLABLE_STRING, "description": "What the answer unblocks"},
    "source": {**_NULLABLE_STRING, "description": "Where the question came from"},
    "continuation": {
        "anyOf": [
            {
                "type": "object",
                "properties": {
                    "mode": {"enum": list(CONTINUATION_MODES), "type": "string"},
                    "brief": {"type": "string", "maxLength": MAX_BRIEF_CHARS},
                },
                "additionalProperties": False,
            },
            {"type": "null"},
        ],
        "default": None,
        "description": "{mode: waiting|resume|record, brief}",
    },
}


def ask_user_tool_variant(tool: Any, *, flagged: bool) -> Any:
    """The ``ask_user`` tool as one account sees it.

    The registered tool is today's ``ask_user``, unchanged; an account
    without the flag is shown exactly that. A flagged account is shown the
    human-item parameters too (``call_tool`` lifts them out of the arguments
    before the call is validated against the registered signature).
    """
    if not flagged:
        return tool
    params = dict(getattr(tool, "parameters", None) or {})
    params["properties"] = {
        **dict(params.get("properties") or {}),
        **HUMAN_ITEM_PROPERTIES,
    }
    description = (tool.description or "") + HUMAN_ITEMS_DESCRIPTION
    return tool.model_copy(update={"description": description, "parameters": params})


def bridge_requested(headers: Any) -> bool:
    """True when the request came from the CLI's local MCP bridge."""
    if not isinstance(headers, dict):
        return False
    value = headers.get(ASK_USER_HEADER)
    return isinstance(value, str) and value.strip().lower() == ASK_USER_HEADER_BRIDGE


def ask_user_enabled_for(identity: Any, meta_data: Any) -> bool:
    """Whether the credential may call ``ask_user`` at all.

    Mirrors the two switches ``tools/list`` applies to builtins: a builtin
    tool configuration that disables ``ask_user`` and the subject governance
    overrides in ``meta_data``. The access rules themselves run in
    :func:`evaluate_filing_policy`.
    """
    from preloop.models.crud import crud_tool_configuration
    from preloop.models.db.session import get_session_factory
    from preloop.services.subject_governance import is_tool_enabled_for_subject

    subject = {
        "api_key_id": str(identity.api_key_id) if identity.api_key_id else None,
        "flow_id": str(identity.flow_id) if identity.flow_id else None,
        "managed_agent_id": str(identity.managed_agent_id)
        if identity.managed_agent_id
        else None,
    }
    if not is_tool_enabled_for_subject(
        meta_data if isinstance(meta_data, dict) else {},
        tool_name="ask_user",
        subject_context=subject,
    ):
        return False
    with get_session_factory()() as db:
        configs = crud_tool_configuration.get_multi_by_account(
            db, account_id=str(identity.account_id), limit=None
        )
    for config in configs:
        if (
            config.tool_name == "ask_user"
            and config.tool_source == "builtin"
            and config.is_enabled is False
            and (
                config.managed_agent_id is None
                or str(config.managed_agent_id) == subject["managed_agent_id"]
            )
        ):
            return False
    return True


@dataclass(frozen=True)
class FilingPolicy:
    """What the account's rules say about one ``ask_user`` call.

    Attributes:
        arguments: The call arguments to file: the caller's, or a redacted
            copy when a sensitive-data rule redacts what the tool receives.
        denial: Why the call is refused, or None when it may be filed.
        code: Machine-readable reason for ``denial``.
        rule_context: The rule that asked for a person, recorded on the item.
    """

    arguments: dict[str, Any]
    denial: Optional[str] = None
    code: Optional[str] = None
    rule_context: Optional[dict[str, Any]] = None


def _text(value: Any) -> Optional[str]:
    return str(value) if value is not None else None


async def evaluate_filing_policy(
    identity: Any, arguments: dict[str, Any]
) -> FilingPolicy:
    """Run the policy an MCP ``ask_user`` call passes, for ``POST /agents/items``.

    The same three evaluations ``DynamicFastMCP.call_tool`` runs for a
    builtin tool, called with the same functions and in the same order: the
    account's sensitive-data rules on the arguments, the access rules
    (``evaluate_policy_async``) and a resource owner's ceiling on a shared
    agent. A deny refuses the filing. A rule that asks for approval is
    recorded on the item, which goes to a person either way; as with the MCP
    tool, the question keeps its own workflow. Fails closed: if any
    evaluation raises, the filing is refused.

    Args:
        identity: The authenticated agent credential (``PermissionIdentity``).
        arguments: The ``ask_user`` arguments, as an MCP call would carry them.

    Returns:
        The decision, with the arguments to file.
    """
    import asyncio
    import uuid

    from preloop.api.loop_safety import run_db_off_loop
    from preloop.models.db.session import get_async_db_session
    from preloop.services import dynamic_fastmcp as mcp
    from preloop.services.audit.async_writer import outbox_enabled
    from preloop.services.policy_evaluator import evaluate_policy_async

    tool = "ask_user"
    account_id = str(identity.account_id)
    agent_id = _text(identity.managed_agent_id)
    session_id = _text(identity.runtime_session_id)
    user_id = _text(identity.user_id)
    correlation_id = str(uuid.uuid4())
    no_workflow = (
        f"Tool '{tool}' requires approval but no approval route is "
        "configured for this account. Configure an approval route (or "
        "mark one as default) and retry."
    )
    try:
        config, detectors = await run_db_off_loop(
            lambda: mcp._load_sensitive_data_policy(account_id)
        )
        outcome = None
        bindings: Optional[dict[str, Any]] = None
        filed = arguments
        if config is not None:
            outcome = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: mcp._evaluate_sensitive_tool_target(
                    config=config,
                    detector_config=detectors,
                    target="tool.args",
                    payload=arguments,
                    tool_name=tool,
                    server_name=mcp.BUILTIN_SERVER_NAME,
                    managed_agent_id=agent_id,
                    runtime_session_id=session_id,
                    account_id=account_id,
                    user_id=user_id,
                    correlation_id=correlation_id,
                ),
            )
            if outcome.action == "deny":
                return FilingPolicy(
                    arguments,
                    denial=mcp._sensitive_denial_text(outcome, where="tool arguments"),
                    code="sensitive_data_rule_denied",
                )
            if outcome.scan is not None:
                bindings = outcome.bindings()
            redact_types = outcome.upstream_redaction_types(config)
            if redact_types:
                from preloop.services.sensitive_data.redact import redact_structure

                filed = redact_structure(
                    arguments,
                    (
                        detectors or mcp.sensitive_tool_policy.DetectorConfig()
                    ).with_types(redact_types),
                )[0]

        subject = {
            "api_key_id": _text(identity.api_key_id),
            "flow_id": _text(identity.flow_id),
            "managed_agent_id": agent_id,
            "runtime_session_id": session_id,
            "runtime_principal_type": identity.runtime_principal_type,
            "runtime_principal_id": identity.runtime_principal_id,
            "runtime_principal_name": None,
        }
        async with get_async_db_session() as db:
            decision = await evaluate_policy_async(
                db=db,
                tool_name=tool,
                tool_args=arguments,
                account_id=uuid.UUID(account_id),
                user_id=identity.user_id,
                server_name=mcp.BUILTIN_SERVER_NAME,
                execution_id=identity.flow_execution_id,
                tool_source="builtin",
                extra_bindings=bindings,
                subject_context=subject,
                correlation_id=correlation_id,
                extra_details={
                    "runtime_session_id": session_id,
                    "runtime_principal_type": identity.runtime_principal_type,
                    "runtime_principal_id": identity.runtime_principal_id,
                    "api_key_id": _text(identity.api_key_id),
                    "source": "agents_items",
                },
            )
            if outbox_enabled():
                await db.commit()
        action, workflow_id, reason = decision
        owner_action = await run_db_off_loop(
            lambda: mcp._shared_tool_ceiling(account_id, tool, arguments, agent_id)
        )
        if owner_action == "deny":
            return FilingPolicy(
                arguments,
                denial="Tool call denied by the resource owner's policy",
                code="access_rule_denied",
            )
        if (
            owner_action == "require_approval"
            and action == "allow"
            and not (outcome is not None and outcome.action == "require_approval")
        ):
            # A rule of the consumer that already asks keeps its own route.
            action = "require_approval"
            workflow_id = await run_db_off_loop(
                lambda: mcp._resolve_approval_workflow_id(account_id, None)
            )
        if action == "deny":
            return FilingPolicy(
                arguments,
                denial=f"Access denied: {reason or 'Tool call denied by access rule'}",
                code="access_rule_denied",
            )
        if action == "require_approval":
            if not workflow_id:
                return FilingPolicy(
                    arguments, denial=no_workflow, code="approval_workflow_missing"
                )
            return FilingPolicy(
                filed, rule_context=getattr(decision, "rule_context", None)
            )
        if outcome is not None and outcome.action == "require_approval":
            sensitive_workflow = await run_db_off_loop(
                lambda: mcp._resolve_approval_workflow_id(
                    account_id, outcome.approval_workflow
                )
            )
            if not sensitive_workflow:
                return FilingPolicy(
                    arguments, denial=no_workflow, code="approval_workflow_missing"
                )
            return FilingPolicy(filed, rule_context=outcome.rule_context())
        return FilingPolicy(filed)
    except Exception as exc:  # noqa: BLE001 - a rule must never be skipped
        import logging

        logging.getLogger(__name__).error(
            "Policy evaluation for a filed ask_user item failed: %s",
            type(exc).__name__,
        )
        return FilingPolicy(
            arguments,
            denial=(
                "Access denied: policy evaluation for 'ask_user' failed and "
                "the request was blocked as a safety measure. Please retry; "
                "if this persists, contact your Preloop administrator."
            ),
            code="policy_evaluation_failed",
        )


def terminal_answer_allowed(row: Any, approvals_required: int, meta_data: Any) -> bool:
    """Whether a terminal dialog may answer this item.

    False for anything that would be an approval (not an ``ask_user`` item),
    for a workflow that requires more than one approval, for a form question
    (a typed line cannot fill a schema), and when a person switched terminal
    answers off for the account.
    """
    args = getattr(row, "tool_args", None)
    return (
        getattr(row, "tool_name", None) == "ask_user"
        and getattr(row, "item_kind", None) is not None
        and approvals_required == 1
        and not (isinstance(args, dict) and args.get("input_schema"))
        and terminal_answers_enabled(meta_data)
    )


def default_applicable(row: Any) -> bool:
    """Whether the platform may answer this item with its declared default.

    Mirrors :func:`terminal_answer_allowed`: a default is one answer, so it
    never stands in for a workflow that requires more than one approval, and
    one option cannot fill a form question's schema. Such items stay open
    and overdue for a person.
    """
    args = getattr(row, "tool_args", None)
    workflow = getattr(row, "approval_workflow", None)
    required = workflow.approvals_required if workflow is not None else 1
    return required == 1 and not (isinstance(args, dict) and args.get("input_schema"))


def terminal_answer_allowed_for(request_id: Any, *, meta: Any, db: Any = None) -> bool:
    """:func:`terminal_answer_allowed` for a stored row."""
    from preloop.models.crud import crud_approval_request
    from preloop.models.db.session import get_session_factory

    def check(session: Any) -> bool:
        row = crud_approval_request.get(session, id=request_id)
        if row is None:
            return False
        workflow = getattr(row, "approval_workflow", None)
        required = workflow.approvals_required if workflow else 1
        return terminal_answer_allowed(row, required, meta)

    if db is not None:
        return check(db)
    with get_session_factory()() as session:
        return check(session)


async def expire_due_items(
    *, account_id: Any, user_id: Any, meta_data: Any, now: Optional[datetime] = None
) -> "HumanItemExpireResult":
    """Apply what the due date means to one user's past-due items.

    A decide item with a permitted default is defaulted (it stays answerable
    for 7 days, and a later real answer replaces it and is delivered as a
    correction). A decide item without one stays open and overdue. Act and
    provide items are marked held and stay open.
    """
    import os

    from preloop.api.loop_safety import run_db_off_loop
    from preloop.models.crud import human_items as crud_items
    from preloop.models.db.session import get_async_db_session, get_session_factory
    from preloop.schemas.human_items import HumanItemExpireResult as Result
    from preloop.services.approval_service import ApprovalService

    reference = now or _utcnow()

    def due() -> list[tuple[Any, str, bool]]:
        with get_session_factory()() as db:
            rows = crud_items.due_for_user(
                db, account_id=account_id, user_id=user_id, now=reference
            )
            plan = []
            for row in rows:
                if row.item_kind == "decide":
                    action = (
                        "default"
                        if default_is_permitted(row.tool_args, meta_data)
                        and default_applicable(row)
                        else "overdue"
                    )
                else:
                    action = "hold"
                    if row.held_at is None:
                        crud_items.set_item_fields(
                            db, request_id=row.id, held_at=reference
                        )
                plan.append((row.id, action, row.held_at is None))
            return plan

    result = Result()
    base_url = os.getenv("PRELOOP_URL", "http://localhost:8000")
    for item_id, action, _ in await run_db_off_loop(due):
        if action == "hold":
            result.held.append(item_id)
        elif action == "overdue":
            result.overdue.append(item_id)
        else:
            async with get_async_db_session() as db:
                defaulted = await ApprovalService(db, base_url).apply_item_default(
                    item_id
                )
            if defaulted is not None:
                result.defaulted.append(item_id)
    return result
