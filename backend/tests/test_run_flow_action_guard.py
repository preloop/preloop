"""Offline checks for the run-flow action inputs and CLI compatibility."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml  # type: ignore[import-untyped]

from tests.ci_workflow import REPO_ROOT

ACTION = REPO_ROOT / ".github" / "actions" / "run-flow" / "action.yml"


def _check_inputs(token: str) -> subprocess.CompletedProcess[str]:
    document = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    script = next(
        step["run"]
        for step in document["runs"]["steps"]
        if step.get("name") == "Check inputs"
    )
    env = os.environ.copy()
    env.update(
        {
            "PRELOOP_ACTION_TOKEN": token,
            "MODE": "hosted",
            "LABELS": "",
            "PAYLOAD": "",
            "RUNNER_OS": "Linux",
        }
    )
    return subprocess.run(
        ["bash", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


def test_whitespace_around_a_ci_token_is_still_rejected() -> None:
    for token in ("ci_synthetic", " ci_synthetic", "ci_ synthetic", "\tci_synthetic\n"):
        result = _check_inputs(token)
        assert result.returncode == 1, token
        assert "restricted CI tokens" in result.stdout


def test_a_non_ci_token_is_not_rejected() -> None:
    for token in ("plt_synthetic", "  plt_synthetic  "):
        result = _check_inputs(token)
        assert result.returncode == 0, (token, result.stdout, result.stderr)


def test_default_cli_supports_one_shot_runners() -> None:
    """Keep the default on a verified stable release with both runner flags."""
    document = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    assert document["inputs"]["cli-version"]["default"] == "1.0.2"


def test_unsupported_cli_override_fails_before_runner_start(tmp_path: Path) -> None:
    """Pass the selected release to installation and check its actual capabilities."""
    document = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    steps = {step["name"]: step for step in document["runs"]["steps"]}
    install = steps["Install the Preloop CLI"]
    runner = steps["Start a one-shot ephemeral runner"]
    assert install["env"]["PRELOOP_VERSION"] == "${{ inputs.cli-version }}"
    assert runner["env"]["CLI_VERSION"] == "${{ inputs.cli-version }}"
    stubs = """
    docker() { return 0; }
    preloop() {
        echo "$*" >> "$RUNNER_TEMP/calls"
        echo 'Usage: preloop runner fg --labels strings'
    }
    nohup() { echo started >> "$RUNNER_TEMP/calls"; }
    """
    result = subprocess.run(
        ["bash", "-c", stubs + runner["run"]],
        capture_output=True,
        text=True,
        env={
            "CLI_VERSION": "0.15.0",
            "PRELOOP_DISABLE_TELEMETRY": "true",
            "RUNNER_LABEL": "ci-example",
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_ENV": str(tmp_path / "env"),
            "TIMEOUT": "1m",
        },
        check=False,
    )
    assert result.returncode == 1
    assert "CLI 0.15.0 has no one-shot ephemeral mode" in result.stdout
    assert (tmp_path / "calls").read_text().splitlines() == ["runner fg --help"]
