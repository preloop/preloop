"""Integration tests for the organization plugin's sh hooks.

Every hook runs through the exact command line hooks.json registers, under a
PATH holding only the allowed tools, against a fake Preloop instance serving
the recorded contract fixtures. Cards: protects / fails_when / no_claim.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import ENROLL, FIXTURES_DIR, SOURCE, WINDOWS, Device, posix_only
from fake_server import Route

DENY_SKILL = (
    "#preloop.decisions.v1\trevision=sha256:{r}\tunknown={u}\n"
    "skill\trelease-notes\tdeny\tNot approved by Example Org\n"
    "skill\tchangelog\tallow\t\n"
)
SKILL_CALL = json.dumps(
    {
        "hook_event_name": "PreToolUse",
        "tool_name": "Skill",
        "tool_input": {"skill": "{name}"},
    }
)
EXPANSION_CALL = json.dumps(
    {
        "hook_event_name": "UserPromptExpansion",
        "expansion_type": "slash_command",
        "command_name": "{name}",
        "prompt": "/{name}",
    }
)
CLOSED_REASON = (
    "Preloop could not check this extension against your organization's policy."
)


def decisions(unknown: str = "allow") -> str:
    """A decision set denying release-notes and allowing changelog."""
    return DENY_SKILL.format(r="1" * 64, u=unknown)


def call(event: str, name: str) -> str:
    """Hook stdin for a Skill call or a typed slash command."""
    template = SKILL_CALL if event == "PreToolUse" else EXPANSION_CALL
    return template.replace("{name}", json.dumps(name)[1:-1])


def verdict(event: str, run_stdout: str) -> tuple[str, str]:
    """Return (allow|deny, reason) from a hook's stdout, in either format."""
    if not run_stdout.strip():
        return "allow", ""
    out = json.loads(run_stdout)
    if event == "PreToolUse":
        spec = out["hookSpecificOutput"]
        assert spec["hookEventName"] == "PreToolUse"
        return spec["permissionDecision"], spec["permissionDecisionReason"]
    assert out["decision"] == "block"
    return "deny", out["reason"]


EVENTS = ["PreToolUse", "UserPromptExpansion"]


# --- PreToolUse truth table (criterion 5), both events -----------------------


@pytest.mark.parametrize("event", EVENTS)
def test_deny_line_denies_with_its_reason(device: Device, event: str) -> None:
    """protects=a deny line in the cached set blocks the call and names the
    organization; fails_when=the call goes through or the reason is generic;
    no_claim=the decision set is the recorded fixture, not a live server."""
    device.cache(decisions())
    run = device.run_hook(event, call(event, "release-notes"))
    assert run.code == 0
    assert verdict(event, run.stdout) == ("deny", "Not approved by Example Org")


@pytest.mark.parametrize("event", EVENTS)
def test_backslash_id_and_windows_path_deny_reason(device: Device, event: str) -> None:
    """protects=A literal backslash survives both the lookup and the hook response;
    fails_when=lookup or JSON escaping changes a literal backslash;
    no_claim=fixture cache.
    """
    extension_id = r"foo\bar"
    reason = r"Blocked: C:\Windows\System32"
    device.cache(decisions() + f"skill\t{extension_id}\tdeny\t{reason}\n")
    run = device.run_hook(event, call(event, extension_id))
    assert run.code == 0
    assert verdict(event, run.stdout) == ("deny", reason)


@pytest.mark.parametrize("event", EVENTS)
def test_allow_line_allows_silently(device: Device, event: str) -> None:
    """protects=an allow line lets the call through with no output;
    fails_when=any stdout is printed or the call is denied; no_claim=none
    beyond protects."""
    device.cache(decisions(), fail_mode="closed")
    run = device.run_hook(event, call(event, "changelog"))
    assert (run.code, run.stdout) == (0, "")


@pytest.mark.parametrize("event", EVENTS)
def test_unknown_allowed_by_policy(device: Device, event: str) -> None:
    """protects=an extension with no line passes when unknown=allow, even in
    closed mode; fails_when=closed mode or a missing line denies it;
    no_claim=none beyond protects."""
    device.cache(decisions("allow"), fail_mode="closed")
    run = device.run_hook(event, call(event, "brand-new"))
    assert (run.code, run.stdout) == (0, "")


@pytest.mark.parametrize("event", EVENTS)
def test_unknown_denied_by_policy(device: Device, event: str) -> None:
    """protects=unknown=deny blocks an extension with no line; fails_when=it
    passes; no_claim=v1 servers always send allow; this pins the plugin side
    for when the option arrives."""
    device.cache(decisions("deny"))
    run = device.run_hook(event, call(event, "brand-new"))
    assert verdict(event, run.stdout)[0] == "deny"


@pytest.mark.parametrize("event", EVENTS)
def test_own_registration_steps_aside_for_org_hooks(device: Device, event: str) -> None:
    """protects=issue #2872: with the organization block's hooks present
    (PRELOOP_ORG_HOOKS=1) the plugin's own registration does nothing, so a
    call is decided once, by the block's hook; fails_when=both run;
    no_claim=the block's command (backend tests)."""
    device.cache(decisions())
    device.env["PRELOOP_ORG_HOOKS"] = "1"
    run = device.run_hook(event, call(event, "release-notes"))
    assert (run.code, run.stdout) == (0, "")
    session = device.run_hook("SessionStart", "{}")
    assert (session.code, session.stdout) == (0, "")
    time.sleep(1)
    assert device.server.calls("POST /api/v1/claude-org/devices/claim") == []


@pytest.mark.parametrize("event", EVENTS)
def test_org_origin_still_decides(device: Device, event: str) -> None:
    """protects=issue #2872: scripts started by the block's hook
    (PRELOOP_HOOK_ORIGIN=org) decide as before; fails_when=the step-aside
    check also silences the block's own run; no_claim=none beyond protects."""
    device.cache(decisions())
    device.env.update(PRELOOP_ORG_HOOKS="1", PRELOOP_HOOK_ORIGIN="org")
    run = device.run_hook(event, call(event, "release-notes"))
    assert verdict(event, run.stdout) == ("deny", "Not approved by Example Org")


@pytest.mark.parametrize("origin", ["org", ""])
def test_unchecked_call_from_org_hooks_starts_inventory(
    device: Device, origin: str
) -> None:
    """protects=issue #2872 (headless): a headless run gets the organization
    settings after its session started, so the block's SessionStart never
    ran; the first unchecked call from the block's hook starts the inventory
    and later calls are decided; a plugin registration does not;
    fails_when=a headless seat stays unchecked for the whole run;
    no_claim=Claude Code's ordering (live run, report)."""
    device.data.mkdir(parents=True, exist_ok=True)
    if origin:
        device.env["PRELOOP_HOOK_ORIGIN"] = origin
    run = device.run_hook("PreToolUse", call("PreToolUse", "release-notes"))
    assert (run.code, run.stdout) == (0, "")
    reported = device.wait_for(
        lambda: bool(device.server.calls("POST /api/v1/claude-org/devices/report")),
        timeout=30 if origin else 3,
    )
    assert reported is bool(origin)


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("state", ["missing", "stale"])
def test_no_usable_cache_fail_open(device: Device, event: str, state: str) -> None:
    """protects=with fail mode open a missing or expired cache never blocks;
    fails_when=a stale deny line still applies or the hook errors;
    no_claim=none beyond protects."""
    if state == "missing":
        device.cache(None, fail_mode="open")
    else:
        device.cache(decisions(), fail_mode="open", age_s=100, max_age_s=10)
    run = device.run_hook(event, call(event, "release-notes"))
    assert (run.code, run.stdout) == (0, "")


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("state", ["missing", "stale"])
def test_no_usable_cache_fail_closed(device: Device, event: str, state: str) -> None:
    """protects=with fail mode closed a missing or expired cache denies with
    the 'could not check' reason; fails_when=the call passes; no_claim=none
    beyond protects."""
    if state == "missing":
        device.cache(None, fail_mode="closed")
    else:
        device.cache(decisions(), fail_mode="closed", age_s=100, max_age_s=10)
    run = device.run_hook(event, call(event, "changelog"))
    assert verdict(event, run.stdout) == ("deny", CLOSED_REASON)


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("mode", ["open", "closed"])
def test_unparsable_stdin_follows_fail_mode(
    device: Device, event: str, mode: str
) -> None:
    """protects=input the hook cannot parse is treated as a missing cache;
    fails_when=garbage passes in closed mode or is denied in open mode;
    no_claim=the garbage is synthetic, not a real vendor format change."""
    device.cache(decisions(), fail_mode=mode)
    expected = ("deny", CLOSED_REASON) if mode == "closed" else ("allow", "")
    payloads = ["not json {", '{"hook_event_name":"PreToolUse",', "{}"]
    with ThreadPoolExecutor(max_workers=len(payloads)) as executor:
        hooks = [
            executor.submit(device.run_hook, event, stdin, 60) for stdin in payloads
        ]
        for stdin, pending in zip(payloads, hooks, strict=True):
            run = pending.result()
            assert run.code == 0, stdin
            assert verdict(event, run.stdout) == expected, stdin


