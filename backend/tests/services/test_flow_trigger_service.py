"""Tests for flow trigger service."""

import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from sqlalchemy.orm import Session

from preloop.services.flow_trigger_service import FlowTriggerService
from preloop.sync.event_normalizer import normalize_event_type

pytestmark = pytest.mark.asyncio


@pytest.fixture
def mock_db():
    """Create a mock database session.

    The delivery-idempotency guard queries the session directly, so the
    default answer for "has this delivery already produced an execution" has
    to be "no" instead of a truthy MagicMock. Content-key lookups add a
    second ``filter()`` for the 900s window; keep that extra chain returning
    None too, or ``first()`` is a truthy MagicMock and every content-keyed
    event looks already processed.
    """
    db = MagicMock(spec=Session)
    filtered = db.query.return_value.filter.return_value
    filtered.filter.return_value = filtered
    filtered.order_by.return_value.first.return_value = None
    return db


@pytest.fixture
def mock_session_factory():
    """Create a mock session factory."""
    factory = MagicMock()
    mock_session = MagicMock(spec=Session)
    factory.return_value = mock_session
    return factory


@pytest.fixture
def flow_trigger_service(mock_db, mock_session_factory):
    """Create FlowTriggerService instance."""
    return FlowTriggerService(mock_db, mock_session_factory)


@pytest.fixture
def sample_github_pr_event():
    """Sample GitHub PR event data."""
    return {
        "source": "github",
        "type": "pull_request.opened",
        "account_id": str(uuid.uuid4()),
        "payload": {
            "action": "opened",
            "pull_request": {
                "number": 123,
                "title": "Test PR",
            },
            "repository": {
                "full_name": "owner/repo",
            },
        },
    }


@pytest.fixture
def sample_github_issue_event():
    """Sample GitHub issue event data."""
    return {
        "source": "github",
        "type": "issues.opened",
        "account_id": str(uuid.uuid4()),
        "payload": {
            "action": "opened",
            "issue": {
                "number": 456,
                "title": "Test Issue",
            },
            "repository": {
                "full_name": "owner/repo",
            },
        },
    }


@pytest.fixture
def sample_gitlab_mr_event():
    """Sample GitLab MR event data."""
    return {
        "source": "gitlab",
        "type": "merge_request",
        "account_id": str(uuid.uuid4()),
        "payload": {
            "object_kind": "merge_request",
            "object_attributes": {
                "iid": 789,
                "title": "Test MR",
            },
            "project": {
                "path_with_namespace": "group/project",
            },
        },
    }


@pytest.fixture
def sample_flow():
    """Create a sample flow."""
    flow = MagicMock()
    flow.id = uuid.uuid4()
    flow.name = "Test Flow"
    flow.is_enabled = True
    flow.trigger_config = None
    flow.prompt_template = "Test prompt"
    flow.allowed_mcp_tools = []
    return flow


