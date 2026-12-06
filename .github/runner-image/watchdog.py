#!/usr/bin/python3
"""Check an explicitly managed pool of GitHub Actions runners."""

import argparse
import email.utils
import errno
import json
import os
import pwd
import re
import shutil
import socket
import stat
import tempfile
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from watchdog_common import Watchdog, atomic_write, run

PREFIX = "ci_runner_watchdog"
LEGACY = "actions.runner."
UNIFORM = "preloop-uniform@"
START = re.compile(r"\b(?:Running job:|Job request received\b)", re.I)
END = re.compile(
    r"\b(?:Job .+ completed with result:|Job request .+ (?:finished|completed))", re.I
)
GITHUB_POLL = 300
GITHUB_INVALID_RESPONSE = 1000
RESTART_GRACE = 180
WORKER_IDLE = 900
DAY = 86400


@dataclass
class Process:
    """Identity and CPU use from one /proc snapshot."""

    pid: int
    parent: int
    identity: str
    ticks: int
    name: str
    cgroup: str


@dataclass
class Runner:
    """Local observations sufficient to restart a known failed unit."""

    unit: str
    name: str
    active: bool | None
    restarts: int
    root: Path | None
    observable: bool
    listener: bool
    workers: dict[str, int]
    pending: bool
    log_signature: str

    @property
    def idle(self) -> bool:
        """Require observable local state before disrupting a healthy unit."""
        return self.observable and not self.workers and not self.pending


def proc_snapshot() -> dict[int, Process]:
    """Read process accounting without invoking Docker or ps per worker."""
    processes = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            stat = (entry / "stat").read_text()
            name, fields = stat.rsplit(") ", 1)
            values = fields.split()
            pid = int(entry.name)
            processes[pid] = Process(
                pid,
                int(values[1]),
                f"{pid}:{values[19]}",
                int(values[11]) + int(values[12]),
                name.split("(", 1)[1],
                (entry / "cgroup").read_text().split("0::", 1)[-1].strip(),
            )
        except (OSError, ValueError, IndexError):
            continue
    return processes


def descendant_ticks(
    workers: set[int], processes: dict[int, Process]
) -> dict[str, int]:
    """Include child CPU and preserve individual counters across child exits."""
    ticks = {}
    for process in processes.values():
        ancestor = process
        while ancestor.pid != 1 and ancestor.pid not in workers:
            parent = processes.get(ancestor.parent)
            if parent is None or parent.pid == ancestor.pid:
                break
            ancestor = parent
        if ancestor.pid in workers:
            ticks[process.identity] = process.ticks
    return ticks


def latest(directory: Path, pattern: str) -> Path | None:
    """Find the newest matching diagnostic file."""
    try:
        return max(
            directory.glob(pattern),
            key=lambda path: path.stat().st_mtime_ns,
            default=None,
        )
    except OSError:
        return None


def diagnostics(root: Path) -> tuple[bool, bool, str]:
    """Read bounded listener evidence and track the job log and live step logs."""
    diag = root / "_diag"
    listener = latest(diag, "Runner_*.log")
    pending = False
    if listener is not None:
        try:
            descriptor = os.open(listener, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "rb") as file:
                status = os.fstat(file.fileno())
                if not stat.S_ISREG(status.st_mode):
                    return False, False, ""
                file.seek(max(0, status.st_size - 128 * 1024))
                for line in file.read(128 * 1024).decode(errors="replace").splitlines():
                    if START.search(line):
                        pending = True
                    elif END.search(line):
                        pending = False
        except OSError:
            listener = None
    signatures = []
    for path in [latest(diag, "Worker_*.log"), *diag.glob("pages/*.log")]:
        if path is not None:
            try:
                status = path.stat()
                signatures.append(f"{path.name}:{status.st_size}:{status.st_mtime_ns}")
            except OSError:
                continue
    return listener is not None, pending, ",".join(sorted(signatures))


def unit_properties(unit: str) -> dict[str, str]:
    """Ask systemd for machine-readable runner state."""
    code, output = run(
        "systemctl",
        "show",
        unit,
        "-p",
        "ActiveState,NRestarts,WorkingDirectory,ControlGroup,UnitFileState,MainPID",
    )
    return (
        dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        if code == 0
        else {}
    )


