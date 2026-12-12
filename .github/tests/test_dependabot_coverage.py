"""Verify Dependabot covers standalone npm runtime plugins."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_dependabot_covers_npm_runtime_plugins() -> None:
    """Require an npm update directory for each top-level plugin lockfile."""
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    npm_directories = {
        directory
        for update in updates
        if update["package-ecosystem"] == "npm"
        for directory in update.get("directories", [update.get("directory")])
    }
    plugins = {
        f"/{lockfile.parent.relative_to(ROOT).as_posix()}"
        for lockfile in (ROOT / "runtime-plugins").glob("*/package-lock.json")
    }

    missing = plugins - npm_directories
    assert not missing, (
        f"Missing Dependabot npm directories: {', '.join(sorted(missing))}"
    )
