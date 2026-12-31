"""Check out submodules without trusting ``.gitmodules``.

This stdlib-only module also runs inside the agent image, after the clone and
before the agent starts (:func:`checkout_shell` embeds its source).

``.gitmodules`` comes from the change under review, so nothing in it reaches
git. Its URL is only a lookup key into the repositories the control plane
allowed for the run. git gets the control plane's own URL and a credential
file that holds that one repository, and nothing else. The path and name are
checked before they become directories.

The result has the layout ``git submodule update`` produces: a detached
checkout at the recorded commit with its git directory in ``.git/modules``.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

ACCESS_ENV = "PRELOOP_SUBMODULE_CREDENTIALS"
MAX_DEPTH = 3
MAX_SUBMODULES = 20
MAX_GITMODULES_BYTES = 256 * 1024
MAX_SUBMODULE_BYTES = 512 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
FETCH_SECONDS = 120
TOTAL_SECONDS = 300

_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_SEGMENT = re.compile(r"[\w.@+=, ()&~-]+")
_SSH = re.compile(r"(?:[A-Za-z0-9_.-]+@)?([A-Za-z0-9.-]+):(.+)")
_PORTS = {"http": 80, "https": 443}
#: Transport settings the operator may have put in the image. Everything else
#: in the system and global configuration is ignored.
_TRANSPORT_KEYS = ("http.sslCAInfo", "http.sslCAPath", "http.sslVerify", "http.proxy")

ADVICE = {
    "list": (
        "To fetch it, add the repository to the flow's repositories. If the "
        "flow clones the repository that started it, connect the submodule's "
        "repository as a project on the same tracker"
    ),
    "many": (
        "The tracker has too many connected projects to allow all of them. To "
        "fetch it, add the repository to the flow's repositories"
    ),
    "read_only": (
        "A read-only review fetches a submodule only when its repository is "
        "in the flow's shared project list and the base branch already uses "
        "it. Add the repository to that list"
    ),
    "fork": (
        "This change comes from a fork, or its source is unknown, so Preloop fetches only repositories "
        "that the run already checks out"
    ),
}

Remote = tuple[str, int | None, str]


class SubmoduleError(Exception):
    """A submodule is left empty. The message says why, for the run log."""


def parse_remote(url: str) -> Remote | None:
    """Reduce a remote URL to the repository it names.

    Args:
        url: HTTP(S), ``ssh://`` or ``git@host:path`` URL.

    Returns:
        ``(host, port, path)``, lower case and without ``.git``. ``port`` is
        None for a default port and for SSH, whose port says nothing about
        the HTTPS one. None when the URL is any other transport or malformed.
    """
    if not url or url != url.strip() or url.startswith("-") or not url.isprintable():
        return None
    port = None
    try:
        if "://" in url:
            parsed = urlsplit(url)
            scheme, host, path = parsed.scheme, parsed.hostname, parsed.path
            if scheme not in {"http", "https", "ssh"} or parsed.query:
                return None
            if parsed.fragment or not host:
                return None
            if scheme != "ssh" and parsed.port != _PORTS[scheme]:
                port = parsed.port
        else:
            match = _SSH.fullmatch(url)
            if match is None or "::" in url:
                return None
            host, path = match.groups()
        path = unquote(path, errors="strict").strip("/")
    except ValueError:
        return None
    path = path[:-4] if path.lower().endswith(".git") else path
    parts = path.split("/")
    if any(part in {".", ".."} or not _SEGMENT.fullmatch(part) for part in parts):
        return None
    host = host.lower()
    if host == "ssh.dev.azure.com" and len(parts) == 4 and parts[0].lower() == "v3":
        host, parts = "dev.azure.com", [parts[1], parts[2], "_git", parts[3]]
    return host, port, "/".join(parts).lower()


def resolve_remote(parent: str, url: str) -> Remote | None:
    """Resolve a ``.gitmodules`` URL, which may be relative to its parent.

    Args:
        parent: Allowed URL of the repository that contains the submodule.
        url: Untrusted URL from ``.gitmodules``.

    Returns:
        The repository the URL names, or None when it is not acceptable.
    """
    if not url.startswith(("./", "../")):
        return parse_remote(url)
    base = urlsplit(parent)
    segments = base.path.strip("/").split("/")
    rest = url
    while rest.startswith(("./", "../")):
        if rest.startswith("../"):
            if not segments:
                return None
            segments.pop()
            rest = rest[3:]
        else:
            rest = rest[2:]
    return parse_remote(
        f"{base.scheme}://{base.netloc}/" + "/".join([*segments, quote(rest)])
    )


def find_repository(
    remote: Remote | None, repositories: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Look up an allowed repository.

    Args:
        remote: Result of :func:`resolve_remote`.
        repositories: Allowed repositories, each with a control plane ``url``.

    Returns:
        The allowed entry, or None when nothing matches or the match is not
        unique (an SSH URL and two servers on different ports of one host).
    """
    if remote is None:
        return None
    host, port, path = remote
    exact, loose = [], []
    for entry in repositories:
        known = parse_remote(entry["url"])
        if known is None or known[0] != host or known[2] != path:
            continue
        (exact if known[1] == port else loose).append(entry)
    if exact:
        return exact[0]
    return loose[0] if port is None and len(loose) == 1 else None


