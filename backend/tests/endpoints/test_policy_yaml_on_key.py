"""Policy files may write the sensitive-data rule key ``on`` without quotes.

YAML 1.1 reads a bare ``on`` as the boolean true, so a file copied from the
guides used to fail with ``$.sensitive_data.rules.0.on: Field required``.
The guides' own examples run through the API here, as written and with the
quotes of ``on`` swapped, so neither form can stop working unnoticed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.policy import load_policy_from_string
from preloop.services.policy.yaml_loader import load_policy_yaml
from preloop.services.policy_changes import parse
from preloop.services.policy_generation import PolicyGenerationService
from preloop.services.policy_references import (
    InventoryServer,
    InventoryTool,
    ToolInventory,
    fill_missing_sources,
)

ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "docs/guide"
CONSOLE_EXAMPLE = ROOT / "frontend/src/views/authed/rule-files.ts"
HEADER = 'version: "1.0"\nmetadata:\n  name: Documented example\n'
BARE = """\
version: "1.0"
metadata:
  name: Bare key
sensitive_data:
  rules:
    - id: redact-email
      on: [tool.args, tool.result]
      types: [email]
      action: redact
      redact_upstream: yes
"""


def _documented() -> dict[str, str]:
    """Every sensitive-data policy the guides and the console show."""
    found: dict[str, str] = {}
    for path in sorted(GUIDE.rglob("*.md")):
        blocks = re.findall(r"```yaml\n(.*?)```", path.read_text(), re.DOTALL)
        for index, block in enumerate(blocks):
            if re.search(r"^sensitive_data:", block, re.MULTILINE):
                found[f"{path.relative_to(GUIDE)}#{index}"] = block
    for path in sorted(GUIDE.rglob("*.yaml")):
        if re.search(r"^sensitive_data:", path.read_text(), re.MULTILINE):
            found[str(path.relative_to(GUIDE))] = path.read_text()
    example = re.search(
        r'aria-label="Example policy file"><code>(.*?)</code>',
        CONSOLE_EXAMPLE.read_text(),
        re.DOTALL,
    )
    assert example is not None
    found["console example"] = example.group(1)
    return {
        name: text if text.startswith("version:") else HEADER + text
        for name, text in found.items()
    }


DOCUMENTED = _documented()


def _unquoted(text: str) -> str:
    return re.sub(r"""^(\s*(?:- )?)["']on["']:""", r"\1on:", text, flags=re.M)


def _quoted(text: str) -> str:
    return re.sub(r"^(\s*(?:- )?)on:", r'\1"on":', text, flags=re.M)


def _file(text: str) -> dict[str, tuple[str, str]]:
    return {"file": ("policy.yaml", text)}


@pytest.fixture
def referenced(db_session: Session, test_user: models.User) -> None:
    """The MCP servers and approval routes the examples expect to exist."""
    servers: set[str] = set()
    routes: set[str] = set()
    for text in DOCUMENTED.values():
        block = yaml.safe_load(_quoted(text))["sensitive_data"]
        for rule in [*block.get("rules", []), *block.get("reference_only", [])]:
            servers.update(rule.get("scope", {}).get("servers", []))
            servers.update(route["server"] for route in rule.get("restore_to", []))
            routes.update(filter(None, [rule.get("approval_route")]))
    for name in servers - {"preloop-mcp"}:
        db_session.add(
            models.MCPServer(
                name=name,
                url=f"https://{name}.example.com/mcp",
                transport="http-streaming",
                auth_type="none",
                account_id=test_user.account_id,
                status="active",
            )
        )
    for name in routes:
        db_session.add(
            models.ApprovalWorkflow(account_id=test_user.account_id, name=name)
        )
    db_session.flush()


def test_the_guides_still_show_policies() -> None:
    assert "model-content-policies.md#1" in DOCUMENTED
    assert "sensitive-data.md#0" in DOCUMENTED
    assert len(DOCUMENTED) >= 9


@pytest.mark.parametrize("form", [str, _unquoted, _quoted])
@pytest.mark.parametrize("name", [n for n in DOCUMENTED if "classifier" not in n])
def test_documented_examples_pass_the_api(
    name: str, form: Any, client: TestClient, referenced: None
) -> None:
    """Validate, compare, review and upload all accept the example."""
    text = form(DOCUMENTED[name])
    checked = client.post("/api/v1/policies/validate", files=_file(text))
    assert checked.status_code == 200, checked.text
    assert checked.json()["is_valid"], checked.text
    for path in ("diff", "review"):
        response = client.post(f"/api/v1/policies/{path}", files=_file(text))
        assert response.status_code == 200, (path, response.text)
    uploaded = client.post(
        "/api/v1/policies/upload", files=_file(text), data={"dry_run": "false"}
    )
    assert uploaded.status_code == 200, uploaded.text
    exported = client.get("/api/v1/policies/export", params={"format": "json"}).json()
    block = yaml.safe_load(_quoted(text))["sensitive_data"]
    if "placeholder_ttl_seconds" in block:
        assert (
            exported["sensitive_data"]["placeholder_ttl_seconds"]
            == block["placeholder_ttl_seconds"]
        )
    wanted = block.get("rules", [])
    stored = exported.get("sensitive_data", {}).get("rules", [])
    assert [r["restore_to"] for r in stored if r.get("restore_to")] == [
        r["restore_to"] for r in wanted if r.get("restore_to")
    ]
    assert [(r["id"], r["on"]) for r in stored] == [(r["id"], r["on"]) for r in wanted]


@pytest.mark.parametrize("form", [_unquoted, _quoted])
def test_classifier_example_parses(form: Any) -> None:
    """Its local model does not exist here, so only the document is checked."""
    policy, result = load_policy_from_string(
        form(DOCUMENTED["policies/local-classifier.md#0"])
    )
    assert policy is not None, result.errors


@pytest.mark.parametrize("key", ["on", "On", "ON", '"on"', "'on'"])
def test_rule_key_is_read_in_every_spelling(key: str) -> None:
    data = load_policy_yaml(BARE.replace("on: [", f"{key}: ["))
    rule = data["sensitive_data"]["rules"][0]
    assert rule["on"] == ["tool.args", "tool.result"]
    assert True not in rule


def test_other_yaml_booleans_are_read_as_before() -> None:
    text = """\
on: 1
sensitive_data:
  on: 2
  rules:
    - id: a
      on: [tool.args]
      enabled: off
      redact_upstream: yes
      description: on
      scope: {on: no}
    - {id: b, yes: 1, true: 2, off: 3}
"""
    data = load_policy_yaml(text)
    plain = yaml.safe_load(text)
    assert data[True] == 1 and data["sensitive_data"][True] == 2
    first, second = data["sensitive_data"]["rules"]
    assert first == {
        "id": "a",
        "on": ["tool.args"],
        "enabled": False,
        "redact_upstream": True,
        "description": True,
        "scope": {True: False},
    }
    assert second == plain["sensitive_data"]["rules"][1]


def test_anchored_and_merged_rules_are_covered() -> None:
    data = load_policy_yaml("""\
shared: &shared
  on: [tool.args]
  action: redact
block: &block
  rules:
    - {id: a, <<: *shared}
    - {id: b, <<: [*shared]}
sensitive_data:
  <<: *block
""")
    assert [r["on"] for r in data["sensitive_data"]["rules"]] == [["tool.args"]] * 2


@pytest.mark.parametrize("text", ["", "[]", "a", "sensitive_data: 1", "&a [*a]"])
def test_documents_without_rules_load_as_before(text: str) -> None:
    assert repr(load_policy_yaml(text)) == repr(yaml.safe_load(text))


def test_errors_and_unsafe_tags_stay_rejected() -> None:
    for text in ("a: [", "!!python/object/apply:os.getcwd []"):
        with pytest.raises(yaml.YAMLError):
            load_policy_yaml(text)


def test_proposals_and_generated_policies_accept_the_bare_key() -> None:
    policy = parse(BARE, draft=True)
    assert policy.sensitive_data is not None
    assert policy.sensitive_data.rules[0].on == ["tool.args", "tool.result"]
    assert PolicyGenerationService._validate_output(BARE) == []


def test_filling_sources_keeps_the_rule_key() -> None:
    """This path writes YAML back: a key read as true came out as ``true:``."""
    tool = InventoryTool("save_note", "save_note", "Save", {})
    server = InventoryServer(
        "crm", "https://crm.example.com/mcp", None, None, {"save_note": tool}
    )
    inventory = ToolInventory(servers={"crm": server})
    text = fill_missing_sources(BARE + "tools:\n  - name: save_note\n", inventory)
    assert "source: crm" in text
    policy, result = load_policy_from_string(text)
    assert policy is not None, result.errors


def test_a_sample_call_can_be_tested_against_the_bare_key(client: TestClient) -> None:
    response = client.post(
        "/api/v1/policies/evaluate",
        json={
            "name": "save_note",
            "args": {"note": "a@example.com"},
            "draft_yaml": BARE,
        },
    )
    assert response.status_code == 200, response.text
