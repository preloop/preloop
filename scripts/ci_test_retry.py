"""Retry failed Go test cases and report recovered flakes in GitHub Actions."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path


def report_flake(name: str) -> None:
    """Emit a GitHub annotation and a single-line summary entry."""
    name = " ".join(name.splitlines())
    print(f"::warning::Passed on retry: {name.replace('%', '%25')}", flush=True)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write(f"- Passed on retry: {name}\n")


def go_test(
    args: list[str], packages: list[str]
) -> tuple[int, dict[str, set[str]], dict[str, set[str]], set[str]]:
    """Run Go tests while recording per-test and per-package results."""
    failed: dict[str, set[str]] = {}
    passed: dict[str, set[str]] = {}
    failed_packages: set[str] = set()
    with subprocess.Popen(
        ["go", "test", "-json", *args, *packages],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                print(line, end="")
                continue
            if output := event.get("Output"):
                print(output, end="")
            action, package, case = (
                event.get(key) for key in ("Action", "Package", "Test")
            )
            if not package:
                continue
            if action == "fail":
                failed_packages.add(package)
                if case:
                    failed.setdefault(package, set()).add(case)
            elif action == "pass" and case:
                passed.setdefault(package, set()).add(case)
        return process.wait(), failed, passed, failed_packages


def go_retry(args: list[str]) -> int:
    """Re-run only failed cases once and preserve build or package failures."""
    packages = os.environ.get("PRELOOP_CI_GO_PACKAGES", "").splitlines() or ["./..."]
    code, failures, _, failed_packages = go_test(args, packages)
    if code != 1 or not failures:
        return code
    result = int(bool(failed_packages - failures.keys()))
    for package, cases in sorted(failures.items()):
        # Go marks parent tests failed when a subtest fails. Select the leaf
        # paths, independently escaped for Go's slash-separated -run syntax.
        leaves = [
            case
            for case in sorted(cases)
            if not any(other.startswith(case + "/") for other in cases)
        ]
        # Go splits top-level alternatives into independent slash-delimited
        # matchers, so paths from different failing cases stay independent.
        pattern = "|".join(
            "/".join(f"^{re.escape(segment)}$" for segment in case.split("/"))
            for case in leaves
        )
        retry, _, passed, _ = go_test([*args, "-count=1", "-run", pattern], [package])
        recovered = set(leaves) & passed.get(package, set())
        for case in sorted(recovered):
            report_flake(f"{package}: {case}")
        if retry or set(leaves) - recovered:
            result = 1
    return result


if __name__ == "__main__":
    # Windows Actions can redirect Python through a legacy code page while
    # Go's JSON log still contains Unicode test output.
    sys.stdout.reconfigure(
        encoding="utf-8", errors="backslashreplace", line_buffering=True
    )
    raise SystemExit(go_retry(sys.argv[1:]))