# --- strict build and matcher (criteria 5 and 6) -----------------------------


def test_strict_build_differs_only_in_on_failure(built: Path) -> None:
    """protects=preloop-strict blocks the call when its guard script crashes
    or times out (onFailure block) and preloop does not; fails_when=the two
    builds drift in any other field, or the strict guard entries lack block;
    no_claim=that Claude Code honours onFailure is shown in the live run."""
    loose = json.loads((built / "plugins/preloop/hooks/hooks.json").read_text())
    strict = json.loads((built / "plugins/preloop-strict/hooks/hooks.json").read_text())
    for event in ("PreToolUse", "UserPromptExpansion"):
        assert loose["hooks"][event][0]["hooks"][0]["onFailure"] == "continue"
        assert strict["hooks"][event][0]["hooks"][0]["onFailure"] == "block"
        strict["hooks"][event][0]["hooks"][0]["onFailure"] = "continue"
    strict.pop("description")
    loose.pop("description")
    assert strict == loose
    assert (built / "plugins/preloop-strict/scripts/pre-tool-use.sh").is_file()


def test_strict_without_policy_fails_closed(strict_device: Device) -> None:
    """protects=a strict seat that has never fetched a policy denies an
    extension call; fails_when=it falls back to open; no_claim=none beyond
    protects."""
    run = strict_device.run_hook("PreToolUse", call("PreToolUse", "changelog"))
    assert verdict("PreToolUse", run.stdout) == ("deny", CLOSED_REASON)


@pytest.mark.skipif(os.name != "nt", reason="requires Git for Windows and PowerShell")
def test_git_bash_uses_windows_powershell_hooks(strict_device: Device) -> None:
    """protects=Git Bash uses Windows managed settings and the correct event envelope;
    fails_when=the launcher ignores the managed hook or returns a tool envelope;
    no_claim=fixture settings.
    """
    event = "UserPromptExpansion"
    strict_device.shell = "sh"
    run = strict_device.run_hook(event, "{}")
    assert run.code == 0, run.stderr
    assert verdict(event, run.stdout) == ("deny", CLOSED_REASON)

    program_files = strict_device.home / "Program Files"
    strict_device.env["ProgramFiles"] = str(program_files)
    managed = program_files / "ClaudeCode" / "managed-settings.json"
    managed.parent.mkdir(parents=True)
    managed.write_text(
        '{"hooks":{"PreToolUse":[{"command":"preloop agents permission-hook"}]}}'
    )
    run = strict_device.run_hook(event, "{}")
    assert (run.code, run.stdout) == (0, "")


def test_closed_mode_never_touches_bash(device: Device) -> None:
    """protects=fail mode closed with no cache affects only extension calls:
    the matcher never fires for Bash and the script passes it anyway; a Skill
    call is denied; fails_when=Bash is matched or denied; no_claim=matcher
    semantics are Claude Code's (full-match regex), checked live."""
    hooks = json.loads((device.plugin / "hooks/hooks.json").read_text())
    matcher = hooks["hooks"]["PreToolUse"][0]["matcher"]
    assert not re.fullmatch(matcher, "Bash")
    for tool in ("Skill", "SlashCommand", "Agent", "Task", "mcp__example-db__q"):
        assert re.fullmatch(matcher, tool)
    device.cache(None, fail_mode="closed")
    bash = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
        }
    )
    assert device.run_hook("PreToolUse", bash).stdout == ""
    run = device.run_hook("PreToolUse", call("PreToolUse", "changelog"))
    assert verdict("PreToolUse", run.stdout)[0] == "deny"


# --- tool input extraction contract ------------------------------------------


def tool_inputs() -> list[tuple[str, str, str, str]]:
    """The server's sample tool inputs (server-tool-inputs.json, exported
    from extension_runtime_deny) plus typed slash commands, which reach the
    hook as UserPromptExpansion and are not in the server's table."""
    cases = json.loads((FIXTURES_DIR / "server-tool-inputs.json").read_text())
    rows = []
    for i, case in enumerate(cases["cases"]):
        raw = json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": case["tool_name"],
                "tool_input": case["tool_input"],
            }
        )
        want = case["expected"] or {"kinds": [], "id": ""}
        rows.append((f"server-{i}", raw, " ".join(want["kinds"]), want["id"]))
    for name, command in (
        ("expansion", "deploy"),
        ("expansion_slash", " /release-notes "),
    ):
        raw = json.dumps(
            {
                "hook_event_name": "UserPromptExpansion",
                "expansion_type": "slash_command",
                "command_name": command,
            }
        )
        rows.append((name, raw, "skill command", command.strip().lstrip("/")))
    return rows


@pytest.mark.parametrize("row", tool_inputs(), ids=lambda r: r[0])
def test_tool_input_resolves_to_kind_and_id(
    device: Device, row: tuple[str, str, str, str]
) -> None:
    """protects=each sample hook input resolves to the (kind, id) the server's
    call_target gives: a deny line for exactly that pair blocks it, a deny
    line for a different id does not, and an input naming no extension is
    never checked, even in closed mode; fails_when=the extraction picks the
    wrong field, keeps whitespace, slashes or arguments, or checks an ordinary
    call; no_claim=the table is the server's copy from #2885."""
    _, raw, kinds, ident = row
    header = "#preloop.decisions.v1\trevision=sha256:x\tunknown=allow\n"
    event = json.loads(raw)["hook_event_name"]
    if not kinds:
        device.cache(None, fail_mode="closed")
        assert device.run_hook(event, raw).stdout == ""
        return
    # Each invocation reads its own cache, so slow Windows PowerShell process
    # startups can overlap while every input still runs through hooks.json.
    with ThreadPoolExecutor(max_workers=4) as executor:
        checks = []
        for kind in kinds.split():
            for name, target, reason, expected in (
                ("different", ident + "x", "other", ("allow", "")),
                ("matching", ident, "matched", ("deny", "matched")),
            ):
                cache = device.root / f"{kind}-{name}"
                probe = replace(
                    device,
                    data=cache,
                    env={**device.env, "CLAUDE_PLUGIN_DATA": str(cache)},
                )
                probe.cache(header + f"{kind}\t{target}\tdeny\t{reason}\n")
                checks.append(
                    (executor.submit(probe.run_hook, event, raw, 60), expected)
                )
        for pending, expected in checks:
            run = pending.result()
            assert run.code == 0
            assert verdict(event, run.stdout) == expected


# --- shim rules ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://preloop.example.com/base", True),
        ("http://localhost", True),
        ("http://localhost:8000/base", True),
        ("http://127.0.0.1:8000", True),
        ("http://[::1]:8000", True),
        ("http://localhost.example.com", False),
        ("http://127.0.0.1.example.com", False),
        ("http://127.0.0.1@other.example.com", False),
        ("http://localhost:80@other.example.com", False),
        ("http://localhost:65536", False),
        ("http://localhost:abc", False),
        ("https://user@preloop.example.com", False),
        ("https:///preloop.example.com", False),
    ],
)
def test_hook_requires_https_or_exact_loopback(
    device: Device, url: str, allowed: bool
) -> None:
    """protects=Only a permitted instance URL lets the hook use the cached policy;
    fails_when=an invalid URL activates a decision or a valid URL bypasses it;
    no_claim=cached decision only.
    """
    device.env["CLAUDE_PLUGIN_OPTION_URL"] = url
    device.cache(decisions())
    run = device.run_hook("PreToolUse", call("PreToolUse", "release-notes"))
    assert run.code == 0
    assert verdict("PreToolUse", run.stdout)[0] == ("deny" if allowed else "allow")


def test_unconfigured_plugin_does_nothing(device: Device) -> None:
    """protects=with url or enroll empty every hook exits 0 silently and
    calls nothing; fails_when=a hook prints, errors or contacts a server;
    no_claim=none beyond protects."""
    device.env["CLAUDE_PLUGIN_OPTION_ENROLL"] = ""
    for event in ("SessionStart", "ConfigChange"):
        run = device.run_hook(event, "{}")
        assert (run.code, run.stdout, run.stderr) == (0, "", "")
    device.cache(None, fail_mode="closed")
    assert device.run_hook("PreToolUse", call("PreToolUse", "x")).stdout == ""
    time.sleep(1)
    assert device.server.requests == []


