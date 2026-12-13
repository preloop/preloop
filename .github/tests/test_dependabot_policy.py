"""Keep monthly dependency batches small and security updates independent."""

from collections import Counter
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _config() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())


def _directories(update: dict[str, Any]) -> list[str]:
    return update["directories"] if "directories" in update else [update["directory"]]


def test_monthly_version_updates_share_two_open_batch_slots() -> None:
    config = _config()
    ((group_name, routine),) = config["multi-ecosystem-groups"].items()
    assert routine["schedule"]["interval"] == "monthly"
    assert routine["open-pull-requests-limit"] == 1
    assert "update-types" not in routine

    slots: Counter[str] = Counter()
    seen: set[tuple[str, str]] = set()
    members = set()
    for update in config["updates"]:
        ecosystem = update["package-ecosystem"]
        for directory in _directories(update):
            assert (ecosystem, directory) not in seen
            seen.add((ecosystem, directory))
        if "multi-ecosystem-group" in update:
            assert update["multi-ecosystem-group"] == group_name
            assert update["patterns"] == ["*"]
            assert ecosystem not in members
            members.add(ecosystem)
            slots[ecosystem] += routine["open-pull-requests-limit"]
        else:
            assert ecosystem == "pip" and _directories(update) == ["/"]
            assert update["schedule"]["interval"] == "monthly"
            assert update["open-pull-requests-limit"] == 1
            slots[ecosystem] += update["open-pull-requests-limit"]

    assert members == {"github-actions", "gomod", "npm", "pip"}
    assert all(1 <= count <= 2 for count in slots.values())


def test_existing_manifests_remain_covered() -> None:
    updates = _config()["updates"]
    coverage = {
        (update["package-ecosystem"], directory)
        for update in updates
        for directory in _directories(update)
    }
    for directory in {
        "/frontend",
        "/.github/runner-image",
        "/.github/tools/clawhub",
        "/runtime-plugins/claude-preloop",
        "/runtime-plugins/harness-preloop",
        "/runtime-plugins/harness-preloop/agents/pi",
        "/runtime-plugins/harness-preloop/agents/deepseek",
    }:
        assert ("npm", directory) in coverage
        assert (ROOT / directory.lstrip("/") / "package-lock.json").is_file()
    assert {("gomod", "/cli"), ("github-actions", "/"), ("pip", "/")} <= coverage

    plugin_directories = {
        f"/{manifest.parent.relative_to(ROOT).as_posix()}"
        for manifest in (ROOT / "runtime-plugins").glob("*/pyproject.toml")
    }
    for directory in plugin_directories:
        (update,) = [
            u
            for u in updates
            if u["package-ecosystem"] == "pip" and directory in _directories(u)
        ]
        assert update["versioning-strategy"] == "increase"
        assert update["multi-ecosystem-group"] == "routine-dependencies"


def test_python_compatibility_and_security_rules_remain_scoped() -> None:
    updates = _config()["updates"]
    root, plugins = [u for u in updates if u["package-ecosystem"] == "pip"]
    assert root["exclude-paths"] == ["requirements/**", ".github/requirements/**"]
    assert {
        rule["dependency-name"]: rule["update-types"] for rule in root["ignore"]
    } == {
        "mcp": ["version-update:semver-major"],
        "fastmcp": ["version-update:semver-major"],
    }

    groups = root["groups"]
    assert groups["pip-monthly"] == {
        "applies-to": "version-updates",
        "patterns": ["*"],
    }
    security_patterns = {
        name: group["patterns"]
        for name, group in groups.items()
        if group["applies-to"] == "security-updates"
    }
    assert security_patterns == {
        "pydantic-security": [
            "pydantic",
            "pydantic-core",
            "pydantic-settings",
            "pydantic-extra-types",
        ],
        "psycopg-security": ["psycopg", "psycopg-binary", "psycopg-c", "psycopg-pool"],
        "opentelemetry-security": ["opentelemetry-*"],
        "aws-sdk-security": ["boto3", "botocore", "s3transfer", "awscli"],
        "grpc-security": ["grpcio", "grpcio-*"],
    }

    ignores = {rule["dependency-name"]: rule for rule in plugins["ignore"]}
    assert ignores["browser-use"]["versions"] == [">=0.8"]
    assert ignores["httpx"]["versions"] == [">=1"]
    assert "versions" not in ignores["nanobot-ai"]
    assert set(ignores["nanobot-ai"]["update-types"]) == {
        "version-update:semver-major",
        "version-update:semver-minor",
        "version-update:semver-patch",
    }
