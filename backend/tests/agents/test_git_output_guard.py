"""Exercise the shared publication shell with local Git repositories."""

import os
import subprocess
from pathlib import Path

import pytest

from preloop.agents.container import ContainerAgentExecutor
from preloop.agents.git_output_guard import GUARD_SECRET, git_output_guard

DUMMY = "synthetic-runtime-value-123456"


def git(repo: Path, *args: str) -> str:
    """Run Git locally with a synthetic identity."""
    return subprocess.check_output(
        ["git", "-c", "user.name=Tester", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        text=True,
    ).strip()


@pytest.mark.parametrize("mode", ["push", "isolated", "restored", "moved", "clean"])
def test_publication_history(tmp_path: Path, mode: str) -> None:
    """A later removal must not hide a leak or destroy tracked config."""
    repo = tmp_path / "workspace"
    repo.mkdir()
    remote = tmp_path / "remote.git"
    git(repo, "init", "-q", "--bare", str(remote))
    git(repo, "init", "-q", "-b", "main")
    git(repo, "remote", "add", "origin", str(remote))
    config = repo / "opencode.json"
    config.write_text("{}")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-qb", "topic")
    value = "example" if mode in {"clean", "moved"} else DUMMY
    if mode == "restored":
        value = "flow_" + "Z9a_" * 10 + "xyz"
    config.write_text('{"apiKey":"' + value + '"}')
    git(repo, "commit", "-qam", "edit")
    config.write_text('{"theme":"dark"}')
    git(repo, "commit", "-qam", "update")
    executor = ContainerAgentExecutor("codex", {}, "test-image", use_kubernetes=False)
    context = {
        "account_api_token": DUMMY,
        "_git_target_branch": "topic",
        "_git_source_branch": "main",
        "git_clone_config": {
            "enabled": True,
            "publication_mode": "isolated" if mode == "isolated" else "legacy",
            "repositories": [
                {
                    "repository_url": "https://example.com/org/repo.git",
                    "clone_path": "/workspace",
                }
            ],
        },
    }
    shell = executor._prepare_git_post_execution_commands(context).replace(
        "/workspace", str(repo)
    )
    launch = executor._git_credential_env(context)
    assert launch[GUARD_SECRET] not in shell
    if mode == "moved":
        shell = shell.replace(
            'echo "Wrote git recovery',
            'git update-ref refs/heads/topic HEAD~1\n  echo "Wrote git recovery',
        )
    assert DUMMY not in shell
    result = subprocess.run(
        ["bash", "-c", shell],
        cwd=repo,
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), **launch},
    )
    assert DUMMY not in result.stdout + result.stderr
    pushed = git(remote, "branch", "--list", "topic")
    if mode == "clean":
        assert result.returncode == 0 and pushed
    elif mode == "moved":
        assert result.returncode != 0 and not pushed
        return
    else:
        assert result.returncode != 0 and not pushed
        assert not (repo / "evidence/branch.bundle").exists()
        assert not (repo / "evidence/branch.patch").exists()
    assert config.read_text() == '{"theme":"dark"}'


def test_cache_exclusion(tmp_path: Path) -> None:
    """Broad staging keeps tracked bytecode and unrelated cache contents."""
    git(tmp_path, "init", "-q")
    cache = tmp_path / "pkg" / "__pycache__"
    cache.mkdir(parents=True)
    tracked = cache / "tracked.pyc"
    tracked.write_bytes(b"old")
    git(tmp_path, "add", "-f", ".")
    git(tmp_path, "commit", "-qm", "base")
    tracked.write_bytes(b"new")
    (cache / "generated.pyc").write_bytes(b"generated")
    (cache / "notes.txt").write_text("notes")
    executor = ContainerAgentExecutor("codex", {}, "test-image", use_kubernetes=False)
    commands = executor._evidence_exclude_commands(
        {
            "git_clone_config": {
                "enabled": True,
                "repositories": [
                    {
                        "clone_path": str(tmp_path),
                        "repository_url": "https://example.com/org/repo.git",
                    }
                ],
            }
        }
    )
    shell = " && ".join(commands)
    assert subprocess.run(["bash", "-c", "false && " + shell], cwd=tmp_path).returncode
    subprocess.run(["bash", "-c", shell], cwd=tmp_path, check=True)
    git(tmp_path, "add", "-A")
    assert git(tmp_path, "diff", "--cached", "--name-only").splitlines() == [
        "pkg/__pycache__/notes.txt",
        "pkg/__pycache__/tracked.pyc",
    ]


@pytest.mark.parametrize("case", ["binary", "error", "message", "branch"])
def test_guard_fails_closed(tmp_path: Path, case: str) -> None:
    """Cover raw object inspection, wrong push refs and unreadable objects."""

    git(tmp_path, "init", "-q", "-b", "topic")
    payload = b"\0" * (1024 * 1024 - 3) + DUMMY.encode() if case == "binary" else b"ok"
    (tmp_path / "file").write_bytes(payload)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", DUMMY if case == "message" else "test")
    if case == "error":
        oid = git(tmp_path, "rev-parse", "HEAD:file")
        (tmp_path / ".git/objects" / oid[:2] / oid[2:]).unlink()
    context = {"model_gateway_token": DUMMY}
    shell = git_output_guard(context, "other" if case == "branch" else "topic")
    result = subprocess.run(
        ["bash", "-c", shell + "echo published"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            GUARD_SECRET: context[GUARD_SECRET],
        },
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr == "Git publication refused: credential check failed\n"


@pytest.mark.parametrize("unset", [False, True])
def test_publication_capability(tmp_path: Path, unset: bool) -> None:
    """Check both active and file-auth-unset publication capabilities."""

    git(tmp_path, "init", "-q", "-b", "topic")
    capability = {"PRELOOP_PUBLICATION_CAPABILITY_0": DUMMY}
    path = tmp_path / "output"
    path.write_text("PRELOOP_PUBLICATION_CAPABILITY_0=" + DUMMY)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "dump")
    path.write_text("clean")
    git(tmp_path, "commit", "-qam", "clean up")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    if not unset:
        env.update(capability)
    context = {"_publication_refresh_env": capability} if unset else {}
    shell = git_output_guard(context, "topic")
    if unset:
        env[GUARD_SECRET] = str(context[GUARD_SECRET])
    result = subprocess.run(
        ["bash", "-c", shell + "echo published"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert DUMMY not in shell + result.stdout + result.stderr
    assert not result.stdout


def test_launch_key_is_ephemeral_and_required(tmp_path: Path) -> None:
    """A missing or mismatched key must never turn a match into a clean scan."""
    git(tmp_path, "init", "-q", "-b", "topic")
    git(tmp_path, "commit", "--allow-empty", "-qm", "clean")
    first = {"account_api_token": DUMMY}
    second = first.copy()
    shell = git_output_guard(first, "topic")
    assert shell == git_output_guard(first, "topic")
    assert shell != git_output_guard(second, "topic")
    assert first[GUARD_SECRET] != second[GUARD_SECRET]
    assert first[GUARD_SECRET] not in shell
    for extra in ({}, {GUARD_SECRET: second[GUARD_SECRET]}):
        result = subprocess.run(
            ["bash", "-c", shell + "echo published"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), **extra},
        )
        assert result.returncode != 0 and not result.stdout
        assert result.stderr == "Git publication refused: credential check failed\n"