def observe(
    unit: str, processes: dict[int, Process], docker: tuple[str, ...]
) -> Runner | None:
    """Associate a unit with legacy or container processes and diagnostics."""
    properties = unit_properties(unit)
    if properties.get("UnitFileState") in {"disabled", "masked", "masked-runtime"}:
        return None
    state = properties.get("ActiveState")
    active = None if not state else state not in {"inactive", "failed"}
    group = properties.get("ControlGroup", "")
    main_pid = int(properties.get("MainPID", "0") or "0")
    root: Path | None = None
    if active is None:
        name = unit.removesuffix(".service")
    elif unit.startswith(UNIFORM):
        name = "preloop-uniform-" + unit.removeprefix(UNIFORM).removesuffix(".service")
        code, result = run(
            *docker,
            "container",
            "inspect",
            "-f",
            '{{index .Config.Labels "io.preloop.uniform-runner"}} {{.State.Pid}}',
            name,
        )
        match = (
            re.fullmatch(r"true ([1-9][0-9]*)", result.strip()) if code == 0 else None
        )
        if match and (container := processes.get(int(match[1]))):
            group = container.cgroup
            root = Path(f"/proc/{container.pid}/root/home/runner")
        elif active:
            group = ""
    else:
        name = unit.removesuffix(".service").rsplit(".", 1)[-1]
        directory = properties.get("WorkingDirectory", "")
        if directory.startswith("/") and directory != "/":
            root = Path(directory)
    members = [
        p
        for p in processes.values()
        if group and (p.cgroup == group or p.cgroup.startswith(group + "/"))
    ]
    if main_pid and not members and unit.startswith(LEGACY):
        # A missing cgroup snapshot is not evidence that the runner is idle.
        root = None
    workers = {p.pid for p in members if p.name == "Runner.Worker"}
    listener = any(p.name == "Runner.Listener" for p in members)
    available, pending, signature = (
        diagnostics(root) if root is not None else (False, False, "")
    )
    return Runner(
        unit,
        name,
        active,
        int(properties.get("NRestarts", "0") or "0"),
        root,
        available and bool(members),
        listener,
        descendant_ticks(workers, processes),
        pending,
        signature,
    )


def mount(path: Path) -> tuple[str, str, str, set[str]] | None:
    """Find the actual filesystem backing a path."""
    code, output = run(
        "findmnt", "-n", "-o", "TARGET,SOURCE,FSTYPE,OPTIONS", "--target", str(path)
    )
    fields = output.strip().split(maxsplit=3)
    if code or len(fields) != 4:
        return None
    target, device, filesystem, options = fields
    return target, device, filesystem, set(options.split(","))


def probe_write(path: Path) -> int:
    """Write and sync a small file without leaving a directory entry."""
    try:
        with tempfile.TemporaryFile(dir=path) as file:
            file.write(b"watchdog\n")
            file.flush()
            os.fsync(file.fileno())
    except OSError as error:
        return 0 if error.errno in {errno.ENOSPC, errno.EDQUOT} else 1
    return 0


def filesystem_failure(
    path: Path,
    info: tuple[str, str, str, set[str]],
    user: str = "",
    *,
    check_ext4: bool = True,
) -> str | None:
    """Distinguish a failed write from expected ENOSPC and ext4 errors."""
    _, device, filesystem, options = info
    if "ro" in options:
        return "readonly"
    if check_ext4 and filesystem == "ext4" and device.startswith("/dev/"):
        code, superblock = run("tune2fs", "-l", device)
        if code == 0 and re.search(
            r"^Filesystem state:.*\berrors\b", superblock, re.M | re.I
        ):
            return "ext4_errors"
    if user:
        code, _ = run(
            "runuser",
            "-u",
            user,
            "--",
            "/usr/bin/python3",
            str(Path(__file__).resolve()),
            "--probe-write",
            str(path),
        )
    else:
        code = probe_write(path)
    return "unwritable" if code else None


