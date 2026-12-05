"""Publish the Daily CI and QA repair title and configured label."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from preloop.agents import container


@pytest.mark.parametrize("kind", ["github", "gitlab"])
@pytest.mark.parametrize("repair", [True, False])
def test_default_branch_fix_metadata(tmp_path: Path, kind: str, repair: bool) -> None:
    """Only a default-branch fix carries the configured label."""
    payload_file = tmp_path / "payload.json"
    labels_file = tmp_path / "labels.json"
    title = "Fix the default branch: tests" if repair else ""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    result = workspace / "result.json"
    result.write_text(json.dumps({"pull_request": {"title": "CI improvement"}}))
    script = container.WRITE_PR_PAYLOAD_PY.replace("/workspace/", str(workspace) + "/")
    subprocess.run(
        [
            sys.executable,
            "-",
            str(payload_file),
            "branch",
            "main",
            kind,
            "",
            "CI health",
            "",
            "1",
            "",
            title,
            "ci repair",
            str(labels_file),
        ],
        input=script,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(payload_file.read_text())
    assert payload["title"] == (title or "CI improvement")
    if kind == "gitlab" and repair:
        assert payload["labels"] == "ci repair"
    else:
        assert "labels" not in payload
    if kind == "github" and repair:
        assert json.loads(labels_file.read_text()) == {"labels": ["ci repair"]}
    else:
        assert not labels_file.exists()


@pytest.mark.parametrize("opened", [True, False])
def test_github_label_write_is_scoped_to_the_new_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: bool
) -> None:
    """The wrapper creates a missing label and applies it only after HTTP 201."""
    labels = tmp_path / "labels.json"
    labels.write_text('{"labels": ["ci repair"]}')
    response = tmp_path / "response.json"
    response.write_text('{"number": 42}')
    monkeypatch.setattr(container, "PR_FIX_LABEL_FILE", labels)
    monkeypatch.setattr(container, "PR_RESPONSE_FILE", response)
    api_url = "https://api.github.com/repos/example-team/app"
    shell = container._github_fix_label_shell(
        token_ref="synthetic", api_url=api_url, label="ci repair"
    )
    prefix = f"""HTTP_CODE={"201" if opened else "422"}
PRELOOP_PR_PY={sys.executable}
curl() {{
    url="${{!#}}"
    echo "$url" >&2
    case "$url" in
      */labels/ci%20repair) echo 404 ;;
      */issues/42/labels) echo 200 ;;
    esac
}}
"""
    result = subprocess.run(
        ["bash", "-eu"],
        input=prefix + shell,
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stderr.splitlines() == (
        [
            f"{api_url}/labels/ci%20repair",
            f"{api_url}/labels",
            f"{api_url}/issues/42/labels",
        ]
        if opened
        else []
    )
