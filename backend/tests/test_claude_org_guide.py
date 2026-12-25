"""Contracts between organization deployment instructions and the implementation."""

import re
from pathlib import Path

from preloop.schemas.claude_org_device import BOOTSTRAP_REASONS

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs/guide/clients/claude-organization.md"


def test_bootstrap_troubleshooting_reasons() -> None:
    """protects=every accepted status reason has its own troubleshooting row;
    fails_when=a reason is missing, misspelled or has no advice;
    no_claim=whether the recommended steps repair a particular device.
    """
    table = GUIDE.read_text().split("## Troubleshooting\n", 1)[1]
    codes = re.findall(r"^\| `(\w+)` \| \S.+ \|$", table, re.MULTILINE)
    assert set(codes) == BOOTSTRAP_REASONS | {"other"}


def test_bootstrap_paths_and_service_names() -> None:
    """protects=the guide matches the CLI's logs, state and service names;
    fails_when=the CLI renames an artifact without updating the page;
    no_claim=static inspection of the Go definitions, no service installation.
    """
    cmd = ROOT / "cli/internal/cmd"
    guide = GUIDE.read_text()

    def constant(file: str, name: str) -> str:
        """Read a quoted constant from its defining Go source."""
        match = re.search(
            rf'^\s*{name}\s*=\s*"([^"]+)"', (cmd / file).read_text(), re.MULTILINE
        )
        assert match, name
        return match[1]

    directory = constant("agents_bootstrap.go", "orgBootstrapDirName")
    state = constant("agents_bootstrap.go", "orgBootstrapStateFile")
    log = constant("agents_bootstrap_log.go", "orgBootstrapLogName")
    task = constant("runner_logon_task.go", "windowsLogonTaskPrefix")
    assert f"`~/.preloop/{directory}/{state}`" in guide
    assert f"`~/.preloop/logs/{log}`" in guide
    assert rf"`%USERPROFILE%\.preloop\{directory}\{state}`" in guide
    assert rf"`%USERPROFILE%\.preloop\logs\{log}`" in guide
    assert f"`{task}-<user>`" in guide
    service = (cmd / "runner.go").read_text()
    for filename in (
        "ai.preloop.runner.plist",
        "preloop-runner.service",
        "runner-task.ps1",
        "runner-task.xml",
    ):
        assert f'"{filename}"' in service
        assert filename in guide
    assert "`ai.preloop.runner`" in guide
