"""Tests for trigger event resolver."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from preloop.services.prompt_resolvers.base import ResolverContext
from preloop.services.prompt_resolvers.trigger_event import TriggerEventResolver


class TestTriggerEventResolver:
    """Test TriggerEventResolver class."""

    def test_prefix(self):
        """Test that prefix returns correct value."""
        resolver = TriggerEventResolver()
        assert resolver.prefix == "trigger_event"

    @pytest.mark.asyncio
    async def test_resolve_simple_field(self):
        """Test resolving a simple field from trigger event."""
        resolver = TriggerEventResolver()

        mock_db = MagicMock()
        context = ResolverContext(
            db=mock_db,
            trigger_event_data={"source": "github", "action": "created"},
            flow_id="flow-1",
            execution_id="exec-1",
        )

        result = await resolver.resolve("source", context)
        assert result == "github"

        result = await resolver.resolve("action", context)
        assert result == "created"

    @pytest.mark.asyncio
    async def test_resolve_nested_field(self):
        """Test resolving a nested field from trigger event."""
        resolver = TriggerEventResolver()

        mock_db = MagicMock()
        context = ResolverContext(
            db=mock_db,
            trigger_event_data={
                "payload": {
                    "issue": {"title": "Test Issue", "number": 123},
                    "commit": {"sha": "abc123"},
                }
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )

        result = await resolver.resolve("payload.issue.title", context)
        assert result == "Test Issue"

        result = await resolver.resolve("payload.commit.sha", context)
        assert result == "abc123"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            {"issue": 42, "pr": 99, "title": "demo"},
            {"pull_request": "99", "issue": None},
            {"issue": [42], "pull_request": False},
        ],
    )
    async def test_resolve_manual_payload_with_non_object_tracker_keys(
        self, payload: dict[str, Any]
    ) -> None:
        """Resolve manual input as supplied when tracker keys hold non-objects."""
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={"source": "manual", "payload": payload},
            flow_id="flow-1",
            execution_id="exec-1",
        )

        assert await TriggerEventResolver().resolve("payload", context) == payload

    @pytest.mark.asyncio
    async def test_resolve_no_trigger_event_data(self):
        """Test resolving when no trigger event data is available."""
        resolver = TriggerEventResolver()

        mock_db = MagicMock()
        context = ResolverContext(
            db=mock_db,
            trigger_event_data=None,
            flow_id="flow-1",
            execution_id="exec-1",
        )

        result = await resolver.resolve("source", context)
        assert result is None

    @pytest.mark.asyncio
    async def test_resolve_nonexistent_field(self):
        """Test resolving a field that doesn't exist."""
        resolver = TriggerEventResolver()

        mock_db = MagicMock()
        context = ResolverContext(
            db=mock_db,
            trigger_event_data={"source": "github"},
            flow_id="flow-1",
            execution_id="exec-1",
        )

        result = await resolver.resolve("nonexistent.field", context)
        assert result is None

    @pytest.mark.asyncio
    async def test_resolve_empty_trigger_event_data(self):
        """Test resolving when trigger event data is empty."""
        resolver = TriggerEventResolver()

        mock_db = MagicMock()
        context = ResolverContext(
            db=mock_db,
            trigger_event_data={},
            flow_id="flow-1",
            execution_id="exec-1",
        )

        result = await resolver.resolve("source", context)
        assert result is None

    @pytest.mark.asyncio
    async def test_resolve_entire_event(self):
        """Test resolving the entire trigger event as JSON when no path is provided.

        Note: The resolver normalizes GitHub events by adding object_attributes
        for cross-platform compatibility with GitLab.
        """

        resolver = TriggerEventResolver()

        mock_db = MagicMock()
        trigger_data = {
            "source": "github",
            "action": "opened",
            "payload": {
                "issue": {"title": "Test Issue", "number": 123},
                "repository": {"name": "test-repo"},
            },
        }
        context = ResolverContext(
            db=mock_db,
            trigger_event_data=trigger_data,
            flow_id="flow-1",
            execution_id="exec-1",
        )

        # Test with empty string path
        result = await resolver.resolve("", context)
        assert result is not None
        assert isinstance(result, dict)
        parsed = result

        # The resolver normalizes GitHub events by adding object_attributes
        assert parsed["source"] == "github"
        assert parsed["action"] == "opened"
        assert parsed["payload"]["issue"] == {"title": "Test Issue", "number": 123}
        assert parsed["payload"]["repository"] == {"name": "test-repo"}
        # Normalized object_attributes should be present for GitHub issue events
        assert "object_attributes" in parsed["payload"]
        assert parsed["payload"]["object_attributes"]["title"] == "Test Issue"
        assert parsed["payload"]["object_attributes"]["number"] == 123

        # Test with whitespace-only path
        result = await resolver.resolve("  ", context)
        assert result is not None
        assert isinstance(result, dict)
        parsed = result
        assert parsed["source"] == "github"
        assert "object_attributes" in parsed["payload"]

    @pytest.mark.asyncio
    async def test_resolve_entire_event_complex_structure(self):
        """Test resolving entire event with complex nested structure."""

        resolver = TriggerEventResolver()

        mock_db = MagicMock()
        trigger_data = {
            "tracker_type": "gitlab",
            "event_type": "merge_request",
            "timestamp": "2025-11-05T12:00:00Z",
            "payload": {
                "object_attributes": {
                    "id": 999,
                    "title": "Add new feature",
                    "state": "opened",
                    "source_branch": "feature/new",
                    "target_branch": "main",
                },
                "user": {"name": "John Doe", "email": "john@example.com"},
                "labels": [
                    {"name": "enhancement", "color": "#00FF00"},
                    {"name": "priority:high", "color": "#FF0000"},
                ],
            },
        }
        context = ResolverContext(
            db=mock_db,
            trigger_event_data=trigger_data,
            flow_id="flow-1",
            execution_id="exec-1",
        )

        result = await resolver.resolve("", context)
        assert result is not None
        assert isinstance(result, dict)
        parsed = result
        assert parsed["payload"]["object_attributes"]["title"] == "Add new feature"
        assert parsed["payload"]["object_attributes"]["labels"] == [
            "enhancement",
            "priority:high",
        ]
        assert parsed["payload"]["labels"] == trigger_data["payload"]["labels"]
        # No iid/number on this fixture, so aliasing is a no-op.
        assert "number" not in parsed["payload"]["object_attributes"]
        assert "iid" not in parsed["payload"]["object_attributes"]


