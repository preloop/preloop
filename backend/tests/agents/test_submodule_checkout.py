"""Submodules in hosted checkouts, against real repositories over HTTP.

The generated launch shell runs unchanged except for the workspace path. The
server asks for a password on every private repository and records what each
request offered, so a test can prove where a credential never went.
"""

import base64
import hashlib
import json
import os
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest

from preloop.agents import checkpoint_client
from preloop.agents.codex import CodexAgent
from preloop.agents.openhands import OpenHandsAgent
from preloop.services import submodule_checkout
from preloop.services.submodule_access import CONTEXT_KEY
from preloop.services.submodule_checkout import (
    ACCESS_ENV,
    find_repository,
    parse_remote,
    resolve_remote,
    safe_path,
)

TOKEN = "synthetic-token"
ENV = {
    **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_AUTHOR_NAME": "Jane Doe",
    "GIT_AUTHOR_EMAIL": "jane@example.com",
    "GIT_COMMITTER_NAME": "Jane Doe",
    "GIT_COMMITTER_EMAIL": "jane@example.com",
    "PRELOOP_DISABLE_TELEMETRY": "true",
}


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        env=ENV,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


class Host:
    """A code host: bare repositories, one token per repository."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.tokens: dict[str, str] = {}
        self.requests: list[tuple[str, str | None]] = []
        host = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def handle_git(self) -> None:
                url = urlsplit(self.path)
                name = "/".join(url.path.strip("/").split("/")[:2]).removesuffix(".git")
                header = self.headers.get("Authorization")
                password = None
                if header:
                    decoded = base64.b64decode(header.split()[1]).decode()
                    password = decoded.partition(":")[2]
                host.requests.append((name, password))
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                wanted = host.tokens.get(name)
                if wanted is not None and password != wanted:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="git"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                environ = {
                    **ENV,
                    "GIT_PROJECT_ROOT": str(host.root),
                    "GIT_HTTP_EXPORT_ALL": "1",
                    "PATH_INFO": url.path,
                    "QUERY_STRING": url.query,
                    "REQUEST_METHOD": self.command,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                    "CONTENT_LENGTH": str(len(body)),
                    "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
                    "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                }
                raw = subprocess.run(
                    ["git", "http-backend"],
                    input=body,
                    env=environ,
                    capture_output=True,
                ).stdout
                head, _, payload = raw.partition(b"\r\n\r\n")
                status, headers = 200, []
                for line in head.decode().splitlines():
                    key, _, value = line.partition(": ")
                    if key == "Status":
                        status = int(value.split()[0])
                    else:
                        headers.append((key, value))
                self.send_response(status)
                for key, value in headers:
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = handle_git  # noqa: N815

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def repository(self, name: str, token: str | None = TOKEN) -> Path:
        """Create a repository with one commit; returns its worktree."""
        bare = self.root / f"{name}.git"
        bare.parent.mkdir(parents=True, exist_ok=True)
        git(self.root, "init", "-q", "--bare", "-b", "main", str(bare))
        git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
        work = self.root / "work" / name
        work.mkdir(parents=True)
        git(work, "init", "-q", "-b", "main")
        git(work, "remote", "add", "origin", str(bare))
        if token is not None:
            self.tokens[name] = token
        (work / "file.txt").write_text(f"{name} one\n")
        self.commit(work)
        return work

    @staticmethod
    def commit(work: Path) -> str:
        git(work, "add", "-A")
        git(work, "commit", "-q", "--allow-empty", "-m", "change")
        git(work, "push", "-q", "origin", "HEAD")
        return git(work, "rev-parse", "HEAD")

    def offered(self, name: str) -> list[str]:
        """Passwords sent to one repository."""
        return [sent for repo, sent in self.requests if repo == name and sent]


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Host]:
    root = tmp_path / "host"
    root.mkdir()
    server = Host(root)
    yield server
    server.server.shutdown()
    server.server.server_close()


def link(work: Path, path: str, url: str, commit: str, name: str | None = None) -> None:
    """Record a submodule without checking it out."""
    modules = str(work / ".gitmodules")
    git(work, "config", "-f", modules, f"submodule.{name or path}.path", path)
    git(work, "config", "-f", modules, f"submodule.{name or path}.url", url)
    git(work, "update-index", "--add", "--cacheinfo", f"160000,{commit},{path}")
    git(work, "add", ".gitmodules")


def commit_index(work: Path) -> str:
    git(work, "commit", "-q", "-m", "submodule")
    git(work, "push", "-q", "origin", "HEAD")
    return git(work, "rev-parse", "HEAD")


class Run:
    """One launch: its workspace, exit code and log."""

    def __init__(
        self, tmp_path: Path, shell: str, agent: Any, context: dict[str, Any]
    ) -> None:
        self.root = tmp_path / "ws"
        self.root.mkdir(exist_ok=True)
        home = tmp_path / "home"
        home.mkdir(exist_ok=True)
        script = shell.replace("/workspace", str(self.root)).replace(
            "/tmp/.preloop-git-credentials", str(home / "store")
        )
        result = subprocess.run(
            ["bash", "-c", script + "\necho left=${" + ACCESS_ENV + ":-none}"],
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(home),
                "GIT_CONFIG_NOSYSTEM": "1",
                **agent._git_credential_env(context),
            },
            cwd=self.root,
            text=True,
            capture_output=True,
            timeout=120,
        )
        self.code, self.log = result.returncode, result.stdout
        self.errors = result.stderr

    def line(self, path: str) -> str:
        found = [x for x in self.log.splitlines() if x.startswith(f'Submodule "{path}')]
        assert len(found) == 1, self.log + self.errors
        return found[0]


def launch(
    host: Host,
    tmp_path: Path,
    *repositories: dict[str, Any],
    access: list[dict[str, str]] | None = None,
    advice: str = "list",
    agent_class: Any = CodexAgent,
    trigger: dict[str, Any] | None = None,
    token: str | None = TOKEN,
) -> Run:
    """Run the generated clone step of an ordinary flow."""
    agent = agent_class({})
    agent.logger = MagicMock()
    context = {
        "git_clone_config": {
            "enabled": True,
            "repositories": [
                {"tracker_id": "t", "clone_path": "/workspace", **repo}
                for repo in repositories
            ],
        },
        "git_credentials_map": {
            "t": {"token": token, "tracker_type": "gitlab", "username": "bot"}
        },
        "trigger_event_data": trigger or {},
        CONTEXT_KEY: {"advice": advice, "repositories": access or []},
    }
    shell = agent._prepare_git_clone_command(context)
    assert TOKEN not in shell
    return Run(tmp_path, shell, agent, context)


def allowed(url: str, token: str = TOKEN) -> dict[str, str]:
    return {"url": url, "username": "bot", "token": token}


@pytest.mark.parametrize("agent_class", [CodexAgent, OpenHandsAgent])
@pytest.mark.parametrize("relative", [False, True])
def test_listed_submodules_are_checked_out_at_the_recorded_commit(
    host: Host, tmp_path: Path, relative: bool, agent_class: Any
) -> None:
    """Nested ones too; the parent stays clean and later commits are ignored."""
    deep, lib, app = (host.repository(f"team/{n}") for n in ("deep", "lib", "app"))
    deep_commit = git(deep, "rev-parse", "HEAD")
    link(lib, "vendor/deep", "../deep.git", deep_commit)
    lib_commit = commit_index(lib)
    (lib / "file.txt").write_text("newer\n")
    host.commit(lib)
    link(
        app,
        "libs/lib",
        "../lib.git" if relative else f"{host.url}/team/lib",
        lib_commit,
    )
    commit_index(app)
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/{n}.git") for n in ("lib", "deep")],
        agent_class=agent_class,
    )
    assert run.code == 0, run.log + run.errors
    checkout = run.root / "libs/lib"
    assert (checkout / "file.txt").read_text() == "team/lib one\n"
    assert git(checkout, "rev-parse", "HEAD") == lib_commit
    assert git(checkout / "vendor/deep", "rev-parse", "HEAD") == deep_commit
    assert git(run.root, "status", "--porcelain", "--ignore-submodules=none") == ""
    assert git(run.root, "submodule", "status").startswith(lib_commit)
    # Standard layout: git's own command accepts it and has nothing to do.
    git(run.root, "submodule", "update", "--init", "--recursive")
    assert "checked out" in run.line("libs/lib")
    assert "left=none" in run.log and TOKEN not in run.log + run.errors
    for config in run.root.rglob("config"):
        assert TOKEN not in config.read_text()


def test_a_repository_without_gitmodules_starts_nothing(
    host: Host, tmp_path: Path
) -> None:
    host.repository("team/app")
    run = launch(host, tmp_path, {"repository_url": f"{host.url}/team/app.git"})
    assert run.code == 0 and "Submodule" not in run.log
    assert "left=none" in run.log


@pytest.mark.parametrize("token", [TOKEN, None])
def test_a_second_cloned_repository_is_allowed_as_a_submodule(
    host: Host, tmp_path: Path, token: str | None
) -> None:
    """Also when both are public and the run has no credential at all."""
    lib, app = host.repository("team/lib", token), host.repository("team/app", token)
    link(app, "lib", "../lib.git", git(lib, "rev-parse", "HEAD"))
    commit_index(app)
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git", "clone_path": "/workspace/app"},
        {"repository_url": f"{host.url}/team/lib.git", "clone_path": "/workspace/lib"},
        token=token,
    )
    assert run.code == 0, run.log + run.errors
    assert (run.root / "app/lib/file.txt").exists()


def test_unlisted_repositories_are_never_contacted(host: Host, tmp_path: Path) -> None:
    """Private, public or on another host: the log names each and what to do."""
    other_root = tmp_path / "other"
    other_root.mkdir()
    other = Host(other_root)
    try:
        app = host.repository("team/app")
        commits = {
            name: git(host.repository(name, token), "rev-parse", "HEAD")
            for name, token in (("team/secret", TOKEN), ("team/public", None))
        }
        stolen = git(other.repository("team/lib"), "rev-parse", "HEAD")
        link(app, "secret", "../secret.git", commits["team/secret"])
        link(app, "public", f"{host.url}/team/public.git", commits["team/public"])
        link(app, "foreign", f"{other.url}/team/lib.git", stolen)
        commit_index(app)
        run = launch(
            host,
            tmp_path,
            {"repository_url": f"{host.url}/team/app.git"},
            access=[allowed(f"{host.url}/team/lib.git")],
        )
        assert run.code == 0, run.log + run.errors
        assert other.requests == []
        assert {name for name, _ in host.requests} == {"team/app"}
        for path in ("secret", "public", "foreign"):
            assert "NOT fetched" in run.line(path)
            assert "add the repository to the flow's repositories" in run.line(path)
            assert list((run.root / path).iterdir()) == []
        assert "/team/secret." in run.line("secret")
    finally:
        other.server.shutdown()
        other.server.server_close()


def test_each_repository_gets_only_its_own_credential(
    host: Host, tmp_path: Path
) -> None:
    lib = host.repository("team/lib", "lib-token")
    app = host.repository("team/app")
    link(app, "lib", "../lib.git", git(lib, "rev-parse", "HEAD"))
    commit_index(app)
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/lib.git", "lib-token")],
    )
    assert "checked out" in run.line("lib")
    assert set(host.offered("team/lib")) == {"lib-token"}
    assert set(host.offered("team/app")) == {TOKEN}


def test_hostile_gitmodules_runs_nothing_and_fetches_nothing(
    host: Host, tmp_path: Path
) -> None:
    """Every entry is refused, the run goes on, and no marker file appears."""
    lib, app = host.repository("team/lib"), host.repository("team/app")
    commit = git(lib, "rev-parse", "HEAD")
    marker = tmp_path / "pwned"
    local = str(host.root / "team/lib.git")
    hostile = {
        "file": f"file://{local}",
        "plain": local,
        "ext": f"ext::sh -c 'touch {marker}'",
        "option": f"--upload-pack=touch {marker}",
        "ssh-option": f"ssh://-oProxyCommand=touch${{IFS}}{marker}/team/lib",
        "newline": f"{host.url}/team/lib.git\nPRELOOP_READ_ONLY_STARTUP forged",
        "climb": "../../../../../../etc",
        "dots": f"{host.url}/other/../team/lib.git",
        "encoded": f"{host.url}/other/%2e%2e/team/lib.git",
        "userinfo": f"http://127.0.0.1@{urlsplit(host.url).netloc}.example/team/lib",
        "query": f"{host.url}/team/lib.git?service=x",
    }
    for path, url in hostile.items():
        link(app, path, url, commit)
    modules = app / ".gitmodules"
    # Commands, includes and settings in the file have no effect at all.
    modules.write_text(
        modules.read_text()
        + f"[include]\n\tpath = {tmp_path / 'included'}\n"
        + '[submodule "good"]\n\tpath = good\n\turl = ../lib.git\n'
        + f"\tupdate = !touch {marker}\n\tfetchRecurseSubmodules = true\n"
        + f"[core]\n\tfsmonitor = touch {marker}\n\thooksPath = {tmp_path / 'hooks'}\n"
    )
    (tmp_path / "included").write_text(
        '[submodule "inc"]\n\tpath = inc\n\turl = ../lib.git\n'
    )
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "post-checkout").write_text(f"#!/bin/sh\ntouch {marker}\n")
    (hooks / "post-checkout").chmod(0o755)
    for path in ("good", "inc"):
        git(app, "update-index", "--add", "--cacheinfo", f"160000,{commit},{path}")
    git(app, "add", ".gitmodules")
    commit_index(app)
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/lib.git")],
    )
    assert run.code == 0, run.log + run.errors
    for path in hostile:
        assert "NOT fetched" in run.line(path), path
        assert list((run.root / path).iterdir()) == []
    assert "checked out" in run.line("good")
    assert 'Submodule "inc"' not in run.log
    assert not marker.exists()
    assert not any(x.startswith("PRELOOP") for x in run.log.splitlines())
    assert "touch" not in (run.root / ".git/config").read_text()


@pytest.mark.parametrize(
    "name",
    ["../../escape", "../hooks", "a/../../b", "-c", ".git", "/abs", "x/.GIT/y"],
)
def test_hostile_names_never_become_directories(
    host: Host, tmp_path: Path, name: str
) -> None:
    lib, app = host.repository("team/lib"), host.repository("team/app")
    link(app, "lib", "../lib.git", git(lib, "rev-parse", "HEAD"), name=name)
    commit_index(app)
    before = {path.name for path in tmp_path.iterdir()} | {"ws", "home"}
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/lib.git")],
    )
    assert run.code == 0
    assert "name or path is not safe" in run.line("lib")
    assert {path.name for path in tmp_path.iterdir()} == before
    assert not (run.root / ".git/modules").exists()
    assert host.offered("team/lib") == []


def test_a_name_inside_another_submodule_is_refused(host: Host, tmp_path: Path) -> None:
    """``a/hooks`` would put its git directory into the hooks of ``a``."""
    lib, app = host.repository("team/lib"), host.repository("team/app")
    commit = git(lib, "rev-parse", "HEAD")
    link(app, "one", "../lib.git", commit, name="a")
    link(app, "two", "../lib.git", commit, name="a/hooks")
    commit_index(app)
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/lib.git")],
    )
    assert "checked out" in run.line("one")
    assert "inside another submodule" in run.line("two")


def test_symbolic_links_are_not_followed(host: Host, tmp_path: Path) -> None:
    """A link in the worktree or in place of ``.gitmodules`` stops the fetch."""
    lib = host.repository("team/lib")
    app = host.repository("team/app")
    outside = tmp_path / "outside"
    outside.mkdir()
    (app / "dir").symlink_to(outside)
    checkout = submodule_checkout.Checkout({}, "list")
    assert submodule_checkout.has_symlink(app, "dir/lib")
    assert not submodule_checkout.has_symlink(app, "other/lib")
    assert checkout.repositories == []
    # git refuses to stage such a link, so write the tree object directly.
    target = tmp_path / "target"
    target.write_text(str(tmp_path / "modules"))
    blob = git(app, "hash-object", "-w", str(target))
    commit = git(lib, "rev-parse", "HEAD")
    entries = f"120000 blob {blob}\t.gitmodules\n160000 commit {commit}\tlib\n"
    tree = subprocess.run(
        ["git", "-C", str(app), "mktree"],
        input=entries,
        env=ENV,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    head = git(app, "commit-tree", tree, "-p", "HEAD", "-m", "link")
    git(app, "update-ref", "HEAD", head)
    # git itself refuses to check this tree out; the reader does not rely on it.
    with pytest.raises(submodule_checkout.SubmoduleError, match="not a regular file"):
        checkout.modules(app / ".git")


@pytest.mark.parametrize("case", ["commit", "denied"])
def test_a_failed_fetch_leaves_an_empty_directory_and_the_run_going(
    host: Host, tmp_path: Path, case: str
) -> None:
    host.repository("team/lib")
    app = host.repository("team/app")
    commit = (
        "1" * 40
        if case == "commit"
        else git(host.root / "team/lib.git", "rev-parse", "HEAD")
    )
    link(app, "lib", "../lib.git", commit)
    commit_index(app)
    if case != "commit":
        host.tokens["team/lib"] = "rotated"
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/lib.git")],
    )
    assert run.code == 0, run.log + run.errors
    expected = (
        "does not have the recorded commit" if case == "commit" else "refused access"
    )
    assert expected in run.line("lib")
    assert list((run.root / "lib").iterdir()) == []
    assert not (run.root / ".git/modules/lib").exists()
    assert git(run.root, "status", "--porcelain") == ""


def test_limits_on_depth_count_time_and_size(
    host: Host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    loop = host.repository("team/loop")
    link(loop, "self", "../loop.git", git(loop, "rev-parse", "HEAD"))
    for _ in range(5):
        # Each commit nests the one before it.
        head = commit_index(loop)
        git(loop, "update-index", "--cacheinfo", f"160000,{head},self")
    commit_index(loop)
    url = f"{host.url}/team/loop.git"
    access = {
        "repositories": [{"url": url, "credential": 0}],
        "credentials": [{"username": "bot", "token": TOKEN}],
    }

    def run(name: str, **limits: Any) -> str:
        for key, value in limits.items():
            monkeypatch.setattr(submodule_checkout, key, value)
        root = tmp_path / name
        subprocess.run(
            ["git", "clone", "-q", str(host.root / "team/loop.git"), str(root)],
            env=ENV,
            check=True,
        )
        checkout = submodule_checkout.Checkout(
            access, "list", total_seconds=limits.get("TOTAL_SECONDS", 60)
        )
        checkout.run(root, root / ".git", url)
        return capsys.readouterr().out

    log = run("depth")
    assert log.count("checked out") == 3
    assert "nested more than 3 levels" in log
    assert "already has 1 submodules" in run("count", MAX_SUBMODULES=1)
    assert "larger than the size limit" in run("size", MAX_SUBMODULE_BYTES=10)
    assert "second limit" in run("time", TOTAL_SECONDS=0)


def test_pull_request_bump_offers_the_base_commit_too(
    host: Host, tmp_path: Path
) -> None:
    lib, app = host.repository("team/lib"), host.repository("team/app")
    old = git(lib, "rev-parse", "HEAD")
    link(app, "lib", "../lib.git", old)
    commit_index(app)
    (lib / "file.txt").write_text("two\n")
    new = host.commit(lib)
    git(app, "checkout", "-q", "-b", "bump")
    git(app, "update-index", "--cacheinfo", f"160000,{new},lib")
    head = commit_index(app)
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/lib.git")],
        trigger={
            "payload": {
                "pull_request": {
                    "number": 1,
                    "head": {"sha": head, "ref": "bump"},
                    "base": {"ref": "main"},
                }
            }
        },
    )
    assert run.code == 0, run.log + run.errors
    assert f"base commit {old[:12]} is available" in run.line("lib")
    assert "+two" in git(run.root / "lib", "diff", old, new)
    assert "+two" in git(run.root, "diff", "--submodule=diff", "origin/main", "HEAD")


def test_nested_bump_offers_the_base_commit_at_every_level(
    host: Host, tmp_path: Path
) -> None:
    names = ("last", "deep", "lib", "app")
    last, deep, lib, app = (host.repository(f"team/{name}") for name in names)
    old, new = [git(last, "rev-parse", "HEAD")], []
    for parent, child in ((deep, "last"), (lib, "deep"), (app, "lib")):
        link(parent, child, f"../{child}.git", old[-1])
        old.append(commit_index(parent))
    (last / "file.txt").write_text("two\n")
    new.append(host.commit(last))
    git(app, "checkout", "-q", "-b", "bump")
    for parent, child in ((deep, "last"), (lib, "deep"), (app, "lib")):
        git(parent, "update-index", "--cacheinfo", f"160000,{new[-1]},{child}")
        new.append(commit_index(parent))
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/{name}.git") for name in names[:3]],
        trigger={
            "payload": {
                "pull_request": {
                    "number": 1,
                    "head": {"sha": new[-1], "ref": "bump"},
                    "base": {"ref": "main"},
                }
            }
        },
    )
    assert run.code == 0, run.log + run.errors
    for commit in old[:3]:
        assert f"base commit {commit[:12]} is available" in run.log
    nested = run.root / "lib/deep/last"
    assert "+two" in git(nested, "diff", old[0], new[0])


def review_context(host: Host, base: str, head: str, access: list[Any]) -> dict:
    url = f"{host.url}/team/app.git"
    return {
        "read_only_review": True,
        "read_only_head_sha": head,
        "read_only_base_sha": base,
        "read_only_base_ref": "main",
        "git_clone_config": {
            "enabled": True,
            "publication_mode": "read_only",
            "repositories": [
                {
                    "repository_url": url,
                    "commit": head,
                    "branch": "main",
                    "clone_path": "/workspace",
                }
            ],
        },
        "git_credentials_map": {url: {"token": TOKEN, "permission": "read"}},
        CONTEXT_KEY: {"advice": "read_only", "repositories": access},
    }


@pytest.mark.parametrize("leased", [True, False])
def test_read_only_review_keeps_its_diff_identity_and_clean_checkout(
    host: Host, tmp_path: Path, leased: bool
) -> None:
    """The diff receipt is the same bytes with and without the submodule."""
    lib, app = host.repository("team/lib", "lease"), host.repository("team/app")
    link(app, "lib", "../lib.git", git(lib, "rev-parse", "HEAD"))
    base = commit_index(app)
    (lib / "file.txt").write_text("two\n")
    git(app, "update-index", "--cacheinfo", f"160000,{host.commit(lib)},lib")
    head = commit_index(app)
    context = review_context(
        host,
        base,
        head,
        [allowed(f"{host.url}/team/lib.git", "lease")] if leased else [],
    )
    agent = CodexAgent({})
    agent.logger = MagicMock()
    run = Run(tmp_path, agent._prepare_init_commands(context), agent, context)
    assert run.code == 0, run.log + run.errors
    lines = run.log.splitlines()
    assert f"PRELOOP_READ_ONLY_STARTUP {head}" in lines
    receipt = json.loads(
        next(x for x in lines if x.startswith("PRELOOP_REVIEW_DIFF ")).split(" ", 1)[1]
    )["diff"]
    patch = subprocess.run(
        [
            "git",
            "-C",
            str(app),
            "diff",
            "--full-index",
            "--submodule=short",
            base,
            head,
        ],
        env=ENV,
        capture_output=True,
        check=True,
    ).stdout
    assert receipt["files"] == ["lib"]
    assert receipt["sha256"] == hashlib.sha256(patch).hexdigest()
    assert git(run.root, "rev-parse", "HEAD") == head
    assert git(run.root, "status", "--porcelain", "--ignore-submodules=none") == ""
    if leased:
        assert (run.root / "lib/file.txt").read_text() == "two\n"
        assert set(host.offered("team/lib")) == {"lease"}
    else:
        assert "shared project list" in run.line("lib")
        assert host.offered("team/lib") == []


def test_checkpoints_see_work_inside_a_submodule(host: Host, tmp_path: Path) -> None:
    """A populated submodule is clean by itself and dirty once edited."""
    lib, app = host.repository("team/lib"), host.repository("team/app")
    link(app, "lib", "../lib.git", git(lib, "rev-parse", "HEAD"))
    git(app, "config", "-f", ".gitmodules", "submodule.lib.ignore", "all")
    git(app, "add", ".gitmodules")
    head = commit_index(app)
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/lib.git")],
    )

    def clean() -> bool:
        return checkpoint_client.repo_is_clean(run.root, run.root, head)

    assert "checked out" in run.line("lib")
    assert clean()
    (run.root / "lib/file.txt").write_text("edited\n")
    assert not clean()
    git(run.root / "lib", "checkout", "-q", "file.txt")
    assert clean()
    (run.root / "lib/new.txt").write_text("new\n")
    assert not clean()
    (run.root / "lib/new.txt").unlink()
    git(run.root / "lib", "checkout", "-q", "-b", "local")
    git(run.root / "lib", "commit", "-q", "--allow-empty", "-m", "local")
    git(run.root / "lib", "checkout", "-q", "--detach", "HEAD^")
    assert not clean()


def test_a_restored_snapshot_with_submodules_still_works(
    host: Host, tmp_path: Path
) -> None:
    """Snapshots drop every git config, including the submodule's."""
    lib, app = host.repository("team/lib"), host.repository("team/app")
    link(app, "lib", "../lib.git", git(lib, "rev-parse", "HEAD"))
    commit_index(app)
    run = launch(
        host,
        tmp_path,
        {"repository_url": f"{host.url}/team/app.git"},
        access=[allowed(f"{host.url}/team/lib.git")],
    )
    for config in (".git/config", ".git/modules/lib/config"):
        (run.root / config).unlink()
    git(run.root, "config", "fetch.recurseSubmodules", "false")
    git(run.root, "remote", "add", "origin", str(host.root / "team/app.git"))
    git(app, "update-index", "--cacheinfo", f"160000,{host.commit(lib)},lib")
    commit_index(app)
    git(run.root, "fetch", "origin", "main")
    assert git(run.root, "status", "--porcelain") == ""