def readonly_repair(
    watch: Watchdog,
    failures: dict[Path, str],
    users: dict[Path, str],
    runners: list[Runner],
    docker: tuple[str, ...],
    fence: Path,
) -> bool:
    """Fence idle or dead runners before attempting a remount."""
    to_stop = []
    blocked = False
    processes = proc_snapshot() if runners else {}
    for runner in runners:
        if runner.active is False:
            continue
        current = observe(runner.unit, processes, docker)
        if (
            current is None
            or current.active is None
            or not current.observable
            or current.workers
            or (current.pending and stalled(watch, current) != "worker_missing")
        ):
            watch.check("fence_deferred")
            blocked = True
            continue
        # A listener with no Worker has no progressing job on a failed disk.
        to_stop.append(runner.unit)
    if blocked:
        return False
    if to_stop:
        saved = watch.data.get("fenced_units", [])
        watch.data["fenced_units"] = sorted(set(saved + to_stop))
        if not watch.repair(
            "fence",
            "runner-pool",
            partial(command_ok, "systemctl", "stop", *to_stop, timeout=85),
        ):
            return False
    # The outer watchdog may restart the VM only after this explicit fence.
    if not watch.dry_run:
        atomic_write(fence, "fenced\n")
    remounted = set()
    for path in failures:
        info = mount(path)
        if info is None:
            return False
        target = info[0]
        if target in remounted:
            continue
        if not watch.repair(
            "remount",
            target,
            partial(command_ok, "mount", "-o", "remount,rw", target, timeout=15),
        ):
            return False
        remounted.add(target)
    return all(
        (info := mount(path)) is not None
        and not filesystem_failure(path, info, users[path])
        for path in failures
    )


def disk_pressure(
    path: Path, free_percent: int, inode_percent: int
) -> tuple[bool, bool]:
    """Check user-available blocks and inodes on an existing path."""
    stat = os.statvfs(path)
    return (
        stat.f_bavail * 100 < stat.f_blocks * free_percent,
        stat.f_favail * 100 < stat.f_files * inode_percent,
    )


def prune_legacy(directory: Path) -> None:
    """Remove old checkout directories and tool versions as the runner user."""
    now = time.time()
    work = directory / "_work"
    if work.is_symlink() or not work.is_dir():
        return
    for entry in work.iterdir():
        if (
            not entry.name.startswith(("_", "."))
            and entry.is_dir()
            and not entry.is_symlink()
        ):
            stat = entry.stat()
            if now - max(stat.st_atime, stat.st_mtime) >= 7 * DAY:
                shutil.rmtree(entry)
    tools = work / "_tool"
    if tools.is_symlink() or not tools.is_dir():
        return
    old_versions = []
    for tool in tools.iterdir():
        if not tool.is_dir() or tool.is_symlink():
            continue
        for version in tool.iterdir():
            if not version.is_dir() or version.is_symlink():
                continue
            last_used = version.stat().st_mtime
            for cache_dir, _, filenames in os.walk(version):
                for name in filenames:
                    status = (Path(cache_dir) / name).lstat()
                    last_used = max(last_used, status.st_atime, status.st_mtime)
            if now - last_used >= 14 * DAY:
                old_versions.append((last_used, version))
    for _, version in sorted(old_versions):
        shutil.rmtree(version)


def trim(watch: Watchdog, paths: set[Path]) -> None:
    """Return free extents to the hypervisor once a day."""
    for path in sorted(paths):
        info = mount(path)
        if info is None or info[2] not in {"ext4", "xfs", "btrfs"}:
            continue
        target, device, *_ = info
        if not device.startswith("/dev/"):
            continue
        last = watch.data.setdefault("trim", {})
        if watch.now - last.get(target, 0) >= DAY:
            if watch.repair(
                "trim",
                target,
                partial(command_ok, "fstrim", target, timeout=45),
            ):
                last[target] = watch.now


