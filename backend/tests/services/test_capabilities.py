"""The capability list covers what this release ships, and nothing it does not."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from preloop.config import SERVER_VERSION
from preloop.services import capabilities as shipped
from preloop.services.action_catalogue import definitions
from preloop.services.agent_setup import FACTS
from preloop.services.console_destinations import registry
from preloop.services.operation_classifier import CORE_ROUTES
from preloop.services.server_switches import SWITCHES

ROOT = Path(__file__).resolve().parents[3]
KINDS = ("actions", "destinations", "docs", "areas")


def _shipped() -> dict[str, set[str]]:
    """Collect every item of this release that needs a home."""
    return {
        "actions": {action.id for action in definitions().actions},
        "destinations": set(registry()),
        "docs": set(shipped.pages()),
        "areas": {shipped.area(path) for _, path in CORE_ROUTES},
    }


def problems(
    listed: shipped.Catalogue, items: dict[str, set[str]]
) -> list[tuple[str, str, str]]:
    """Name every item without a home, with two, or that does not exist."""
    found = []
    for kind in KINDS:
        homes = [name for item in listed.capabilities for name in getattr(item, kind)]
        homes += list(getattr(listed.internal, kind))
        found += [(kind, "no capability", n) for n in sorted(items[kind] - set(homes))]
        found += [(kind, "unknown", n) for n in sorted(set(homes) - items[kind])]
        found += [
            (kind, "two homes", n)
            for n in sorted({n for n in homes if homes.count(n) > 1})
        ]
    return found


def test_every_shipped_item_has_one_home() -> None:
    """Add the new item to a capability in catalog/capabilities.yaml.

    An item that no account ever meets goes under ``internal`` with a reason.
    """
    assert problems(shipped.catalogue(), _shipped()) == []


def test_member_server_routes_belong_to_mcp_servers() -> None:
    """Keep the member inventory and private server routes under MCP servers."""
    for path in ("/api/v1/mcp-server-view", "/api/v1/private-mcp-servers"):
        assert shipped.by_area()[shipped.area(path)] == "mcp-servers"


def test_mcp_execution_routes_belong_to_mcp_servers() -> None:
    """Group Code Mode availability, receipts and cancellations with MCP tools."""
    paths = [
        path for _, path in CORE_ROUTES if path.startswith("/api/v1/mcp/executions")
    ]
    assert paths
    assert {shipped.by_area()[shipped.area(path)] for path in paths} == {"mcp-servers"}


@pytest.mark.parametrize("kind", KINDS)
def test_a_new_item_without_a_home_fails_the_build(kind: str) -> None:
    """The check notices one more action, destination, page or area."""
    items = _shipped()
    items[kind].add("new-thing")
    assert problems(shipped.catalogue(), items) == [
        (kind, "no capability", "new-thing")
    ]


def test_references_inside_the_list_resolve() -> None:
    """Setup facts, forms, pages and nearest capabilities exist."""
    listed = shipped.catalogue()
    ids = [item.id for item in listed.capabilities]
    assert len(ids) == len(set(ids))
    parts = [part for item in shipped.catalogue().capabilities for part in item.parts]
    known = [*ids, *(part.id for part in parts)]
    assert len(known) == len(set(known)) == len(shipped.capabilities())
    for item in shipped.capabilities().values():
        assert item.switch is None or item.switch in SWITCHES
        assert item.setup is None or item.setup in FACTS
        for name in (item.start, item.open):
            assert name is None or name in registry()
        assert set(item.docs) <= set(shipped.pages())
    assert not set(ids) & {item.id for item in listed.not_for}
    for item in listed.capabilities:
        assert item.setup is None or item.setup in FACTS, item.id
        for target in (item.start, item.open):
            assert target is None or target in registry(), item.id
        assert item.start is None or item.start.startswith("draft."), item.id
        # A feature nobody has released yet cannot be served.
        assert tuple(map(int, item.since.split("."))) <= tuple(
            int(part) for part in re.findall(r"\d+", SERVER_VERSION)[:3]
        ), item.id
    for limit in listed.not_for:
        assert set(limit.nearest) <= set(ids), limit.id
        assert limit.summary.startswith("Preloop is not meant to")
    assert all(listed.internal.docs.values()) and all(listed.internal.areas.values())


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("GitHub issues in Preloop", "trackers"),
        ("sync my Jira tickets", "trackers"),
        ("review pull requests", "review"),
        ("budget for each person", "team-budgets"),
        ("run agents on my laptop", "runners"),
        ("ask someone before an agent deletes data", "approvals"),
        ("export audit log", "audit"),
    ],
)
def test_plain_words_find_the_capability(query: str, expected: str) -> None:
    """The words a person uses lead to the capability that serves them."""
    assert expected in shipped.find_capabilities(query)


@pytest.mark.parametrize(
    "find", [shipped.find_capabilities, shipped.find_pages, shipped.find_boundaries]
)
def test_filler_and_marks_match_nothing(find: Callable[[str], list[str]]) -> None:
    """A search without a real word returns nothing instead of everything."""
    for query in ("", "?!", "can you do it for me"):
        assert find(query) == []


def test_issue_titles_need_two_shared_words() -> None:
    """One common word is not the same request."""
    issues: list[dict[str, Any]] = [
        {"number": 1, "title": "Agents page is slow"},
        {"number": 2, "title": "Record telephone calls of agents"},
    ]
    assert shipped.find_titles(["agents"], issues) == []
    assert shipped.find_titles(["record telephone calls"], issues) == [issues[1]]


def test_documentation_pages_are_the_published_ones() -> None:
    """The backend index names pages that exist in the documentation."""
    for key in shipped.pages():
        assert any(
            (ROOT / "docs" / name).is_file()
            for name in (f"{key}.md", f"{key}/index.md", f"{key}/README.md")
        ), key
