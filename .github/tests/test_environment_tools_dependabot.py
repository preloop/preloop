"""Check scheduled npm updates for the Preloop environment tools."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_environment_tools_get_weekly_npm_updates() -> None:
    """Require a weekly version-update entry for the CI tools lockfile."""
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    assert any(
        update["package-ecosystem"] == "npm"
        and (
            update.get("directory") == "/environments/preloop/tools"
            or "/environments/preloop/tools" in update.get("directories", [])
        )
        and update["schedule"]["interval"] == "weekly"
        and update.get("open-pull-requests-limit", 5) > 0
        for update in updates
    ), "Missing weekly npm version updates for environments/preloop/tools"