def github_status(credential: Path, repository: str) -> tuple[int, float | None, dict]:
    """Get one runner page and its server clock without exposing credentials."""
    try:
        token = credential.read_text().strip()
    except OSError:
        return GITHUB_INVALID_RESPONSE, None, {}
    if not re.fullmatch(r"[a-zA-Z0-9_]+", token):
        return GITHUB_INVALID_RESPONSE, None, {}
    started = time.time()
    code, output = run(
        "curl",
        "--config",
        "-",
        "--silent",
        "--max-time",
        "7",
        "--include",
        "--suppress-connect-headers",
        "--header",
        "Accept: application/vnd.github+json",
        "--header",
        "Cache-Control: no-cache",
        f"https://api.github.com/repos/{repository}/actions/runners?per_page=100",
        stdin=f'header = "Authorization: Bearer {token}"\n',
    )
    if code:
        return code, None, {}
    headers, _, body = output.partition("\n\n")
    response = re.match(r"HTTP/\S+ ([1-5]\d\d)\b", headers)
    if response is None:
        return GITHUB_INVALID_RESPONSE, None, {}
    date = re.search(r"^date: (.+)$", headers, re.I | re.M)
    try:
        skew = (
            (
                email.utils.parsedate_to_datetime(date[1]).timestamp()
                - (started + time.time()) / 2
            )
            if date
            else None
        )
        status = int(response[1])
        if status != 200:
            return status, skew, {}
        items = json.loads(body)["runners"]
        return 0, skew, {item["name"]: item for item in items}
    except (ValueError, KeyError, TypeError):
        return GITHUB_INVALID_RESPONSE, None, {}


def stalled(watch: Watchdog, runner: Runner) -> str | None:
    """Require consecutive observations with neither job CPU nor log progress."""
    observations = watch.data.setdefault("observations", {})
    previous = observations.get(runner.unit, {})
    kind = ""
    if runner.observable and runner.listener:
        if runner.workers:
            kind = "worker_stalled"
        elif runner.pending:
            kind = "worker_missing"
    progress = (
        kind != previous.get("kind")
        or runner.log_signature != previous.get("logs")
        or any(
            ticks > previous.get("cpu", {}).get(key, -1)
            for key, ticks in runner.workers.items()
        )
        or not 0 <= watch.now - previous.get("seen", 0) <= 150
    )
    since = watch.now if progress else previous["since"]
    observations[runner.unit] = {
        "kind": kind,
        "logs": runner.log_signature,
        "cpu": runner.workers,
        "since": since,
        "seen": watch.now,
    }
    threshold = WORKER_IDLE if kind == "worker_stalled" else RESTART_GRACE
    return kind if kind and watch.now - since >= threshold else None


def command_ok(*args: str, timeout: int) -> bool:
    """Return whether a repair command completed successfully."""
    return run(*args, timeout=timeout)[0] == 0


def service_action(action: str, unit: str) -> bool:
    """Wait for systemd to confirm that the requested operation completed."""
    return run("systemctl", action, unit, timeout=85)[0] == 0


def postgres_ready(port: int) -> bool:
    """Check whether the existing CI fixture accepts a local connection."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def check_disk(
    watch: Watchdog,
    config: dict,
    paths: set[Path],
    runners: list[Runner],
    docker: tuple[str, ...],
) -> None:
    """Check disk thresholds, reclaim unused space and schedule daily discard."""
    pressure = False
    for path in paths:
        blocks, inodes = disk_pressure(
            path, config.get("free_percent", 20), config.get("inode_free_percent", 15)
        )
        watch.check("disk_space", blocks)
        watch.check("disk_inodes", inodes)
        pressure |= blocks or inodes
    if pressure:

        def prune() -> bool:
            """Reuse the host's Docker cleanup and only touch idle legacy caches."""
            command = config.get("prune_command")
            success = (
                run(*command, timeout=90)[0] == 0
                if command
                else (
                    run(
                        *docker,
                        "system",
                        "prune",
                        "-f",
                        "--filter",
                        "until=24h",
                        timeout=90,
                    )[0]
                    == 0
                )
            )
            for runner in runners:
                if not runner.unit.startswith(LEGACY) or runner.root is None:
                    continue
                current = observe(runner.unit, proc_snapshot(), docker)
                try:
                    user = pwd.getpwuid(runner.root.stat().st_uid).pw_name
                except (KeyError, OSError):
                    success = False
                    continue
                if user != "root" and current is not None and current.idle:
                    success &= (
                        run(
                            "runuser",
                            "-u",
                            user,
                            "--",
                            "/usr/bin/python3",
                            str(Path(__file__).resolve()),
                            "--prune-legacy",
                            str(runner.root),
                            timeout=15,
                        )[0]
                        == 0
                    )
            return success

        watch.repair("prune", "runner-storage", prune)
    if config.get("trim", True):
        trim(watch, paths)


