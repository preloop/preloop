#!/usr/bin/python3
"""Check an Incus runner VM from its unprivileged host account."""

import argparse
import re
import time
from dataclasses import dataclass
from pathlib import Path

from watchdog_common import Watchdog, run

PREFIX = "ci_runner_vm_watchdog"
INCUS = "/usr/bin/incus"
GUEST_STATE = "/run/ci-runner-watchdog"
SIZES = {
    "B": 1,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
    "kB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
}
ROOT_DEVICE = re.compile(r"/dev/[a-zA-Z0-9_./-]+")
BOOT_GRACE = 300


@dataclass(frozen=True)
class GuestStatus:
    """Health evidence available through the Incus guest agent."""

    responsive: bool
    unhealthy: bool = False
    fenced: bool = False
    watchdog_stale: bool = False


def volume_bytes(output: str, label: str) -> float | None:
    """Parse Incus human-readable usage or quota, retaining the units."""
    match = re.search(rf"^{label}:\s*([0-9.]+)\s*([A-Za-z]+)\s*$", output, re.M)
    if not match or match[2] not in SIZES:
        return None
    return float(match[1]) * SIZES[match[2]]


def guest(vm: str, *args: str, timeout: int = 8) -> tuple[int, str]:
    """Invoke an installed guest executable without a shell."""
    return run(INCUS, "exec", vm, "--", *args, timeout=timeout)


def state(vm: str) -> GuestStatus:
    """Read guest agent reachability, watchdog health and the runner fence."""
    code, _ = guest(vm, "/usr/bin/true")
    if code:
        return GuestStatus(False)
    _, metrics = guest(vm, "/usr/bin/cat", GUEST_STATE + "/guest.prom")
    sample = re.search(
        r"^ci_runner_watchdog_last_run_timestamp_seconds (\d+)$", metrics, re.M
    )
    age = abs(time.time() - int(sample[1])) if sample else float("inf")
    health = re.search(r"^ci_runner_watchdog_unhealthy ([01])$", metrics, re.M)
    if age < BOOT_GRACE and health is not None:
        unhealthy = health[1] == "1"
        fenced = False
        if unhealthy and age < 180:
            fenced = guest(vm, "/usr/bin/test", "-f", GUEST_STATE + "/fenced")[0] == 0
        return GuestStatus(True, unhealthy=unhealthy, fenced=fenced)
    code, uptime = guest(vm, "/usr/bin/cat", "/proc/uptime")
    started = re.match(r"[0-9]+(?:\.[0-9]+)?\s", uptime) if not code else None
    return GuestStatus(
        True, watchdog_stale=started is None or float(started[0]) >= BOOT_GRACE
    )


def root_mount(vm: str) -> tuple[str, str, set[str]] | None:
    """Return the guest root source, type and mount flags."""
    code, output = guest(
        vm, "/usr/bin/findmnt", "-n", "-o", "SOURCE,FSTYPE,OPTIONS", "--target", "/"
    )
    fields = output.strip().split()
    if code or len(fields) != 3:
        return None
    return fields[0], fields[1], set(fields[2].split(","))


def wait_for_root(vm: str) -> tuple[str, str, set[str]] | None:
    """Allow a normal boot to complete before checking its filesystem."""
    for _ in range(12):
        if (info := root_mount(vm)) is not None:
            return info
        time.sleep(3)
    return None


def trim(vm: str) -> bool:
    """Issue a bounded trim through the Incus agent."""
    return guest(vm, "/usr/sbin/fstrim", "/", timeout=45)[0] == 0