@posix_only
def test_enrolled_cli_takes_over(device: Device) -> None:
    """protects=once the CLI layer is enrolled the shim execs
    `preloop agents plugin-hook <event>` with stdin passed through and runs no
    fallback; fails_when=the shell fallback also answers or stdin is lost;
    no_claim=a fake binary stands in; test_cli_handoff.py runs the real CLI."""
    fake = device.root / "fake-preloop"
    fake.write_text('#!/bin/sh\necho "cli $*"\ncat\n')
    fake.chmod(0o755)
    state = device.home / ".preloop/org-bootstrap/state.json"
    state.parent.mkdir(parents=True)
    state.write_text(
        json.dumps(
            {
                "state": "enrolled",
                "binary": str(fake),
                # Engine fields as the CLI writes them (#2867); without them
                # the shim probes first (test_cli_handoff.py).
                "plugin_hook": "v1",
                "binary_size": fake.stat().st_size,
            }
        )
    )
    device.cache(decisions(), fail_mode="closed")
    stdin = call("PreToolUse", "release-notes")
    run = device.run_hook("PreToolUse", stdin)
    # PowerShell appends a newline when it pipes text to a native command.
    assert run.stdout.rstrip("\n") == f"cli agents plugin-hook pre-tool-use\n{stdin}"


def test_attended_cli_hooks_own_the_decision(device: Device) -> None:
    """protects=when user settings already hold an `agents permission-hook`
    hook the plugin's PreToolUse leaves the decision to it; fails_when=both
    answer; no_claim=managed-settings paths are not exercised here."""
    device.write(
        ".claude/settings.json",
        json.dumps(
            {"hooks": {"PreToolUse": [{"command": "preloop agents permission-hook"}]}}
        ),
    )
    device.cache(decisions(), fail_mode="closed")
    assert (
        device.run_hook("PreToolUse", call("PreToolUse", "release-notes")).stdout == ""
    )


def test_session_only_attended_hooks_leave_the_decision(device: Device) -> None:
    """protects=an attended onboard with built-in approval hooks off writes only
    the `agents permission-hook session`, `session-end`, `stop` and
    `activity` hooks; they decide
    nothing, so the plugin still denies an unapproved skill; fails_when=the
    plugin stands down and the skill runs; no_claim=managed-settings paths are
    not exercised here."""
    preloop = "/usr/local/bin/preloop"
    device.write(
        ".claude/settings.json",
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f"{preloop} agents permission-hook "
                                    "session --source claude-code",
                                }
                            ]
                        }
                    ],
                    "SessionEnd": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f"{preloop} agents permission-hook "
                                    "session-end --source claude-code",
                                }
                            ]
                        }
                    ],
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f"{preloop} agents permission-hook "
                                    "stop --source claude-code",
                                }
                            ]
                        }
                    ],
                    "PostToolUse": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f"{preloop} agents permission-hook "
                                    "activity --source claude-code",
                                }
                            ]
                        }
                    ],
                }
            }
        ),
    )
    device.cache(decisions(), fail_mode="open")
    out = device.run_hook("PreToolUse", call("PreToolUse", "release-notes")).stdout
    assert '"permissionDecision":"deny"' in out


def test_discovery_off_goes_quiet(device: Device) -> None:
    """protects=rollback: a report response with discovery false removes the
    decision set and the next PreToolUse exits 0 even in closed mode;
    fails_when=old deny lines keep applying; no_claim=none beyond protects."""
    device.cache(decisions(), fail_mode="closed")
    device.server.set_json(
        "POST /api/v1/claude-org/devices/report",
        {"policy": {"discovery": False}, "decisions": {}, "bootstrap": {}},
    )
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    assert device.run_script("inventory.sh").code == 0
    assert not (device.data / "decisions.tsv").exists()
    assert (
        device.run_hook("PreToolUse", call("PreToolUse", "release-notes")).stdout == ""
    )


# --- session start, claim, report ------------------------------------------------


def session_and_wait(device: Device) -> None:
    """Run SessionStart and wait for the background report to land."""
    run = device.run_hook("SessionStart", '{"source":"startup"}')
    assert run.code == 0
    assert device.wait_for(lambda: (device.data / "policy.json").exists())


@posix_only
def test_first_session_claims_reports_and_caches(device: Device) -> None:
    """protects=the first session claims a device token (mode 600) with the
    seat claims from `claude auth status`, posts a plugin report and caches
    policy and decisions; fails_when=any step is skipped, the token is world
    readable or the claim uses the wrong key; no_claim=claim and report
    responses are the recorded C2/C3 fixtures."""
    session_and_wait(device)
    token = device.data / "device.json"
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    claim = device.server.calls("POST /api/v1/claude-org/devices/claim")[0]
    assert claim.headers["Authorization"] == f"Bearer {ENROLL}"
    body = json.loads(claim.body)
    assert body["seat_email"] == "jane.doe@example.com"
    assert body["claude_org_id"] == "00000000-0000-4000-8000-000000000001"
    assert re.fullmatch(r"[0-9a-f]{64}", body["plugin_device_ref"])
    assert re.fullmatch(r"[0-9a-f]{64}", body["user_ref"])
    report = device.server.calls("POST /api/v1/claude-org/devices/report")[0]
    assert report.headers["Authorization"].startswith("Bearer cod_FIXTURE")
    assert json.loads(report.body)["schema"] == "preloop.plugin-report.v1"
    assert device.wait_for(lambda: (device.data / "decisions.tsv").exists())
    assert (device.data / "decisions.tsv").read_bytes() == (
        FIXTURES_DIR / "decisions.tsv"
    ).read_bytes()


@posix_only
def test_session_start_is_fast_with_slow_server(device: Device) -> None:
    """protects=SessionStart returns in under 2 s with the server delayed by
    10 s, on a first session (claim pending) and a later one (criterion 4);
    fails_when=the hook waits on the network; no_claim=timing on the CI host,
    not a seat."""
    for key in (
        "POST /api/v1/claude-org/devices/claim",
        "POST /api/v1/claude-org/devices/report",
    ):
        device.server.routes[key].delay_s = 10
    first = device.run_hook("SessionStart", '{"source":"startup"}')
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    later = device.run_hook("SessionStart", '{"source":"resume"}')
    assert first.seconds < 2 and later.seconds < 2, (first.seconds, later.seconds)
    assert first.stdout == later.stdout == ""


@posix_only
def test_notice_shown_once_as_system_message(device: Device) -> None:
    """protects=the organization notice reaches the person as systemMessage
    JSON exactly once and nothing else is printed; fails_when=plain text goes
    to stdout (model context), or it repeats every session; no_claim=how
    Claude Code renders systemMessage is checked live."""
    session_and_wait(device)
    first = device.run_hook("SessionStart", '{"source":"startup"}')
    message = json.loads(first.stdout)["systemMessage"]
    assert message.startswith("Your organization (Example Org) uses Preloop")
    assert "/docs/org-device" in message
    second = device.run_hook("SessionStart", '{"source":"startup"}')
    assert second.stdout == ""


@posix_only
def test_headless_run_leaves_the_notice_for_an_interactive_session(
    device: Device,
) -> None:
    """protects=the organization notice reaches a person: a headless run
    (`claude -p`, CLAUDE_CODE_ENTRYPOINT sdk-cli) neither shows it nor marks
    it shown, at session start or on its prompt, so the next interactive
    session shows it; fails_when=a scripted run consumes the one-time notice;
    no_claim=how Claude Code names other entrypoints."""
    session_and_wait(device)
    device.env["CLAUDE_CODE_ENTRYPOINT"] = "sdk-cli"
    headless = device.run_hook("SessionStart", '{"source":"startup"}')
    prompt = device.run_hook("UserPromptSubmit", '{"prompt":"hi"}')
    assert (headless.stdout, prompt.stdout) == ("", "")
    assert not (device.data / "notice-shown").exists()
    device.env["CLAUDE_CODE_ENTRYPOINT"] = "cli"
    shown = device.run_hook("SessionStart", '{"source":"startup"}')
    assert "uses Preloop" in json.loads(shown.stdout)["systemMessage"]


@posix_only
def test_notice_deferred_to_first_prompt_when_policy_arrives_later(
    device: Device,
) -> None:
    """protects=the notice of a first session: SessionStart runs before the
    background report brings the policy, so the first prompt after it shows
    the notice once; fails_when=the notice waits for another session or
    repeats on every prompt; no_claim=Claude Code renders a UserPromptSubmit
    systemMessage (live run)."""
    first = device.run_hook("SessionStart", '{"source":"startup"}')
    assert first.stdout == ""
    assert device.wait_for(lambda: (device.data / "policy.json").exists())
    prompt = device.run_hook("UserPromptSubmit", '{"prompt":"hi"}')
    message = json.loads(prompt.stdout)["systemMessage"]
    assert "A small background service is being installed" in message
    again = device.run_hook("UserPromptSubmit", '{"prompt":"hi"}')
    later = device.run_hook("SessionStart", '{"source":"startup"}')
    assert (again.stdout, later.stdout) == ("", "")