class TestCrossTrackerObjectAttributes:
    """GitHub number and GitLab iid must both resolve in presets."""

    @pytest.mark.asyncio
    async def test_gitlab_issue_iid_aliases_as_number(self):
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "gitlab",
                "payload": {
                    "object_kind": "issue",
                    "object_attributes": {
                        "title": "Add login",
                        "description": "Please implement OAuth",
                        "iid": 12,
                        "url": "https://gitlab.example/group/proj/-/issues/12",
                    },
                    "repository": {"name": "proj"},
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )

        assert await resolver.resolve("payload.object_attributes.iid", context) == "12"
        assert (
            await resolver.resolve("payload.object_attributes.number", context) == "12"
        )
        assert (
            await resolver.resolve("payload.object_attributes.title", context)
            == "Add login"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("extra_payload", [{}, {"pull_request": 99}])
    async def test_github_issue_number_aliases_as_iid(
        self, extra_payload: dict[str, Any]
    ) -> None:
        """Resolve a GitHub issue even when a sibling PR key holds a scalar."""
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "github",
                "payload": {
                    **extra_payload,
                    "issue": {
                        "title": "Add login",
                        "body": "Please implement OAuth",
                        "number": 12,
                    },
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )

        assert (
            await resolver.resolve("payload.object_attributes.number", context) == "12"
        )
        assert await resolver.resolve("payload.object_attributes.iid", context) == "12"
        assert (
            await resolver.resolve("payload.subject.link_text", context) == "Closes #12"
        )

    @pytest.mark.asyncio
    async def test_gitlab_note_lifts_issue_iid(self):
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "gitlab",
                "payload": {
                    "object_kind": "note",
                    "object_attributes": {
                        "id": 9001,
                        "note": "please also add tests",
                        "noteable_type": "Issue",
                        "url": "https://gitlab.example/group/proj/-/issues/12#note_9001",
                    },
                    "issue": {
                        "iid": 12,
                        "title": "Add login",
                        "description": "Please implement OAuth",
                        "url": "https://gitlab.example/group/proj/-/issues/12",
                    },
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )

        assert (
            await resolver.resolve("payload.object_attributes.number", context) == "12"
        )
        assert await resolver.resolve("payload.object_attributes.iid", context) == "12"
        assert (
            await resolver.resolve("payload.object_attributes.title", context)
            == "Add login"
        )
        assert (
            await resolver.resolve("payload.object_attributes.url", context)
            == "https://gitlab.example/group/proj/-/issues/12#note_9001"
        )

    @pytest.mark.asyncio
    async def test_gitlab_note_lifts_merge_request_iid(self):
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "gitlab",
                "payload": {
                    "object_kind": "note",
                    "object_attributes": {
                        "id": 9002,
                        "note": "please rebase",
                        "noteable_type": "MergeRequest",
                        "url": "https://gitlab.example/group/proj/-/merge_requests/8#note_9002",
                    },
                    "merge_request": {
                        "iid": 8,
                        "title": "Implements: Add login",
                        "description": "Closes #12",
                        "url": "https://gitlab.example/group/proj/-/merge_requests/8",
                    },
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )

        assert (
            await resolver.resolve("payload.object_attributes.number", context) == "8"
        )
        assert await resolver.resolve("payload.object_attributes.iid", context) == "8"
        assert (
            await resolver.resolve("payload.object_attributes.title", context)
            == "Implements: Add login"
        )
        assert (
            await resolver.resolve("payload.object_attributes.description", context)
            == "Closes #12"
        )
        assert (
            await resolver.resolve("payload.object_attributes.url", context)
            == "https://gitlab.example/group/proj/-/merge_requests/8#note_9002"
        )


class TestIssueLabelContext:
    def test_github_issue_labels_flatten_onto_object_attributes(self):
        resolver = TriggerEventResolver()
        normalized = resolver._normalize_event_data(
            {
                "source": "github",
                "payload": {
                    "issue": {
                        "title": "Broken search",
                        "body": "Search returns 500",
                        "number": 9,
                        "updated_at": "2026-01-04T00:00:00Z",
                        "labels": [{"name": "bug"}, {"name": "search"}],
                    }
                },
            }
        )
        attrs = normalized["payload"]["object_attributes"]
        assert attrs["labels"] == ["bug", "search"]
        assert attrs["updated_at"] == "2026-01-04T00:00:00Z"
        assert attrs["title"] == "Broken search"


class TestWorkspaceFilesRedaction:
    """workspace_files blobs must never be embedded into prompts."""

    @pytest.mark.asyncio
    async def test_full_event_dump_redacts_content(self):
        """{{trigger_event}} omits inline file contents but keeps paths."""
        import base64
        import json

        resolver = TriggerEventResolver()
        content = base64.b64encode(b"fixture-bytes" * 100).decode("ascii")
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "webhook",
                "payload": {
                    "run": "smoke-1",
                    "workspace_files": [
                        {"path": "fixtures/input.json", "content_base64": content}
                    ],
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )

        result = await resolver.resolve("", context)
        assert content not in json.dumps(result)
        assert isinstance(result, dict)
        parsed = result
        entry = parsed["payload"]["workspace_files"][0]
        assert entry["path"] == "fixtures/input.json"
        assert "omitted" in entry["content_base64"]
        # The rest of the payload still resolves normally.
        assert parsed["payload"]["run"] == "smoke-1"

    @pytest.mark.asyncio
    async def test_full_event_dump_redacts_seeds_beside_payload(self):
        """Seeds declared next to payload are redacted the same way."""
        import base64
        import json

        resolver = TriggerEventResolver()
        content = base64.b64encode(b"fixture-bytes" * 100).decode("ascii")
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "webhook",
                "payload": {"run": "smoke-1"},
                "workspace_files": [
                    {"path": "fixtures/input.json", "content_base64": content}
                ],
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )

        result = await resolver.resolve("", context)
        assert content not in json.dumps(result)
        assert isinstance(result, dict)
        parsed = result
        entry = parsed["workspace_files"][0]
        assert entry["path"] == "fixtures/input.json"
        assert "omitted" in entry["content_base64"]

    @pytest.mark.asyncio
    async def test_payload_fields_still_resolve(self):
        """Deep paths next to workspace_files are unaffected."""
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "payload": {
                    "run": "smoke-1",
                    "workspace_files": [{"path": "a.txt", "content_base64": "eA=="}],
                }
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )
        assert await resolver.resolve("payload.run", context) == "smoke-1"


