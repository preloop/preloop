"""Operations shared by the guest and Incus runner watchdogs."""

import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

# Only use binaries installed by the operator or the distribution. In
# particular, never search /snap/bin or try lxc as a fallback for incus.
SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"


def run(*args: str, timeout: int = 8, stdin: str | None = None) -> tuple[int, str]:
    """Run a bounded command without forwarding its output to the journal."""
    try:
        result = subprocess.run(
            args,
            input=stdin,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
            env={
                "PATH": SYSTEM_PATH,
                "LC_ALL": "C",
                "PRELOOP_DISABLE_TELEMETRY": "true",
            },
        )
    except (OSError, subprocess.TimeoutExpired):
        return 125, ""
    return result.returncode, result.stdout


def atomic_write(path: Path, content: str) -> None:
    """Replace a textfile without exposing a partial sample."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.close()
            temporary.chmod(0o644)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class Watchdog:
    """Record failed checks and rate-limit attempts, including failed repairs."""

    def __init__(
        self,
        state: Path,
        metrics: Path,
        dry_run: bool,
        *,
        limit: int,
        window: int,
        runtime_state: Path | None = None,
        now: float | None = None,
    ) -> None:
        self.state_path = state
        self.runtime_state = runtime_state
        self.metrics_path = metrics
        self.dry_run = dry_run
        self.limit = limit
        self.window = window
        self.now = time.time() if now is None else now
        self.data: dict = {}
        for candidate in (runtime_state, state):
            if candidate is None:
                continue
            try:
                self.data = json.loads(candidate.read_text())
                break
            except (OSError, ValueError):
                continue
        self.checks: dict[str, int] = {}
        self.exhausted: set[str] = set()

    def save(self) -> None:
        """Preserve the repair budget before making changes."""
        content = json.dumps(self.data, separators=(",", ":")) + "\n"
        if self.runtime_state is not None:
            atomic_write(self.runtime_state, content)
        try:
            atomic_write(self.state_path, content)
        except OSError:
            if self.runtime_state is None:
                raise
            # The guest runtime directory remains writable on a read-only root.
            # The external watchdog owns the persistent reboot budget.

    def check(self, kind: str, failing: bool = True) -> None:
        """Count a failing check without unbounded labels."""
        self.checks[kind] = self.checks.get(kind, 0) + int(failing)

    def repair(
        self,
        kind: str,
        target: str,
        action: Callable[[], bool],
        *,
        budget: str | None = None,
    ) -> bool:
        """Attempt one idempotent repair within its rolling time window."""
        budget = budget or kind
        attempts = self.data.setdefault("attempts", {})
        recent = [t for t in attempts.get(budget, []) if self.now - t < self.window]
        if len(recent) >= self.limit:
            self.exhausted.add(budget)
            print(f"repair={kind} target={target} result=rate-limited", flush=True)
            return False
        if self.dry_run:
            print(f"repair={kind} target={target} result=dry-run", flush=True)
            return False
        attempts[budget] = [*recent, self.now]
        self.save()
        success = action()
        result = "success" if success else "failed"
        counts = self.data.setdefault("repairs", {}).setdefault(kind, {})
        counts[result] = counts.get(result, 0) + 1
        print(f"repair={kind} target={target} result={result}", flush=True)
        return success

    def publish(self, prefix: str, gauges: dict[str, int | float]) -> None:
        """Publish the same observations on stdout and as Prometheus metrics."""
        samples = [f"{prefix}_last_run_timestamp_seconds {int(self.now)}"]
        for name, value in gauges.items():
            samples.append(f"{prefix}_{name} {value}")
        for kind, count in sorted(self.checks.items()):
            samples.append(f'{prefix}_check_failures{{check="{kind}"}} {count}')
        for kind, results in sorted(self.data.get("repairs", {}).items()):
            for result, count in sorted(results.items()):
                samples.append(
                    f'{prefix}_repairs_total{{kind="{kind}",result="{result}"}} {count}'
                )
        for kind in sorted(set(self.data.get("attempts", {})) | self.exhausted):
            samples.append(
                f'{prefix}_repairs_exhausted{{kind="{kind}"}} '
                f"{int(kind in self.exhausted)}"
            )
        failed = (
            ",".join(kind for kind, count in self.checks.items() if count) or "none"
        )
        print(f"checks_failing={failed}", flush=True)
        if not self.dry_run:
            self.save()
            atomic_write(self.metrics_path, "\n".join(samples) + "\n")
