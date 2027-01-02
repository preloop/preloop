"""Which hook commands are Preloop's own.

Onboarding writes hooks into agent settings. They count as approved without a
decision and need no risk check, so this decides what is trusted. A command is
Preloop's own only when all of it is one that Preloop writes: one program named
``preloop``, written the way an installer writes it, and one of the argument
lists below. Nothing may stand before, after or inside it.

The collector applies the same rules on the device
(``cli/internal/cmd/agents_preloop_hooks.go``). Both are tested against
``cli/internal/cmd/testdata/preloop-hook-commands.json``. An older collector
looks only at the first words, which is why the server reads the stored text.

What no text can show is which program stands at a path. ``USUAL`` places are
those the installers and the guide use; anything else is ``UNUSUAL``.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Optional

Place = Literal["usual", "unusual"]

#: Every argument list Preloop puts behind its own program in a hook file.
ARGUMENTS: frozenset[str] = frozenset(
    {
        # Claude Code.
        "agents permission-hook --source claude_code",
        "agents permission-hook --source claude_code --hook-event PermissionRequest",
        "agents permission-hook session --source claude_code",
        "agents permission-hook stop --source claude_code",
        "agents permission-hook session-end --source claude_code",
        "agents permission-hook activity --source claude_code",
        "agents subscription-sync",
        "agents subscription-sync --after-tool",
        # Claude Code, in settings an organization manages.
        "agents permission-hook --source claude-code",
        "agents permission-hook session --source claude-code",
        # Codex.
        "agents permission-hook --source codex_cli",
        "agents permission-hook --source codex_cli --hook-event PreToolUse",
        "agents permission-hook session --source codex_cli",
        "agents permission-hook stop --source codex_cli",
        "agents permission-hook session-end --source codex_cli",
        # Codex, in the private home of a flow or an employee agent.
        "agents permission-hook --source codex_cli --hook-event PreToolUse"
        " --require-flow-credential",
        "agents permission-hook --source codex_cli --require-flow-credential",
        "agents permission-hook --source codex_cli --require-flow-credential"
        " --hook-event PreToolUse",
        # Cursor.
        "agents permission-hook --source cursor",
        "agents permission-hook session --source cursor",
        "agents permission-hook stop --source cursor",
        "agents permission-hook session-end --source cursor",
        "usage hook --from cursor",
        "usage hook --from cursor --store-transcript",
        # Copilot CLI.
        "agents permission-hook --source copilot_cli",
        "agents permission-hook session --source copilot_cli",
        "agents permission-hook session-end --source copilot_cli",
        "usage hook --from copilot",
        # Devin CLI.
        "agents permission-hook --source devin_cli",
        "agents permission-hook session --source devin_cli",
    }
)

#: The program in the settings block the console gives to an organization. It
#: is the only command with an expansion Preloop writes.
ORG_EXECUTABLE = '"$HOME/.local/bin/preloop"'

_NAMES = ("preloop", "preloop.exe")
_PLACEHOLDER = re.compile(r"\[REDACTED:([a-z0-9-]+)\]")
#: The device replaces a home directory only at the start of a path.
_HOME = re.compile(r"^(& '|'|\"|)\[REDACTED:home-path\](?=([/\\]))")
#: Stands for a part of a path the device took for a secret.
_HIDDEN = "redacted-part"
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_USUAL = re.compile(
    r"(?:/usr/local/bin|/opt/preloop/bin"
    r"|(?:/home/[^/]+|/Users/[^/]+|/root)/\.local/bin)/preloop"
)
_USUAL_WINDOWS = re.compile(
    r"[A-Z]:/(?:Program Files/Preloop"
    r"|Users/[^/]+/AppData/Local/Preloop/bin)/preloop\.exe",
    re.IGNORECASE,
)


def _unquoted(word: str) -> Optional[tuple[str, bool, bool]]:
    """Read the one shell word in front of the arguments.

    Returns:
        The path, and whether it may be a POSIX and a Windows path, or None
        when the word is not written like an installer writes it.
    """
    # Control and invisible characters, and every space but the plain one.
    if any(char != " " and unicodedata.category(char)[0] in "ZC" for char in word):
        return None
    if word.startswith("& "):
        # PowerShell: a literal string behind the call operator.
        path = word[2:]
        if len(path) < 2 or path[0] != "'" or path[-1] != "'":
            return None
        path = path[1:-1]
        if "'" in path.replace("''", ""):
            return None
        return path.replace("''", "'"), False, True
    if word.startswith("'"):
        # A POSIX shell takes everything in single quotes literally.
        if len(word) < 2 or word[-1] != "'":
            return None
        path = word[1:-1].replace("'\\''", "\0").replace("'\"'\"'", "\0")
        if "'" in path:
            return None
        return path.replace("\0", "'"), True, False
    if word.startswith('"'):
        if len(word) < 2 or word[-1] != '"':
            return None
        path = word[1:-1]
        if any(char in path for char in "\"'$`%!^&|;<>"):
            return None
        return path, True, True
    if any(char in word for char in " \"'$`%!^&|;<>()*?[]{}#~"):
        return None
    return word, True, True


def _steps(path: str, posix: bool, windows: bool) -> Optional[list[str]]:
    """Split an absolute path without a step back, or return None."""
    if posix and path.startswith("/") and "\\" not in path:
        steps = path[1:].split("/")
    elif (
        windows
        and _DRIVE.match(path)
        and not any(char in path[2:] for char in ':*?"<>|')
    ):
        steps = path[3:].replace("\\", "/").split("/")
    else:
        return None
    return None if any(step in ("", ".", "..") for step in steps) else steps


def own_command(
    text: str, redactions: Optional[Mapping[str, int]] = None
) -> Optional[Place]:
    """Say whether a whole command is one that Preloop writes.

    Args:
        text: The command as stored, with what the device replaced.
        redactions: How often the device replaced each kind of value. A
            placeholder the device did not count was written by the author.

    Returns:
        Where the program stands, or None when the command is not Preloop's.
    """
    word = next(
        (text[: -len(a) - 1] for a in ARGUMENTS if text.endswith(f" {a}")), None
    )
    if word is None:
        return None
    if word == ORG_EXECUTABLE:
        return "usual"
    counted = {kind: count for kind, count in (redactions or {}).items() if count}
    hidden = False
    if counted:
        if Counter(_PLACEHOLDER.findall(text)) != counted:
            return None
        word = _HOME.sub(
            lambda m: m[1] + ("/home/user" if m[2] == "/" else "C:\\Users\\user"),
            word,
        )
        # A version or build directory can look like a secret. Nothing but the
        # letters and signs of a path is replaced under this name.
        hidden = "high-entropy" in counted
        word = word.replace("[REDACTED:high-entropy]", _HIDDEN)
        if _PLACEHOLDER.search(word):
            return None
    read = _unquoted(word)
    if read is None:
        return None
    path, posix, windows = read
    if path in _NAMES:
        return "usual"
    steps = _steps(path, posix, windows)
    if not steps:
        return None
    if steps[-1] not in _NAMES and not (hidden and _HIDDEN in steps[-1]):
        return None
    plain = path.replace("\\", "/")
    if hidden or not (_USUAL.fullmatch(plain) or _USUAL_WINDOWS.fullmatch(plain)):
        return "unusual"
    return "usual"


@dataclass(frozen=True)
class HookReading:
    """What the stored text says about one hook event."""

    #: How many of its commands can be Preloop's own at most: those that are,
    #: and those whose text the device did not send. None without any text.
    commands: Optional[int]
    #: Every command was read, is Preloop's own and stands in a usual place.
    own: bool


def read_hooks(document: Mapping[str, Any]) -> HookReading:
    """Read the commands of a stored hook document."""
    places: list[Optional[Place]] = []
    unread = 0
    for hook in document.get("hooks") or []:
        command = hook.get("command")
        if isinstance(command, str):
            places.append(own_command(command, hook.get("redactions")))
        else:
            unread += 1
    if not places:
        return HookReading(None, False)
    return HookReading(
        sum(place is not None for place in places) + unread,
        not unread and all(place == "usual" for place in places),
    )
