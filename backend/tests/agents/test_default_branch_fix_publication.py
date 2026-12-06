"""Publish the Daily CI and QA repair title and configured label."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest

from preloop.agents import container
from preloop.utils.pr_metadata import ci_health_branch_prefix


@pytest.mark.parametrize(
    ("check_id", "guard_enabled", "repair"),
    [
        ("repair_default", True, True),
        ("main_red", None, True),
        ("main_red", False, False),
        ("observe_default", False, False),
    ],
)
def test_default_branch_fix_clone_and_publication(
    monkeypatch: pytest.MonkeyPatch,
    check_id: str,
    guard_enabled: bool | None,
    repair: bool,
) -> None:
    """Use the evaluated guard to choose the branch and metadata for each repo."""
    executor = container.ContainerAgentExecutor(
        agent_type="codex", config={}, image="test-image", use_kubernetes=False
    )
    flow_id = UUID(int=1)
    execution_id = UUID("12345678-0000-0000-0000-000000000000")
    check = {
        "type": "default_branch_ci",
        "matched": True,
        "items": [
            {
                "repository": "example-team/api",
                "branch": "main",
                "state": "failing",
                "failing_checks": [{"name": "Tests"}],
            }
        ],
    }
    if guard_enabled is not None:
        check["skip_if_own_fix_open"] = guard_enabled
    repositories = [
        {
            "repository_url": f"https://github.com/example-team/{name}.git",
            "clone_path": f"/workspace/{name}",
            "source_branch": branch,
            "tracker_id": "example-tracker",
        }
        for name, branch in [("api", "main"), ("web", "release")]
    ]
    context = {
        "flow_id": str(flow_id),
        "execution_id": str(execution_id),
        "git_clone_config": {
            "enabled": True,
            "repositories": repositories,
            "create_pull_request": True,
            "default_branch_fix_label": "ci repair",
        },
        "git_credentials_map": {
            "example-tracker": {"token": "synthetic", "type": "github"}
        },
        "trigger_event_data": {
            "source": "schedule",
            "payload": {"precheck": {"decision": "run", "checks": {check_id: check}}},
        },
    }
    payload = Mock(wraps=container.build_write_pr_payload_shell)
    monkeypatch.setattr(container, "build_write_pr_payload_shell", payload)
    ordinary = ci_health_branch_prefix(str(flow_id)) + execution_id.hex[:8]
    red = ci_health_branch_prefix(str(flow_id), red=True) + execution_id.hex[:8]
    api_target = red if repair else ordinary

    clone = executor._prepare_git_clone_command(context)
    post = executor._prepare_git_post_execution_commands(context)

    assert f"main..{api_target}" in post
    assert f"release..{ordinary}" in post
    assert (
        f"cd /workspace/api\necho Setting up branches: source=main, target={api_target}"
        in clone
    )
    assert (
        f"cd /workspace/web\necho Setting up branches: source=release, target={ordinary}"
        in clone
    )
    api, web = [call.kwargs for call in payload.call_args_list]
    assert (api["head"], api["base"]) == (api_target, "main")
    assert api["fix_title"] == ("Fix the default branch: Tests" if repair else "")
    assert api["fix_label"] == ("ci repair" if repair else "")
    assert (web["head"], web["base"], web["fix_title"], web["fix_label"]) == (
        ordinary,
        "release",
        "",
        "",
    )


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