class TestExtractResourceKey:
    """Tests for _extract_resource_key method."""

    def test_github_pr_resource_key(self, flow_trigger_service, sample_github_pr_event):
        """Test extracting resource key from GitHub PR event."""
        result = flow_trigger_service._extract_resource_key(sample_github_pr_event)

        assert result == "github:owner/repo:pr:123"

    def test_github_issue_resource_key(
        self, flow_trigger_service, sample_github_issue_event
    ):
        """Test extracting resource key from GitHub issue event."""
        result = flow_trigger_service._extract_resource_key(sample_github_issue_event)

        assert result == "github:owner/repo:issue:456"

    def test_gitlab_mr_resource_key(self, flow_trigger_service, sample_gitlab_mr_event):
        """Test extracting resource key from GitLab MR event."""
        result = flow_trigger_service._extract_resource_key(sample_gitlab_mr_event)

        assert result == "gitlab:group/project:merge_request:789"

    def test_unknown_source_returns_none(self, flow_trigger_service):
        """Test that unknown source returns None."""
        event_data = {
            "source": "unknown",
            "payload": {},
        }
        result = flow_trigger_service._extract_resource_key(event_data)

        assert result is None

    def test_missing_pr_number_returns_none(self, flow_trigger_service):
        """Test that missing PR number returns None."""
        event_data = {
            "source": "github",
            "payload": {
                "pull_request": {},
                "repository": {"full_name": "owner/repo"},
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)

        assert result is None

    def test_missing_repo_returns_none(self, flow_trigger_service):
        """Test that missing repository returns None."""
        event_data = {
            "source": "github",
            "payload": {
                "pull_request": {"number": 123},
                "repository": {},
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)

        assert result is None

    def test_empty_source(self, flow_trigger_service):
        """Test handling empty source."""
        event_data = {
            "source": "",
            "payload": {},
        }
        result = flow_trigger_service._extract_resource_key(event_data)

        assert result is None


class TestMatchesTriggerConfig:
    """Tests for _matches_trigger_config method."""

    def test_gitlab_console_create_and_edit(
        self, flow_trigger_service: FlowTriggerService, sample_flow: MagicMock
    ) -> None:
        """Match flat creation and reviewed edits with preserved sibling filters."""
        matches = flow_trigger_service.matches_trigger_config
        payload = {
            "project": {"id": 456},
            "labels": ["ready"],
            "draft": False,
            "extra": {"match": True},
        }
        event = {"source": "gitlab", "payload": payload}
        sample_flow.trigger_config = {"gitlab_project_id": [123, 456]}
        assert matches(sample_flow, event)
        sample_flow.trigger_config = {
            "labels_all": ["ready"],
            "filter_conditions": {
                "draft": False,
                "extra": {"match": True},
                "gitlab_project_id": [234, 567],
            },
        }
        assert not matches(sample_flow, event)
        payload["project"] = {"id": 567}
        assert matches(sample_flow, event)
        payload["draft"] = True
        assert not matches(sample_flow, event)
        sample_flow.trigger_config = {"gitlab_project_id": 456}
        assert not matches(sample_flow, event)
        payload["project"] = {"id": 456}
        assert matches(sample_flow, event)
        sample_flow.trigger_config = None
        payload["project"] = {"id": 123}
        assert matches(sample_flow, event)

    @pytest.mark.parametrize("configured", [123, [456, 123]])
    def test_gitlab_project_id(
        self,
        flow_trigger_service: FlowTriggerService,
        sample_flow: MagicMock,
        sample_gitlab_mr_event: dict,
        configured: int | list[int],
    ) -> None:
        """Match a stable project ID alongside other filters after a rename."""
        sample_flow.trigger_config = {
            "filter_conditions": {"gitlab_project_id": configured, "draft": False}
        }
        payload = sample_gitlab_mr_event["payload"]
        payload.update(project={"id": 123, "name": "Renamed"}, draft=False)
        matches = flow_trigger_service.matches_trigger_config
        assert matches(sample_flow, sample_gitlab_mr_event)
        payload["draft"] = True
        assert not matches(sample_flow, sample_gitlab_mr_event)

    @pytest.mark.parametrize(
        ("source", "project", "configured"),
        [
            ("gitlab", {"id": 456}, 123),
            ("gitlab", {}, 123),
            ("gitlab", None, 123),
            ("gitlab", {"id": True}, 1),
            ("gitlab", {"id": 1}, [True]),
            ("gitlab", {"id": -1}, -1),
            ("gitlab", {"id": "123"}, 123),
            ("github", {"id": 123}, 123),
        ],
    )
    def test_gitlab_project_id_requires_valid_gitlab_project(
        self,
        flow_trigger_service: FlowTriggerService,
        sample_flow: MagicMock,
        source: str,
        project: dict | None,
        configured: int | list[int],
    ) -> None:
        """A flat payload key cannot override or substitute for project.id."""
        sample_flow.trigger_config = {"gitlab_project_id": configured}
        event = {
            "source": source,
            "payload": {"project": project, "gitlab_project_id": configured},
        }
        assert not flow_trigger_service.matches_trigger_config(sample_flow, event)

    def test_no_trigger_config_always_matches(self, flow_trigger_service, sample_flow):
        """Test that no trigger config always matches."""
        sample_flow.trigger_config = None
        event_data = {"payload": {"status": "opened"}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_single_value_match(self, flow_trigger_service, sample_flow):
        """Test matching a single value condition."""
        sample_flow.trigger_config = {"status": "opened"}
        event_data = {"payload": {"status": "opened"}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_single_value_mismatch(self, flow_trigger_service, sample_flow):
        """Test non-matching single value condition."""
        sample_flow.trigger_config = {"status": "closed"}
        event_data = {"payload": {"status": "opened"}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is False

    def test_list_expected_single_actual_match(self, flow_trigger_service, sample_flow):
        """Test list expected value matching single actual value."""
        sample_flow.trigger_config = {"status": ["opened", "reopened"]}
        event_data = {"payload": {"status": "opened"}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_list_expected_single_actual_no_match(
        self, flow_trigger_service, sample_flow
    ):
        """Test list expected value not matching single actual value."""
        sample_flow.trigger_config = {"status": ["opened", "reopened"]}
        event_data = {"payload": {"status": "closed"}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is False

    def test_single_expected_list_actual_match(self, flow_trigger_service, sample_flow):
        """Test single expected value matching list actual value."""
        sample_flow.trigger_config = {"labels": "bug"}
        event_data = {"payload": {"labels": ["bug", "priority"]}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_single_expected_list_actual_no_match(
        self, flow_trigger_service, sample_flow
    ):
        """Test single expected value not in list actual value."""
        sample_flow.trigger_config = {"labels": "security"}
        event_data = {"payload": {"labels": ["bug", "priority"]}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is False

    def test_list_expected_list_actual_match(self, flow_trigger_service, sample_flow):
        """Test list expected matching list actual (any match)."""
        sample_flow.trigger_config = {"labels": ["bug", "security"]}
        event_data = {"payload": {"labels": ["bug", "priority"]}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_list_expected_list_actual_no_match(
        self, flow_trigger_service, sample_flow
    ):
        """Test list expected not matching list actual."""
        sample_flow.trigger_config = {"labels": ["security", "urgent"]}
        event_data = {"payload": {"labels": ["bug", "priority"]}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is False

    def test_missing_key_in_payload(self, flow_trigger_service, sample_flow):
        """Test that missing key returns False."""
        sample_flow.trigger_config = {"branch": "main"}
        event_data = {"payload": {}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is False

    def test_multiple_conditions_all_match(self, flow_trigger_service, sample_flow):
        """Test multiple conditions all matching."""
        sample_flow.trigger_config = {"status": "opened", "branch": "main"}
        event_data = {"payload": {"status": "opened", "branch": "main"}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_multiple_conditions_one_fails(self, flow_trigger_service, sample_flow):
        """Test multiple conditions with one failing."""
        sample_flow.trigger_config = {"status": "opened", "branch": "develop"}
        event_data = {"payload": {"status": "opened", "branch": "main"}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is False

    def test_filter_conditions_nested_format(self, flow_trigger_service, sample_flow):
        """Test backward-compatible filter_conditions nested format."""
        sample_flow.trigger_config = {
            "assignee": "user1",
            "filter_conditions": {"labels": ["bug"]},
        }
        event_data = {"payload": {"assignee": "user1", "labels": ["bug", "urgent"]}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_github_issue_labels_objects_match_filter(
        self, flow_trigger_service, sample_flow
    ):
        """Raw GitHub ``issue.labels[].name`` objects satisfy labels filters."""
        from preloop.sync.webhook_payloads import GITHUB_ISSUE_OPENED

        sample_flow.trigger_config = {"filter_conditions": {"labels": ["bug"]}}
        event_data = {"payload": GITHUB_ISSUE_OPENED}

        assert (
            flow_trigger_service._matches_trigger_config(sample_flow, event_data)
            is True
        )

    def test_gitlab_issue_labels_objects_match_filter(
        self, flow_trigger_service, sample_flow
    ):
        """Raw GitLab ``labels[].title`` objects satisfy labels filters."""
        from preloop.sync.webhook_payloads import GITLAB_ISSUE_OPENED

        sample_flow.trigger_config = {"filter_conditions": {"labels": ["API"]}}
        event_data = {"payload": GITLAB_ISSUE_OPENED}

        assert (
            flow_trigger_service._matches_trigger_config(sample_flow, event_data)
            is True
        )

    def test_enriched_filter_fields_labels_still_match(
        self, flow_trigger_service, sample_flow
    ):
        """Webhook path merges extract_filter_fields strings into the payload."""
        from preloop.sync.event_normalizer import extract_filter_fields
        from preloop.sync.webhook_payloads import GITHUB_ISSUE_OPENED

        sample_flow.trigger_config = {"filter_conditions": {"labels": ["bug"]}}
        event_data = {
            "payload": {
                **GITHUB_ISSUE_OPENED,
                **extract_filter_fields("github", "issues", GITHUB_ISSUE_OPENED),
            }
        }

        assert (
            flow_trigger_service._matches_trigger_config(sample_flow, event_data)
            is True
        )


class TestHasRunningExecution:
    """Tests for _has_running_execution method."""

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_no_running_executions(self, mock_crud, flow_trigger_service):
        """Test when no running executions exist."""
        mock_crud.get_running_by_flow.return_value = []

        result = flow_trigger_service._has_running_execution(
            flow_id=uuid.uuid4(),
            resource_key="github:owner/repo:pr:123",
            account_id=str(uuid.uuid4()),
        )

        assert result is False

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_running_execution_same_resource(self, mock_crud, flow_trigger_service):
        """Test when running execution exists for same resource."""
        mock_execution = MagicMock()
        mock_execution.id = uuid.uuid4()
        mock_execution.status = "RUNNING"
        mock_execution.trigger_event_details = {
            "source": "github",
            "payload": {
                "pull_request": {"number": 123},
                "repository": {"full_name": "owner/repo"},
            },
        }
        mock_crud.get_running_by_flow.return_value = [mock_execution]

        result = flow_trigger_service._has_running_execution(
            flow_id=uuid.uuid4(),
            resource_key="github:owner/repo:pr:123",
            account_id=str(uuid.uuid4()),
        )

        assert result is True

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_running_execution_different_resource(
        self, mock_crud, flow_trigger_service
    ):
        """Test when running execution exists for different resource."""
        mock_execution = MagicMock()
        mock_execution.id = uuid.uuid4()
        mock_execution.status = "RUNNING"
        mock_execution.trigger_event_details = {
            "source": "github",
            "payload": {
                "pull_request": {"number": 456},
                "repository": {"full_name": "owner/repo"},
            },
        }
        mock_crud.get_running_by_flow.return_value = [mock_execution]

        result = flow_trigger_service._has_running_execution(
            flow_id=uuid.uuid4(),
            resource_key="github:owner/repo:pr:123",
            account_id=str(uuid.uuid4()),
        )

        assert result is False

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_handles_none_trigger_details(self, mock_crud, flow_trigger_service):
        """Test handling execution with None trigger details."""
        mock_execution = MagicMock()
        mock_execution.trigger_event_details = None
        mock_crud.get_running_by_flow.return_value = [mock_execution]

        result = flow_trigger_service._has_running_execution(
            flow_id=uuid.uuid4(),
            resource_key="github:owner/repo:pr:123",
            account_id=str(uuid.uuid4()),
        )

        assert result is False


class TestProcessEvent:
    """Tests for process_event method."""

    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_missing_source(
        self, mock_crud, mock_nats, flow_trigger_service
    ):
        """Test handling event with missing source."""
        event_data = {"type": "test", "account_id": "123"}

        await flow_trigger_service.process_event(event_data)

        # Should return early without querying flows
        mock_crud.get_by_trigger.assert_not_called()

    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_missing_type(
        self, mock_crud, mock_nats, flow_trigger_service
    ):
        """Test handling event with missing type."""
        event_data = {"source": "github", "account_id": "123"}

        await flow_trigger_service.process_event(event_data)

        mock_crud.get_by_trigger.assert_not_called()

    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_no_matching_flows(
        self, mock_crud, mock_nats, flow_trigger_service
    ):
        """Test handling event with no matching flows."""
        mock_crud.get_by_trigger.return_value = []

        event_data = {
            "source": "github",
            "type": "push",
            "account_id": str(uuid.uuid4()),
        }

        await flow_trigger_service.process_event(event_data)

        mock_crud.get_by_trigger.assert_called_once()

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_triggers_enabled_flow(
        self, mock_crud, mock_nats, mock_create_task, flow_trigger_service, sample_flow
    ):
        """Test that enabled flows are triggered."""
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]

        event_data = {
            "source": "github",
            "type": "push",
            "account_id": str(uuid.uuid4()),
            "payload": {},
        }

        await flow_trigger_service.process_event(event_data)

        mock_create_task.assert_called_once()

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_skips_disabled_flow(
        self, mock_crud, mock_nats, mock_create_task, flow_trigger_service, sample_flow
    ):
        """Test that disabled flows are skipped."""
        sample_flow.is_enabled = False
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]

        event_data = {
            "source": "github",
            "type": "push",
            "account_id": str(uuid.uuid4()),
            "payload": {},
        }

        await flow_trigger_service.process_event(event_data)

        mock_create_task.assert_not_called()

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_skips_non_matching_trigger_config(
        self, mock_crud, mock_nats, mock_create_task, flow_trigger_service, sample_flow
    ):
        """Test that flows with non-matching trigger_config are skipped."""
        sample_flow.trigger_config = {"branch": "develop"}
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]

        event_data = {
            "source": "github",
            "type": "push",
            "account_id": str(uuid.uuid4()),
            "payload": {"branch": "main"},
        }

        await flow_trigger_service.process_event(event_data)

        mock_create_task.assert_not_called()

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    @patch.object(FlowTriggerService, "_find_running_execution_for_commit")
    async def test_process_event_skips_duplicate_execution(
        self,
        mock_has_commit,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
        sample_github_pr_event,
        sample_flow,
    ):
        """Test that duplicate executions are skipped when same repo+commit."""
        mock_has_commit.return_value = MagicMock()  # an existing execution
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]
        existing = mock_has_commit.return_value
        existing.id = uuid.uuid4()
        existing.status = "RUNNING"

        # Add a commit SHA so the dedup path is triggered
        sample_github_pr_event["payload"]["pull_request"]["head"] = {
            "sha": "abc123def456"
        }

        with patch("preloop.models.crud.crud_event.log_event") as record:
            await flow_trigger_service.process_event(sample_github_pr_event)

        mock_create_task.assert_not_called()
        data = record.call_args.kwargs["event_data"]
        assert data["reason"] == "execution_already_exists_for_commit"
        assert data["commit_sha"] == "abc123def456"
        assert data["flow_id"] == str(sample_flow.id)
        assert data["existing_execution_id"] == str(existing.id)
        assert (
            data["existing_execution_url"] == f"/console/flows/executions/{existing.id}"
        )

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    @patch("preloop.services.flow_pr_binding.bind_resume_or_skip")
    async def test_comment_on_opened_pr_resumes(
        self,
        mock_bind,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
        sample_flow,
    ):
        sample_flow.trigger_event_types = ["issue_labeled", "comment_created"]
        mock_bind.return_value = {
            "execution_id": str(uuid.uuid4()),
            "pr_url": "https://github.com/preloop/preloop/pull/353",
            "source_branch": "feat/x",
        }
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]
        event = {
            "source": "github",
            "type": "comment_created",
            "account_id": str(uuid.uuid4()),
            "payload": {
                "issue": {
                    "pull_request": {
                        "html_url": "https://github.com/preloop/preloop/pull/353"
                    }
                }
            },
        }

        source = MagicMock(
            flow_id=sample_flow.id,
            trigger_event_details={
                "_model_routing": {
                    "schema_version": 1,
                    "agent_type": "codex",
                    "ai_model_id": str(uuid.uuid4()),
                },
            },
        )
        with (
            patch(
                "preloop.services.model_routing.crud_flow_execution.get",
                return_value=source,
            ),
            patch("preloop.services.model_routing.load_usable_model"),
        ):
            await flow_trigger_service.process_event(event)

        mock_bind.assert_called_once()
        mock_create_task.assert_called_once()

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_unmatched_pr_comment_does_not_start_run(
        self,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
        sample_flow,
    ):
        sample_flow.trigger_event_types = ["issue_labeled", "comment_created"]
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]
        event = {
            "source": "github",
            "type": "comment_created",
            "account_id": str(uuid.uuid4()),
            "payload": {
                "issue": {
                    "number": 1,
                    "html_url": "https://github.com/preloop/preloop/issues/1",
                }
            },
        }

        await flow_trigger_service.process_event(event)

        mock_create_task.assert_not_called()

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    @patch("preloop.services.flow_trigger_service.bind_ci_failure_resume_or_skip")
    @patch.object(FlowTriggerService, "_find_running_execution_for_commit")
    async def test_failed_check_run_on_bound_pr_resumes(
        self,
        mock_running,
        mock_bind,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
        sample_flow,
    ):
        sample_flow.trigger_event_types = ["issue_labeled", "check_run"]
        mock_running.return_value = None
        mock_bind.return_value = {
            "execution_id": str(uuid.uuid4()),
            "pr_url": "https://github.com/preloop/preloop/pull/353",
            "source_branch": "feat/x",
        }
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]
        event = {
            "source": "github",
            "type": "check_run",
            "account_id": str(uuid.uuid4()),
            "payload": {
                "action": "completed",
                "check_run": {
                    "name": "backend-tests",
                    "status": "completed",
                    "conclusion": "failure",
                    "head_sha": "abc123def456",
                    "html_url": "https://github.com/preloop/preloop/runs/9",
                    "check_suite": {"head_branch": "feat/x"},
                },
            },
        }

        source = MagicMock(
            flow_id=sample_flow.id,
            trigger_event_details={
                "_model_routing": {
                    "schema_version": 1,
                    "agent_type": "codex",
                    "ai_model_id": str(uuid.uuid4()),
                },
            },
        )
        with (
            patch(
                "preloop.services.model_routing.crud_flow_execution.get",
                return_value=source,
            ),
            patch("preloop.services.model_routing.load_usable_model"),
        ):
            await flow_trigger_service.process_event(event)

        mock_bind.assert_called_once()
        mock_create_task.assert_called_once()

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    @patch.object(FlowTriggerService, "_find_running_execution_for_commit")
    async def test_failed_pipeline_on_issue_flow_starts_a_normal_run(
        self,
        mock_running,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
        sample_flow,
    ):
        sample_flow.trigger_event_types = ["issue_labeled", "pipeline"]
        mock_running.return_value = None
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]
        event = {
            "source": "gitlab",
            "type": "pipeline",
            "account_id": str(uuid.uuid4()),
            "payload": {
                "object_kind": "pipeline",
                "project": {"web_url": "https://gitlab.com/acme/backend"},
                "object_attributes": {
                    "id": 4242,
                    "status": "failed",
                    "ref": "preloop/issue-42",
                    "sha": "abc123def456",
                },
            },
        }

        await flow_trigger_service.process_event(event)

        mock_create_task.assert_called_once()


class TestProcessEventReleaseDedupe:
    """process_event must coalesce duplicate release events (issue #241).

    Release events reach process_event via /private/webhooks -> NATS with no
    commit SHA, so only the fallback resource-key dedup can catch retries.
    """

    @staticmethod
    def _release_event(tag: str) -> dict:
        return {
            "source": "github",
            "type": "release",
            "account_id": str(uuid.uuid4()),
            "payload": {
                "action": "published",
                "release": {"tag_name": tag},
                "repository": {"full_name": "owner/repo"},
            },
        }

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    @patch.object(FlowTriggerService, "_find_running_execution_for_resource_key")
    async def test_duplicate_release_event_is_skipped(
        self,
        mock_find_resource,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
        sample_flow,
    ):
        """A running execution for the same release tag must not retrigger."""
        mock_find_resource.return_value = MagicMock()  # existing execution
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]

        await flow_trigger_service.process_event(self._release_event("v1.2.3"))

        mock_create_task.assert_not_called()
        assert mock_find_resource.call_count == 1
        assert mock_find_resource.call_args[0][1] == "github:owner/repo:release:v1.2.3"

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    @patch.object(FlowTriggerService, "_find_running_execution_for_resource_key")
    async def test_different_release_tag_still_triggers(
        self,
        mock_find_resource,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
        sample_flow,
    ):
        """A new release tag must trigger a fresh execution."""
        mock_find_resource.return_value = None
        mock_nats.return_value = AsyncMock()
        mock_crud.get_by_trigger.return_value = [sample_flow]

        await flow_trigger_service.process_event(self._release_event("v2.0.0"))

        mock_create_task.assert_called_once()
        assert mock_find_resource.call_args[0][1] == "github:owner/repo:release:v2.0.0"


class TestTriggerFlow:
    """Tests for trigger_flow method."""

    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_trigger_flow_not_found(
        self, mock_crud_flow, mock_crud_exec, mock_nats, flow_trigger_service
    ):
        """Test triggering a flow that doesn't exist."""
        mock_crud_flow.get.return_value = None

        with pytest.raises(ValueError, match="not found"):
            await flow_trigger_service.trigger_flow(uuid.uuid4())

    @patch("preloop.models.db.session.get_db_session")
    @patch("preloop.services.flow_trigger_service.FlowExecutionOrchestrator")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_trigger_flow_creates_execution(
        self,
        mock_crud_flow,
        mock_crud_exec,
        mock_nats,
        mock_orchestrator_class,
        mock_get_db,
        flow_trigger_service,
        sample_flow,
    ):
        """Test that trigger_flow creates an execution record."""
        mock_crud_flow.get.return_value = sample_flow
        mock_nats.return_value = AsyncMock()

        # Mock execution creation
        mock_execution = MagicMock()
        mock_execution.id = uuid.uuid4()
        mock_execution.status = "PENDING"
        mock_crud_exec.create.return_value = mock_execution
        mock_crud_exec.get.return_value = mock_execution

        # Mock db session generator
        mock_session = MagicMock()
        mock_get_db.return_value = iter([mock_session])

        result = await flow_trigger_service.trigger_flow(sample_flow.id, test_mode=True)

        assert "id" in result
        assert result["status"] == "PENDING"
        mock_crud_exec.create.assert_called_once()

    @patch("preloop.models.db.session.get_db_session")
    @patch("preloop.services.flow_trigger_service.FlowExecutionOrchestrator")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_trigger_flow_includes_test_mode_in_details(
        self,
        mock_crud_flow,
        mock_crud_exec,
        mock_nats,
        mock_orchestrator_class,
        mock_get_db,
        flow_trigger_service,
        sample_flow,
    ):
        """Test that trigger_flow includes test_mode in trigger details."""
        mock_crud_flow.get.return_value = sample_flow
        mock_nats.return_value = AsyncMock()

        mock_execution = MagicMock()
        mock_execution.id = uuid.uuid4()
        mock_execution.status = "PENDING"
        mock_crud_exec.create.return_value = mock_execution
        mock_crud_exec.get.return_value = mock_execution

        mock_session = MagicMock()
        mock_get_db.return_value = iter([mock_session])

        await flow_trigger_service.trigger_flow(sample_flow.id, test_mode=True)

        # Check that the execution was created with test_mode in details
        create_call = mock_crud_exec.create.call_args
        execution_data = create_call[1]["obj_in"]
        assert execution_data.trigger_event_details["test_mode"] is True

    @patch("preloop.models.db.session.get_db_session")
    @patch("preloop.services.flow_trigger_service.FlowExecutionOrchestrator")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    @pytest.mark.parametrize("feedback_enabled", [False, True])
    async def test_trigger_flow_merges_custom_event_data(
        self,
        mock_crud_flow,
        mock_crud_exec,
        mock_nats,
        mock_orchestrator_class,
        mock_get_db,
        flow_trigger_service,
        sample_flow,
        feedback_enabled,
    ):
        """Test triggering a flow with custom event data merges correctly."""
        mock_crud_flow.get.return_value = sample_flow
        mock_nats.return_value = AsyncMock()

        mock_execution = MagicMock()
        mock_execution.id = uuid.uuid4()
        mock_execution.status = "PENDING"
        mock_crud_exec.create.return_value = mock_execution
        mock_crud_exec.get.return_value = mock_execution

        mock_session = MagicMock()
        mock_get_db.return_value = iter([mock_session])

        sample_flow.agent_config = {"feedback": {"enabled": feedback_enabled}}
        planted = str(uuid.uuid4())
        custom_event = {
            "source": "manual",
            "payload": {"test": True},
            "_session_thread_id": planted,
            "_thread_id": planted,
        }
        await flow_trigger_service.trigger_flow(
            sample_flow.id,
            test_mode=True,
            trigger_event_data=custom_event,
        )

        # Verify execution was created with merged trigger details
        create_call = mock_crud_exec.create.call_args
        execution_data = create_call[1]["obj_in"]
        assert execution_data.trigger_event_details["test_mode"] is True
        assert execution_data.trigger_event_details["source"] == "manual"
        assert "_thread_id" not in execution_data.trigger_event_details
        marker = execution_data.trigger_event_details.get("_session_thread_id")
        assert bool(marker) is feedback_enabled
        assert marker != planted


class TestCreateOrchestratorSession:
    """Tests for _create_orchestrator_session method."""

    def test_creates_new_session(self, flow_trigger_service, mock_session_factory):
        """Test that a new session is created."""
        result = flow_trigger_service._create_orchestrator_session()

        mock_session_factory.assert_called_once()
        assert result == mock_session_factory.return_value


class TestExtractResourceKeyEdgeCases:
    """Additional edge case tests for _extract_resource_key method."""

    def test_gitlab_issue_resource_key(self, flow_trigger_service):
        """Test extracting resource key from GitLab issue event."""
        event_data = {
            "source": "gitlab",
            "payload": {
                "object_kind": "issue",
                "object_attributes": {
                    "iid": 42,
                },
                "project": {
                    "path_with_namespace": "company/project",
                },
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)
        assert result == "gitlab:company/project:issue:42"

    def test_gitlab_missing_iid_returns_none(self, flow_trigger_service):
        """Test that missing GitLab iid returns None."""
        event_data = {
            "source": "gitlab",
            "payload": {
                "object_kind": "merge_request",
                "object_attributes": {},
                "project": {
                    "path_with_namespace": "group/project",
                },
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)
        assert result is None

    def test_gitlab_missing_project_path_returns_none(self, flow_trigger_service):
        """Test that missing project path returns None."""
        event_data = {
            "source": "gitlab",
            "payload": {
                "object_kind": "merge_request",
                "object_attributes": {"iid": 123},
                "project": {},
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)
        assert result is None

    def test_gitlab_missing_project_returns_none(self, flow_trigger_service):
        """Test that missing project object returns None."""
        event_data = {
            "source": "gitlab",
            "payload": {
                "object_kind": "merge_request",
                "object_attributes": {"iid": 123},
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)
        assert result is None

    def test_github_empty_full_name_returns_none(self, flow_trigger_service):
        """Test that empty full_name returns None."""
        event_data = {
            "source": "github",
            "payload": {
                "pull_request": {"number": 123},
                "repository": {"full_name": ""},
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)
        assert result is None

    def test_github_pr_zero_number(self, flow_trigger_service):
        """Test that PR number 0 is treated as falsy and returns None."""
        event_data = {
            "source": "github",
            "payload": {
                "pull_request": {"number": 0},
                "repository": {"full_name": "owner/repo"},
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)
        # Number 0 is falsy in Python, should return None
        assert result is None

    def test_case_insensitive_source(self, flow_trigger_service):
        """Test that source comparison is case-insensitive."""
        event_data = {
            "source": "GITHUB",
            "payload": {
                "pull_request": {"number": 123},
                "repository": {"full_name": "owner/repo"},
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)
        assert result == "github:owner/repo:pr:123"

    def test_github_prefers_pr_over_issue(self, flow_trigger_service):
        """Test that PR is preferred over issue when both present."""
        event_data = {
            "source": "github",
            "payload": {
                "pull_request": {"number": 100},
                "issue": {"number": 200},
                "repository": {"full_name": "owner/repo"},
            },
        }
        result = flow_trigger_service._extract_resource_key(event_data)
        assert result == "github:owner/repo:pr:100"


class TestMatchesTriggerConfigEdgeCases:
    """Additional edge case tests for _matches_trigger_config method."""

    def test_empty_trigger_config_matches(self, flow_trigger_service, sample_flow):
        """Test that empty trigger config matches."""
        sample_flow.trigger_config = {}
        event_data = {"payload": {"status": "opened"}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_actual_value_is_empty_string(self, flow_trigger_service, sample_flow):
        """Test matching when actual value is empty string."""
        sample_flow.trigger_config = {"branch": ""}
        event_data = {"payload": {"branch": ""}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_actual_value_is_zero(self, flow_trigger_service, sample_flow):
        """Test matching when actual value is zero (falsy but not None)."""
        sample_flow.trigger_config = {"priority": 0}
        event_data = {"payload": {"priority": 0}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_actual_value_is_false(self, flow_trigger_service, sample_flow):
        """Test matching when actual value is False (falsy but not None)."""
        sample_flow.trigger_config = {"draft": False}
        event_data = {"payload": {"draft": False}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_expected_empty_list_with_empty_actual_list(
        self, flow_trigger_service, sample_flow
    ):
        """Test empty list expected matching empty list actual."""
        sample_flow.trigger_config = {"labels": []}
        event_data = {"payload": {"labels": []}}

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        # Empty list matches - no items required
        assert result is False  # Empty expected list means nothing can match

    def test_nested_filter_conditions_multiple_keys(
        self, flow_trigger_service, sample_flow
    ):
        """Test nested filter_conditions with multiple keys."""
        sample_flow.trigger_config = {
            "assignee": "user1",
            "filter_conditions": {
                "labels": ["bug"],
                "milestone": "v1.0",
            },
        }
        event_data = {
            "payload": {
                "assignee": "user1",
                "labels": ["bug", "critical"],
                "milestone": "v1.0",
            }
        }

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is True

    def test_nested_filter_conditions_partial_match_fails(
        self, flow_trigger_service, sample_flow
    ):
        """Test that partial match in nested filter_conditions fails."""
        sample_flow.trigger_config = {
            "assignee": "user1",
            "filter_conditions": {
                "labels": ["bug"],
                "milestone": "v2.0",
            },
        }
        event_data = {
            "payload": {
                "assignee": "user1",
                "labels": ["bug"],
                "milestone": "v1.0",  # Wrong milestone
            }
        }

        result = flow_trigger_service._matches_trigger_config(sample_flow, event_data)

        assert result is False


class TestHasRunningExecutionEdgeCases:
    """Additional edge case tests for _has_running_execution method."""

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_handles_empty_trigger_details_dict(self, mock_crud, flow_trigger_service):
        """Test handling execution with empty trigger details dict."""
        mock_execution = MagicMock()
        mock_execution.trigger_event_details = {}
        mock_crud.get_running_by_flow.return_value = [mock_execution]

        result = flow_trigger_service._has_running_execution(
            flow_id=uuid.uuid4(),
            resource_key="github:owner/repo:pr:123",
            account_id=str(uuid.uuid4()),
        )

        assert result is False

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_handles_missing_payload_in_trigger_details(
        self, mock_crud, flow_trigger_service
    ):
        """Test handling execution with missing payload in trigger details."""
        mock_execution = MagicMock()
        mock_execution.trigger_event_details = {"source": "github"}
        mock_crud.get_running_by_flow.return_value = [mock_execution]

        result = flow_trigger_service._has_running_execution(
            flow_id=uuid.uuid4(),
            resource_key="github:owner/repo:pr:123",
            account_id=str(uuid.uuid4()),
        )

        assert result is False

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_account_id_as_uuid_object(self, mock_crud, flow_trigger_service):
        """Test that account_id can be passed as UUID object."""
        mock_crud.get_running_by_flow.return_value = []
        account_uuid = uuid.uuid4()

        result = flow_trigger_service._has_running_execution(
            flow_id=uuid.uuid4(),
            resource_key="github:owner/repo:pr:123",
            account_id=account_uuid,  # Pass as UUID, not string
        )

        assert result is False
        # Verify the UUID was passed correctly
        call_args = mock_crud.get_running_by_flow.call_args
        assert call_args.kwargs["account_id"] == account_uuid

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_multiple_running_executions_only_one_matches(
        self, mock_crud, flow_trigger_service
    ):
        """Test with multiple running executions where only one matches."""
        # Execution 1 - different resource
        mock_execution1 = MagicMock()
        mock_execution1.id = uuid.uuid4()
        mock_execution1.status = "RUNNING"
        mock_execution1.trigger_event_details = {
            "source": "github",
            "payload": {
                "pull_request": {"number": 456},
                "repository": {"full_name": "owner/repo"},
            },
        }

        # Execution 2 - matching resource
        mock_execution2 = MagicMock()
        mock_execution2.id = uuid.uuid4()
        mock_execution2.status = "RUNNING"
        mock_execution2.trigger_event_details = {
            "source": "github",
            "payload": {
                "pull_request": {"number": 123},
                "repository": {"full_name": "owner/repo"},
            },
        }

        mock_crud.get_running_by_flow.return_value = [mock_execution1, mock_execution2]

        result = flow_trigger_service._has_running_execution(
            flow_id=uuid.uuid4(),
            resource_key="github:owner/repo:pr:123",
            account_id=str(uuid.uuid4()),
        )

        assert result is True


class TestProcessEventEdgeCases:
    """Additional edge case tests for process_event method."""

    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_handles_exception_in_flow_query(
        self, mock_crud, mock_nats, flow_trigger_service
    ):
        """Test that exceptions in flow query are handled."""
        mock_crud.get_by_trigger.side_effect = Exception("Database error")

        event_data = {
            "source": "github",
            "type": "push",
            "account_id": str(uuid.uuid4()),
            "payload": {},
        }

        # Should not raise
        await flow_trigger_service.process_event(event_data)

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_triggers_multiple_matching_flows(
        self,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
    ):
        """Test that multiple matching flows are all triggered."""
        mock_nats.return_value = AsyncMock()

        # Create two matching flows
        flow1 = MagicMock()
        flow1.id = uuid.uuid4()
        flow1.name = "Flow 1"
        flow1.is_enabled = True
        flow1.trigger_config = None

        flow2 = MagicMock()
        flow2.id = uuid.uuid4()
        flow2.name = "Flow 2"
        flow2.is_enabled = True
        flow2.trigger_config = None

        mock_crud.get_by_trigger.return_value = [flow1, flow2]

        event_data = {
            "source": "github",
            "type": "push",
            "account_id": str(uuid.uuid4()),
            "payload": {},
        }

        await flow_trigger_service.process_event(event_data)

        # Both flows should be triggered
        assert mock_create_task.call_count == 2

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_process_event_continues_after_single_flow_error(
        self,
        mock_crud,
        mock_nats,
        mock_create_task,
        flow_trigger_service,
    ):
        """Test that processing continues even if one flow raises an error."""
        mock_nats.return_value = AsyncMock()

        # Create two flows - first will error, second should still trigger
        flow1 = MagicMock()
        flow1.id = uuid.uuid4()
        flow1.name = "Flow 1"
        flow1.is_enabled = True
        flow1.trigger_config = None

        flow2 = MagicMock()
        flow2.id = uuid.uuid4()
        flow2.name = "Flow 2"
        flow2.is_enabled = True
        flow2.trigger_config = None

        mock_crud.get_by_trigger.return_value = [flow1, flow2]

        # First call raises exception, second succeeds
        mock_create_task.side_effect = [Exception("Error"), None]

        event_data = {
            "source": "github",
            "type": "push",
            "account_id": str(uuid.uuid4()),
            "payload": {},
        }

        # Should not raise - should handle error and continue
        await flow_trigger_service.process_event(event_data)

        # Both flows should have been attempted
        assert mock_create_task.call_count == 2


class TestIsPreloopTriggeredEvent:
    """Bot-loop guard: reaction events from Preloop bots are dropped,
    but intentional PR/MR opens, label hops, and human events pass."""

    # -- Bot reaction events: MUST be blocked --

    def test_github_bot_comment_is_ignored(self, flow_trigger_service):
        """Bot-posted comments are side-effects and must be dropped."""
        event = {
            "source": "github",
            "type": "comment_created",
            "payload": {"sender": {"login": "preloop[bot]"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is True

    def test_gitlab_bot_issue_updated_is_ignored(self, flow_trigger_service):
        """Bot-edited issue bodies are side-effects and must be dropped."""
        event = {
            "source": "gitlab",
            "type": "issue_updated",
            "payload": {"user": {"username": "preloop"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is True

    def test_github_bot_issue_updated_is_ignored(self, flow_trigger_service):
        """Bot-edited GitHub issues are side-effects and must be dropped."""
        event = {
            "source": "github",
            "type": "issue_updated",
            "payload": {"sender": {"login": "preloop[bot]"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is True

    def test_github_bot_pr_updated_is_ignored(self, flow_trigger_service):
        """Bot pushing status/body edits on an existing PR: drop."""
        event = {
            "source": "github",
            "type": "pull_request_updated",
            "payload": {"sender": {"login": "preloop[bot]"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is True

    # -- Bot-opened PR events: MUST pass (the fix for #306/#307) --

    @pytest.mark.parametrize(
        "action", ["labeled", "unlabeled", "assigned", "converted_to_draft", "unknown"]
    )
    def test_github_bot_pr_metadata_is_guarded(
        self, flow_trigger_service: FlowTriggerService, action: str
    ) -> None:
        """PR metadata changes by the bot must pass through the loop guard."""
        payload = {
            "action": action,
            "sender": {"login": "preloop[bot]"},
            "label": {"name": "preloop-review"},
        }
        event = {
            "source": "github",
            "type": normalize_event_type("github", "pull_request", payload),
            "payload": payload,
        }
        assert flow_trigger_service._is_preloop_triggered_event(event)

    def test_github_bot_pr_opened_passes(self, flow_trigger_service):
        """PR opened by the Preloop App is an intentional action, not a
        loop vector.  This is the core fix for PRs #306 and #307."""
        event = {
            "source": "github",
            "type": "pull_request_opened",
            "payload": {"sender": {"login": "preloop[bot]"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_github_bot_pr_reopened_passes(self, flow_trigger_service):
        event = {
            "source": "github",
            "type": "pull_request_reopened",
            "payload": {"sender": {"login": "preloop[bot]"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_gitlab_bot_mr_opened_passes(self, flow_trigger_service):
        event = {
            "source": "gitlab",
            "type": "merge_request_opened",
            "payload": {"user": {"username": "preloop"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_loop_guard_exempt_types_are_underscore_forms(self, flow_trigger_service):
        """Dotted GitHub-style names never match; keep only normalized forms."""
        exempt = flow_trigger_service._LOOP_GUARD_EXEMPT_EVENT_TYPES
        assert "pull_request.opened" not in exempt
        assert "pull_request.reopened" not in exempt
        assert "merge_request.opened" not in exempt
        assert "merge_request.reopened" not in exempt
        assert exempt == frozenset(
            {
                "pull_request_opened",
                "pull_request_reopened",
                "merge_request_opened",
                "merge_request_reopened",
            }
        )

    # -- Label hop events: MUST pass --

    def test_github_bot_issue_labeled_is_not_ignored(self, flow_trigger_service):
        event = {
            "source": "github",
            "type": "issue_labeled",
            "payload": {
                "sender": {"login": "preloop[bot]"},
                "label": {"name": "agent-ready"},
            },
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_gitlab_bot_issue_labeled_is_not_ignored(self, flow_trigger_service):
        event = {
            "source": "gitlab",
            "type": "issue_labeled",
            "payload": {"user": {"username": "preloop"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    # -- Human events: MUST always pass --

    def test_human_issue_labeled_is_not_ignored(self, flow_trigger_service):
        event = {
            "source": "github",
            "type": "issue_labeled",
            "payload": {"sender": {"login": "dimitris"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_human_github_issue_updated_passes(self, flow_trigger_service):
        event = {
            "source": "github",
            "type": "issue_updated",
            "payload": {"sender": {"login": "janedoe"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_human_comment_passes(self, flow_trigger_service):
        """Human comments must never be blocked."""
        event = {
            "source": "github",
            "type": "comment_created",
            "payload": {"sender": {"login": "dimitris"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_human_pr_opened_passes(self, flow_trigger_service):
        event = {
            "source": "github",
            "type": "pull_request.opened",
            "payload": {"sender": {"login": "dimitris"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    # -- Lookalike usernames: MUST pass (no prefix matching) --

    def test_lookalike_username_preloop_fan_passes(self, flow_trigger_service):
        """A human named 'preloop-fan' must not be caught by the guard.
        The old startswith('preloop') check would incorrectly drop this."""
        event = {
            "source": "github",
            "type": "comment_created",
            "payload": {"sender": {"login": "preloop-fan"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_lookalike_username_prelooper_passes(self, flow_trigger_service):
        """Username 'prelooper' must not be caught."""
        event = {
            "source": "github",
            "type": "pull_request_updated",
            "payload": {"sender": {"login": "prelooper"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False

    def test_lookalike_gitlab_username_passes(self, flow_trigger_service):
        """GitLab user 'preloop-contributor' must not be caught."""
        event = {
            "source": "gitlab",
            "type": "issue_updated",
            "payload": {"user": {"username": "preloop-contributor"}},
        }
        assert flow_trigger_service._is_preloop_triggered_event(event) is False


class TestExtractResourceKeyRelease:
    """Release events must produce a resource key (issue #241)."""

    def test_github_release_resource_key(self, flow_trigger_service):
        event = {
            "source": "github",
            "type": "release",
            "payload": {
                "action": "published",
                "release": {"tag_name": "v1.2.3"},
                "repository": {"full_name": "owner/repo"},
            },
        }
        result = flow_trigger_service._extract_resource_key(event)
        assert result == "github:owner/repo:release:v1.2.3"

    def test_github_release_missing_tag_returns_none(self, flow_trigger_service):
        event = {
            "source": "github",
            "payload": {
                "release": {},
                "repository": {"full_name": "owner/repo"},
            },
        }
        assert flow_trigger_service._extract_resource_key(event) is None

    def test_gitlab_release_resource_key(self, flow_trigger_service):
        """Real GitLab Release Hook shape: tag is a top-level field."""
        event = {
            "source": "gitlab",
            "object_kind": "release",
            "payload": {
                "object_kind": "release",
                "tag": "v2.0.0",
                "commit": {"id": "abcdef1234567890"},
                "project": {"path_with_namespace": "group/project"},
            },
        }
        result = flow_trigger_service._extract_resource_key(event)
        assert result == "gitlab:group/project:release:v2.0.0"

    def test_gitlab_release_missing_project_path_returns_none(
        self, flow_trigger_service
    ):
        event = {
            "source": "gitlab",
            "payload": {
                "object_kind": "release",
                "tag": "v2.0.0",
            },
        }
        assert flow_trigger_service._extract_resource_key(event) is None


class TestResolveJsonPath:
    """Tests for the dotted-path resolver used by webhook dedupe."""

    def test_simple_dict_path(self, flow_trigger_service):
        assert flow_trigger_service._resolve_json_path({"a": {"b": 1}}, "a.b") == 1

    def test_numeric_index_into_list(self, flow_trigger_service):
        payload = {"attachments": [{"title_link": "https://example.com/x"}]}
        assert (
            flow_trigger_service._resolve_json_path(payload, "attachments.0.title_link")
            == "https://example.com/x"
        )

    def test_missing_key_returns_none(self, flow_trigger_service):
        assert flow_trigger_service._resolve_json_path({"a": {}}, "a.b") is None

    def test_out_of_range_index_returns_none(self, flow_trigger_service):
        assert flow_trigger_service._resolve_json_path([], "0.x") is None

    def test_non_numeric_index_into_list_returns_none(self, flow_trigger_service):
        assert flow_trigger_service._resolve_json_path({"a": [1]}, "a.b") is None

    def test_scalar_traversal_returns_none(self, flow_trigger_service):
        assert flow_trigger_service._resolve_json_path({"a": "str"}, "a.b") is None


class TestExtractWebhookResourceKey:
    """Webhook dedupe key extraction (issue #241)."""

    def _flow(self, webhook_config=None):
        flow = MagicMock()
        flow.webhook_config = webhook_config or {}
        return flow

    def test_default_glitchtip_title_link(self, flow_trigger_service):
        flow = self._flow()
        payload = {
            "text": "alert",
            "attachments": [{"title_link": "https://glitchtip/issues/42"}],
        }
        result = flow_trigger_service._extract_webhook_resource_key(flow, payload)
        assert result == "webhook:attachments.0.title_link=https://glitchtip/issues/42"

    def test_default_falls_back_to_sentry_issue_id(self, flow_trigger_service):
        flow = self._flow()
        payload = {"data": {"issue": {"id": 99}}}
        result = flow_trigger_service._extract_webhook_resource_key(flow, payload)
        assert result == "webhook:data.issue.id=99"

    def test_custom_dedupe_path_overrides_defaults(self, flow_trigger_service):
        flow = self._flow(webhook_config={"dedupe_path": "event_id"})
        payload = {
            "event_id": "abc-123",
            "attachments": [{"title_link": "https://x"}],
        }
        result = flow_trigger_service._extract_webhook_resource_key(flow, payload)
        assert result == "webhook:event_id=abc-123"

    def test_custom_dedupe_path_no_match_returns_none(self, flow_trigger_service):
        flow = self._flow(webhook_config={"dedupe_path": "missing.path"})
        assert (
            flow_trigger_service._extract_webhook_resource_key(flow, {"a": 1}) is None
        )

    def test_no_defaults_match_returns_none(self, flow_trigger_service):
        flow = self._flow()
        assert flow_trigger_service._extract_webhook_resource_key(flow, {}) is None

    def test_empty_string_value_is_skipped(self, flow_trigger_service):
        flow = self._flow()
        payload = {"data": {"issue": {"id": ""}}, "other": "v"}
        assert flow_trigger_service._extract_webhook_resource_key(flow, payload) is None

    def test_non_dict_webhook_config_is_tolerated(self, flow_trigger_service):
        flow = self._flow()
        flow.webhook_config = None
        payload = {"attachments": [{"title_link": "https://x"}]}
        result = flow_trigger_service._extract_webhook_resource_key(flow, payload)
        assert result == "webhook:attachments.0.title_link=https://x"


class TestFallbackDedupeResourceKey:
    """The fallback key must apply to webhooks and releases only."""

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_webhook_event_gets_key(self, mock_crud, flow_trigger_service):
        flow = MagicMock()
        flow.webhook_config = {}
        event = {
            "source": "webhook",
            "payload": {"data": {"issue": {"id": 7}}},
        }
        result = flow_trigger_service._fallback_dedupe_resource_key(flow, event)
        assert result == "webhook:data.issue.id=7"

    def test_github_issue_event_gets_no_fallback_key(self, flow_trigger_service):
        """Issue/PR dedup behavior must remain commit-SHA-only."""
        flow = MagicMock()
        flow.webhook_config = {}
        event = {
            "source": "github",
            "payload": {
                "issue": {"number": 5},
                "repository": {"full_name": "owner/repo"},
            },
        }
        assert flow_trigger_service._fallback_dedupe_resource_key(flow, event) is None

    def test_gitlab_mr_event_gets_no_fallback_key(self, flow_trigger_service):
        flow = MagicMock()
        flow.webhook_config = {}
        event = {
            "source": "gitlab",
            "payload": {
                "object_attributes": {"iid": 9},
                "project": {"path_with_namespace": "g/p"},
            },
        }
        assert flow_trigger_service._fallback_dedupe_resource_key(flow, event) is None


class TestFindDuplicateExecutionResourceKey:
    """find_duplicate_execution falls back to resource keys when no SHA."""

    def _flow(self):
        flow = MagicMock()
        flow.id = uuid.uuid4()
        flow.account_id = uuid.uuid4()
        flow.webhook_config = {}
        return flow

    def _running_execution(self, payload):
        execution = MagicMock()
        execution.id = uuid.uuid4()
        execution.status = "PENDING"
        execution.trigger_event_details = {
            "source": "webhook",
            "type": "webhook",
            "payload": payload,
        }
        return execution

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_commitless_identical_payload_deduplicates(
        self, mock_crud, flow_trigger_service
    ):
        flow = self._flow()
        payload = {"attachments": [{"title_link": "https://gt/issues/1"}]}
        mock_crud.get_running_by_flow.return_value = [self._running_execution(payload)]

        duplicate = flow_trigger_service.find_duplicate_execution(
            flow,
            {"source": "webhook", "type": "webhook", "payload": dict(payload)},
        )
        assert duplicate is not None

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_commitless_different_payload_not_deduplicated(
        self, mock_crud, flow_trigger_service
    ):
        flow = self._flow()
        mock_crud.get_running_by_flow.return_value = [
            self._running_execution(
                {"attachments": [{"title_link": "https://gt/issues/1"}]}
            )
        ]

        duplicate = flow_trigger_service.find_duplicate_execution(
            flow,
            {
                "source": "webhook",
                "type": "webhook",
                "payload": {"data": {"issue": {"id": 55}}},
            },
        )
        assert duplicate is None

    @patch("preloop.services.flow_trigger_service.crud_flow_execution")
    def test_payload_without_any_identity_returns_none(
        self, mock_crud, flow_trigger_service
    ):
        flow = self._flow()
        duplicate = flow_trigger_service.find_duplicate_execution(
            flow,
            {"source": "webhook", "type": "webhook", "payload": {"foo": "bar"}},
        )
        assert duplicate is None
        mock_crud.get_running_by_flow.assert_not_called()


class TestTriageDispatchHandOff:
    """Labels from one triage write start the implementation flow exactly once."""

    @staticmethod
    def _labeled(label: str, account_id: str) -> dict:
        return {
            "source": "github",
            "type": "issue_labeled",
            "account_id": account_id,
            "payload": {
                "action": "labeled",
                "sender": {"login": "preloop[bot]"},
                "label": {"name": label},
                "issue": {
                    "number": 17,
                    "title": "Improve first render performance",
                    "labels": [{"name": label}],
                },
                "repository": {"full_name": "example/widgets"},
            },
        }

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_bot_dispatch_label_starts_implementation_once(
        self, mock_crud, mock_nats, mock_create_task, flow_trigger_service
    ):
        mock_nats.return_value = AsyncMock()
        implementation = MagicMock()
        implementation.id = uuid.uuid4()
        implementation.name = "Automated Issue Implementation"
        implementation.is_enabled = True
        implementation.is_preset = False
        implementation.source_preset_id = None
        implementation.git_clone_config = None
        implementation.trigger_config = {"labels": ["agent-ready"]}
        triage = MagicMock()
        triage.id = uuid.uuid4()
        triage.name = "Issue Triage Assistant"
        triage.is_enabled = True
        triage.git_clone_config = None
        triage.trigger_config = None
        subscribed = {"issue_labeled": [implementation], "issue_updated": [triage]}
        mock_crud.get_by_trigger.side_effect = lambda db, event_type, **kwargs: list(
            subscribed.get(event_type, [])
        )
        account_id = str(uuid.uuid4())
        start = AsyncMock()
        with patch.object(flow_trigger_service, "_start_flow_execution", new=start):
            # GitHub reports one labeled delivery per label in the delta.
            for label in (
                "complexity:low",
                "risk:low",
                "readiness:ready",
                "agent-ready",
            ):
                await flow_trigger_service.process_event(
                    self._labeled(label, account_id)
                )
        started = [call.kwargs["flow"] for call in start.await_args_list]
        assert started == [implementation]


def _gh_labeled(label: str, issue_labels: list, action: str = "labeled") -> dict:
    return {
        "source": "github",
        "type": "issue_labeled" if action == "labeled" else "issue_unlabeled",
        "account_id": str(uuid.uuid4()),
        "payload": {
            "action": action,
            "sender": {"login": "octocat"},
            "label": {"name": label},
            "issue": {
                "number": 42,
                "title": "Route me",
                "labels": [{"name": n} for n in issue_labels],
            },
            "repository": {"full_name": "example/widgets"},
        },
    }


class TestLabelsAll:
    """``labels_all``: the issue must carry every listed label (issue #1243)."""

    def _match(self, svc, flow, config, event):
        flow.trigger_config = config
        flow.git_clone_config = None
        return svc._matches_trigger_config(flow, event)

    def test_any_of_only_unchanged(self, flow_trigger_service, sample_flow):
        ev = _gh_labeled("agent-ready", ["agent-ready", "complexity:low"])
        assert self._match(
            flow_trigger_service, sample_flow, {"labels": ["agent-ready"]}, ev
        )

    def test_all_of_only(self, flow_trigger_service, sample_flow):
        cfg = {"labels_all": ["complexity:low", "risk:low"]}
        ok = {"payload": {"labels": ["complexity:low", "risk:low", "bug"]}}
        partial = {"payload": {"labels": ["complexity:low"]}}
        assert self._match(flow_trigger_service, sample_flow, cfg, ok)
        assert not self._match(flow_trigger_service, sample_flow, cfg, partial)

    def test_both_conditions(self, flow_trigger_service, sample_flow):
        cfg = {"labels": ["agent-ready"], "labels_all": ["complexity:low"]}
        low = _gh_labeled("agent-ready", ["agent-ready", "complexity:low"])
        medium = _gh_labeled("agent-ready", ["agent-ready", "complexity:medium"])
        other_event = _gh_labeled("complexity:low", ["agent-ready", "complexity:low"])
        assert self._match(flow_trigger_service, sample_flow, cfg, low)
        assert not self._match(flow_trigger_service, sample_flow, cfg, medium)
        # The any-of part still reads the event's own label.
        assert not self._match(flow_trigger_service, sample_flow, cfg, other_event)

    def test_label_change_reads_object_list(self, flow_trigger_service, sample_flow):
        cfg = {"labels_all": ["complexity:low"]}
        # The event's own label is not the required one; the issue list is.
        ev = _gh_labeled("agent-ready", ["agent-ready", "complexity:low"])
        assert self._match(flow_trigger_service, sample_flow, cfg, ev)
        # An unlabeled delivery does not count the label that just left.
        gone = _gh_labeled("complexity:low", ["agent-ready"], action="unlabeled")
        assert not self._match(flow_trigger_service, sample_flow, cfg, gone)

    def test_gitlab_object_list(self, flow_trigger_service, sample_flow):
        cfg = {"labels_all": ["complexity:medium"]}
        ev = {
            "type": "issue_labeled",
            "payload": {
                "object_kind": "issue",
                "labels": [{"title": "agent-ready"}, {"title": "complexity:medium"}],
            },
        }
        assert self._match(flow_trigger_service, sample_flow, cfg, ev)

    def test_missing_list_does_not_match(self, flow_trigger_service, sample_flow):
        cfg = {"labels_all": ["complexity:low"]}
        assert not self._match(
            flow_trigger_service, sample_flow, cfg, {"payload": {"title": "x"}}
        )

    def test_empty_labels_all_is_ignored(self, flow_trigger_service, sample_flow):
        assert self._match(
            flow_trigger_service,
            sample_flow,
            {"labels_all": []},
            {"payload": {"title": "x"}},
        )

    def test_nested_filter_conditions(self, flow_trigger_service, sample_flow):
        cfg = {"filter_conditions": {"labels_all": ["complexity:low"]}}
        ev = _gh_labeled("agent-ready", ["agent-ready", "complexity:medium"])
        assert not self._match(flow_trigger_service, sample_flow, cfg, ev)

    @patch("preloop.services.flow_trigger_service.asyncio.create_task")
    @patch("preloop.services.flow_trigger_service.get_nats_client")
    @patch("preloop.services.flow_trigger_service.crud_flow")
    async def test_one_dispatch_starts_only_matching_flow(
        self, mock_crud, mock_nats, mock_create_task, flow_trigger_service
    ):
        mock_nats.return_value = AsyncMock()

        def _flow(name, tier):
            f = MagicMock()
            f.id = uuid.uuid4()
            f.name = name
            f.is_enabled = True
            f.is_preset = False
            f.source_preset_id = None
            f.git_clone_config = None
            f.trigger_config = {"labels": ["agent-ready"], "labels_all": [tier]}
            return f

        low = _flow("Implementation (low)", "complexity:low")
        medium = _flow("Implementation (medium)", "complexity:medium")
        mock_crud.get_by_trigger.side_effect = lambda db, event_type, **kw: (
            [low, medium] if event_type == "issue_labeled" else []
        )
        start = AsyncMock()
        with patch.object(flow_trigger_service, "_start_flow_execution", new=start):
            await flow_trigger_service.process_event(
                _gh_labeled("agent-ready", ["complexity:medium", "agent-ready"])
            )
        started = [call.kwargs["flow"] for call in start.await_args_list]
        assert started == [medium]

    def test_jira_fields_labels(self, flow_trigger_service, sample_flow):
        cfg = {"labels_all": ["complexity:low"]}
        ev = {"payload": {"issue": {"fields": {"labels": ["complexity:low"]}}}}
        assert self._match(flow_trigger_service, sample_flow, cfg, ev)

    def test_github_pull_request_labels(self, flow_trigger_service, sample_flow):
        cfg = {"labels_all": ["complexity:low", "risk:low"]}
        ev = {
            "type": "pull_request_labeled",
            "payload": {
                "action": "labeled",
                "label": {"name": "risk:low"},
                "pull_request": {
                    "number": 9,
                    "labels": [{"name": "complexity:low"}, {"name": "risk:low"}],
                },
            },
        }
        assert self._match(flow_trigger_service, sample_flow, cfg, ev)
        ev["payload"]["pull_request"]["labels"] = [{"name": "risk:low"}]
        assert not self._match(flow_trigger_service, sample_flow, cfg, ev)

    def test_bound_comment_bypasses_both_with_one_lookup(
        self, flow_trigger_service, sample_flow
    ):
        cfg = {"labels": ["agent-ready"], "labels_all": ["complexity:low"]}
        ev = {
            "type": "comment_created",
            "payload": {"issue": {"number": 700, "labels": []}},
        }
        with patch(
            "preloop.services.flow_pr_binding.is_bound_implementation_comment",
            return_value=True,
        ) as bound:
            assert self._match(flow_trigger_service, sample_flow, cfg, ev)
        assert bound.call_count == 1
        with patch(
            "preloop.services.flow_pr_binding.is_bound_implementation_comment",
            return_value=False,
        ):
            assert not self._match(flow_trigger_service, sample_flow, cfg, ev)


async def test_flow_run_authorizer_denies_before_execution_creation(
    flow_trigger_service,
):
    """Trusted user context reaches H4 before manual execution rows exist."""
    from types import SimpleNamespace
    from preloop.plugins.account_hooks import (
        AuthorizationContext,
        Decision,
        register_authorizer,
        reset_account_hooks,
    )

    flow = SimpleNamespace(id=uuid.uuid4(), account_id=uuid.uuid4(), name="Synthetic")
    user = SimpleNamespace(id=uuid.uuid4(), account_id=flow.account_id)
    context = AuthorizationContext(account_id=flow.account_id, user=user)
    calls = []

    def deny(ctx, action, resource):
        calls.append((ctx, action, resource))
        return Decision("deny", reason="Synthetic forbid")

    register_authorizer(deny)
    try:
        with (
            patch(
                "preloop.services.flow_trigger_service.crud_flow.get", return_value=flow
            ),
            patch(
                "preloop.services.flow_trigger_service.crud_flow_execution.create"
            ) as create,
        ):
            with pytest.raises(PermissionError, match="Synthetic forbid"):
                await flow_trigger_service.trigger_flow(
                    flow.id, authorization_context=context
                )
        assert not create.called
        assert calls == [(context, "flow:run", flow)]
    finally:
        reset_account_hooks()


@pytest.mark.asyncio
async def test_container_trigger_is_refused_before_execution_creation(
    monkeypatch: pytest.MonkeyPatch,
    flow_trigger_service: FlowTriggerService,
    sample_flow: MagicMock,
) -> None:
    from types import SimpleNamespace

    from preloop.models.crud.flow_runner import crud_flow_runner
    from preloop.services.runner_service import RunnerCapabilityError

    sample_flow.runner_pool = "workstation"
    sample_flow.agent_type = "codex"
    sample_flow.agent_config = {}
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.crud_flow.get",
        lambda *args, **kwargs: sample_flow,
    )
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.flows_halted", lambda *args: False
    )
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.prepare_execution_routing",
        lambda db, flow, details, **kwargs: details,
    )
    monkeypatch.setattr(flow_trigger_service, "_authorize_flow_run", AsyncMock())
    monkeypatch.setattr(
        crud_flow_runner,
        "find_matching",
        lambda *args, **kwargs: [
            SimpleNamespace(capabilities={"docker_available": False})
        ],
    )
    create = MagicMock()
    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.crud_flow_execution.create", create
    )
    with pytest.raises(RunnerCapabilityError, match="working Docker daemon"):
        await flow_trigger_service.trigger_flow(sample_flow.id)
    create.assert_not_called()


@pytest.mark.parametrize(
    ("already_reviewed", "customized"), [(True, False), (False, False), (True, True)]
)
async def test_github_unchanged_successful_head_is_not_reviewed_again(
    flow_trigger_service: FlowTriggerService,
    sample_flow: MagicMock,
    already_reviewed: bool,
    customized: bool,
) -> None:
    """Only stock reviewers skip metadata edits on a successfully reviewed head."""
    from preloop.services.review_publication import managed_github_reviewer

    preset = (
        Path(__file__).resolve().parents[2] / "presets/002-pull-request-reviewer.yaml"
    )
    sample_flow.git_clone_config = {"review_publication": {"required": True}}
    sample_flow.source_preset_id = uuid.uuid4()
    sample_flow.prompt_template = yaml.safe_load(preset.read_text())["prompt_template"]
    sample_flow.prompt_customized = customized
    if customized:
        sample_flow.prompt_template += "\nVerify the PR description against the diff."
    event = {
        "source": "github",
        "type": "pull_request_updated",
        "account_id": str(uuid.uuid4()),
        "payload": {
            "repository": {"full_name": "ws/repo"},
            "action": "edited",
            "changes": {"body": {"from": "old"}},
            "pull_request": {
                "number": 7,
                "head": {"sha": "head"},
                "base": {"ref": "main"},
            },
        },
    }
    with (
        patch("preloop.services.flow_trigger_service.crud_flow") as flows,
        patch(
            "preloop.services.flow_trigger_service.crud_flow_execution"
        ) as executions,
        patch(
            "preloop.services.flow_trigger_service.get_nats_client",
            new_callable=AsyncMock,
        ),
        patch("preloop.services.flow_trigger_service.asyncio.create_task") as launch,
        patch.object(
            flow_trigger_service,
            "_find_running_execution_for_commit",
            return_value=None,
        ),
        patch.object(flow_trigger_service, "_is_out_of_order_head", return_value=False),
        patch.object(
            flow_trigger_service,
            "_find_active_execution_for_tracker_object",
            return_value=None,
        ),
        patch("preloop.models.crud.crud_event.log_event") as record,
    ):
        flows.get_by_trigger.return_value = [sample_flow]
        executions.get_reviewed_github_head.return_value = (
            MagicMock(status="SUCCEEDED") if already_reviewed else None
        )
        assert managed_github_reviewer(sample_flow, event)
        await flow_trigger_service.process_event(event)
        if customized:
            executions.get_reviewed_github_head.assert_not_called()
            launch.assert_called_once()
            record.assert_not_called()
            return
        executions.get_reviewed_github_head.assert_called_once_with(
            flow_trigger_service.db,
            flow_id=sample_flow.id,
            account_id=uuid.UUID(event["account_id"]),
            tracker_object_key="github:ws/repo:pr:7",
            head_sha="head",
            base_ref="main",
        )
        assert launch.call_count == (0 if already_reviewed else 1)
        assert record.call_count == int(already_reviewed)
        if already_reviewed:
            assert (
                record.call_args.kwargs["event_data"]["existing_status"] == "SUCCEEDED"
            )


@pytest.mark.parametrize("already_reviewed", [True, False])
async def test_bitbucket_unchanged_successful_head_is_not_reviewed_again(
    flow_trigger_service: FlowTriggerService,
    sample_flow: MagicMock,
    already_reviewed: bool,
) -> None:
    """A metadata-only PR update must not repeat a successful head review."""
    event = {
        "source": "bitbucket",
        "type": "pull_request_updated",
        "account_id": str(uuid.uuid4()),
        "payload": {
            "repository": {"full_name": "ws/repo"},
            "pullrequest": {"id": 7, "source": {"commit": {"hash": "head"}}},
        },
    }
    with (
        patch("preloop.services.flow_trigger_service.crud_flow") as flows,
        patch(
            "preloop.services.flow_trigger_service.crud_flow_execution"
        ) as executions,
        patch(
            "preloop.services.flow_trigger_service.get_nats_client",
            new_callable=AsyncMock,
        ),
        patch("preloop.services.flow_trigger_service.asyncio.create_task") as launch,
        patch.object(
            flow_trigger_service,
            "_find_running_execution_for_commit",
            return_value=None,
        ),
        patch.object(flow_trigger_service, "_is_out_of_order_head", return_value=False),
        patch.object(
            flow_trigger_service,
            "_find_active_execution_for_tracker_object",
            return_value=None,
        ),
        patch("preloop.models.crud.crud_event.log_event") as record,
    ):
        flows.get_by_trigger.return_value = [sample_flow]
        executions.get_successful_for_bitbucket_head.return_value = (
            MagicMock(status="SUCCEEDED") if already_reviewed else None
        )
        await flow_trigger_service.process_event(event)
        executions.get_successful_for_bitbucket_head.assert_called_once_with(
            flow_trigger_service.db,
            flow_id=sample_flow.id,
            account_id=uuid.UUID(event["account_id"]),
            tracker_object_key="bitbucket:ws/repo:pr:7",
            head_sha="head",
        )
        assert launch.call_count == (0 if already_reviewed else 1)
        assert record.call_count == int(already_reviewed)
        if already_reviewed:
            assert (
                record.call_args.kwargs["event_data"]["existing_status"] == "SUCCEEDED"
            )


def test_commit_skip_audit_failure_leaves_the_dispatch_session_alone(
    flow_trigger_service: FlowTriggerService,
    sample_flow: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed audit write is isolated and does not interrupt event processing."""
    from sqlalchemy.exc import SQLAlchemyError

    with patch(
        "preloop.models.crud.crud_event.log_event",
        side_effect=SQLAlchemyError("write failed"),
    ) as record:
        flow_trigger_service._record_commit_skip(
            sample_flow, {"type": "push"}, "abc123", MagicMock(status="RUNNING")
        )
    assert record.call_args.args[0] is not flow_trigger_service.db
    assert "Could not record" in caplog.text and "abc123" in caplog.text
