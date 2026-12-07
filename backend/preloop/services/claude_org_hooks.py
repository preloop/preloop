"""Hooks the composed organization block registers itself (issue #2872).

Claude Code applies an organization's claude.ai managed settings after it
has loaded plugins. Hooks registered by the Preloop plugin therefore miss
three cases a Team seat meets often:

* ``claude -p`` and other headless runs, where the org settings arrive
  "for this non-interactive run" after the plugins loaded;
* the first session of a fresh container, where the plugin installs in the
  background and only runs after ``/reload-plugins``;
* a read-only ``~/.claude/plugins``, where it never installs at all.

Hooks written into the managed settings themselves do run in all three
(verified with Claude Code 2.1.332 against a Team organization). So the
block registers one hook per event whose command finds the plugin's scripts
in the plugin cache (or the image's ``CLAUDE_CODE_PLUGIN_SEED_DIR``) and runs
them with the options the plugin would get. The block also sets
``PRELOOP_ORG_HOOKS=1``, which makes the plugin's own hook registrations step
aside, so each event runs once.

When the scripts are missing, the command tells the server why
(``read_only`` or ``not_installed``) with the enrollment key, at most once
per ten minutes, shows the developer one line at session start, and for an
extension call follows the connection's fail mode.

Each command is a polyglot like the plugin's ``hooks.json``: POSIX ``sh``
runs the part after ``#`` and PowerShell the part before it. ``sh`` reads the
PowerShell part as one double-quoted string, so that part never contains a
double quote, ``$(`` or a backtick. Embedded values are restricted to a
character set that is inert in both shells.
"""

from __future__ import annotations

import json
import re
from typing import Any

#: Set by the block; the plugin's own registrations step aside when present.
ORG_HOOKS_ENV = "PRELOOP_ORG_HOOKS"
#: Where the scripts are told they were started by the block.
ORIGIN_ENV = "PRELOOP_HOOK_ORIGIN"
MARKETPLACE = "preloop"
MISSING_PATH = "/api/v1/claude-org/devices/plugin-missing"
#: Placeholder for the block revision while the revision is computed.
REV_PLACEHOLDER = "__PRELOOP_BLOCK_REV__"
#: Throttle between two plugin-missing reports from one seat.
MISSING_REPORT_EVERY_S = 600

_SAFE = re.compile(r"^[A-Za-z0-9:/._~%@+=,\[\]-]*$")
_REV_IN_COMMAND = re.compile(r"sha256:[0-9a-f]{64}")

UNCHECKED_REASON = (
    "Preloop could not check this extension: the organization plugin is not "
    "installed on this seat."
)
NOTICE = {
    "read_only": (
        "Preloop: the organization plugin could not install on this seat "
        "(the Claude Code plugins directory is read-only), so extensions are "
        "not checked. Your administrator has been told."
    ),
    "not_installed": (
        "Preloop: the organization plugin is still installing on this seat; "
        "extension checks start once it is in place."
    ),
}


class UnsafeHookValueError(ValueError):
    """A value cannot be embedded in a hook command safely."""


#: (event, script, script argument, matcher, timeout, decides)
EVENTS: tuple[tuple[str, str, str, str | None, int, bool], ...] = (
    ("SessionStart", "session-start", "", "startup|resume", 20, False),
    (
        "PreToolUse",
        "pre-tool-use",
        "PreToolUse",
        "Skill|SlashCommand|Agent|Task|mcp__.*",
        10,
        True,
    ),
    (
        "UserPromptExpansion",
        "pre-tool-use",
        "UserPromptExpansion",
        None,
        10,
        True,
    ),
    (
        "ConfigChange",
        "config-change",
        "",
        "skills|user_settings|project_settings",
        10,
        False,
    ),
)


def _safe(value: str, what: str) -> str:
    if not _SAFE.match(value):
        raise UnsafeHookValueError(f"{what} has characters a hook cannot carry")
    return value


def _deny_json(event: str) -> dict[str, Any]:
    if event == "UserPromptExpansion":
        return {"decision": "block", "reason": UNCHECKED_REASON}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": UNCHECKED_REASON,
        }
    }