def check_runners(
    watch: Watchdog, runners: list[Runner], docker: tuple[str, ...]
) -> None:
    """Repair confirmed zombie jobs and inactive or crashing listeners."""
    for runner in runners:
        if runner.active is None:
            watch.check("unit_unknown")
            continue
        kind = stalled(watch, runner)
        previous = watch.data.setdefault("unit_state", {}).get(runner.unit, {})
        no_listener = runner.active and not runner.listener
        since = previous.get("missing_since", watch.now) if no_listener else watch.now
        loop = no_listener and (
            previous.get("loop", False)
            or runner.restarts > previous.get("restarts", runner.restarts)
        )
        watch.data["unit_state"][runner.unit] = {
            "restarts": runner.restarts,
            "missing_since": since,
            "loop": loop,
        }
        if kind:
            watch.check(kind)
            current = observe(runner.unit, proc_snapshot(), docker)
            if (
                current is not None
                and current.observable
                and current.listener
                and current.workers == runner.workers
                and current.pending == runner.pending
                and current.log_signature == runner.log_signature
            ):
                watch.repair(
                    "zombie",
                    runner.name,
                    partial(service_action, "restart", runner.unit),
                )
        elif not runner.active or (no_listener and watch.now - since >= RESTART_GRACE):
            watch.check(
                "listener_crash_loop"
                if loop
                else "listener_missing"
                if no_listener
                else "unit_inactive"
            )
            current = observe(runner.unit, proc_snapshot(), docker)
            if current is None:
                continue
            # Old diagnostic logs survive a stopped service. An active unit
            # needs both observable local state and an idle listener view.
            if (
                not runner.active and current.active is False and not current.workers
            ) or (
                no_listener and current.active and not current.listener and current.idle
            ):
                watch.repair(
                    "runner_restart",
                    runner.name,
                    partial(service_action, "restart", runner.unit),
                )


def check_github(
    watch: Watchdog,
    repository: str,
    credential: Path,
    runners: list[Runner],
    docker: tuple[str, ...],
) -> None:
    """Poll once for remote runner state and restart a persistently offline slot."""
    if watch.now - watch.data.get("github_seen", 0) >= GITHUB_POLL:
        code, skew, records = github_status(credential, repository)
        watch.data["github_seen"] = watch.now
        watch.data["github_checks"] = {
            "dns": code == 6,
            "https": code not in {0, 6} and code < 100,
            "github_api": code >= 100,
            "clock_skew": skew is not None and abs(skew) > 5,
        }
        watch.data["github_gauges"] = {}
        offline = watch.data.setdefault("offline", {})
        if code == 0:
            managed = {runner.name for runner in runners}
            watch.data["github_gauges"] = {
                "github_busy": sum(
                    bool(item.get("busy"))
                    for name, item in records.items()
                    if name in managed
                ),
                "github_general_online": sum(
                    item.get("status") == "online"
                    and any(
                        label.get("name") == "preloop-ci-general"
                        for label in item.get("labels", [])
                    )
                    for item in records.values()
                ),
            }
            for runner in runners:
                record = records.get(runner.name, {})
                if not runner.active or record.get("status") != "offline":
                    offline.pop(runner.unit, None)
                    continue
                since = offline.setdefault(runner.unit, watch.now)
                if watch.now - since >= RESTART_GRACE:
                    watch.check("github_offline")
                    current = observe(runner.unit, proc_snapshot(), docker)
                    if (
                        current is not None
                        and current.idle
                        and not record.get("busy", True)
                    ):
                        watch.repair(
                            "runner_restart",
                            runner.name,
                            partial(service_action, "restart", runner.unit),
                        )


def check_services(
    watch: Watchdog,
    config: dict,
    runners: list[Runner],
    docker: tuple[str, ...],
) -> None:
    """Repair the dedicated CI Docker daemon and configured Postgres fixtures."""
    docker_unit = config.get("docker_unit")
    if docker_unit and run(*docker, "info", "--format", "{{.ServerVersion}}")[0] != 0:
        watch.check("docker")
        outage_since = watch.data.setdefault("docker_outage_since", watch.now)
        if docker_restart_safe(
            runners, docker, watch.now - outage_since >= RESTART_GRACE
        ):
            watch.repair(
                "docker_restart",
                docker_unit,
                lambda: service_action("restart", docker_unit),
            )
    else:
        watch.data.pop("docker_outage_since", None)
    if any(r.unit.startswith(LEGACY) for r in runners):
        for port, container in config.get("postgres", {}).items():
            if not postgres_ready(int(port)):
                watch.check("postgres")
                watch.repair(
                    "postgres_restart",
                    container,
                    partial(command_ok, *docker, "restart", container, timeout=30),
                )


