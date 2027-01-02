"""The server and the CLI agree on which hook commands are Preloop's own."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from preloop.services.claude_org_settings import build_org_hooks_block
from preloop.services.preloop_hooks import ARGUMENTS, own_command, read_hooks

ROOT = Path(__file__).resolve().parents[2]
CORPUS: dict[str, Any] = json.loads(
    (ROOT / "cli/internal/cmd/testdata/preloop-hook-commands.json").read_text("utf-8")
)
OWN = "preloop agents permission-hook --source claude_code"


def expected(place: str) -> str | None:
    """The corpus writes "no" where the matcher answers None."""
    return None if place == "no" else place


def test_the_argument_lists_are_the_same() -> None:
    """protects=one list on both sides; fails_when=only one side learns a
    command; no_claim=installers, which the CLI test runs.
    """
    assert ARGUMENTS == set(CORPUS["arguments"])


@pytest.mark.parametrize("case", CORPUS["executables"], ids=lambda c: repr(c["text"]))
def test_programs(case: dict[str, str]) -> None:
    """protects=the program in front; fails_when=an expansion, a prefix, a
    relative path or another name counts as Preloop.
    """
    for arguments in ARGUMENTS:
        assert own_command(f"{case['text']} {arguments}") == expected(case["place"])


@pytest.mark.parametrize("command", CORPUS["foreign"], ids=repr)
def test_foreign_commands(command: str) -> None:
    """protects=the rest of the command; fails_when=anything is added to it."""
    assert own_command(command) is None


@pytest.mark.parametrize("case", CORPUS["redacted"], ids=lambda c: repr(c["text"]))
def test_redacted_commands(case: dict[str, Any]) -> None:
    """protects=text with replaced values; fails_when=a placeholder the author
    typed, or one that can hide shell signs, is read as a home directory.
    """
    assert own_command(case["text"], case["redactions"]) == expected(case["place"])


def test_writers_outside_the_cli_are_known() -> None:
    """protects=hooks the server and the Codex plugin write; fails_when=one of
    them gains a flag the matcher does not know.
    """
    groups = build_org_hooks_block()["hooks"].values()
    commands = {h["command"] for g in groups for one in g for h in one["hooks"]}
    assert len(commands) == 2
    assert {own_command(command) for command in commands} == {"usual"}

    flow = (ROOT / "backend/preloop/agents/codex_native_hook.py").read_text("utf-8")
    (arguments,) = re.findall(r"_pl_hook_cmd=\"'\$_pl_cli' (.+)\"", flow)
    assert arguments in ARGUMENTS
    plugin = (ROOT / "runtime-plugins/codex-preloop/src/employee.ts").read_text("utf-8")
    (base,) = re.findall(r"const hook = `\$\{quote\(cli\)\} (.+)`;", plugin)
    (event,) = re.findall(r"command: hook \+ .*\? \"(.+)\" : \"\"", plugin)
    assert {base, base + event} <= ARGUMENTS


@pytest.mark.parametrize(
    ("commands", "count", "own"),
    [
        ([OWN], 1, True),
        ([OWN, OWN], 2, True),
        ([OWN, "audit-hook"], 1, False),
        ([OWN, None], 2, False),
        ([f"/srv/{OWN}"], 1, False),
        ([None], None, False),
        ([], None, False),
    ],
)
def test_reading_a_hook(
    commands: list[str | None], count: int | None, own: bool
) -> None:
    """protects=what is stored beside the text; fails_when=unread or foreign
    commands make a hook Preloop's own.
    """
    hooks = [{"command": c} if c is not None else {"status": "x"} for c in commands]
    reading = read_hooks({"hooks": hooks})
    assert (reading.commands, reading.own) == (count, own)