class TestReferencedIssues:
    """PR/MR payloads carry a parsed issue-reference hint for the reviewer."""

    @pytest.mark.asyncio
    async def test_github_pull_request(self):
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "github",
                "payload": {
                    "repository": {"full_name": "org/repo"},
                    "pull_request": {
                        "number": 45,
                        "title": "Add widget",
                        "body": "Closes #123",
                        "html_url": "https://github.com/org/repo/pull/45",
                        "head": {"ref": "123-add-widget"},
                        "base": {"ref": "main"},
                        "user": {"login": "dev"},
                    },
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )
        value = await resolver.resolve(
            "payload.object_attributes.referenced_issues", context
        )
        assert value == (
            "org/repo#123 [closes, from body] https://github.com/org/repo/issues/123"
        )

    @pytest.mark.asyncio
    async def test_gitlab_merge_request(self):
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "gitlab",
                "payload": {
                    "object_kind": "merge_request",
                    "project": {"path_with_namespace": "grp/proj"},
                    "object_attributes": {
                        "iid": 12,
                        "title": "Add widget",
                        "description": "Closes #7",
                        "url": "https://gitlab.example.com/grp/proj/-/merge_requests/12",
                        "source_branch": "feature/add-widget",
                        "target_branch": "main",
                    },
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )
        value = await resolver.resolve(
            "payload.object_attributes.referenced_issues", context
        )
        assert value.startswith("grp/proj#7 [closes, from body]")

    @pytest.mark.asyncio
    async def test_pull_request_without_a_reference_says_none_detected(self):
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "github",
                "payload": {
                    "repository": {"full_name": "org/repo"},
                    "pull_request": {
                        "number": 45,
                        "title": "Tidy the console shell",
                        "body": "Pure refactor, no issue.",
                        "html_url": "https://github.com/org/repo/pull/45",
                        "head": {"ref": "chore/console-shell"},
                        "base": {"ref": "main"},
                        "user": {"login": "dev"},
                    },
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )
        value = await resolver.resolve(
            "payload.object_attributes.referenced_issues", context
        )
        assert value == "none detected"

    @pytest.mark.asyncio
    async def test_issue_payloads_get_no_reference_field(self):
        """Only pull/merge requests need the hint; issue flows are untouched."""
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "github",
                "payload": {
                    "issue": {
                        "number": 9,
                        "title": "Broken search",
                        "body": "Relates to #8",
                        "html_url": "https://github.com/org/repo/issues/9",
                    }
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )
        value = await resolver.resolve(
            "payload.object_attributes.referenced_issues", context
        )
        assert value is None


