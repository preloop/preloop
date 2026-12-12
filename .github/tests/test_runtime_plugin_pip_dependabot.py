"""Verify scheduled dependency updates for standalone Python runtime plugins."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_python_runtime_plugins_get_weekly_pip_updates() -> None:
    """Require weekly pip version updates for each top-level plugin manifest."""
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    weekly_pip_directories = {
        directory
        for update in updates
        if update["package-ecosystem"] == "pip"
        and update["schedule"]["interval"] == "weekly"
        and update.get("open-pull-requests-limit", 5) > 0
        for directory in update.get("directories", [update.get("directory")])
    }
    plugin_directories = {
        f"/{manifest.parent.relative_to(ROOT).as_posix()}"
        for manifest in (ROOT / "runtime-plugins").glob("*/pyproject.toml")
    }

    missing = plugin_directories - weekly_pip_directories
    assert not missing, f"Missing weekly pip updates for: {', '.join(sorted(missing))}"