def safe_path(value: str) -> bool:
    """Whether a submodule path or name can be used as a directory."""
    parts = value.split("/")
    return (
        0 < len(value) <= 512
        and value.isprintable()
        and "\\" not in value
        and not value.startswith("-")
        and all(
            part not in {"", ".", ".."}
            and part.rstrip(". ").lower() not in {".git", "git~1"}
            for part in parts
        )
    )


def shown(value: str) -> str:
    """An untrusted value for one log line; it cannot start another."""
    return json.dumps(value[:200])


def label(remote: Remote | None) -> str:
    """The repository name for the log, never the raw URL."""
    if remote is None:
        return "an unsupported URL"
    host, port, path = remote
    return f"{host}{f':{port}' if port else ''}/{path}"


class Checkout:
    """One run's submodule checkout, with its shared limits."""

    def __init__(
        self,
        access: dict[str, Any],
        advice: str,
        *,
        total_seconds: float = TOTAL_SECONDS,
    ) -> None:
        """Take the allowed repositories and start the clock."""
        self.repositories = [
            entry for entry in access.get("repositories") or [] if entry.get("url")
        ]
        self.credentials = access.get("credentials") or []
        self.advice = ADVICE.get(advice, ADVICE["list"])
        self.deadline = time.monotonic() + total_seconds
        self.count = 0
        self.bytes = 0
        self.scratch = tempfile.mkdtemp(prefix="preloop-submodules-")

    def environment(self, config: dict[str, str] | None = None) -> dict[str, str]:
        """An environment in which git sees only the given configuration."""
        env = {
            key: value
            for key, value in os.environ.items()
            if key != ACCESS_ENV
            and (not key.startswith("GIT_") or key.startswith("GIT_SSL_"))
        }
        settings = {
            "safe.directory": "*",
            "core.hooksPath": "/dev/null",
            "core.fsmonitor": "false",
            "credential.useHttpPath": "true",
            "http.followRedirects": "false",
            "submodule.recurse": "false",
            "gc.auto": "0",
            "maintenance.auto": "false",
            "protocol.allow": "never",
            **(config or {}),
        }
        env.update(
            HOME=self.scratch,
            LC_ALL="C",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_ATTR_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
            GIT_LFS_SKIP_SMUDGE="1",
            GIT_NO_LAZY_FETCH="1",
            GIT_CONFIG_COUNT=str(len(settings)),
        )
        for index, (key, value) in enumerate(settings.items()):
            env[f"GIT_CONFIG_KEY_{index}"] = key
            env[f"GIT_CONFIG_VALUE_{index}"] = value
        return env

    def git(self, *args: str) -> bytes:
        """Run a local git command that cannot use the network."""
        return subprocess.run(
            ["git", *args],
            env=self.environment(),
            cwd=self.scratch,
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=60,
        ).stdout

    def transport(self, entry: dict[str, Any]) -> dict[str, str]:
        """Git settings for fetching one allowed repository."""
        url = str(entry["url"])
        config = {f"protocol.{urlsplit(url).scheme}.allow": "always"}
        for key in _TRANSPORT_KEYS:
            found = subprocess.run(
                ["git", "config", "--get-urlmatch", key, url],
                cwd="/",
                capture_output=True,
                text=True,
                timeout=30,
            )
            if found.returncode == 0 and found.stdout.strip():
                config[key] = found.stdout.strip()
        index = entry.get("credential")
        if isinstance(index, int) and 0 <= index < len(self.credentials):
            secret = self.credentials[index]
            parsed = urlsplit(url)
            store = Path(self.scratch, "credential")
            store.unlink(missing_ok=True)
            fd = os.open(store, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(
                    f"{parsed.scheme}://{quote(secret['username'], safe='')}:"
                    f"{quote(secret['token'], safe='')}@{parsed.netloc}{parsed.path}\n"
                )
            config["credential.helper"] = f"store --file={store}"
        return config

    def fetch(self, git_dir: Path, entry: dict[str, Any], commit: str) -> None:
        """Fetch exactly one commit, within the time and size limits.

        Raises:
            SubmoduleError: The commit could not be fetched.
        """
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise SubmoduleError(
                f"the {TOTAL_SECONDS} second limit for submodules was used"
            )
        end = time.monotonic() + min(FETCH_SECONDS, remaining)
        limit = min(MAX_SUBMODULE_BYTES, MAX_TOTAL_BYTES - self.bytes)
        errors = Path(self.scratch, "errors")
        with errors.open("wb") as stderr:
            process = subprocess.Popen(
                [
                    "git",
                    f"--git-dir={git_dir}",
                    "fetch",
                    "--quiet",
                    "--depth=1",
                    "--no-tags",
                    "--no-recurse-submodules",
                    "--no-write-fetch-head",
                    entry["url"],
                    commit,
                ],
                env=self.environment(self.transport(entry)),
                cwd=self.scratch,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
                start_new_session=True,
            )
            stopped = None
            try:
                while stopped is None:
                    try:
                        process.wait(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if time.monotonic() > end:
                        stopped = "the fetch took too long"
                    elif tree_bytes(git_dir) > limit:
                        stopped = "the repository is larger than the size limit"
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                Path(self.scratch, "credential").unlink(missing_ok=True)
        if stopped is None and tree_bytes(git_dir) > limit:
            stopped = "the repository is larger than the size limit"
        if stopped:
            raise SubmoduleError(stopped)
        if process.returncode:
            text = errors.read_text(errors="replace").lower()
            if re.search(r"not our ref|couldn't find remote ref|unadvertised", text):
                raise SubmoduleError("the repository does not have the recorded commit")
            if re.search(r"authentication|could not read|not found|40[134]", text):
                raise SubmoduleError("the code host refused access to the repository")
            raise SubmoduleError(f"git fetch failed (exit {process.returncode})")

    def modules(self, git_dir: Path) -> list[tuple[str, str, str]]:
        """Read ``(name, path, url)`` entries from the checked-out commit."""
        base = f"--git-dir={git_dir}"
        found = self.git(base, "ls-tree", "-l", "HEAD", "--", ".gitmodules").split()
        if not found:
            return []
        if found[0] not in {b"100644", b"100755"}:
            raise SubmoduleError(".gitmodules is not a regular file")
        if int(found[3]) > MAX_GITMODULES_BYTES:
            raise SubmoduleError(".gitmodules is too large")
        try:
            raw = self.git(
                base,
                "config",
                "--no-includes",
                "--blob=HEAD:.gitmodules",
                "-z",
                "--list",
            )
        except subprocess.CalledProcessError:
            raise SubmoduleError(".gitmodules is not valid") from None
        values: dict[str, dict[str, str]] = {}
        for item in raw.decode("utf-8", "replace").split("\0"):
            key, _, value = item.partition("\n")
            section, _, rest = key.partition(".")
            name, _, field = rest.rpartition(".")
            if section == "submodule" and name and field in {"path", "url"}:
                values.setdefault(name, {})[field] = value
        return [
            (name, entry["path"], entry.get("url", ""))
            for name, entry in values.items()
            if entry.get("path")
        ]

    def recorded(self, git_dir: Path, revision: str, path: str) -> str | None:
        """The commit a tree records for a submodule path."""
        try:
            fields = self.git(
                f"--git-dir={git_dir}",
                "--literal-pathspecs",
                "ls-tree",
                revision,
                "--",
                path,
            ).split(b"\t", 1)[0]
        except (OSError, subprocess.SubprocessError):
            return None
        mode, _, rest = fields.decode().partition(" ")
        commit = rest.rpartition(" ")[2]
        return commit if mode == "160000" and _SHA.fullmatch(commit) else None

    def run(
        self, root: Path, git_dir: Path, url: str, base: str | None = None, depth=1
    ) -> None:
        """Check out every submodule of one repository, then its own.

        Args:
            root: Checked-out repository.
            git_dir: Its git directory.
            url: Its allowed URL, which relative submodule URLs start from.
            base: Commit or ref the change is compared with, when known. For
                a nested repository it is the commit its parent used before.
            depth: Nesting level of the submodules handled here.
        """
        try:
            entries = self.modules(git_dir)
        except (SubmoduleError, OSError, ValueError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, SubmoduleError) else type(exc).__name__
            print(f"Submodules of {label(parse_remote(url))}: NOT fetched: {reason}.")
            return
        names = [name for name, _, _ in entries]
        # A nested repository is fetched without history and has no merge base.
        merge_base = base if depth > 1 else None
        if entries and base and depth == 1:
            try:
                merge_base = (
                    self.git(f"--git-dir={git_dir}", "merge-base", base, "HEAD")
                    .decode()
                    .strip()
                )
            except (OSError, subprocess.SubprocessError):
                pass
        for name, path, raw_url in entries:
            commit = (
                self.recorded(git_dir, "HEAD", path) if safe_path(path) else "unsafe"
            )
            if commit is None:
                continue  # A leftover entry: the commit has no such submodule.
            where = shown(str(path))
            remote = resolve_remote(url, raw_url)
            entry = find_repository(remote, self.repositories)
            target = root / path
            module = git_dir / "modules" / name
            created = False
            try:
                if commit == "unsafe" or not safe_path(name):
                    raise SubmoduleError("its name or path is not safe")
                if any(name.startswith(other + "/") for other in names):
                    raise SubmoduleError("its name is inside another submodule's name")
                if remote is None:
                    raise SubmoduleError(
                        "its URL is not an HTTPS or SSH URL of a code host. "
                        "Correct the URL in .gitmodules"
                    )
                if entry is None:
                    raise SubmoduleError(
                        f"this run may not use {label(remote)}. {self.advice}"
                    )
                if depth > MAX_DEPTH:
                    raise SubmoduleError(
                        f"it is nested more than {MAX_DEPTH} levels deep"
                    )
                if self.count >= MAX_SUBMODULES:
                    raise SubmoduleError(
                        f"the run already has {MAX_SUBMODULES} submodules"
                    )
                if has_symlink(root, path) or has_symlink(git_dir, f"modules/{name}"):
                    raise SubmoduleError("its path goes through a symbolic link")
                if module.exists() or (target.exists() and os.listdir(target)):
                    raise SubmoduleError("its directory is already in use")
                self.count += 1
                created = True
                self.populate(target, module, entry, commit)
                self.register(git_dir / "config", name, str(entry["url"]))
            except (
                SubmoduleError,
                OSError,
                ValueError,
                subprocess.SubprocessError,
            ) as exc:
                if created:
                    shutil.rmtree(module, ignore_errors=True)
                    empty(target)
                reason = (
                    str(exc) if isinstance(exc, SubmoduleError) else type(exc).__name__
                )
                print(f"Submodule {where}: NOT fetched: {reason}.", flush=True)
                continue
            previous, nested_base = "", None
            old = self.recorded(git_dir, merge_base, path) if merge_base else None
            if old and old != commit:
                try:
                    self.fetch(module, entry, old)
                    self.git(
                        f"--git-dir={module}", "update-ref", "refs/preloop/base", old
                    )
                    previous = f"; the base commit {old[:12]} is available there too"
                    nested_base = old
                except (SubmoduleError, OSError, subprocess.SubprocessError):
                    previous = f"; its base commit {old[:12]} could not be fetched"
            self.bytes += tree_bytes(module)
            print(
                f"Submodule {where}: checked out {commit[:12]} from "
                f"{label(remote)}{previous}.",
                flush=True,
            )
            self.run(target, module, entry["url"], nested_base, depth + 1)

    def register(self, config: Path, name: str, url: str) -> None:
        """Tell the parent about the submodule, with the allowed URL."""
        for key, value in (
            (f"submodule.{name}.url", url),
            (f"submodule.{name}.active", "true"),
            # A later fetch of the parent must not depend on its submodules.
            ("fetch.recurseSubmodules", "false"),
        ):
            self.git("config", f"--file={config}", key, value)

    def populate(
        self, target: Path, module: Path, entry: dict[str, Any], commit: str
    ) -> None:
        """Create the standard submodule layout at the recorded commit."""
        module.parent.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True, exist_ok=True)
        self.git(
            "init",
            "--quiet",
            "--bare",
            "--template=",
            "--object-format=" + ("sha256" if len(commit) == 64 else "sha1"),
            str(module),
        )
        self.fetch(module, entry, commit)
        config = f"--file={module / 'config'}"
        self.git("config", config, "core.bare", "false")
        self.git("config", config, "core.worktree", os.path.relpath(target, module))
        self.git("config", config, "remote.origin.url", str(entry["url"]))
        self.git(
            "config",
            config,
            "remote.origin.fetch",
            "+refs/heads/*:refs/remotes/origin/*",
        )
        (target / ".git").write_text(f"gitdir: {os.path.relpath(module, target)}\n")
        self.git("-C", str(target), "checkout", "--quiet", "--detach", commit)
        if self.git("-C", str(target), "rev-parse", "HEAD").decode().strip() != commit:
            raise SubmoduleError("the checkout is not the recorded commit")


def has_symlink(root: Path, relative: str) -> bool:
    """Whether any component below ``root`` is a symbolic link."""
    current = root
    for part in relative.split("/"):
        current = current / part
        if current.is_symlink():
            return True
    return False


def empty(directory: Path) -> None:
    """Remove a failed checkout's files and keep its directory."""
    for child in list(directory.iterdir()) if directory.is_dir() else []:
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def tree_bytes(directory: Path) -> int:
    """Bytes stored below a git directory. Files may vanish while it runs."""
    total = 0
    for parent, _, names in os.walk(directory):
        for name in names:
            try:
                total += os.lstat(os.path.join(parent, name)).st_size
            except OSError:
                pass
    return total


def access_from_store(path: str) -> dict[str, Any]:
    """Allowed repositories of a run whose setup arrived as a mounted file.

    Every line names one repository the run cloned, so the credential store
    is itself the list.
    """
    credentials, repositories = [], []
    for line in Path(path).read_text().splitlines():
        parsed = urlsplit(line)
        repositories.append(
            {
                "url": f"{parsed.scheme}://{parsed.netloc.rpartition('@')[2]}"
                + parsed.path,
                "credential": len(credentials),
            }
        )
        credentials.append(
            {
                "username": unquote(parsed.username or ""),
                "token": unquote(parsed.password or ""),
            }
        )
    return {"repositories": repositories, "credentials": credentials}


def main(argument: str) -> None:
    """Entry point in the container. Never fails the run.

    Args:
        argument: JSON with ``checkouts`` (``path``, ``url``, ``base``),
            ``advice`` and optionally ``store``, a credential store to use
            when the environment does not list the allowed repositories.
    """
    options = json.loads(argument)
    listed = os.environ.pop(ACCESS_ENV, "")
    store = options.get("store")
    if listed:
        access = json.loads(listed)
    elif store and os.path.isfile(store):
        access = access_from_store(store)
    else:
        access = {}
    checkout = Checkout(access, options["advice"])
    # A repository the run clones without a credential is allowed as such.
    checkout.repositories += [{"url": item["url"]} for item in options["checkouts"]]
    try:
        for item in options["checkouts"]:
            root = Path(item["path"])
            git_dir = root / ".git"
            if git_dir.is_dir() and not git_dir.is_symlink():
                checkout.run(root, git_dir, item["url"], item.get("base"))
    finally:
        shutil.rmtree(checkout.scratch, ignore_errors=True)


if __name__ == "__main__" and len(sys.argv) == 2:
    main(sys.argv[1])