class TestJiraIssueObjectAttributes:
    """Jira webhooks map onto the same object_attributes keys as GitLab."""

    @pytest.mark.asyncio
    async def test_string_description_and_browse_url_from_project_self(self):
        resolver = TriggerEventResolver()
        event = {
            "source": "jira",
            "type": "issue_labeled",
            "payload": {
                "webhookEvent": "jira:issue_updated",
                "issue": {
                    "key": "ALP-9",
                    "fields": {
                        "summary": "Broken search",
                        "description": "Search returns 500",
                        "project": {
                            "key": "ALP",
                            "self": "https://jira.example.com/rest/api/2/project/1",
                        },
                    },
                },
            },
        }
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data=event,
            flow_id="flow-1",
            execution_id="exec-1",
        )
        assert (
            await resolver.resolve("payload.object_attributes.description", context)
            == "Search returns 500"
        )
        assert (
            await resolver.resolve("payload.object_attributes.url", context)
            == "https://jira.example.com/browse/ALP-9"
        )
        assert (
            await resolver.resolve("payload.object_attributes.close_reference", context)
            == "ALP-9"
        )
        assert "object_attributes" not in event["payload"]

    @pytest.mark.asyncio
    async def test_unbound_jira_trigger_leaves_repository_name_unset(self):
        from unittest.mock import patch

        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "jira",
                "project_id": "project-jira",
                "payload": {
                    "issue": {"key": "ALP-9", "fields": {"summary": "Broken search"}}
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )
        with (
            patch(
                "preloop.services.repository_binding.resolve_repository_binding",
                return_value=None,
            ) as resolve_binding,
            patch("preloop.models.crud.crud_flow.get", return_value=MagicMock()),
        ):
            assert await resolver.resolve("payload.repository.name", context) is None
        resolve_binding.assert_called_once()

    @pytest.mark.asyncio
    async def test_github_issue_is_not_mapped_as_jira(self):
        resolver = TriggerEventResolver()
        context = ResolverContext(
            db=MagicMock(),
            trigger_event_data={
                "source": "github",
                "payload": {
                    "issue": {
                        "number": 12,
                        "title": "Validate title",
                        "body": "Details",
                        "html_url": "https://github.com/acme/app/issues/12",
                        "key": "ALP-9",
                    }
                },
            },
            flow_id="flow-1",
            execution_id="exec-1",
        )
        assert (
            await resolver.resolve("payload.object_attributes.number", context) == "12"
        )
        assert (
            await resolver.resolve("payload.object_attributes.close_reference", context)
            == "#12"
        )
