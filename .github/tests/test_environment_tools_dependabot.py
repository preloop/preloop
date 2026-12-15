"""Check scheduled npm updates for the Preloop environment tools."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_environment_tools_are_in_routine_npm_updates() -> None:
    """Require the CI tools lockfile in the routine npm update batch."""
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    assert any(
        update["package-ecosystem"] == "npm"
        and "/environments/preloop/tools" in update.get("directories", [])
        and update.get("multi-ecosystem-group") == "routine-dependencies"
        for update in updates
    ), "Missing npm version updates for environments/preloop/tools"