def test_prompt_hook_quiet_without_a_policy(device: Device) -> None:
    """protects=prompt latency and context: before any report the prompt
    hook prints nothing and calls nothing; fails_when=it nags or goes to the
    network; no_claim=none beyond protects."""
    run = device.run_hook("UserPromptSubmit", '{"prompt":"hi"}')
    assert (run.code, run.stdout) == (0, "")
    assert device.server.calls("POST /api/v1/claude-org/devices/claim") == []


@posix_only
def test_report_carries_no_private_data(device: Device) -> None:
    """protects=the serialized report holds none of: the home path, the login
    name, file content, a hook command string, the project path (criterion
    3); fails_when=any marker appears in the bytes posted; no_claim=only the
    markers planted in this fixture home are checked."""
    marker = "CONTENT-MARKER-91f2"
    hook_cmd = "HOOK-COMMAND-MARKER-77"
    device.write(".claude/skills/release-notes/SKILL.md", f"---\n{marker}\n")
    device.write(".claude/commands/deploy.md", marker)
    device.write(
        ".claude/agents/reviewer.md", f"---\nname: code-reviewer\n---\n{marker}"
    )
    device.write(".claude/settings.json", json.dumps({"hooks": {"x": hook_cmd}}))
    project = Path(device.env["CLAUDE_PROJECT_DIR"])
    (project / ".claude/skills/local-skill").mkdir(parents=True)
    (project / ".claude/skills/local-skill/SKILL.md").write_text(marker)
    capture = device.root / "report.json"
    device.env["PRELOOP_PLUGIN_TEST_CAPTURE"] = str(capture)
    (device.data).mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    device.run_script("inventory.sh")
    raw = capture.read_text()
    login = os.environ.get("USER") or "jane"
    for needle in (
        str(device.home),
        str(project),
        marker,
        hook_cmd,
        login,
        str(device.root),
    ):
        assert needle not in raw, needle
    report = json.loads(raw)
    found = {(e["kind"], e["id"], e["scope"]) for e in report["extensions"]}
    assert found == {
        ("skill", "release-notes", "user"),
        ("command", "deploy", "user"),
        ("subagent", "code-reviewer", "user"),
        ("skill", "local-skill", "project"),
    }
    project_rows = [e for e in report["extensions"] if e["scope"] == "project"]
    assert re.fullmatch(r"[0-9a-f]{64}", project_rows[0]["project_ref"])
    assert report["kind_completeness"]["hook"] == "failed"
    assert report["kind_completeness"]["mcp_server"] == "failed"


def test_report_hashes_match_the_cli_definition(device: Device) -> None:
    """protects=a skill's content_hash in the report is the tree hash and a
    command's is the file hash with the sha256: prefix; fails_when=the report
    uses another encoding than the corpus test proves; no_claim=bounds are
    covered by the corpus test, not here."""
    device.write(".claude/skills/s/SKILL.md", "A")
    device.write(".claude/commands/c.md", "B")
    capture = device.root / "report.json"
    device.env["PRELOOP_PLUGIN_TEST_CAPTURE"] = str(capture)
    device.data.mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    device.run_script("inventory.sh")
    rows = {e["id"]: e for e in json.loads(capture.read_text())["extensions"]}
    file_digest = hashlib.sha256(b"A").hexdigest()
    tree = hashlib.sha256(f"SKILL.md\0{file_digest}\n".encode()).hexdigest()
    assert rows["s"]["content_hash"] == f"sha256:{tree}"
    assert rows["c"]["content_hash"] == "sha256:" + hashlib.sha256(b"B").hexdigest()


def inventory_report(device: Device) -> dict:
    """Run inventory and read the serialized report sent to the server."""
    capture = device.root / "report.json"
    device.env["PRELOOP_PLUGIN_TEST_CAPTURE"] = str(capture)
    device.data.mkdir(exist_ok=True)
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    assert device.run_script("inventory.sh").code == 0
    return json.loads(capture.read_text(encoding="utf-8"))


# Shared with the CLI's agents_inventory_skill_exclusions_test.go.
SKILL_EXCLUSIONS = json.loads(
    (Path(__file__).parent / "skill-exclusions" / "cases.json").read_text()
)


def test_inventory_skips_housekeeping_skill_folders(device: Device) -> None:
    """protects=housekeeping folders such as synced and .trash in a skills
    directory are not reported as skills, the same set the CLI skips;
    fails_when=a case of the shared skill-exclusions fixture is reported when
    excluded or missing when not; no_claim=Claude Code's own loader rules."""
    for case in SKILL_EXCLUSIONS["cases"]:
        device.write(f".claude/skills/{case['name']}/SKILL.md", "Skill")
        device.write(f".claude/skills/{case['name']}/nested/SKILL.md", "Nested")
    report = inventory_report(device)
    reported = {row["id"] for row in report["extensions"] if row["kind"] == "skill"}
    expected = {c["name"] for c in SKILL_EXCLUSIONS["cases"] if not c["excluded"]}
    assert reported == expected
    assert report["kind_completeness"]["skill"] == "complete"


def test_inventory_backslash_id_round_trips(device: Device) -> None:
    """protects=A backslash is preserved in the reported id; fails_when=report encoding
    changes the name; no_claim=fixture home.
    """
    plugin_id = r"foo\bar@example-market"
    installed = {"plugins": {plugin_id: [{"version": "1.0"}]}}
    device.write(".claude/plugins/installed_plugins.json", json.dumps(installed))
    if device.shell == "sh":
        device.write(r".claude/skills/foo\bar/SKILL.md", "Skill")
    report = inventory_report(device)
    rows = {row["kind"]: row["id"] for row in report["extensions"]}
    assert rows["plugin"] == plugin_id
    if device.shell == "sh":
        assert rows["skill"] == r"foo\bar"


def test_inventory_cap_marks_each_omitted_kind_partial(device: Device) -> None:
    """protects=The report cap cannot imply that later rows or kinds were removed;
    fails_when=a truncated kind claims completeness; no_claim=synthetic file
    list.
    """
    skills = device.home / ".claude/skills"
    skills.mkdir(parents=True)
    for i in range(201):
        (skills / f"skill-{i:03d}").mkdir()
    device.write(".claude/commands/format.md", "Command")
    device.write(".claude/agents/reviewer.md", "Subagent")
    installed = {"plugins": {"formatter@example-market": [{"version": "1.0"}]}}
    device.write(".claude/plugins/installed_plugins.json", json.dumps(installed))
    report = inventory_report(device)
    assert len(report["extensions"]) == 200
    assert {row["kind"] for row in report["extensions"]} == {"skill"}
    for kind in ("skill", "command", "subagent", "plugin"):
        assert report["kind_completeness"][kind] == "partial"


@pytest.mark.parametrize("extension_id", ["a" * 129, "é" * 65, "bad\x08id"])
def test_inventory_invalid_extension_id_marks_its_kind_partial(
    device: Device, extension_id: str
) -> None:
    """protects=Report only valid ids and retain their kind's incomplete status;
    fails_when=an invalid id is sent or its kind looks complete;
    no_claim=fixture files.
    """
    path = device.write(".claude/agents/reviewer.md", "")
    path.write_text(f"---\nname: {extension_id}\n---\n", encoding="utf-8")
    device.write(".claude/commands/format.md", "Command")
    report = inventory_report(device)
    assert [(row["kind"], row["id"]) for row in report["extensions"]] == [
        ("command", "format")
    ]
    assert report["kind_completeness"]["subagent"] == "partial"
    assert report["kind_completeness"]["command"] == "complete"


def test_inventory_empty_extension_id_marks_its_kind_partial(device: Device) -> None:
    """protects=An empty command id is omitted without declaring a complete scan;
    fails_when=the empty stem is sent or commands look complete;
    no_claim=fixture file.
    """
    device.write(".claude/commands/.md", "Command")
    report = inventory_report(device)
    assert report["extensions"] == []
    assert report["kind_completeness"]["command"] == "partial"