def repair_readonly(vm: str) -> bool:
    """After fencing, boot and check ext4 only if the root is still mounted ro."""
    if not state(vm).fenced or (info := root_mount(vm)) is None or "ro" not in info[2]:
        return False
    if run(INCUS, "stop", vm, "--timeout", "45", timeout=50)[0] != 0:
        return False
    if run(INCUS, "start", vm, timeout=45)[0] != 0:
        return False
    info = wait_for_root(vm)
    if info is None:
        return False
    device, fstype, flags = info
    if "rw" in flags and "ro" not in flags:
        return trim(vm)
    if (
        "ro" not in flags
        or "rw" in flags
        or fstype != "ext4"
        or not ROOT_DEVICE.fullmatch(device)
    ):
        return False
    code, mounts = guest(
        vm, "/usr/bin/findmnt", "-n", "-o", "TARGET,OPTIONS", "--source", device
    )
    mount_lines = [line.split() for line in mounts.splitlines() if line.strip()]
    if code or len(mount_lines) != 1 or len(mount_lines[0]) != 2:
        return False
    target, options = mount_lines[0]
    if target != "/" or "ro" not in options.split(",") or "rw" in options.split(","):
        return False
    if root_mount(vm) != info:
        return False
    # Values 1 and 2 mean errors corrected and reboot needed, respectively.
    if guest(vm, "/usr/sbin/e2fsck", "-p", device, timeout=180)[0] not in {0, 1, 2, 3}:
        return False
    if run(INCUS, "restart", vm, "--timeout", "45", timeout=50)[0] != 0:
        return False
    return (
        (recovered := wait_for_root(vm)) is not None
        and "rw" in recovered[2]
        and trim(vm)
    )


def main() -> int:
    """Warn before quota pressure and bound all exterior repairs to one budget."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pool")
    parser.add_argument("vm")
    parser.add_argument("state_dir", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if any(
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", name)
        for name in (args.pool, args.vm)
    ):
        parser.error("invalid Incus pool or instance")
    watch = Watchdog(
        args.state_dir / "state.json",
        args.state_dir / "incus.prom",
        args.dry_run,
        limit=1,
        window=6 * 3600,
    )
    if (args.state_dir / "inhibit").exists():
        watch.check("inhibited")
        watch.publish(PREFIX, {})
        return 0
    vm = args.vm
    # Incus user configuration may determine the connection. Require the exact
    # VM name from the local server and never choose a target from partial matches.
    code, volume = run(
        INCUS, "storage", "volume", "info", args.pool, f"virtual-machine/{vm}"
    )
    usage, quota = volume_bytes(volume, "Usage"), volume_bytes(volume, "Total")
    ratio = usage / quota if not code and usage is not None and quota else None
    metrics: dict[str, int | float] = {}
    if ratio is not None:
        metrics["volume_used_ratio"] = ratio
    watch.check("volume_info", ratio is None)
    watch.check("volume_pressure", ratio is not None and ratio >= 0.8)
    code, result = run(INCUS, "list", vm, "-c", "ns", "--format", "csv")
    rows = [
        line.split(",", 1)[1]
        for line in result.splitlines()
        if line.startswith(vm + ",")
    ]
    status = rows[0] if not code and len(rows) == 1 else ""
    watch.check("vm_state_unknown", not status)
    watch.check("vm_not_running", bool(status) and status != "RUNNING")
    if status == "STOPPED":
        watch.repair(
            "start_vm",
            vm,
            lambda: run(INCUS, "start", vm, timeout=45)[0] == 0,
            budget="external",
        )
    elif status == "RUNNING":
        guest_status = state(vm)
        watch.check("guest_agent", not guest_status.responsive)
        watch.check("guest_unhealthy", guest_status.unhealthy)
        watch.check("guest_watchdog_stale", guest_status.watchdog_stale)
        if (
            guest_status.fenced
            and (info := root_mount(vm)) is not None
            and "ro" in info[2]
        ):
            watch.repair("fsck_vm", vm, lambda: repair_readonly(vm), budget="external")
        elif guest_status.unhealthy:
            watch.check("repair_deferred")
        elif guest_status.responsive and ratio is not None and ratio >= 0.85:
            watch.repair("trim_vm", vm, lambda: trim(vm), budget="external")
        # Without the guest agent there is no evidence that the VM is drained.
        # Report it while leaving any progressing job alive.
    watch.publish(PREFIX, metrics)
    return int(
        any(
            watch.checks.get(k, 0)
            for k in (
                "vm_state_unknown",
                "guest_agent",
                "guest_unhealthy",
                "guest_watchdog_stale",
            )
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