def docker_restart_safe(
    runners: list[Runner], docker: tuple[str, ...], outage_confirmed: bool
) -> bool:
    """Protect workers even when Docker cannot identify uniform containers."""
    snapshot = proc_snapshot()
    uninspected_container = False
    for runner in runners:
        current = observe(runner.unit, snapshot, docker)
        if current is None or current.active is False or current.idle:
            continue
        if (
            runner.unit.startswith(UNIFORM)
            and current.active
            and not current.observable
            and not current.workers
        ):
            uninspected_container = True
        else:
            return False
    if not uninspected_container:
        return True
    # Docker's live-restore can leave jobs running even if the daemon is
    # unavailable. A fresh, readable host process table covers those jobs.
    snapshot = proc_snapshot()
    return (
        outage_confirmed
        and 1 in snapshot
        and not any(process.name == "Runner.Worker" for process in snapshot.values())
    )


def main() -> int:
    """Run filesystem, disk, runner, service and network checks in order."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    repository = config.get("repository", "preloop/preloop")
    credential = Path(
        config.get("credential", "/etc/preloop-uniform/registration.credential")
    )
    units = config["runners"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository, re.ASCII) or any(
        not re.fullmatch(
            r"(?:actions\.runner\.|preloop-uniform@)[\w.-]+\.service", u, re.ASCII
        )
        for u in units
    ):
        parser.error("invalid repository or runner unit")
    volatile = Path(config.get("runtime_dir", "/run/ci-runner-watchdog"))
    state = Path(config.get("state_dir", "/var/lib/ci-runner-watchdog"))
    watch = Watchdog(
        state / "state.json",
        volatile / "guest.prom",
        args.dry_run,
        limit=3,
        window=3600,
        runtime_state=volatile / "state.json",
    )
    docker = ("docker", *config.get("docker_args", []))
    users = {
        Path("/"): "",
        **{Path(p): u for p, u in config.get("work_paths", {}).items()},
    }
    fence = volatile / "fenced"
    failures: dict[Path, str] = {}
    fs_probes: dict[str, Path] = {}
    for path, user in users.items():
        info = mount(path)
        if info is None:
            failures[path] = "mount_unknown"
        else:
            if reason := filesystem_failure(
                path, info, user, check_ext4=info[0] not in fs_probes
            ):
                failures[path] = reason
            fs_probes.setdefault(info[0], path)
    processes = proc_snapshot()
    runners = [
        runner
        for unit in units
        if (runner := observe(unit, processes, docker)) is not None
    ]
    unhealthy = False
    for reason in failures.values():
        watch.check(reason)
    if failures:
        unhealthy = not readonly_repair(watch, failures, users, runners, docker, fence)
    if unhealthy:
        watch.publish(PREFIX, {"unhealthy": 1})
        return 1
    if not args.dry_run:
        fence.unlink(missing_ok=True)
    for unit in watch.data.get("fenced_units", []).copy():
        if args.dry_run:
            continue
        enabled = (
            unit in units and unit_properties(unit).get("UnitFileState") == "enabled"
        )
        if not enabled or watch.repair(
            "unfence", unit, partial(service_action, "start", unit)
        ):
            watch.data["fenced_units"].remove(unit)

    check_disk(watch, config, set(fs_probes.values()), runners, docker)
    check_runners(watch, runners, docker)
    check_github(watch, repository, credential, runners, docker)
    check_services(watch, config, runners, docker)
    for kind, failing in watch.data.get("github_checks", {}).items():
        watch.check(kind, failing)

    watch.publish(PREFIX, {"unhealthy": 0, **watch.data.get("github_gauges", {})})
    return 0


if __name__ == "__main__":
    import sys

    if len(sys.argv) == 3 and sys.argv[1] == "--prune-legacy":
        prune_legacy(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--probe-write":
        raise SystemExit(probe_write(Path(sys.argv[2])))
    else:
        raise SystemExit(main())