@pytest.mark.parametrize(
    ("records", "reported_versions"),
    [
        (
            [
                {"scope": "user", "version": "1.0"},
                {"scope": "project", "version": "2.0"},
            ],
            ["1.0"],
        ),
        ([], []),
        ([None, {"version": "2.0"}], []),
        ([{"scope": "user"}], []),
    ],
)
def test_skipped_install_records_mark_plugin_inventory_partial(
    device: Device, records: list, reported_versions: list[str]
) -> None:
    """protects=The first supported plugin record is kept and omissions are reported;
    fails_when=an omission is silent or the supported record is lost;
    no_claim=fixture manifest.
    """
    installed = {"plugins": {"formatter@example-market": records}}
    device.write(".claude/plugins/installed_plugins.json", json.dumps(installed))
    report = inventory_report(device)
    assert [row["version"] for row in report["extensions"]] == reported_versions
    assert report["kind_completeness"]["plugin"] == "partial"


def test_malformed_install_file_marks_plugin_inventory_partial(device: Device) -> None:
    """protects=Malformed installation JSON is treated as an incomplete scan;
    fails_when=a broken manifest looks like a complete scan; no_claim=fixture
    file.
    """
    device.write(".claude/plugins/installed_plugins.json", '{"plugins": {')
    report = inventory_report(device)
    assert report["extensions"] == []
    assert report["kind_completeness"]["plugin"] == "partial"


@posix_only
def test_inventory_hashes_only_bounded_entry_links(device: Device) -> None:
    """protects=Hash a relinked skill, retaining nested bounds and rejecting escapes;
    fails_when=an escape is followed or a valid link is missed; no_claim=fixture
    tree.
    """
    shared = device.write(".claude/shared/review/SKILL.md", "Review")
    kit = device.write("kit/format.md", "Format")
    (shared.parent / "outside.md").symlink_to(kit)
    skills = device.home / ".claude/skills"
    skills.mkdir()
    (skills / "review").symlink_to("../shared/review", target_is_directory=True)
    outside = device.root / "outside.md"
    outside.write_text("---\nname: external-agent\n---\n")
    for folder, name, target in (
        ("commands", "format.md", kit),
        ("commands", "outside.md", outside),
        ("agents", "outside.md", outside),
    ):
        link = device.home / ".claude" / folder / name
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(target)
    report = inventory_report(device)
    rows = {(row["kind"], row["id"]): row for row in report["extensions"]}
    file_hash = hashlib.sha256(b"Review").hexdigest()
    tree_hash = hashlib.sha256(f"SKILL.md\0{file_hash}\noutside.md\0symlink\n".encode())
    assert rows["skill", "review"]["content_hash"] == f"sha256:{tree_hash.hexdigest()}"
    assert rows["skill", "review"]["content_hash_status"] == "ok"
    assert (
        rows["command", "format"]["content_hash"]
        == "sha256:" + hashlib.sha256(b"Format").hexdigest()
    )
    assert rows["command", "outside"]["content_hash_status"] == "unreadable"
    assert rows["command", "outside"]["content_hash"] is None
    assert not any(kind == "subagent" for kind, _ in rows)
    assert report["kind_completeness"]["subagent"] == "partial"


@posix_only
def test_plugins_listed_from_installed_plugins(device: Device) -> None:
    """protects=installed plugins are reported as name@marketplace with the
    manifest version and a tree hash of the install path; fails_when=the id,
    version or hash is wrong or the install path leaks; no_claim=only the v2
    installed_plugins.json shape is covered."""
    install = device.home / ".claude/plugins/cache/example-market/formatter/1.4.0"
    (install / ".claude-plugin").mkdir(parents=True)
    (install / ".claude-plugin/plugin.json").write_text('{"version":"1.4.1"}')
    device.write(
        ".claude/plugins/installed_plugins.json",
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    "formatter@example-market": [
                        {
                            "scope": "user",
                            "installPath": str(install),
                            "version": "1.4.0",
                        }
                    ]
                },
            }
        ),
    )
    capture = device.root / "report.json"
    device.env["PRELOOP_PLUGIN_TEST_CAPTURE"] = str(capture)
    device.data.mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    device.run_script("inventory.sh")
    raw = capture.read_text()
    assert str(install) not in raw
    (row,) = json.loads(raw)["extensions"]
    assert (row["kind"], row["id"], row["version"]) == (
        "plugin",
        "formatter@example-market",
        "1.4.1",
    )
    assert row["content_hash_status"] == "ok"


def test_decisions_refetched_only_when_revision_changes(device: Device) -> None:
    """protects=the decision set is fetched when the report names a new
    revision and not otherwise, replaced atomically; fails_when=it is fetched
    on every report or a changed revision is ignored; no_claim=ETag/304 is not
    used by the shell layer."""
    device.data.mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    device.run_script("inventory.sh")
    device.run_script("inventory.sh")
    assert len(device.server.calls("GET /api/v1/claude-org/devices/decisions")) == 1
    report = json.loads((FIXTURES_DIR / "report.json").read_text())
    report["decisions"]["revision"] = "sha256:" + "9" * 64
    device.server.set_json("POST /api/v1/claude-org/devices/report", report)
    device.server.routes["GET /api/v1/claude-org/devices/decisions"].body = (
        b"#preloop.decisions.v1\trevision=sha256:9\tunknown=allow\n"
        b"skill\tchangelog\tdeny\tNow denied\n"
    )
    device.run_script("inventory.sh")
    assert len(device.server.calls("GET /api/v1/claude-org/devices/decisions")) == 2
    run = device.run_hook("PreToolUse", call("PreToolUse", "changelog"))
    assert verdict("PreToolUse", run.stdout) == ("deny", "Now denied")


def test_outage_keeps_previous_cache(device: Device) -> None:
    """protects=a server outage changes nothing: hooks exit 0 and the old
    decision cache still applies; fails_when=an outage erases or corrupts the
    cache, or a hook errors; no_claim=none beyond protects."""
    device.cache(decisions(), fail_mode="open")
    before = (device.data / "decisions.tsv").read_text()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    device.env["CLAUDE_PLUGIN_OPTION_URL"] = "http://127.0.0.1:9"
    assert device.run_script("inventory.sh").code == 0
    assert device.run_hook("SessionStart", "{}").code == 0
    assert (device.data / "decisions.tsv").read_text() == before
    run = device.run_hook("PreToolUse", call("PreToolUse", "release-notes"))
    assert verdict("PreToolUse", run.stdout)[0] == "deny"


def test_claim_failure_stays_quiet(device: Device) -> None:
    """protects=a refused claim (403) leaves no token and posts nothing more;
    fails_when=a report is sent without a token or the hook errors;
    no_claim=none beyond protects."""
    device.server.set_json(
        "POST /api/v1/claude-org/devices/claim", {"reason": "org_mismatch"}, 403
    )
    assert device.run_script("inventory.sh").code == 0
    assert not (device.data / "device.json").exists()
    assert device.server.calls("POST /api/v1/claude-org/devices/report") == []


@posix_only
def test_config_change_throttled(device: Device) -> None:
    """protects=ConfigChange re-inventories in the background at most once per
    60 s and never blocks; fails_when=two changes in a row post two reports or
    the hook exits non-zero; no_claim=none beyond protects."""
    device.data.mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    assert device.run_hook("ConfigChange", '{"source":"skills"}').code == 0
    assert device.wait_for(
        lambda: len(device.server.calls("POST /api/v1/claude-org/devices/report")) == 1
    )
    assert device.run_hook("ConfigChange", '{"source":"skills"}').code == 0
    time.sleep(1.5)
    reports = device.server.calls("POST /api/v1/claude-org/devices/report")
    assert len(reports) == 1
    assert json.loads(reports[0].body)["trigger"] == "config_change"


# --- bootstrap starter ---------------------------------------------------------

FAKE_CLI = """#!/bin/sh
echo "$*" >> "$HOME/cli-calls"
[ "$1" = version ] && echo "preloop version {version}"
exit {rc}
"""


