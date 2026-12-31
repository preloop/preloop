"""Regression coverage for publication to self-hosted GitLab instances."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from preloop.agents.container import (
    ContainerAgentExecutor,
    provenance_failure_exit_shell,
)
from tests.agents.test_capture_shell_nounset import _markers, _run


@pytest.mark.parametrize("scheme", ["http", "https", ""])
def test_project_bound_clone_preserves_instance_scheme(scheme: str) -> None:
    """A project binding without a raw URL uses the tracker's scheme and port."""
    executor = ContainerAgentExecutor("codex", {}, "test-image")
    project = MagicMock(slug="example/app", organization=MagicMock(tracker_id="t"))
    tracker = MagicMock(
        tracker_type="gitlab",
        url=f"{scheme + '://' if scheme else ''}gitlab.example.com:53080",
        resolved_api_key="test-token",
        auth_type="api_token",
    )
    with (
        patch(
            "preloop.models.db.session.get_db_session", return_value=iter([MagicMock()])
        ),
        patch("preloop.models.crud.crud_project.get", return_value=project),
        patch("preloop.models.crud.crud_tracker.get", return_value=tracker),
    ):
        assert (
            executor._resolve_repository_clone_url(
                {"project_id": "p"}, 0, {"account_id": "a"}, {}
            )
            == f"{scheme or 'https'}://gitlab.example.com:53080/example/app.git"
        )


def test_unsupported_publication_scheme_is_diagnosed() -> None:
    """A skipped SSH publication leaves a useful operator diagnostic."""
    executor = ContainerAgentExecutor("codex", {}, "test-image")
    with patch.object(executor.logger, "warning") as warning:
        assert (
            executor._build_pr_or_mr_create_shell(
                execution_context={},
                git_config={},
                token_ref="${TOKEN}",
                tracker_type="gitlab",
                host_kind=None,
                repo_url="ssh://git@gitlab.example.com/example/app.git",
                safe_target="preloop/issue-1",
                safe_source="main",
            )
            == ""
        )
    warning.assert_called_once()
    assert "unsupported" in warning.call_args.args[0]


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("existing", [False, True])
def test_gitlab_publication_preserves_instance_url(
    tmp_path: Path, scheme: str, existing: bool
) -> None:
    """Create, lookup and capture use the instance's scheme and custom port."""
    base = f"{scheme}://host.docker.internal:53080"
    executor = ContainerAgentExecutor("codex", {}, "test-image")
    script = executor._build_pr_or_mr_create_shell(
        execution_context={},
        git_config={},
        token_ref="${TOKEN}",
        tracker_type="gitlab",
        host_kind=None,
        repo_url=f"{base}/example/subgroup.gitlab/app.git",
        safe_target="preloop/issue-1",
        safe_source="main",
    )
    api_url = f"{base}/api/v4/projects/example%2Fsubgroup.gitlab%2Fapp/merge_requests"
    assert api_url in script
    assert f"{api_url}?state=opened&source_branch=preloop/issue-1" in script
    assert f"{api_url}/" in script  # Existing MR provenance update.
    if scheme == "http":
        assert "https://host.docker.internal" not in script
    # Run only the capture block, with the same fake REST responses as the
    # strict-shell regression suite. An HTTP URL must survive extraction too.
    capture = script[script.index("    # Initialised here") :]
    url = f"{base}/example/subgroup.gitlab/app/-/merge_requests/5"
    response = json.dumps(
        {"iid": 5, "source_branch": "preloop/issue-1", "web_url": url}
    )
    completed = _run(
        tmp_path,
        capture,
        response='{"message":"already exists"}' if existing else response,
        lookup="[" + response + "]",
        flags=("-euo", "pipefail"),
    )
    assert completed.returncode == 0, completed.stderr
    assert _markers(completed.stdout) == [
        {"url": url, "branch": "preloop/issue-1", "provider": "gitlab"}
    ]


@pytest.mark.parametrize(
    "scenario,attempts,success",
    [
        ("feedback", 0, True),
        ("wrong_iid", 0, False),
        ("lag", 2, True),
        ("late", 7, True),
        ("missing", 7, False),
        ("late_timeout", 4, False),
        ("extra_error", 1, False),
        ("duplicate_key", 1, False),
        ("server_error", 1, False),
        ("invalid", 1, False),
        ("duplicate", 1, True),
        ("wrong", 1, False),
        ("fork", 1, False),
        ("other_base", 1, False),
        ("timeout", 1, False),
        ("ambiguous", 1, False),
    ],
)
def test_gitlab_push_and_publish(
    tmp_path: Path, scenario: str, attempts: int, success: bool
) -> None:
    """Compare every POST with the branch actually pushed to a bare origin."""
    branch = "preloop/issue-42-abc12345"
    repo = tmp_path / "repo"
    repo.mkdir()
    evidence = tmp_path / "workspace/evidence"
    evidence.mkdir(parents=True)
    (evidence / "pr-lookup.json").write_text(
        '[{"web_url":"https://example.com/merge_requests/9"}]'
    )
    # Repository zero already published. Repository one is being rerun.
    previous = evidence / "mr-rejected-0-1.json"
    previous.write_text("previous repository")
    delays = [1, 2, 4, 8, 16, 32]
    for attempt in range(1, len(delays) + 1):
        (evidence / f"mr-rejected-1-{attempt}.json").write_text("stale")
    env = dict(
        os.environ,
        HOME=str(tmp_path),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        PRELOOP_DISABLE_TELEMETRY="true",
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        TOKEN="synthetic",
        SCENARIO=scenario,
    )

    def git(*args: str) -> str:
        """Run an isolated local Git command."""
        return subprocess.check_output(
            ["git", *args], cwd=repo, env=env, text=True
        ).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Jane Doe")
    git("config", "user.email", "jane@example.com")
    git("commit", "--allow-empty", "-m", "Seed")
    git("clone", "--bare", ".", "../origin")
    git("remote", "add", "origin", "../origin")
    git("checkout", "-b", branch)
    git("commit", "--allow-empty", "-m", "Implement change")
    curl = tmp_path / "curl"
    curl.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv
out = Path(args[args.index("-o") + 1])
scenario = os.environ["SCENARIO"]
mr = dict(iid=7, source_branch="preloop/issue-42-abc12345", target_branch="main",
          web_url="https://gitlab.example.com/group/app/-/merge_requests/7")
if "POST" in args:
    raw = Path(args[args.index("--data-binary")+1][1:]).read_bytes()
    with Path("posts").open("ab") as stream:
        stream.write(raw + b"\\n")
    code, body = 400, {"message":{"source_branch":["does not exist"]}}
    sleeps = Path("sleeps")
    elapsed = sum(map(int, sleeps.read_text().split())) if sleeps.exists() else 0
    if scenario == "late" and elapsed >= 60:
        code, body = 201, mr
    elif scenario == "late_timeout" and elapsed >= 7:
        out.write_text(json.dumps(body))
        print(400, end="")
        sys.exit(28)
    elif scenario == "extra_error":
        body["error"] = "invalid request"
    elif scenario == "duplicate_key":
        out.write_text('{"message":"other","message":{"source_branch":["does not exist"]}}')
        print(400, end="")
        sys.exit(0)
    elif scenario == "server_error":
        code = 500
    elif scenario == "lag" and elapsed >= 1:
        code, body = 201, mr
    elif scenario == "invalid":
        body = {"message":{"target_branch":["does not exist"]}}
    elif scenario == "timeout":
        sys.exit(28)
    elif scenario in ("duplicate", "wrong", "fork", "other_base", "ambiguous"):
        code, body = 409, {"message":"already exists"}
    out.write_text(json.dumps(body))
    print(code, end="")
else:
    if scenario == "wrong":
        mr["source_branch"] = "other"
    if scenario == "fork":
        mr.update(source_project_id=1, target_project_id=2)
    if scenario == "other_base":
        mr["target_branch"] = "release"
    if scenario == "timeout":
        sys.exit(28)
    if scenario == "wrong_iid":
        mr["iid"] = 8
    rows = [mr] if scenario in (
        "duplicate", "wrong", "fork", "other_base", "feedback", "wrong_iid"
    ) else []
    out.write_text(json.dumps([mr, mr] if scenario == "ambiguous" else rows))
""")
    curl.chmod(0o755)
    executor = ContainerAgentExecutor("codex", {}, "test-image")
    script = executor._build_git_push_shell(branch, resume_rebase=False)
    script += "\nCOMMIT_COUNT=1\nsleep() { echo $1 >> sleeps; }\n"
    context = {}
    if not attempts:
        context["feedback_pr_url"] = (
            "https://gitlab.example.com/group/app/-/merge_requests/7"
        )
    script += executor._build_pr_or_mr_create_shell(
        execution_context=context,
        git_config={},
        token_ref="${TOKEN}",
        tracker_type="gitlab",
        host_kind=None,
        repo_url="https://gitlab.example.com/group/app.git",
        safe_target=branch,
        repo_index=1,
        safe_source="main",
    )
    script += provenance_failure_exit_shell()
    script = script.replace("/workspace", str(tmp_path / "workspace")).replace(
        "/tmp/preloop-", str(tmp_path / "preloop-")
    )
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert git("ls-remote", "origin", f"refs/heads/{branch}").split()[0] == git(
        "rev-parse", "HEAD"
    )
    posts_file = repo / "posts"
    posts = posts_file.read_bytes().splitlines() if posts_file.exists() else []
    assert posts == [(evidence / "pr-payload.json").read_bytes()] * attempts
    assert previous.read_text() == "previous repository"
    sleeps = repo / "sleeps"
    waited = list(map(int, sleeps.read_text().split())) if sleeps.exists() else []
    assert waited == delays[: max(attempts - 1, 0)]
    for attempt in range(max(attempts, 1), len(delays) + 1):
        assert not (evidence / f"mr-rejected-1-{attempt}.json").exists()
    for attempt in range(1, attempts):
        rejection = json.loads(
            (evidence / f"mr-rejected-1-{attempt}.json").read_bytes()
        )
        assert rejection == {"message": {"source_branch": ["does not exist"]}}
    if scenario == "missing":
        assert json.loads((evidence / "pr.json").read_bytes()) == {
            "message": {"source_branch": ["does not exist"]}
        }
    payload = json.loads((evidence / "pr-payload.json").read_bytes())
    assert payload["source_branch"] == branch
    assert payload["target_branch"] == "main"
    assert payload["title"] == "Implement change"
    assert (result.returncode == 0) == success, result.stdout + result.stderr
    assert len(_markers(result.stdout)) == int(success)
    if not success:
        from preloop.agents.publication_failure import scan_publication_failure

        failure = scan_publication_failure(result.stdout)
        assert failure and "GitLab did not confirm" in failure[1]