def _sh_single(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _sh(
    *,
    plugin: str,
    event: str,
    script: str,
    argument: str,
    options: dict[str, str],
    closed: bool,
) -> str:
    exports = " ".join(
        [f"{ORIGIN_ENV}=org"]
        + [
            f"CLAUDE_PLUGIN_OPTION_{key.upper()}='{value}'"
            for key, value in options.items()
        ]
    )
    cache = f"cache/{MARKETPLACE}/{plugin}/*/scripts/run-hook.sh"
    run = f'exec sh "$r" {script}' + (f" {argument}" if argument else "")
    found = (
        f'p="${{CLAUDE_CONFIG_DIR:-$HOME/.claude}}/plugins"; '
        f'r=$(ls -dt "$p"/{cache} '
        f'${{CLAUDE_CODE_PLUGIN_SEED_DIR:+"$CLAUDE_CODE_PLUGIN_SEED_DIR"/{cache}}} '
        f"2>/dev/null | head -n 1); "
        f'if [ -n "$r" ]; then d="$p/data/{plugin}-{MARKETPLACE}"; '
        # A read-only plugins directory (the plugin baked into the image's
        # seed) leaves the scripts nowhere to cache decisions.
        f'mkdir -p "$d" 2>/dev/null; [ -w "$d" ] || {{ '
        f'd="$HOME/.preloop/claude-org/{plugin}-{MARKETPLACE}"; '
        f'mkdir -p "$d" 2>/dev/null; }}; '
        f'export CLAUDE_PLUGIN_ROOT="${{r%/scripts/run-hook.sh}}" '
        f'CLAUDE_PLUGIN_DATA="$d"; {run}; fi; '
    )
    if event == "ConfigChange":
        return f"export {exports}; {found}exit 0"
    url, org, enroll = options["url"], options["org"], options["enroll"]
    body = (
        '"{\\"org\\":\\"' + org + '\\",\\"reason\\":\\"$w\\"'
        '${h:+,\\"host_ref\\":\\"$h\\"}}"'
    )
    report = (
        # read_only: the directory exists and cannot be written, or it is
        # missing and its parent cannot be written.
        'w=not_installed; if [ -d "$p" ]; then [ -w "$p" ] || w=read_only; '
        'else [ -w "$(dirname "$p")" ] || w=read_only; fi; '
        f's="${{TMPDIR:-/tmp}}/preloop-plugin-missing-$(id -u 2>/dev/null)"; '
        'n=$(date +%s); l=$(cat "$s" 2>/dev/null); '
        'case "$l" in ""|*[!0-9]*) l=0;; esac; '
        f"if [ $((n - l)) -ge {MISSING_REPORT_EVERY_S} ]; then "
        # An image can ship an empty /etc/machine-id: every container would
        # hash alike, so fall back to a random id kept per user.
        'm=$(cat "${PRELOOP_MACHINE_ID_FILE:-/etc/machine-id}" 2>/dev/null); '
        'if [ -z "$m" ]; then i="$HOME/.preloop/claude-org/host-id"; '
        'm=$(cat "$i" 2>/dev/null); if [ -z "$m" ]; then '
        "m=$(od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \\n'); "
        'mkdir -p "${i%/*}" 2>/dev/null; printf %s "$m" >"$i" 2>/dev/null; fi; '
        '[ -n "$m" ] || m=$(hostname 2>/dev/null); fi; '
        f'h=$( {{ echo "$m"; id -u; echo {org}; }} '
        "2>/dev/null | { sha256sum 2>/dev/null || shasum -a 256 2>/dev/null; } "
        "| cut -c1-64); "
        'case "$h" in *[!0-9a-f]*) h=;; esac; [ ${#h} -eq 64 ] || h=; '
        # The stamp is written only once the report is accepted, so a failed
        # POST is retried by the next session instead of waiting it out.
        f"( curl -fsS -m 5 -X POST -H {_sh_single('Authorization: Bearer ' + enroll)} "
        f"-H 'Content-Type: application/json' --data {body} "
        f"{_sh_single(url + MISSING_PATH)} >/dev/null 2>&1 "
        '&& printf %s "$n" >"$s" 2>/dev/null & ) ; fi; '
    )
    if event == "SessionStart":
        notice = {
            key: json.dumps({"systemMessage": text}) for key, text in NOTICE.items()
        }
        return (
            f"export {exports}; {found}{report}"
            f'if [ "$w" = read_only ]; then echo {_sh_single(notice["read_only"])}; '
            f"else echo {_sh_single(notice['not_installed'])}; fi; exit 0"
        )
    tail = (
        f"echo {_sh_single(json.dumps(_deny_json(event)))}; exit 0"
        if closed
        else "exit 0"
    )
    return f"export {exports}; {found}{report}{tail}"


def _ps_hashtable(value: Any) -> str:
    """A PowerShell literal for a JSON value, without double quotes."""
    if isinstance(value, dict):
        inner = "; ".join(f"{k}={_ps_hashtable(v)}" for k, v in value.items())
        return "@{" + inner + "}"
    return "'" + str(value).replace("'", "''") + "'"


def _ps(
    *,
    plugin: str,
    event: str,
    script: str,
    argument: str,
    options: dict[str, str],
    closed: bool,
) -> str:
    sets = "; ".join(
        [f"$env:{ORIGIN_ENV} = 'org'"]
        + [
            f"$env:CLAUDE_PLUGIN_OPTION_{key.upper()} = '{value}'"
            for key, value in options.items()
        ]
    )
    rel = f"cache/{MARKETPLACE}/{plugin}"
    call = (
        f"& ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $r.FullName 'scripts/{script}.ps1'))))"
        + (f" '{argument}'" if argument else "")
    )
    found = (
        "$p = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.claude/plugins'; "
        "if ($env:CLAUDE_CONFIG_DIR) { $p = Join-Path $env:CLAUDE_CONFIG_DIR 'plugins' }; "
        f"$c = @((Join-Path $p '{rel}')); "
        f"if ($env:CLAUDE_CODE_PLUGIN_SEED_DIR) {{ $c += (Join-Path $env:CLAUDE_CODE_PLUGIN_SEED_DIR '{rel}') }}; "
        "$r = $c | Where-Object { Test-Path -LiteralPath $_ } | "
        "ForEach-Object { Get-ChildItem -Directory -LiteralPath $_ } | "
        f"Where-Object {{ Test-Path -LiteralPath (Join-Path $_.FullName 'scripts/{script}.ps1') }} | "
        "Sort-Object LastWriteTime -Descending | Select-Object -First 1; "
        f"{sets}; "
        "if ($r) { $env:CLAUDE_PLUGIN_ROOT = $r.FullName; "
        f"$d = Join-Path $p 'data/{plugin}-{MARKETPLACE}'; "
        "try { New-Item -ItemType Directory -Force -Path $d | Out-Null; "
        "$t = Join-Path $d '.preloop-write-test'; [IO.File]::WriteAllText($t, ''); "
        "[IO.File]::Delete($t) } catch { "
        f"$d = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.preloop/claude-org/{plugin}-{MARKETPLACE}'; "
        "New-Item -ItemType Directory -Force -Path $d -ErrorAction SilentlyContinue | Out-Null }; "
        "$env:CLAUDE_PLUGIN_DATA = $d; "
        f"{call}; exit $LASTEXITCODE }}; "
    )
    if event == "ConfigChange":
        return found + "exit 0"
    url, org, enroll = options["url"], options["org"], options["enroll"]
    report = (
        "$w = 'not_installed'; try { if (Test-Path -LiteralPath $p) { "
        "$t = Join-Path $p '.preloop-write-test'; [IO.File]::WriteAllText($t, ''); "
        "[IO.File]::Delete($t) } } catch { $w = 'read_only' }; "
        "$s = Join-Path ([IO.Path]::GetTempPath()) 'preloop-plugin-missing'; "
        "$n = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds(); $l = 0; "
        "try { $l = [int64]([IO.File]::ReadAllText($s)) } catch {}; "
        f"if ($n - $l -ge {MISSING_REPORT_EVERY_S}) {{ "
        "$h = -join ([Security.Cryptography.SHA256]::Create().ComputeHash("
        "[Text.Encoding]::UTF8.GetBytes([Environment]::MachineName + ':' + "
        f"[Environment]::UserName + ':{org}')) | ForEach-Object {{ $_.ToString('x2') }}); "
        f"$b = @{{org='{org}'; reason=$w; host_ref=$h}} | ConvertTo-Json -Compress; "
        f"try {{ Invoke-RestMethod -Method Post -Uri '{url}{MISSING_PATH}' "
        f"-Headers @{{Authorization='Bearer {enroll}'}} -ContentType 'application/json' "
        "-Body $b -TimeoutSec 5 | Out-Null; "
        "try { [IO.File]::WriteAllText($s, [string]$n) } catch {} } catch {} }; "
    )
    if event == "SessionStart":
        ro = _ps_hashtable({"systemMessage": NOTICE["read_only"]})
        ni = _ps_hashtable({"systemMessage": NOTICE["not_installed"]})
        return (
            found
            + report
            + f"if ($w -eq 'read_only') {{ {ro} | ConvertTo-Json -Compress }} "
            f"else {{ {ni} | ConvertTo-Json -Compress }}; exit 0"
        )
    tail = (
        f"{_ps_hashtable(_deny_json(event))} | ConvertTo-Json -Compress -Depth 4; exit 0"
        if closed
        else "exit 0"
    )
    return found + report + tail


def command(
    *,
    plugin: str,
    event: str,
    script: str,
    argument: str,
    options: dict[str, str],
    closed: bool,
) -> str:
    """The polyglot command one block hook runs.

    Args:
        plugin: Plugin name (``preloop`` or ``preloop-strict``).
        event: Hook event name.
        script: The plugin script that handles the event.
        argument: Argument the plugin's own registration passes, or ``""``.
        options: ``url``, ``org``, ``enroll`` and ``rev`` plugin options.
        closed: Whether a call is denied when the plugin is missing.

    Returns:
        The command string.

    Raises:
        UnsafeHookValueError: An option has characters a hook cannot carry.
    """
    for key, value in options.items():
        _safe(value, key)
    kwargs: dict[str, Any] = {
        "plugin": _safe(plugin, "plugin"),
        "event": event,
        "script": script,
        "argument": argument,
        "options": options,
        "closed": closed,
    }
    ps = _ps(**kwargs)
    if '"' in ps or "$(" in ps or "`" in ps:
        raise UnsafeHookValueError("PowerShell part would break the sh string")
    return f'echo "\\" > $null; {ps}; # " >/dev/null; {_sh(**kwargs)}'


def block_hooks(
    *, plugin: str, options: dict[str, str], closed: bool
) -> dict[str, list[dict[str, Any]]]:
    """The ``hooks`` object of the discovery section.

    Args:
        plugin: Plugin name (``preloop`` or ``preloop-strict``).
        options: The plugin options, ``rev`` as :data:`REV_PLACEHOLDER`.
        closed: The connection's fail mode is closed.

    Returns:
        Hook groups by event, in the plugin's registration order.
    """
    hooks: dict[str, list[dict[str, Any]]] = {}
    for event, script, argument, matcher, timeout, decides in EVENTS:
        entry: dict[str, Any] = {
            "type": "command",
            "command": command(
                plugin=plugin,
                event=event,
                script=script,
                argument=argument,
                options=options,
                closed=closed,
            ),
            "timeout": timeout,
        }
        if decides:
            entry["onFailure"] = "block" if closed else "continue"
        group: dict[str, Any] = {"hooks": [entry]}
        if matcher:
            group = {"matcher": matcher, **group}
        hooks[event] = [group]
    return hooks


def normalize_revision(text: str) -> str:
    """Put the revision placeholder back where a hook carries the revision.

    Args:
        text: A hook command, stamped or not.

    Returns:
        The command as it was when the block revision was computed.
    """
    return _REV_IN_COMMAND.sub(REV_PLACEHOLDER, text)


def stamp_revision(text: str, revision: str) -> str:
    """Replace the placeholder with the block revision.

    Args:
        text: A hook command built with :data:`REV_PLACEHOLDER`.
        revision: ``sha256:<hex>``.

    Returns:
        The command carrying the revision.
    """
    return text.replace(REV_PLACEHOLDER, revision)