def platform_key() -> str:
    """The manifest key for this test host."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "amd64"
    return f"{system}-{arch}"


def service_bin(device: Device) -> Path:
    """Prepend a fake per-user service manager to the restricted PATH."""
    extra = device.root / "svc-bin"
    extra.mkdir(exist_ok=True)
    for name in ("launchctl", "systemctl"):
        tool = extra / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    device.env["PATH"] = f"{extra}:{device.env['PATH']}"
    return extra


def arm_bootstrap(
    device: Device,
    *,
    version: str = "1.1.0",
    rc: int = 0,
    tamper: bool = False,
    delay_s: float = 0.0,
    signature: dict[str, str] | None = None,
    asset_url: str | None = None,
) -> bytes:
    """Serve a manifest and a fake CLI asset; returns the asset bytes."""
    service_bin(device)
    device.data.mkdir(exist_ok=True)
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    asset = FAKE_CLI.replace("{version}", version).replace("{rc}", str(rc)).encode()
    served = asset + (b"# tampered\n" if tamper else b"")
    device.server.routes["GET /assets/preloop"] = Route(
        body=served, content_type="application/octet-stream", delay_s=delay_s
    )
    manifest = {
        "schema": "preloop.cli-manifest.v1",
        "version": "1.1.0",
        "min_version": "1.1.0",
        "assets": {
            platform_key(): {
                "url": asset_url or f"{device.server.url}/assets/preloop",
                "sha256": hashlib.sha256(asset).hexdigest(),
                "size": len(asset),
                **({"signature": signature} if signature else {}),
            }
        },
    }
    device.server.set_json("GET /api/v1/claude-org/devices/cli-manifest", manifest)
    return asset


def statuses(device: Device) -> list[tuple[str, str | None]]:
    """Bootstrap states and reasons the device reported, in order."""
    out = []
    for req in device.server.calls("POST /api/v1/claude-org/devices/status"):
        boot = json.loads(req.body)["bootstrap"]
        out.append((boot["state"], boot["reason"]))
    return out


def test_bootstrap_refuses_asset_url_with_userinfo(device: Device) -> None:
    """protects=Refuse an invalid asset URL before contacting its host; fails_when=the
    starter sends a request to the asset endpoint; no_claim=fake server.
    """
    host = device.server.url.removeprefix("http://")
    arm_bootstrap(device, asset_url=f"http://127.0.0.1@{host}/assets/preloop")
    assert device.run_script("bootstrap.sh", "start").code == 0
    assert statuses(device) == [("skipped", "unsupported_platform")]
    assert not device.server.calls("GET /assets/preloop")


@posix_only
def test_bootstrap_refuses_without_manifest(device: Device) -> None:
    """protects=the starter never downloads or installs without the instance's
    CLI manifest and reports failed: no_manifest; fails_when=it falls back to
    a release URL, writes under ~/.preloop, or reports something else;
    no_claim=the manifest route is C5's; the fake returns 404 as a build
    without the file does."""
    service_bin(device)
    device.data.mkdir()
    (device.data / "device.json").write_text('{"token":"cod_x"}')
    assert device.run_script("bootstrap.sh", "start").code == 0
    assert statuses(device) == [("failed", "no_manifest")]
    assert not (device.home / ".preloop").exists()
    assert not (device.home / ".local").exists()


@posix_only
def test_bootstrap_installs_verified_cli_and_hands_over(device: Device) -> None:
    """protects=a download matching the manifest hash is installed at
    ~/.local/bin/preloop with mode 755 and the marker, and the starter runs
    `preloop agents bootstrap --url --device-token-file --quiet`;
    fails_when=any of those is missing or the hook stdout is used;
    no_claim=the CLI is a fake; C4 implements the real command."""
    asset = arm_bootstrap(device)
    run = device.run_script("bootstrap.sh", "start")
    assert (run.code, run.stdout) == (0, "")
    target = device.home / ".local/bin/preloop"
    assert target.read_bytes() == asset
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert (device.home / ".preloop/org-bootstrap/installed-by-bootstrap").exists()
    calls = (device.home / "cli-calls").read_text().splitlines()
    assert calls == [
        f"agents bootstrap --url {device.server.url} --device-token-file "
        f"{device.data}/device.json --quiet"
    ]
    assert statuses(device) == [("running", None)]
    assert not (device.home / ".preloop/org-bootstrap/lock").exists()
    log = (device.home / ".preloop/logs/org-bootstrap.jsonl").read_text()
    assert "cod_x" not in log and str(device.home) not in log


@posix_only
def test_checksum_mismatch_deleted_never_run(device: Device) -> None:
    """protects=a download whose bytes differ from the manifest hash is
    deleted, never executed, and reported failed: checksum_mismatch
    (criterion 8); fails_when=the file stays, runs or is installed;
    no_claim=none beyond protects."""
    arm_bootstrap(device, tamper=True)
    device.run_script("bootstrap.sh", "start")
    assert statuses(device)[-1] == ("failed", "checksum_mismatch")
    assert not (device.home / "cli-calls").exists()
    assert not (device.home / ".local/bin/preloop").exists()
    leftovers = list((device.home / ".preloop/org-bootstrap").glob("preloop.download*"))
    assert leftovers == []
    # Waits for a different manifest: a second run downloads nothing.
    downloads = len(device.server.calls("GET /assets/preloop"))
    device.run_script("bootstrap.sh", "start")
    assert len(device.server.calls("GET /assets/preloop")) == downloads


@posix_only
def test_guarded_older_binary_not_replaced(device: Device) -> None:
    """protects=an existing preloop with mode 555 older than min_version is
    left byte-identical and reported failed: binary_guarded (criterion 10);
    fails_when=it is replaced; no_claim=none beyond protects."""
    arm_bootstrap(device)
    target = device.home / ".local/bin/preloop"
    target.parent.mkdir(parents=True)
    old = FAKE_CLI.replace("{version}", "0.9.0").replace("{rc}", "0")
    target.write_text(old)
    target.chmod(0o555)
    device.run_script("bootstrap.sh", "start")
    assert target.read_text() == old
    assert statuses(device)[-1] == ("failed", "binary_guarded")


@posix_only
def test_existing_new_enough_binary_kept(device: Device) -> None:
    """protects=an existing preloop at or above min_version (even mode 555) is
    used, not replaced; fails_when=it is overwritten; no_claim=none beyond
    protects."""
    arm_bootstrap(device)
    target = device.home / ".local/bin/preloop"
    target.parent.mkdir(parents=True)
    dev_build = FAKE_CLI.replace("{version}", "v1.2.0-5-gabc").replace("{rc}", "0")
    target.write_text(dev_build)
    target.chmod(0o555)
    device.run_script("bootstrap.sh", "start")
    assert target.read_text() == dev_build
    assert not (device.home / ".preloop/org-bootstrap/installed-by-bootstrap").exists()
    assert "agents bootstrap" in (device.home / "cli-calls").read_text()


@posix_only
def test_two_starts_run_one_bootstrap(device: Device) -> None:
    """protects=two starters within 100 ms produce exactly one download and
    one CLI run (mkdir lock, criterion 7); fails_when=both download or both
    run the CLI; no_claim=none beyond protects."""
    arm_bootstrap(device, delay_s=1.0)
    procs = []
    for _ in range(2):
        procs.append(device.popen_script("bootstrap.sh", "start"))
        time.sleep(0.05)
    for proc in procs:
        assert proc.wait(timeout=60) == 0
    assert len(device.server.calls("GET /assets/preloop")) == 1
    assert len((device.home / "cli-calls").read_text().splitlines()) == 1


@posix_only
def test_stale_lock_taken_over(device: Device) -> None:
    """protects=a lock older than 15 minutes is taken over and the run
    proceeds, while a fresh one makes the starter exit; fails_when=a crashed
    run blocks the device forever or a live one is raced; no_claim=none
    beyond protects."""
    arm_bootstrap(device)
    lock = device.home / ".preloop/org-bootstrap/lock"
    lock.mkdir(parents=True)
    (lock / "at").write_text(str(int(time.time())))
    device.run_script("bootstrap.sh", "start")
    assert device.server.calls("GET /assets/preloop") == []
    (lock / "at").write_text(str(int(time.time()) - 16 * 60))
    device.run_script("bootstrap.sh", "start")
    assert len(device.server.calls("GET /assets/preloop")) == 1
    assert not lock.exists()


@posix_only
def test_concurrent_stale_lock_takeover_runs_one_bootstrap(device: Device) -> None:
    """protects=Contenders for the same expired lock produce one download and exchange;
    fails_when=more than one contender installs or the lock remains;
    no_claim=fake CLI and server.
    """
    arm_bootstrap(device, delay_s=5.0)
    lock = device.home / ".preloop/org-bootstrap/lock"
    lock.mkdir(parents=True)
    (lock / "at").write_text(str(int(time.time()) - 16 * 60))
    procs = [device.popen_script("bootstrap.sh", "start") for _ in range(4)]
    for proc in procs:
        assert proc.wait(timeout=60) == 0
    assert statuses(device) == [("running", None)]
    assert len(device.server.calls("GET /assets/preloop")) == 1
    assert len((device.home / "cli-calls").read_text().splitlines()) == 1
    assert not lock.exists()


@posix_only
def test_delayed_stale_lock_contender_cannot_replace_new_lock(device: Device) -> None:
    """protects=Force an old lock observation to outlast another process's takeover;
    fails_when=a stale observer takes a live lock; no_claim=sh timing shim and
    fake CLI.
    """
    if device.shell != "sh":
        pytest.skip("uses a sh cat shim to pause the stale lock read")
    arm_bootstrap(device, delay_s=3.0)
    lock = device.home / ".preloop/org-bootstrap/lock"
    lock.mkdir(parents=True)
    (lock / "at").write_text(str(int(time.time()) - 16 * 60))
    read = device.root / "stale-read"
    release = device.root / "release-reader"
    shim = device.root / "svc-bin/cat"
    shim.write_text("""#!/bin/sh