def test_a_mounted_setup_uses_its_credential_store(tmp_path: Path) -> None:
    store = tmp_path / "store"
    store.write_text("https://x-access-token:a%2Fb@example.com:8443/team/lib.git\n")
    assert submodule_checkout.access_from_store(str(store)) == {
        "repositories": [
            {"url": "https://example.com:8443/team/lib.git", "credential": 0}
        ],
        "credentials": [{"username": "x-access-token", "token": "a/b"}],
    }


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/Team/Lib.git", ("github.com", None, "team/lib")),
        ("https://user:pw@github.com/team/lib/", ("github.com", None, "team/lib")),
        ("https://github.com:443/team/lib", ("github.com", None, "team/lib")),
        ("https://git.example.com:8443/a/b/c", ("git.example.com", 8443, "a/b/c")),
        ("git@github.com:team/lib.git", ("github.com", None, "team/lib")),
        ("ssh://git@git.example.com:2222/a/b", ("git.example.com", None, "a/b")),
        (
            "git@ssh.dev.azure.com:v3/org/My%20Project/lib",
            ("dev.azure.com", None, "org/my project/_git/lib"),
        ),
        ("git://github.com/team/lib", None),
        ("file:///srv/lib", None),
        ("ext::sh -c x", None),
        ("/srv/lib", None),
        ("-u", None),
        ("", None),
        ("https://github.com/team//lib", None),
        ("https://github.com/team/lib#x", None),
        ("https://github.com/team/..\\lib", None),
        ("https://[bad/team/lib", None),
        ("https://github.com:x/team/lib", None),
    ],
)
def test_parse_remote(url: str, expected: Any) -> None:
    assert parse_remote(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("../lib.git", "team/lib"),
        ("./sub", "team/app.git/sub"),
        ("../../other/lib", "other/lib"),
        ("../../../lib", None),
        ("../x/../lib", None),
        ("../%2e%2e/lib", None),
    ],
)
def test_resolve_relative(url: str, expected: str | None) -> None:
    remote = resolve_remote("https://github.com/team/app.git", url)
    assert (remote and remote[2]) == expected


def test_ssh_url_matches_one_https_repository_only() -> None:
    one = {"url": "https://git.example.com:8443/team/lib.git"}
    two = {"url": "https://git.example.com:9443/team/lib.git"}
    ssh = parse_remote("git@git.example.com:team/lib.git")
    assert find_repository(ssh, [one]) is one
    assert find_repository(ssh, [one, two]) is None
    other_port = parse_remote("https://git.example.com:9000/team/lib.git")
    assert find_repository(other_port, [one]) is None


def test_safe_path() -> None:
    assert safe_path("libs/my lib-1.0")
    for bad in ("", "a//b", "a/./b", ".git/x", "a/.GIT", "a/.git. ", "a\\b", "a\nb"):
        assert not safe_path(bad), bad


def test_restored_workspace_never_hands_the_credential_to_the_agent() -> None:
    agent = CodexAgent({})
    agent.logger = MagicMock()
    context = {
        "git_clone_config": {"repositories": [{"clone_path": "/workspace"}]},
        "workspace_restore_archive": b"x",
    }
    agent.workspace_restore_planned = lambda _: True
    shell = agent._wrap_clone_with_workspace_restore("CLONE", context)
    assert f"unset {ACCESS_ENV}" in shell.partition("CLONE")[0]
