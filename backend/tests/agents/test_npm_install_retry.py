"""Runs of the generated scripts against an npm that fails like a registry."""

import os
import subprocess
from pathlib import Path

import pytest

from preloop.agents.codex import CodexAgent
from preloop.agents.harness import DeepSeekAgent, PiAgent
from preloop.agents.npm_install import NPM_RETRY_FUNCTION, retried_npm_install
from preloop.agents.opencode import OpenCodeAgent
from preloop.services.flow_environment import EnvironmentProfile

ETARGET = (
    "npm error code ETARGET\nnpm error notarget No matching version found for x@1.0.0."
)
HARNESS = {
    PiAgent: "pi",
    DeepSeekAgent: "deepseek",
    CodexAgent: "codex",
    OpenCodeAgent: "opencode",
}
AGENTS = list(HARNESS)


def _tool(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text(f"#!/bin/bash\n{body}\n")
    path.chmod(0o755)


def _run(
    tmp_path: Path, script: str, *, error: str, failures: int
) -> tuple[subprocess.CompletedProcess[str], int, list[int]]:
    """Run ``script``; return its result, the npm calls and the pauses."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "error").write_text(error)
    _tool(
        bin_dir,
        "npm",
        f'echo "online=${{npm_config_prefer_online:-}} $*" >> "{tmp_path}/calls"\n'
        f'if [ "$(wc -l < "{tmp_path}/calls")" -le {failures} ]; then\n'
        f'  cat "{tmp_path}/error" >&2; exit 7\nfi\necho "added 1 package"',
    )
    _tool(bin_dir, "sleep", f'echo "$1" >> "{tmp_path}/pauses"')
    result = subprocess.run(
        ["bash", "-c", script],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    pauses = tmp_path / "pauses"
    return (
        result,
        len((tmp_path / "calls").read_text().splitlines()),
        [int(line) for line in pauses.read_text().split()] if pauses.exists() else [],
    )


def _script(
    agent_class: type, *, environment_profile: EnvironmentProfile | None = None
) -> str:
    agent = agent_class({})
    agent.environment_profile = environment_profile
    context = {
        "prompt": "Example",
        "execution_id": "example",
        "flow_name": "Example",
        "model_identifier": "example-model",
        "model_provider": "openai",
        "agent_config": {},
        "allowed_mcp_servers": [],
        "allowed_mcp_tools": [],
    }
    builder = {
        CodexAgent: "_build_codex_script",
        OpenCodeAgent: "_build_opencode_script",
    }.get(agent_class, "_build_harness_script")
    return getattr(agent, builder)(context)


def _install_part(script: str) -> str:
    """The script from the retry function through its last npm install."""
    lines = script.splitlines()
    first = lines.index("preloop_retry_npm() {")
    last = max(i for i, line in enumerate(lines) if "preloop_retry_npm npm" in line)
    if lines[last + 1].strip() == "fi":
        last += 1
    return "\n".join(["set -euo pipefail", *lines[first : last + 1], "echo STARTED"])


@pytest.mark.parametrize("agent_class", AGENTS)
def test_generated_script_waits_for_the_registry(
    tmp_path: Path, agent_class: type
) -> None:
    script = _install_part(_script(agent_class))

    result, calls, pauses = _run(tmp_path, script, error=ETARGET, failures=2)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "STARTED" in result.stdout
    assert pauses == [5, 10]
    # The Pi and DeepSeek harnesses install their plugin and then the CLI.
    assert calls == (4 if agent_class in (PiAgent, DeepSeekAgent) else 3)


@pytest.mark.parametrize("agent_class", AGENTS)
def test_generated_script_gives_up_with_the_failure_text(
    tmp_path: Path, agent_class: type
) -> None:
    script = _install_part(_script(agent_class))

    result, calls, pauses = _run(tmp_path, script, error=ETARGET, failures=99)

    assert result.returncode == 7
    assert "STARTED" not in result.stdout
    assert "No matching version found for x@1.0.0." in result.stdout
    assert calls == 8
    assert sum(pauses) == pytest.approx(360, abs=10)
    assert pauses[:6] == sorted(pauses[:6])


@pytest.mark.parametrize("agent_class", AGENTS)
def test_environment_profile_never_installs(agent_class: type) -> None:
    profile = EnvironmentProfile(
        image="example.com/project@sha256:" + "a" * 64,
        harness=HARNESS[agent_class],
    )
    script = _script(agent_class, environment_profile=profile)

    assert "exit 78" in script
    assert "preloop_retry_npm" not in script
    assert "npm install" not in script


@pytest.mark.parametrize(
    ("error", "retried"),
    [
        ("npm error code E404", True),
        ("npm ERR! code E503", True),
        ("npm error code ECONNRESET", True),
        ("npm error code EAI_AGAIN", True),
        ("npm error network request to https://registry.example failed", True),
        ("npm error code ENOSPC", False),
        ("npm error code EACCES", False),
        ("npm error code E401", False),
        ("npm error code EINTEGRITY", False),
    ],
)
def test_only_a_failure_that_can_pass_is_retried(
    tmp_path: Path, error: str, retried: bool
) -> None:
    script = f"set -e\n{NPM_RETRY_FUNCTION}\n{retried_npm_install('example')}"

    result, calls, _ = _run(tmp_path, script, error=error, failures=1)

    assert (calls, result.returncode) == ((2, 0) if retried else (1, 7))


def test_a_retry_does_not_trust_the_cached_package_list(tmp_path: Path) -> None:
    script = (
        f"set -e\n{NPM_RETRY_FUNCTION}\n{retried_npm_install('example')}\n"
        'echo "after=${npm_config_prefer_online:-unset}"'
    )

    result, _, _ = _run(tmp_path, script, error=ETARGET, failures=1)

    assert (tmp_path / "calls").read_text().splitlines() == [
        "online= install example",
        "online=true install example",
    ]
    assert "after=unset" in result.stdout


def test_slow_attempts_use_up_the_same_six_minutes(tmp_path: Path) -> None:
    """Each round takes a minute more than its pause, on the shell's own clock."""
    clock = (
        f'sleep() {{ echo "$1" >> "{tmp_path}/pauses"; '
        "SECONDS=$((SECONDS + $1 + 60)); }"
    )
    script = f"set -e\n{clock}\n{NPM_RETRY_FUNCTION}\n{retried_npm_install('example')}"

    result, calls, pauses = _run(tmp_path, script, error=ETARGET, failures=99)

    # 315 seconds are gone after the fourth round, so the fifth pause is cut
    # short, and nothing starts after the limit.
    assert pauses[:4] == [5, 10, 20, 40]
    assert pauses[4] == pytest.approx(45, abs=3)
    assert (len(pauses), calls) == (5, 6)
    assert result.returncode == 7
    assert "No matching version found" in result.stdout