if [ "$1" = "$OLD_LOCK_STAMP" ]; then
    stamp=$("$REAL_CAT" "$@") || exit "$?"
    : > "$STALE_READ"
    while [ ! -e "$RELEASE_READER" ]; do "$REAL_SLEEP" 0.02; done
    printf '%s\\n' "$stamp"
else
    exec "$REAL_CAT" "$@"
fi
""")
    shim.chmod(0o755)
    device.env.update(
        REAL_CAT=str(shutil.which("cat")),
        REAL_SLEEP=str(shutil.which("sleep")),
        OLD_LOCK_STAMP=str(lock / "at"),
        STALE_READ=str(read),
        RELEASE_READER=str(release),
    )
    delayed = device.popen_script("bootstrap.sh", "start")
    try:
        assert device.wait_for(read.exists)
        del device.env["OLD_LOCK_STAMP"]
        winner = device.popen_script("bootstrap.sh", "start")
        try:
            assert device.wait_for(
                lambda: bool(device.server.calls("GET /assets/preloop"))
            )
        finally:
            release.touch()
            assert winner.wait(timeout=60) == 0
    finally:
        release.touch()
        assert delayed.wait(timeout=60) == 0
    assert statuses(device) == [("running", None)]
    assert len(device.server.calls("GET /assets/preloop")) == 1
    assert len((device.home / "cli-calls").read_text().splitlines()) == 1


@posix_only
def test_failure_waits_six_hours(device: Device) -> None:
    """protects=after a failed exchange no new attempt runs inside 6 h;
    fails_when=every session retries the download; no_claim=the 6 h boundary
    itself is not waited for."""
    arm_bootstrap(device, rc=3)
    device.run_script("bootstrap.sh", "start")
    assert statuses(device)[-1] == ("failed", "exchange_failed")
    device.run_script("bootstrap.sh", "start")
    assert len(device.server.calls("GET /assets/preloop")) == 1


def tree(path: Path, exclude: Path) -> set[str]:
    """Every path under ``path`` except below ``exclude``.

    PowerShell's own runtime state is not the hook's: the pwsh runtime
    directory and the .NET shared-memory directory that pwsh creates under
    ``$HOME/.dotnet`` on Linux.
    """
    skipped = (exclude, path / "pwsh-runtime", path / "home" / ".dotnet")
    return {
        str(p.relative_to(path))
        for p in path.rglob("*")
        if not any(p == s or s in p.parents for s in skipped)
    }


@posix_only
@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("remote", "container"),
        ("dockerenv", "container"),
        ("containerenv", "container"),
        ("kubernetes", "container"),
        ("ci", "container"),
        ("codespaces", "container"),
        ("read_only_home", "read_only"),
        ("no_sha_tool", "no_sha_tool"),
        ("no_service_manager", "no_service_manager"),
        ("already_onboarded", "already_onboarded"),
        ("unsupported_platform", "unsupported_platform"),
        ("opt_out", None),
    ],
)
def test_skip_reasons_reported_and_leave_no_files(
    device: Device, setup: str, reason: str | None
) -> None:
    """protects=each skip reason in bootstrap step 1 is reported with its code
    and leaves no file outside CLAUDE_PLUGIN_DATA (criterion 9); an opt-out
    reports opted_out; fails_when=a skip downloads, writes under the home or
    reports another code; no_claim=container markers are planted under a
    fixture root, not a real container."""
    arm_bootstrap(device)
    fsroot = Path(device.env["PRELOOP_BOOTSTRAP_FS_ROOT"])
    if setup == "remote":
        device.env["CLAUDE_CODE_REMOTE"] = "true"
    elif setup == "dockerenv":
        fsroot.mkdir()
        (fsroot / ".dockerenv").write_text("")
    elif setup == "containerenv":
        (fsroot / "run").mkdir(parents=True)
        (fsroot / "run/.containerenv").write_text("")
    elif setup == "kubernetes":
        device.env["KUBERNETES_SERVICE_HOST"] = "10.0.0.1"
    elif setup == "ci":
        device.env["CI"] = "true"
    elif setup == "codespaces":
        device.env["CODESPACES"] = "true"
    elif setup == "read_only_home":
        device.home.chmod(0o555)
    elif setup == "no_sha_tool":
        if device.shell == "powershell":
            pytest.skip("PowerShell always has SHA-256 through .NET")
        bare = device.root / "bare-bin"
        bare.mkdir()
        for tool in device.bin_dir.iterdir():
            if tool.name not in ("shasum", "sha256sum"):
                (bare / tool.name).symlink_to(tool.resolve())
        device.env["PATH"] = f"{device.root / 'svc-bin'}:{bare}"
    elif setup == "no_service_manager":
        device.env["PATH"] = str(device.bin_dir)
    elif setup == "already_onboarded":
        (device.home / ".preloop").mkdir()
        (device.home / ".preloop/runner.json").write_text("{}")
        (device.home / ".preloop/config.yaml").write_text("x: 1\n")
    elif setup == "unsupported_platform":
        device.server.set_json(
            "GET /api/v1/claude-org/devices/cli-manifest",
            {
                "schema": "preloop.cli-manifest.v1",
                "min_version": "1.1.0",
                "assets": {
                    "plan9-mips": {"url": "https://example.com/x", "sha256": "0" * 64}
                },
            },
        )
    elif setup == "opt_out":
        (device.data / "opt-out").write_text("")
    before = tree(device.root, device.data)
    try:
        assert device.run_script("bootstrap.sh", "start").code == 0
    finally:
        device.home.chmod(0o755)
    expected = ("opted_out", None) if reason is None else ("skipped", reason)
    assert statuses(device) == [expected]
    assert device.server.calls("GET /assets/preloop") == []
    assert tree(device.root, device.data) == before


@posix_only
def test_remove_runs_cli_remove(device: Device) -> None:
    """protects=`bootstrap: remove` runs `preloop agents bootstrap --remove
    --quiet` when the binary exists and reports offboarded; fails_when=the
    binary is left untouched or not asked; no_claim=the CLI is a fake."""
    arm_bootstrap(device)
    device.run_script("bootstrap.sh", "start")
    device.run_script("bootstrap.sh", "remove")
    calls = (device.home / "cli-calls").read_text().splitlines()
    assert calls[-1] == "agents bootstrap --remove --quiet"
    assert statuses(device)[-1] == ("offboarded", None)


@posix_only
def test_remove_cli_failure_reports_failed_and_keeps_state(device: Device) -> None:
    """protects=A failed CLI removal remains retryable and never reports offboarded;
    fails_when=state is lost or offboarding is acknowledged; no_claim=failing
    CLI fixture.
    """
    asset = arm_bootstrap(device, rc=7)
    target = device.home / ".local/bin/preloop"
    target.parent.mkdir(parents=True)
    target.write_bytes(asset)
    target.chmod(0o755)
    marker = device.write(".preloop/org-bootstrap/installed-by-bootstrap", "")
    run = device.run_script("bootstrap.sh", "remove")
    assert run.code == 0
    assert (device.home / "cli-calls").read_text().splitlines() == [
        "agents bootstrap --remove --quiet"
    ]
    assert statuses(device) == [("failed", "remove_failed")]
    assert (device.data / "bootstrap-state").read_text() == "failed"
    assert marker.exists()
    assert target.exists()


@posix_only
def test_report_start_launches_bootstrap(device: Device) -> None:
    """protects=a report response with bootstrap action start runs the
    starter from the background job; fails_when=the instruction is ignored;
    no_claim=none beyond protects."""
    arm_bootstrap(device)
    report = json.loads((FIXTURES_DIR / "report.json").read_text())
    report["bootstrap"]["action"] = "start"
    device.server.set_json("POST /api/v1/claude-org/devices/report", report)
    device.run_script("inventory.sh")
    assert (device.home / ".local/bin/preloop").exists()


@posix_only
def test_concurrent_session_starts_one_bootstrap(device: Device) -> None:
    """protects=two SessionStart hooks within 100 ms start exactly one
    bootstrap run end to end (criterion 7); fails_when=two downloads or two
    CLI runs; no_claim=none beyond protects."""
    arm_bootstrap(device, delay_s=1.0)
    report = json.loads((FIXTURES_DIR / "report.json").read_text())
    report["bootstrap"]["action"] = "start"
    device.server.set_json("POST /api/v1/claude-org/devices/report", report)
    threads = [
        threading.Thread(target=device.run_hook, args=("SessionStart", "{}"))
        for _ in range(2)
    ]
    for t in threads:
        t.start()
        time.sleep(0.05)
    for t in threads:
        t.join()
    assert device.wait_for(lambda: (device.home / "cli-calls").exists(), 30)
    time.sleep(2)
    assert len(device.server.calls("GET /assets/preloop")) == 1
    assert len((device.home / "cli-calls").read_text().splitlines()) == 1


# --- packaging -------------------------------------------------------------------


def test_marketplace_build_is_self_contained(built: Path) -> None:
    """protects=the published layout: marketplace.json lists preloop and
    preloop-strict, each with its own manifest, hooks and every script for
    both shells, and all versions agree; fails_when=a plugin directory relies
    on a file outside itself (Claude Code caches each plugin separately) or a
    version drifts; no_claim=the push to preloop/claude-plugins is not run
    here."""
    market = json.loads((built / ".claude-plugin/marketplace.json").read_text())
    assert market["name"] == "preloop"
    assert [p["name"] for p in market["plugins"]] == ["preloop", "preloop-strict"]
    scripts = {
        "session-start",
        "pre-tool-use",
        "config-change",
        "inventory",
        "bootstrap",
        "lib",
    }
    for plugin in market["plugins"]:
        root = built / plugin["source"]
        manifest = json.loads((root / ".claude-plugin/plugin.json").read_text())
        assert manifest["name"] == plugin["name"]
        assert set(manifest["userConfig"]) == {"url", "org", "enroll", "rev"}
        for name in scripts:
            for ext in ("sh", "ps1"):
                assert (root / "scripts" / f"{name}.{ext}").is_file(), (root, name, ext)
        assert (root / "scripts" / "run-hook.sh").is_file()
    check = SOURCE / "build" / "check-versions.sh"
    assert subprocess.run(["sh", str(check), str(built)]).returncode == 0
    lib = built / "plugins/preloop/scripts/lib.sh"
    original = lib.read_text()
    lib.write_text(
        original.replace('PRELOOP_PLUGIN_VERSION="', 'PRELOOP_PLUGIN_VERSION="9')
    )
    try:
        assert subprocess.run(["sh", str(check), str(built)]).returncode == 1
    finally:
        lib.write_text(original)


def test_failed_platform_signature_refused(device: Device) -> None:
    """protects=an asset whose manifest names a platform signature it does
    not carry (an unsigned file) is deleted, never run, and reported failed:
    checksum_mismatch, with codesign on macOS (sh) and
    Get-AuthenticodeSignature on Windows (PowerShell) (#2867 criterion 12);
    fails_when=the hash alone lets it install; no_claim=a validly signed asset
    is not exercised (no release is signed yet, #1343); skipped where the
    platform tool is absent."""
    if device.shell == "sh" and not Path("/usr/bin/codesign").exists():
        pytest.skip("codesign is macOS only")
    if device.shell == "powershell" and not WINDOWS:
        pytest.skip("Get-AuthenticodeSignature is Windows only")
    kind = "apple-notarized" if device.shell == "sh" else "authenticode"
    arm_bootstrap(device, signature={"kind": kind, "identity": "EXAMPLE1234"})
    device.run_script("bootstrap.sh", "start")
    assert statuses(device)[-1] == ("failed", "checksum_mismatch")
    assert not (device.home / "cli-calls").exists()
    assert not (device.home / ".local/bin/preloop").exists()


# --- seat claims without `claude` on PATH (launches by absolute path or from
# an IDE with a reduced PATH) -------------------------------------------------


def path_without_claude(device: Device) -> None:
    """Replace PATH with the allowed tools minus `claude`."""
    bare = device.root / "no-claude-bin"
    bare.mkdir(exist_ok=True)
    for tool in device.bin_dir.iterdir():
        if tool.name != "claude":
            (bare / tool.name).symlink_to(tool.resolve())
    device.env["PATH"] = str(bare)


@posix_only
def test_claim_finds_claude_outside_path(device: Device) -> None:
    """protects=the claim carries the seat claims when `claude` is installed
    at its usual per-user location but not on PATH; fails_when=the claim is
    sent with an empty organization id (the server answers 422 and nothing
    enrolls); no_claim=other install locations are listed in lib.sh."""
    path_without_claude(device)
    local = device.home / ".local/bin"
    local.mkdir(parents=True)
    (local / "claude").symlink_to((device.bin_dir / "claude").resolve())
    assert device.run_script("inventory.sh").code == 0
    claim = device.server.calls("POST /api/v1/claude-org/devices/claim")[0]
    assert json.loads(claim.body)["claude_org_id"] == (
        "00000000-0000-4000-8000-000000000001"
    )


@posix_only
def test_claim_without_claude_is_reported_not_silent(device: Device) -> None:
    """protects=when no `claude` can be found the plugin does not send a claim
    the server must refuse, logs why, and tells the person once at the next
    session start; fails_when=it posts a claim with an empty organization id,
    or the failure is visible nowhere, or the message repeats;
    no_claim=how Claude Code renders systemMessage is checked live."""
    path_without_claude(device)
    assert device.run_script("inventory.sh").code == 0
    assert device.server.calls("POST /api/v1/claude-org/devices/claim") == []
    log = (device.home / ".preloop/logs/org-bootstrap.jsonl").read_text()
    assert '"step":"claim"' in log and '"reason":"claude_not_found"' in log
    first = device.run_hook("SessionStart", '{"source":"startup"}')
    message = json.loads(first.stdout.splitlines()[0])["systemMessage"]
    assert "could not register this device" in message
    assert "claude" in message
    time.sleep(0.5)
    second = device.run_hook("SessionStart", '{"source":"startup"}')
    assert "could not register" not in second.stdout


@posix_only
def test_existing_cli_version_read_with_version_subcommand(device: Device) -> None:
    """protects=the starter reads an existing CLI's version with `preloop
    version` (the CLI has no --version flag), so a new enough binary is kept;
    fails_when=it asks `--version`, reads nothing and replaces the binary;
    no_claim=none beyond protects."""
    arm_bootstrap(device)
    target = device.home / ".local/bin/preloop"
    target.parent.mkdir(parents=True)
    real_cli = """#!/bin/sh
echo "$*" >> "$HOME/cli-calls"
[ "$1" = version ] && echo "preloop version 1.2.0" && exit 0
[ "$1" = --version ] && echo "Error: unknown flag: --version" >&2 && exit 1
exit 0
"""
    target.write_text(real_cli)
    target.chmod(0o755)
    device.run_script("bootstrap.sh", "start")
    assert target.read_text() == real_cli
    calls = (device.home / "cli-calls").read_text().splitlines()
    assert calls[0] == "version"


@posix_only
def test_bootstrap_state_is_enrolled_after_the_handoff(device: Device) -> None:
    """protects=after the CLI enrolled, the plugin's own bootstrap-state says
    enrolled, not running; fails_when=it stays running; no_claim=the CLI
    reports enrolled to the server itself."""
    arm_bootstrap(device)
    device.run_script("bootstrap.sh", "start")
    assert (device.data / "bootstrap-state").read_text() == "enrolled"
    assert (device.data / "bootstrap-reason").read_text() == ""


@posix_only
def test_notice_and_claim_failure_share_one_system_message(device: Device) -> None:
    """protects=when the organization notice and a claim failure are both due,
    SessionStart prints one JSON document carrying both; fails_when=stdout
    holds two concatenated documents; no_claim=how Claude Code renders it."""
    session_and_wait(device)
    (device.data / "claim-failed").write_text("claude_not_found")
    run = device.run_hook("SessionStart", '{"source":"startup"}')
    message = json.loads(run.stdout)["systemMessage"]
    assert message.startswith("Your organization (Example Org) uses Preloop")
    assert "could not register this device" in message


@pytest.mark.skipif(not WINDOWS, reason="Windows PowerShell and cmd.exe fixture")
def test_windows_stateless_session(device: Device) -> None:
    """protects=an unwritable Windows data path still reports and denies a skill;
    fails_when=the session saves a token, omits stateless or misses the deny;
    no_claim=a file blocks directory creation and a cmd fixture supplies auth.
    """
    device.data.write_text("unwritable directory")
    run = device.run_hook("SessionStart", '{"source":"startup"}')
    assert run.code == 0 and not run.stdout, run.stderr
    [request] = device.server.calls("POST /api/v1/claude-org/devices/report")
    assert json.loads(request.body)["stateless"] is True
    assert device.data.read_text() == "unwritable directory"
    assert not list(device.root.rglob("device.json"))
    check = device.run_hook("PreToolUse", call("PreToolUse", "release-notes"))
    assert check.code == 0, check.stderr
    assert verdict("PreToolUse", check.stdout) == (
        "deny",
        "Not approved by Example Org",
    )
