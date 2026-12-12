"""Verify scheduled dependency updates for standalone Python runtime plugins."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_python_runtime_plugins_get_weekly_pip_updates() -> None:
    """Require weekly pip version updates for each top-level plugin manifest."""
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    weekly_pip_updates = {
        directory: update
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

    missing = plugin_directories - weekly_pip_updates.keys()
    assert not missing, f"Missing weekly pip updates for: {', '.join(sorted(missing))}"

    for directory in sorted(plugin_directories):
        assert weekly_pip_updates[directory].get("versioning-strategy") == "increase", (
            f"Weekly pip updates must raise minimum versions for {directory}"
        )


def test_nanobot_sdk_ignore_preserves_security_updates() -> None:
    """Keep regular SDK bumps manual while allowing security update PRs."""
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    nanobot_update = next(
        update
        for update in updates
        if update["package-ecosystem"] == "pip"
        and "/runtime-plugins/nanobot-preloop" in update.get("directories", [])
    )
    (sdk_ignore,) = [
        rule
        for rule in nanobot_update["ignore"]
        if rule["dependency-name"] == "nanobot-ai"
    ]
    assert not sdk_ignore.get("versions")
    assert set(sdk_ignore["update-types"]) == {
        "version-update:semver-major",
        "version-update:semver-minor",
        "version-update:semver-patch",
    }
