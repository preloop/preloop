"""
Tests for event normalization and filter field extraction.

Tests use real webhook payload structures from GitLab, GitHub, and Jira.
"""

import pytest
from preloop.models.models.flow_execution import TRIGGER_SUBJECT_KEY
from preloop.sync.event_normalizer import (
    SUBJECT_KEY,
    attach_trigger_subject,
    describe_schedule,
    extract_trigger_subject,
    gitlab_label_delta,
    humanize_event_type,
    matching_event_types,
    normalize_event_type,
    extract_filter_fields,
)
from preloop.sync.webhook_payloads import (
    GITLAB_ISSUE_OPENED,
    GITLAB_ISSUE_CLOSED,
    GITHUB_ISSUE_OPENED,
    GITHUB_ISSUE_CLOSED,
    JIRA_ISSUE_CREATED,
)

# Standardized event envelopes (see preloop.sync.tasks) for PR/MR triggers.
# Declared here rather than in webhook_payloads so the shared fixture module
# stays focused on the raw webhook bodies it already provides.
GITHUB_PULL_REQUEST_UPDATED = {
    "source": "github",
    "type": "pull_request_updated",
    "tracker_id": "11111111-1111-1111-1111-111111111111",
    "payload": {
        "action": "synchronize",
        "repository": {"full_name": "preloop/preloop"},
        "pull_request": {
            "number": 78,
            "title": "Add subject to executions",
            "html_url": "https://github.com/preloop/preloop/pull/78",
            "head": {"sha": "5167595cb0a94f2e1d3c8a7b6e5f4d3c2b1a0987"},
        },
    },
}

GITLAB_MERGE_REQUEST_UPDATED = {
    "source": "gitlab",
    "type": "merge_request_updated",
    "tracker_id": "22222222-2222-2222-2222-222222222222",
    "payload": {
        "object_kind": "merge_request",
        "project": {"path_with_namespace": "acme/backend"},
        "object_attributes": {
            "iid": 45,
            "title": "Tighten retries",
            "url": "https://gitlab.com/acme/backend/-/merge_requests/45",
            "last_commit": {"id": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"},
        },
    },
}


class TestEventNormalization:
    """Test event type normalization for different trackers."""

    def test_gitlab_issue_opened_normalization(self):
        """Test GitLab 'Issue Hook' with action='open' normalizes to 'issue_opened'."""
        normalized = normalize_event_type("gitlab", "Issue Hook", GITLAB_ISSUE_OPENED)
        assert normalized == "issue_opened"

    def test_gitlab_issue_closed_normalization(self):
        """Test GitLab 'Issue Hook' with action='close' normalizes to 'issue_closed'."""
        normalized = normalize_event_type("gitlab", "Issue Hook", GITLAB_ISSUE_CLOSED)
        assert normalized == "issue_closed"

    def test_gitlab_merge_request_normalization(self):
        """Test GitLab 'Merge Request Hook' normalizes to 'merge_request_opened'."""
        normalized = normalize_event_type("gitlab", "Merge Request Hook", {})
        assert normalized == "merge_request_opened"

    def test_github_issue_opened_normalization(self):
        """Test GitHub 'issues' with action='opened' normalizes to 'issue_opened'."""
        normalized = normalize_event_type("github", "issues", GITHUB_ISSUE_OPENED)
        assert normalized == "issue_opened"

    def test_github_issue_closed_normalization(self):
        """Test GitHub 'issues' with action='closed' normalizes to 'issue_closed'."""
        normalized = normalize_event_type("github", "issues", GITHUB_ISSUE_CLOSED)
        assert normalized == "issue_closed"

    @pytest.mark.parametrize(
        ("action", "expected"),
        [
            ("opened", "pull_request_opened"),
            ("reopened", "pull_request_reopened"),
            ("edited", "pull_request_updated"),
            ("synchronize", "pull_request_updated"),
            ("review_requested", "pull_request_review_requested"),
            ("ready_for_review", "pull_request_ready_for_review"),
            ("labeled", "pull_request_labeled"),
            ("unlabeled", "pull_request_unlabeled"),
            ("assigned", "pull_request"),
            ("unassigned", "pull_request"),
            ("review_request_removed", "pull_request"),
            ("converted_to_draft", "pull_request"),
            ("future_action", "pull_request"),
            ("updated", "pull_request"),
            ("", "pull_request"),
            (None, "pull_request"),
        ],
    )
    def test_github_pull_request_normalization(
        self, action: str | None, expected: str
    ) -> None:
        """Only explicit GitHub actions select a specific PR trigger."""
        payload = {"action": action, "pull_request": {}}
        assert normalize_event_type("github", "pull_request", payload) == expected

    @pytest.mark.parametrize("payload", [None, {}, {"pull_request": {}}])
    def test_github_pull_request_without_action(self, payload: dict | None) -> None:
        """An incomplete delivery cannot establish that the PR was opened."""
        assert normalize_event_type("github", "pull_request", payload) == "pull_request"

    def test_jira_issue_created_normalization(self):
        """Test Jira 'jira:issue_created' normalizes to 'issue_opened'."""
        normalized = normalize_event_type(
            "jira", "jira:issue_created", JIRA_ISSUE_CREATED
        )
        assert normalized == "issue_opened"

    def test_unknown_tracker_type(self):
        """Test unknown tracker type returns original event type."""
        normalized = normalize_event_type("unknown", "some_event", {})
        assert normalized == "some_event"

    def test_gitlab_label_add_normalizes_to_issue_labeled(self):
        """GitLab has no labeled event; a label add on update is issue_labeled."""
        payload = {
            "object_attributes": {"action": "update", "iid": 87},
            "changes": {
                "labels": {
                    "previous": [{"title": "glitchtip"}],
                    "current": [
                        {"title": "glitchtip"},
                        {"title": "agent-ready"},
                    ],
                }
            },
        }
        assert normalize_event_type("gitlab", "Issue Hook", payload) == "issue_labeled"

    def test_gitlab_label_remove_normalizes_to_issue_unlabeled(self):
        """A GitLab update that only removes labels is issue_unlabeled."""
        payload = {
            "object_attributes": {"action": "update"},
            "changes": {
                "labels": {
                    "previous": [{"title": "agent-ready"}],
                    "current": [],
                }
            },
        }
        assert (
            normalize_event_type("gitlab", "Issue Hook", payload) == "issue_unlabeled"
        )

    def test_gitlab_title_only_update_stays_issue_updated(self):
        """Title/body edits without a label delta stay issue_updated."""
        payload = {
            "object_attributes": {"action": "update", "title": "new title"},
            "changes": {"title": {"previous": "old", "current": "new title"}},
        }
        assert normalize_event_type("gitlab", "Issue Hook", payload) == "issue_updated"

    def test_gitlab_mixed_add_and_remove_prefers_issue_labeled(self):
        """A GitLab edit that adds and removes labels is issue_labeled.

        Added wins so intake-to-implementation hops still fire. GitHub
        would emit separate labeled and unlabeled events; GitLab cannot.
        Both deltas stay in filter_fields so removed titles are not lost.
        """
        payload = {
            "object_attributes": {"action": "update", "state": "opened"},
            "user": {"username": "root"},
            "labels": [
                {"title": "glitchtip"},
                {"title": "agent-ready"},
            ],
            "changes": {
                "labels": {
                    "previous": [
                        {"title": "glitchtip"},
                        {"title": "needs-triage"},
                    ],
                    "current": [
                        {"title": "glitchtip"},
                        {"title": "agent-ready"},
                    ],
                }
            },
        }
        assert normalize_event_type("gitlab", "Issue Hook", payload) == "issue_labeled"
        fields = extract_filter_fields("gitlab", "Issue Hook", payload)
        assert fields["added_labels"] == ["agent-ready"]
        assert fields["removed_labels"] == ["needs-triage"]
        added, removed = gitlab_label_delta(payload)
        assert added == ["agent-ready"]
        assert removed == ["needs-triage"]

    def test_github_labeled_still_issue_labeled(self):
        """GitHub issues + action labeled stays issue_labeled."""
        payload = {
            "action": "labeled",
            "label": {"name": "agent-ready"},
            "issue": {"number": 269, "labels": [{"name": "agent-ready"}]},
        }
        assert normalize_event_type("github", "issues", payload) == "issue_labeled"

    def test_github_pr_merged_on_close(self):
        """GitHub PR closed+merged is pull_request_merged, not closed."""
        payload = {"action": "closed", "pull_request": {"merged": True, "number": 1}}
        assert (
            normalize_event_type("github", "pull_request", payload)
            == "pull_request_merged"
        )

    def test_github_pr_closed_without_merge(self):
        payload = {"action": "closed", "pull_request": {"merged": False, "number": 1}}
        assert (
            normalize_event_type("github", "pull_request", payload)
            == "pull_request_closed"
        )

    def test_gitlab_job_hook(self):
        assert normalize_event_type("gitlab", "Job Hook", {}) == "job"

    def test_github_deployment_status(self):
        assert normalize_event_type("github", "deployment_status", {}) == "deployment"

    def test_github_ci_events(self):
        """CI events keep their own normalized types so flows can subscribe."""
        payload = {"action": "completed"}
        assert normalize_event_type("github", "check_run", payload) == "check_run"
        assert normalize_event_type("github", "check_suite", payload) == "check_suite"
        assert normalize_event_type("github", "workflow_run", payload) == "workflow_run"


class TestFilterFieldExtraction:
    """Test extraction of filter fields from webhook payloads."""

    def test_gitlab_issue_opened_filters(self):
        """Test GitLab issue opened event extracts correct filter fields."""
        fields = extract_filter_fields("gitlab", "Issue Hook", GITLAB_ISSUE_OPENED)

        assert fields["author"] == "root"
        assert fields["assignee"] == ["user1"]
        assert set(fields["labels"]) == {"API", "Feature"}
        assert fields["state"] == "opened"
        assert fields["action"] == "open"

    def test_gitlab_label_add_sets_added_labels(self):
        """GitLab label delta is exposed as added_labels for trigger_config."""
        payload = {
            "object_attributes": {"action": "update", "state": "opened"},
            "user": {"username": "root"},
            "labels": [
                {"title": "glitchtip"},
                {"title": "agent-ready"},
            ],
            "changes": {
                "labels": {
                    "previous": [{"title": "glitchtip"}],
                    "current": [
                        {"title": "glitchtip"},
                        {"title": "agent-ready"},
                    ],
                }
            },
        }
        fields = extract_filter_fields("gitlab", "Issue Hook", payload)
        assert fields["added_labels"] == ["agent-ready"]
        assert "removed_labels" not in fields
        added, removed = gitlab_label_delta(payload)
        assert added == ["agent-ready"]
        assert removed == []

    def test_github_labeled_sets_added_labels(self):
        """GitHub issues.labeled exposes the new label as added_labels."""
        payload = {
            "action": "labeled",
            "label": {"name": "agent-ready"},
            "issue": {
                "state": "open",
                "user": {"login": "octocat"},
                "labels": [{"name": "glitchtip"}, {"name": "agent-ready"}],
            },
            "sender": {"login": "preloop[bot]"},
        }
        fields = extract_filter_fields("github", "issues", payload)
        assert fields["added_labels"] == ["agent-ready"]
        assert "agent-ready" in fields["labels"]

    def test_gitlab_issue_closed_filters(self):
        """Test GitLab issue closed event extracts correct filter fields."""
        fields = extract_filter_fields("gitlab", "Issue Hook", GITLAB_ISSUE_CLOSED)

        assert fields["author"] == "root"
        assert fields["state"] == "closed"
        assert fields["action"] == "close"

    def test_github_issue_opened_filters(self):
        """Test GitHub issue opened event extracts correct filter fields."""
        fields = extract_filter_fields("github", "issues", GITHUB_ISSUE_OPENED)

        assert fields["author"] == "octocat"
        assert fields["assignee"] == ["octocat"]
        assert fields["labels"] == ["bug"]
        assert fields["state"] == "open"
        assert fields["action"] == "opened"
        assert fields["sender"] == "octocat"

    def test_github_issue_closed_filters(self):
        """Test GitHub issue closed event extracts correct filter fields."""
        fields = extract_filter_fields("github", "issues", GITHUB_ISSUE_CLOSED)

        assert fields["state"] == "closed"
        assert fields["action"] == "closed"

    def test_jira_issue_created_filters(self):
        """Test Jira issue created event extracts correct filter fields."""
        fields = extract_filter_fields("jira", "jira:issue_created", JIRA_ISSUE_CREATED)

        assert (
            "Creator Name" in fields["author"]
            or fields["author"] == "5b10a2844c20165700ede21g"
        )
        assert (
            "Assignee Name" in fields["assignee"]
            or fields["assignee"] == "5b10a2844c20165700ede21g"
        )
        assert set(fields["labels"]) == {"backend", "api"}
        assert fields["priority"] == "Medium"
        assert fields["state"] == "To Do"
        assert fields["issue_type"] == "Task"

    def test_filter_fields_missing_data(self):
        """Test that missing data doesn't cause errors."""
        # Empty GitHub payload
        fields = extract_filter_fields("github", "issues", {"issue": {}})

        # Should have action but other fields may be None/empty
        assert "action" in fields

    def test_filter_fields_single_assignee(self):
        """Test single assignee (not a list) is handled correctly."""
        payload = {
            "object_attributes": {"assignee_id": 51, "state": "opened"},
            "user": {"username": "testuser"},
            "assignee": {"username": "single_assignee"},
        }

        fields = extract_filter_fields("gitlab", "Issue Hook", payload)

        # Should be a single string, not a list
        assert fields["assignee"] == "single_assignee"

    def test_github_issue_closed_exposes_state_reason(self):
        payload = {
            "action": "closed",
            "issue": {
                "state": "closed",
                "state_reason": "completed",
                "user": {"login": "octocat"},
            },
            "sender": {"login": "octocat"},
        }
        fields = extract_filter_fields("github", "issues", payload)
        assert fields["state_reason"] == "completed"
        assert fields["state"] == "closed"

    def test_gitlab_job_hook_exposes_build_fields(self):
        payload = {
            "object_kind": "build",
            "build_name": "deploy:staging",
            "build_status": "success",
            "build_stage": "deploy",
            "ref": "main",
        }
        fields = extract_filter_fields("gitlab", "Job Hook", payload)
        assert fields["build_name"] == "deploy:staging"
        assert fields["build_status"] == "success"
        assert fields["build_stage"] == "deploy"
        assert fields["ref"] == "main"

    def test_github_deployment_exposes_environment(self):
        payload = {
            "deployment": {"environment": "staging"},
            "deployment_status": {"state": "success", "environment": "staging"},
            "sender": {"login": "octocat"},
        }
        fields = extract_filter_fields("github", "deployment_status", payload)
        assert fields["environment"] == "staging"
        assert fields["state"] == "success"


class TestFilterMatching:
    """Test that filter matching works as expected with FlowTriggerService logic."""

    def test_label_filter_matching(self):
        """Test that label filters would match correctly."""
        # Extract fields from GitHub issue with "bug" label
        fields = extract_filter_fields("github", "issues", GITHUB_ISSUE_OPENED)

        # Simulate trigger_config: {"labels": ["bug"]}
        trigger_config_labels = ["bug"]
        actual_labels = fields.get("labels", [])

        # Check if any trigger label is in actual labels
        matches = any(label in actual_labels for label in trigger_config_labels)
        assert matches is True

    def test_label_filter_no_match(self):
        """Test that label filters correctly don't match when label is absent."""
        fields = extract_filter_fields("github", "issues", GITHUB_ISSUE_OPENED)

        # Simulate trigger_config: {"labels": ["feature"]}
        trigger_config_labels = ["feature"]
        actual_labels = fields.get("labels", [])

        matches = any(label in actual_labels for label in trigger_config_labels)
        assert matches is False

    def test_author_filter_matching(self):
        """Test that author filters would match correctly."""
        fields = extract_filter_fields("github", "issues", GITHUB_ISSUE_OPENED)

        # Simulate trigger_config: {"author": "octocat"}
        trigger_author = "octocat"
        actual_author = fields.get("author")

        assert actual_author == trigger_author

    def test_assignee_filter_matching_list(self):
        """Test that assignee filters work with list of assignees."""
        fields = extract_filter_fields("github", "issues", GITHUB_ISSUE_OPENED)

        # Simulate trigger_config: {"assignee": "octocat"}
        trigger_assignee = "octocat"
        actual_assignees = fields.get("assignee", [])

        # Check if trigger assignee is in the list
        matches = trigger_assignee in actual_assignees
        assert matches is True


@pytest.mark.parametrize(
    "tracker_type,event_type,payload,expected_normalized,expected_fields",
    [
        # GitLab test cases
        (
            "gitlab",
            "Issue Hook",
            GITLAB_ISSUE_OPENED,
            "issue_opened",
            {"author": "root", "state": "opened", "action": "open"},
        ),
        (
            "gitlab",
            "Merge Request Hook",
            {},
            "merge_request_opened",
            {},
        ),
        # GitHub test cases
        (
            "github",
            "issues",
            GITHUB_ISSUE_OPENED,
            "issue_opened",
            {"author": "octocat", "state": "open", "action": "opened"},
        ),
        (
            "github",
            "pull_request",
            {"action": "opened"},
            "pull_request_opened",
            {"action": "opened"},
        ),
        # Jira test cases
        (
            "jira",
            "jira:issue_created",
            JIRA_ISSUE_CREATED,
            "issue_opened",
            {"priority": "Medium", "state": "To Do", "issue_type": "Task"},
        ),
    ],
)
def test_end_to_end_normalization_and_extraction(
    tracker_type, event_type, payload, expected_normalized, expected_fields
):
    """Test complete normalization and extraction flow for various trackers."""
    # Test normalization
    normalized = normalize_event_type(tracker_type, event_type, payload)
    assert normalized == expected_normalized

    # Test extraction
    fields = extract_filter_fields(tracker_type, event_type, payload)

    # Check expected fields are present and match
    for key, value in expected_fields.items():
        assert key in fields
        assert fields[key] == value


class TestUUIDSerialization:
    """Test UUID serialization for JSON storage."""

    def test_serialize_uuids_in_dict(self):
        """Test that UUIDs in dictionaries are converted to strings."""
        from uuid import UUID
        from preloop.sync.tasks import serialize_uuids

        test_uuid = UUID("9607c913-df61-4a24-9179-b6e83893c501")
        data = {"tracker_id": test_uuid, "name": "test"}

        serialized = serialize_uuids(data)

        assert serialized["tracker_id"] == "9607c913-df61-4a24-9179-b6e83893c501"
        assert serialized["name"] == "test"
        assert isinstance(serialized["tracker_id"], str)

    def test_serialize_uuids_in_nested_dict(self):
        """Test that UUIDs in nested structures are converted to strings."""
        from uuid import UUID
        from preloop.sync.tasks import serialize_uuids

        test_uuid1 = UUID("9607c913-df61-4a24-9179-b6e83893c501")
        test_uuid2 = UUID("f3dd00c0-7316-411d-aea7-2fee793b5c08")

        data = {
            "tracker_id": test_uuid1,
            "organization_id": test_uuid2,
            "nested": {"another_uuid": test_uuid1, "value": 42},
            "list": [test_uuid2, "string", 123],
        }

        serialized = serialize_uuids(data)

        assert serialized["tracker_id"] == "9607c913-df61-4a24-9179-b6e83893c501"
        assert serialized["organization_id"] == "f3dd00c0-7316-411d-aea7-2fee793b5c08"
        assert (
            serialized["nested"]["another_uuid"]
            == "9607c913-df61-4a24-9179-b6e83893c501"
        )
        assert serialized["nested"]["value"] == 42
        assert serialized["list"][0] == "f3dd00c0-7316-411d-aea7-2fee793b5c08"
        assert serialized["list"][1] == "string"
        assert serialized["list"][2] == 123

    def test_serialize_uuids_preserves_non_uuid_data(self):
        """Test that non-UUID data is preserved unchanged."""
        from preloop.sync.tasks import serialize_uuids

        data = {
            "string": "test",
            "number": 42,
            "float": 3.14,
            "bool": True,
            "none": None,
            "list": [1, 2, 3],
            "dict": {"key": "value"},
        }

        serialized = serialize_uuids(data)

        assert serialized == data


class TestHumanizeEventType:
    """Test conversion of normalized event types to display labels."""

    def test_known_event_type_uses_curated_label(self):
        """Known event types map to the same labels the flow editor shows."""
        assert humanize_event_type("pull_request_updated") == "Pull Request Updated"
        assert humanize_event_type("merge_request_merged") == "Merge Request Merged"
        assert humanize_event_type("push") == "Push to Repository"
        assert humanize_event_type("job") == "Job Event"
        assert humanize_event_type("deployment") == "Deployment"
        assert humanize_event_type("pull_request_merged") == "Pull Request Merged"
        assert humanize_event_type("check_run") == "Check Run"
        assert humanize_event_type("workflow_run") == "Workflow Run"

    def test_unknown_event_type_falls_back_to_title_case(self):
        """Unknown/future event types still render readably, not as slugs."""
        assert humanize_event_type("pull_request_auto_merged") == (
            "Pull Request Auto Merged"
        )

    def test_missing_event_type_returns_empty_string(self):
        """No event type yields an empty label rather than 'None'."""
        assert humanize_event_type(None) == ""
        assert humanize_event_type("") == ""


class TestExtractTriggerSubject:
    """Test the compact subject derived for flow execution list rows."""

    def test_github_pull_request_subject(self):
        """A GitHub PR event yields repo, number, event label and short SHA."""
        subject = extract_trigger_subject(GITHUB_PULL_REQUEST_UPDATED)

        assert subject["text"] == (
            "preloop/preloop #78 · Pull Request Updated · 5167595c"
        )
        assert subject["repo"] == "preloop/preloop"
        assert subject["reference"] == "#78"
        assert subject["commit"] == "5167595c"
        assert subject["url"] == "https://github.com/preloop/preloop/pull/78"
        assert subject["title"] == "Add subject to executions"

    def test_gitlab_merge_request_subject(self):
        """A GitLab MR event uses GitLab's !N convention and last_commit."""
        subject = extract_trigger_subject(GITLAB_MERGE_REQUEST_UPDATED)

        assert subject["text"] == "acme/backend !45 · Merge Request Updated · a1b2c3d4"
        assert subject["repo"] == "acme/backend"
        assert subject["reference"] == "!45"
        assert subject["commit"] == "a1b2c3d4"
        assert subject["url"] == "https://gitlab.com/acme/backend/-/merge_requests/45"

    def test_github_issue_subject_has_no_commit(self):
        """Issue events identify by repo and number; there is no commit."""
        subject = extract_trigger_subject(
            {
                "source": "github",
                "type": "issue_opened",
                "payload": GITHUB_ISSUE_OPENED,
            }
        )

        assert subject["text"] == "octocat/Hello-World #1 · Issue Opened"
        assert "commit" not in subject

    def test_github_push_subject_uses_branch_and_head_commit(self):
        """Push events identify by branch plus the head commit SHA."""
        subject = extract_trigger_subject(
            {
                "source": "github",
                "type": "push",
                "payload": {
                    "ref": "refs/heads/main",
                    "repository": {"full_name": "preloop/preloop"},
                    "head_commit": {"id": "deadbeefcafe1234"},
                    "compare": "https://github.com/preloop/preloop/compare/a...b",
                },
            }
        )

        assert subject["text"] == (
            "preloop/preloop main · Push to Repository · deadbeef"
        )
        assert subject["url"] == "https://github.com/preloop/preloop/compare/a...b"

    def test_gitlab_push_falls_back_to_checkout_sha(self):
        """GitLab push events carry checkout_sha rather than a head commit."""
        subject = extract_trigger_subject(
            {
                "source": "gitlab",
                "type": "push",
                "payload": {
                    "ref": "refs/heads/release",
                    "project": {"path_with_namespace": "acme/backend"},
                    "checkout_sha": "0123456789abcdef",
                },
            }
        )

        assert subject["text"] == "acme/backend release · Push to Repository · 01234567"

    def test_jira_issue_subject_uses_issue_key(self):
        """Jira has no repo or commit, so the issue key carries the identity."""
        subject = extract_trigger_subject(
            {
                "source": "jira",
                "type": "issue_updated",
                "payload": JIRA_ISSUE_CREATED,
            }
        )

        assert subject["reference"]
        assert "Issue Updated" in subject["text"]
        assert "commit" not in subject

    def test_github_issue_subject_carries_the_title(self):
        """The issue title rides along so the console can show it on hover."""
        subject = extract_trigger_subject(
            {
                "source": "github",
                "type": "issue_opened",
                "payload": GITHUB_ISSUE_OPENED,
            }
        )

        assert subject["title"] == GITHUB_ISSUE_OPENED["issue"]["title"]
        assert subject["repo"] == "octocat/Hello-World"
        assert subject["reference"] == "#1"

    def test_scheduled_run_names_its_schedule(self):
        """Two scheduled runs differ by time, so the subject names the rule."""
        subject = extract_trigger_subject(
            {
                "source": "schedule",
                "type": "schedule",
                "payload": {
                    "schedule": {
                        "type": "daily",
                        "at": "09:00",
                        "timezone": "Europe/Berlin",
                    },
                    "timezone": "Europe/Berlin",
                    "scheduled_at": "2026-09-02T07:00:00+00:00",
                },
            }
        )

        assert subject["text"] == "Scheduled · Daily at 09:00 (Europe/Berlin)"
        assert subject["event"] == "Scheduled"
        assert subject["schedule"] == "Daily at 09:00 (Europe/Berlin)"

    def test_scheduled_run_without_a_readable_config_says_scheduled(self):
        """An unknown schedule shape still labels the row, never an id."""
        subject = extract_trigger_subject(
            {"source": "schedule", "type": "schedule", "payload": {"schedule": None}}
        )

        assert subject["text"] == "Scheduled"

    def test_manual_run_names_the_person(self):
        """A manual run has no repo or reference: who ran it is the subject."""
        subject = extract_trigger_subject(
            {"source": "manual", "type": None, "triggered_by": "Jane Doe"}
        )

        assert subject["text"] == "Manual Run by Jane Doe"
        assert subject["actor"] == "Jane Doe"

    def test_manual_test_run_names_the_person_too(self):
        """The console's Run button sends test_mode; the person still shows."""
        subject = extract_trigger_subject(
            {"test_mode": True, "triggered_by": "jane.doe@example.com"}
        )

        assert subject["text"] == "Manual Test Run by jane.doe@example.com"

    def test_manual_run_without_a_name_degrades_to_the_label(self):
        """Older executions carry no triggered_by; the label alone is enough."""
        subject = extract_trigger_subject({"source": "manual", "type": None})

        assert subject["text"] == "Manual Run"

    def test_test_mode_overrides_event_label(self):
        """Manually triggered runs are labelled as such."""
        subject = extract_trigger_subject(
            {"source": "manual", "type": None, "test_mode": True}
        )

        assert subject["text"] == "Manual Test Run"

    def test_ci_dispatched_github_run_keeps_the_event_label(self):
        """A GitHub Actions run keeps 'Pull Request Updated' and names the CI."""
        subject = extract_trigger_subject(
            {
                **GITHUB_PULL_REQUEST_UPDATED,
                "test_mode": True,
                "triggered_by": "ci",
                "ci": {
                    "provider": "github-actions",
                    "run_url": "https://github.com/preloop/preloop/actions/runs/1",
                },
            }
        )

        assert subject["text"] == (
            "preloop/preloop #78 · Pull Request Updated · 5167595c"
        )
        assert subject["ci"] == "GitHub Actions"
        assert subject["ci_url"] == "https://github.com/preloop/preloop/actions/runs/1"
        assert "Manual Test Run" not in subject["text"]

    def test_ci_dispatched_gitlab_run_names_the_ci(self):
        """A GitLab CI run keeps 'Merge Request Updated' and names the CI."""
        subject = extract_trigger_subject(
            {
                **GITLAB_MERGE_REQUEST_UPDATED,
                "test_mode": True,
                "triggered_by": "ci",
                "ci": {
                    "provider": "gitlab-ci",
                    "run_url": "https://gitlab.com/acme/backend/-/pipelines/9",
                },
            }
        )

        assert subject["text"] == "acme/backend !45 · Merge Request Updated · a1b2c3d4"
        assert subject["ci"] == "GitLab CI"
        assert subject["ci_url"] == "https://gitlab.com/acme/backend/-/pipelines/9"

    def test_ci_provenance_without_run_url_still_names_the_provider(self):
        """A provider without a run URL shows the hint, just not linked."""
        subject = extract_trigger_subject(
            {
                **GITHUB_PULL_REQUEST_UPDATED,
                "test_mode": True,
                "ci": {"provider": "github-actions"},
            }
        )

        assert subject["ci"] == "GitHub Actions"
        assert "ci_url" not in subject

    def test_unknown_ci_provider_falls_back_to_title_case(self):
        """A provider outside the curated map still renders readably."""
        subject = extract_trigger_subject(
            {
                **GITHUB_PULL_REQUEST_UPDATED,
                "test_mode": True,
                "ci": {"provider": "my-internal-bot"},
            }
        )

        assert subject["ci"] == "My Internal Bot"

    def test_ci_dispatched_api_run_keeps_the_event_label(self):
        """An ``api``-source run with a ``ci`` block is not a manual test run.

        The generic CLI route does not require a tracker ``source``, so a CI
        job that triggers with ``source: "api"`` and a ``ci`` block must keep
        its real event label and name the CI instead of falling into the
        manual early return that would render "Manual Test Run".
        """
        subject = extract_trigger_subject(
            {
                "source": "api",
                "type": "pull_request_updated",
                "test_mode": True,
                "ci": {
                    "provider": "github-actions",
                    "run_url": "https://github.com/preloop/preloop/actions/runs/1",
                },
            }
        )

        assert subject["text"] == "Pull Request Updated"
        assert subject["ci"] == "GitHub Actions"
        assert subject["ci_url"] == "https://github.com/preloop/preloop/actions/runs/1"
        assert "Manual Test Run" not in subject["text"]

    def test_ci_dispatched_run_without_source_keeps_the_event_label(self):
        """A source-less payload carrying ``ci`` is not a manual run either."""
        subject = extract_trigger_subject(
            {
                "type": "pull_request_updated",
                "test_mode": True,
                "triggered_by": "ci",
                "ci": {"provider": "github-actions"},
            }
        )

        assert subject["text"] == "Pull Request Updated"
        assert subject["ci"] == "GitHub Actions"
        assert "ci_url" not in subject
        assert "Manual Test Run" not in subject["text"]

    def test_unknown_source_still_yields_event_label(self):
        """An unrecognised trigger source degrades to the event label alone."""
        subject = extract_trigger_subject(
            {"source": "webhook", "type": "webhook", "payload": {}}
        )

        assert subject["text"] == "Webhook"

    def test_returns_none_when_nothing_identifying(self):
        """With no source, type or payload there is no subject to store."""
        assert extract_trigger_subject({}) is None
        assert extract_trigger_subject({"source": "github", "payload": {}}) is None

    def test_non_dict_input_is_tolerated(self):
        """Malformed trigger data must not raise during execution creation."""
        assert extract_trigger_subject(None) is None
        assert extract_trigger_subject("not a dict") is None

    def test_malformed_payload_does_not_raise(self):
        """Unexpected payload shapes degrade instead of blowing up."""
        subject = extract_trigger_subject(
            {
                "source": "github",
                "type": "pull_request_updated",
                "payload": {"pull_request": "unexpected", "repository": None},
            }
        )

        assert subject["text"] == "Pull Request Updated"


class TestDescribeSchedule:
    """The stored schedule config renders the phrase the editor shows."""

    def test_cron(self):
        """Cron is the power option and shows its expression verbatim."""
        assert (
            describe_schedule({"type": "cron", "expr": "0 9 * * 1", "timezone": "UTC"})
            == "Cron '0 9 * * 1' (UTC)"
        )

    def test_legacy_cron_shape(self):
        """Early rows stored {"cron": ...} with no type discriminator."""
        assert (
            describe_schedule({"cron": "*/30 * * * *", "timezone": "UTC"})
            == "Cron '*/30 * * * *' (UTC)"
        )

    def test_interval_singular_unit(self):
        """'Every 1 hours' reads wrong, so the unit loses its plural."""
        assert (
            describe_schedule({"type": "interval", "every": 1, "unit": "hours"})
            == "Every 1 hour"
        )
        assert (
            describe_schedule({"type": "interval", "every": 6, "unit": "hours"})
            == "Every 6 hours"
        )

    def test_weekly_uses_the_editor_day_labels(self):
        """Weekly days read as Mon, Wed rather than mon, wed."""
        assert (
            describe_schedule(
                {
                    "type": "weekly",
                    "days": ["mon", "wed"],
                    "at": "18:30",
                    "timezone": "UTC",
                }
            )
            == "Weekly on Mon, Wed at 18:30 (UTC)"
        )

    def test_unknown_shapes_return_none(self):
        """A shape this function does not know degrades to no description."""
        assert describe_schedule(None) is None
        assert describe_schedule({}) is None
        assert describe_schedule({"type": "daily"}) is None


class TestAttachTriggerSubject:
    """Test persistence of the subject onto the trigger details snapshot."""

    def test_attaches_subject_under_reserved_key(self):
        """The subject is stored under the key the CRUD layer projects."""
        details = dict(GITHUB_PULL_REQUEST_UPDATED)

        attach_trigger_subject(details)

        assert details[TRIGGER_SUBJECT_KEY]["text"] == (
            "preloop/preloop #78 · Pull Request Updated · 5167595c"
        )

    def test_returns_same_object(self):
        """Callers may use the return value or the mutated dict."""
        details = dict(GITHUB_PULL_REQUEST_UPDATED)

        assert attach_trigger_subject(details) is details

    def test_no_subject_leaves_snapshot_untouched(self):
        """Nothing identifying means no empty blob is written."""
        details = {"source": "github", "payload": {}}

        attach_trigger_subject(details)

        assert TRIGGER_SUBJECT_KEY not in details

    def test_non_dict_input_is_returned_unchanged(self):
        """Guard against malformed snapshots reaching execution creation."""
        assert attach_trigger_subject(None) is None

    def test_subject_key_matches_model_constant(self):
        """The writer and the CRUD reader must agree on the storage key."""
        assert SUBJECT_KEY == TRIGGER_SUBJECT_KEY


def test_matching_event_types_includes_legacy_dotted_issue_names() -> None:
    assert matching_event_types("issue_opened") == ("issue_opened", "issue.opened")
    assert matching_event_types("issue_updated") == (
        "issue_updated",
        "issue.updated",
    )
    assert matching_event_types("comment_created") == ("comment_created",)


class TestPullRequestLifecycleStops:
    """Which normalized events end, or move, a pull request (#1032)."""

    @pytest.mark.parametrize(
        ("tracker", "raw", "payload", "normalized", "stop_source"),
        [
            (
                "github",
                "pull_request",
                {"action": "closed", "pull_request": {"merged": True, "number": 1}},
                "pull_request_merged",
                "pr_merged",
            ),
            (
                "github",
                "pull_request",
                {"action": "closed", "pull_request": {"merged": False, "number": 1}},
                "pull_request_closed",
                "pr_closed",
            ),
            (
                "gitlab",
                "Merge Request Hook",
                {"object_attributes": {"action": "merge", "iid": 7}},
                "merge_request_merged",
                "pr_merged",
            ),
            (
                "gitlab",
                "Merge Request Hook",
                {"object_attributes": {"action": "close", "iid": 7}},
                "merge_request_closed",
                "pr_closed",
            ),
            (
                "bitbucket",
                "pullrequest:fulfilled",
                {},
                "pull_request_merged",
                "pr_merged",
            ),
            (
                "bitbucket",
                "pullrequest:rejected",
                {},
                "pull_request_closed",
                "pr_closed",
            ),
        ],
    )
    def test_end_of_a_request_maps_to_a_stop_source(
        self, tracker, raw, payload, normalized, stop_source
    ):
        from preloop.sync.event_normalizer import pr_close_stop_source

        assert normalize_event_type(tracker, raw, payload) == normalized
        assert pr_close_stop_source(normalized) == stop_source

    @pytest.mark.parametrize(
        ("tracker", "raw", "payload", "normalized"),
        [
            (
                "github",
                "pull_request",
                {"action": "synchronize"},
                "pull_request_updated",
            ),
            (
                "gitlab",
                "Merge Request Hook",
                {"object_attributes": {"action": "update", "iid": 7}},
                "merge_request_updated",
            ),
            ("bitbucket", "pullrequest:updated", {}, "pull_request_updated"),
        ],
    )
    def test_new_head_maps_to_an_update_type(self, tracker, raw, payload, normalized):
        from preloop.sync.event_normalizer import (
            PR_HEAD_UPDATE_EVENT_TYPES,
            pr_close_stop_source,
        )

        assert normalize_event_type(tracker, raw, payload) == normalized
        assert normalized in PR_HEAD_UPDATE_EVENT_TYPES
        assert pr_close_stop_source(normalized) is None

    @pytest.mark.parametrize(
        "event_type",
        [None, "", "pull_request_opened", "issue_closed", "comment_created"],
    )
    def test_other_events_stop_nothing(self, event_type):
        from preloop.sync.event_normalizer import pr_close_stop_source

        assert pr_close_stop_source(event_type) is None


class TestCIFailureSubject:
    """A CI failure names its project, branch and job, not only the event."""

    def test_names_the_change_that_failed(self):
        subject = extract_trigger_subject(
            {
                "source": "webhook",
                "type": "ci_failure",
                "payload": {
                    "repository_slug": "example/web",
                    "branch": "fix/login",
                    "commit": "abcdef0123456789",
                    "run_url": "https://example.com/runs/7",
                    "jobs": [{"id": 1, "name": "unit tests"}, {"id": 2, "name": "e2e"}],
                },
            }
        )
        assert subject["text"] == (
            "example/web fix/login · CI Failure · unit tests and 1 more · abcdef01"
        )
        assert subject["url"] == "https://example.com/runs/7"

    @pytest.mark.parametrize(
        "payload", [{}, {"repository": {"a": 1}, "branch": 3, "jobs": "x", "ref": []}]
    )
    def test_keeps_the_event_when_nothing_else_is_known(self, payload):
        event = {"source": "webhook", "type": "ci_failure", "payload": payload}
        assert extract_trigger_subject(event)["text"] == "CI Failure"
