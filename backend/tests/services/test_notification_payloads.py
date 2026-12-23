"""Tests for notification payload builder."""

from datetime import datetime, UTC

import pytest

from preloop.services.push_notifications.notification_payloads import (
    NotificationPayloadBuilder,
)


class TestNewApprovalRequestPayload:
    """Test new_approval_request payload generation."""

    @pytest.mark.parametrize("summary", [None, "Review the refund", "a" * 250])
    def test_push_shows_catalog_amount_and_oauth_caller(
        self, summary: str | None
    ) -> None:
        """The push shows the full amount phrase even with a long summary."""
        caller = "Claude Code, signed in as Example member"
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="example",
            tool_name="stripe_api_write",
            tool_args={"parameters": {"amount": 8000}},
            summary=summary,
            agent_name=caller,
        )
        alert = payload["aps"]["alert"]
        assert "amount 80.00 (sent as 8000 cents)" in alert["body"]
        assert caller in alert["subtitle"]

    @pytest.mark.parametrize("member", ["Member A", "Member B"])
    def test_caller_survives_delivery_without_subtitles(self, member: str) -> None:
        """Both native and proxied alerts distinguish users of the same client."""
        from preloop.services.approval_service import _approval_push_title

        caller = f"Example client, signed in as {member}"
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="example", tool_name="update_record", agent_name=caller
        )
        alert = payload["aps"]["alert"]
        assert caller in alert["subtitle"]
        assert caller in _approval_push_title(alert["title"], caller)
        assert _approval_push_title(alert["title"], None) == alert["title"]

    def test_basic_payload_structure(self):
        """Test basic payload structure for new approval request."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="123e4567-e89b-12d3-a456-426614174000",
            tool_name="create_issue",
            priority="medium",
        )

        assert "aps" in payload
        assert "alert" in payload["aps"]
        assert "title" in payload["aps"]["alert"]
        assert "subtitle" in payload["aps"]["alert"]
        assert "body" in payload["aps"]["alert"]
        assert payload["aps"]["sound"] == "default"
        assert payload["aps"]["badge"] == 1
        assert payload["aps"]["category"] == "APPROVAL_REQUEST"
        assert payload["aps"]["thread-id"] == "approval-requests"

        # Custom data
        assert payload["type"] == "new_approval_request"
        assert payload["approval_request_id"] == "123e4567-e89b-12d3-a456-426614174000"
        assert payload["tool_name"] == "create_issue"
        assert payload["priority"] == "medium"
        assert payload["risk_level"] == "danger"
        assert payload["aps"]["category"] == "APPROVAL_REQUEST"

    def test_unmatched_hook_uses_neutral_risk_and_standard_actions(self) -> None:
        """A missing rule does not assess risk or enable low-risk shortcuts."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="synthetic-id",
            tool_name="Bash",
            tool_args={"command": "ls"},
            rule_context={"source": "agent_permission_hook"},
        )
        assert payload["risk_level"] == "unassessed"
        assert payload["aps"]["category"] == "APPROVAL_REQUEST"

    def test_names_the_agent_in_the_subtitle_and_the_data(self):
        """A push is decided on a phone, so who asked travels with it."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id",
            tool_name="force_push",
            tool_args={},
            agent_name="Claude Code (laptop)",
        )

        assert (
            payload["aps"]["alert"]["subtitle"] == "Force Push · Claude Code (laptop)"
        )
        # The fallback body names the agent instead of "AI agent".
        assert (
            payload["aps"]["alert"]["body"]
            == "Claude Code (laptop) needs approval for Force Push"
        )
        assert payload["agent_name"] == "Claude Code (laptop)"
        assert payload["data"]["agent_name"] == "Claude Code (laptop)"

    def test_says_ai_agent_only_when_no_agent_is_known(self):
        """An unattributed request reads exactly as it did before."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id",
            tool_name="force_push",
            tool_args={},
        )

        assert payload["aps"]["alert"]["subtitle"] == "Force Push"
        assert (
            payload["aps"]["alert"]["body"] == "AI agent needs approval for Force Push"
        )
        assert "agent_name" not in payload

    def test_summary_keeps_the_body_and_still_names_the_agent(self):
        """The ask owns the body; the agent rides in the subtitle."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id",
            tool_name="force_push",
            summary="Allow the coding agent to force-push branch main?",
            agent_name="Release Bot",
        )

        assert (
            payload["aps"]["alert"]["body"]
            == "Allow the coding agent to force-push branch main?"
        )
        assert payload["aps"]["alert"]["subtitle"] == "Force Push · Release Bot"
        assert payload["agent_name"] == "Release Bot"

    def test_low_risk_read_uses_low_risk_category(self):
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="read-id",
            tool_name="read",
            tool_args={"path": "README.md"},
        )
        assert payload["risk_level"] == "low"
        assert payload["aps"]["category"] == "LOW_RISK_APPROVAL"
        assert payload["data"]["risk_level"] == "low"

    def test_summary_becomes_notification_body(self):
        """Plain-language summary is the primary body; tool name is subtitle."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id",
            tool_name="force_push",
            summary="Allow the coding agent to force-push branch main?",
            tool_args={"branch": "main"},
            agent_reasoning="Need to update prod",
        )

        assert (
            payload["aps"]["alert"]["body"]
            == "Allow the coding agent to force-push branch main?"
        )
        assert payload["aps"]["alert"]["subtitle"] == "Force Push"
        assert payload["summary"] == "Allow the coding agent to force-push branch main?"
        assert (
            payload["data"]["body"]
            == "Allow the coding agent to force-push branch main?"
        )
        assert (
            payload["data"]["summary"]
            == "Allow the coding agent to force-push branch main?"
        )

    def test_urgent_priority_notification(self):
        """Test urgent priority produces correct alert and sound."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id", tool_name="delete_database", priority="urgent"
        )

        assert payload["aps"]["alert"]["title"] == "🚨 URGENT: Approval Needed"
        assert payload["aps"]["sound"] == "critical.caf"
        assert payload["aps"]["interruption-level"] == "critical"
        assert payload["aps"]["relevance-score"] == 1.0

    def test_high_priority_notification(self):
        """Test high priority produces correct alert."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id", tool_name="modify_production", priority="high"
        )

        assert payload["aps"]["alert"]["title"] == "⚠️ High Priority Approval"
        assert payload["aps"]["sound"] == "default"
        assert payload["aps"]["interruption-level"] == "time-sensitive"
        assert payload["aps"]["relevance-score"] == 1.0

    def test_medium_priority_notification(self):
        """Test medium priority produces correct alert."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id", tool_name="create_issue", priority="medium"
        )

        assert payload["aps"]["alert"]["title"] == "New Approval Request"
        assert payload["aps"]["sound"] == "default"
        assert payload["aps"]["interruption-level"] == "active"
        assert payload["aps"]["relevance-score"] == 0.5

    def test_low_priority_notification(self):
        """Test low priority produces correct alert."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id", tool_name="add_comment", priority="low"
        )

        assert payload["aps"]["alert"]["title"] == "New Approval Request"
        assert payload["aps"]["interruption-level"] == "active"
        assert payload["aps"]["relevance-score"] == 0.5

    def test_tool_name_formatting(self):
        """Test tool name is formatted nicely in subtitle and body."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id", tool_name="create_github_issue", priority="medium"
        )

        # Tool name should be formatted: underscores -> spaces, title case
        assert payload["aps"]["alert"]["subtitle"] == "Create Github Issue"
        assert "Create Github Issue" in payload["aps"]["alert"]["body"]

    def test_with_agent_reasoning(self):
        """Test payload includes agent reasoning in body."""
        reasoning = "This issue needs to be created to track the bug"
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id",
            tool_name="create_issue",
            priority="medium",
            agent_reasoning=reasoning,
        )

        assert reasoning in payload["aps"]["alert"]["body"]

    def test_agent_reasoning_truncation(self):
        """Test agent reasoning is truncated to 100 chars."""
        long_reasoning = "A" * 150
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id",
            tool_name="create_issue",
            priority="medium",
            agent_reasoning=long_reasoning,
        )

        # Should be truncated with ellipsis
        body = payload["aps"]["alert"]["body"]
        assert len(body) < len(long_reasoning) + 50  # Accounting for prefix text
        assert "..." in body

    def test_with_expires_at(self):
        """Test payload includes expiration timestamp."""
        expires_at = datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC)
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id",
            tool_name="create_issue",
            priority="medium",
            expires_at=expires_at,
        )

        assert "expires_at" in payload
        assert payload["expires_at"] == "2025-01-01T12:00:00+00:00"

    def test_without_expires_at(self):
        """Test payload works without expiration timestamp."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="test-id", tool_name="create_issue", priority="medium"
        )

        assert "expires_at" not in payload


class TestRequestExpiringPayload:
    """Test request_expiring_soon payload generation."""

    def test_basic_structure(self):
        """Test basic structure of expiring request payload."""
        payload = NotificationPayloadBuilder.request_expiring_soon(
            request_id="test-id", tool_name="create_issue", minutes_remaining=15
        )

        assert payload["aps"]["alert"]["title"] == "⏰ Request Expiring Soon"
        assert "Create Issue" in payload["aps"]["alert"]["subtitle"]
        assert "expires in 15 minutes" in payload["aps"]["alert"]["body"]
        assert payload["aps"]["sound"] == "default"
        assert payload["aps"]["badge"] == 1
        assert payload["aps"]["category"] == "APPROVAL_REQUEST"
        assert payload["aps"]["interruption-level"] == "time-sensitive"

        assert payload["type"] == "request_expiring_soon"
        assert payload["approval_request_id"] == "test-id"
        assert payload["tool_name"] == "create_issue"
        assert payload["minutes_remaining"] == 15

    def test_minutes_remaining_formatting(self):
        """Test different minute values are formatted correctly."""
        payload_1 = NotificationPayloadBuilder.request_expiring_soon(
            request_id="test-id", tool_name="create_issue", minutes_remaining=1
        )
        assert "expires in 1 minutes" in payload_1["aps"]["alert"]["body"]

        payload_30 = NotificationPayloadBuilder.request_expiring_soon(
            request_id="test-id", tool_name="create_issue", minutes_remaining=30
        )
        assert "expires in 30 minutes" in payload_30["aps"]["alert"]["body"]


class TestRequestExpiredPayload:
    """Test request_expired payload generation."""

    def test_basic_structure(self):
        """Test basic structure of expired request payload."""
        payload = NotificationPayloadBuilder.request_expired(
            request_id="test-id", tool_name="create_issue"
        )

        assert payload["aps"]["alert"]["title"] == "Request Expired"
        assert "Create Issue" in payload["aps"]["alert"]["subtitle"]
        assert payload["aps"]["alert"]["body"] == "An approval request has expired"
        assert payload["aps"]["sound"] == "default"
        assert payload["aps"]["badge"] == 0  # Clear badge

        assert payload["type"] == "request_expired"
        assert payload["approval_request_id"] == "test-id"
        assert payload["tool_name"] == "create_issue"

    def test_badge_cleared(self):
        """Test that badge is cleared (set to 0) for expired requests."""
        payload = NotificationPayloadBuilder.request_expired(
            request_id="test-id", tool_name="create_issue"
        )

        assert payload["aps"]["badge"] == 0


class TestRequestResolvedPayload:
    """Test request_resolved payload generation."""

    def test_approved_notification(self):
        """Test resolved payload for approved request."""
        payload = NotificationPayloadBuilder.request_resolved(
            request_id="test-id",
            tool_name="create_issue",
            resolved_by="john@example.com",
            decision="approved",
        )

        assert payload["aps"]["alert"]["title"] == "Request Resolved"
        assert "Create Issue" in payload["aps"]["alert"]["subtitle"]
        assert (
            "john@example.com approved this request" in payload["aps"]["alert"]["body"]
        )
        assert payload["aps"]["sound"] == "default"
        assert payload["aps"]["badge"] == 0

        assert payload["type"] == "request_resolved"
        assert payload["approval_request_id"] == "test-id"
        assert payload["tool_name"] == "create_issue"
        assert payload["resolved_by"] == "john@example.com"
        assert payload["decision"] == "approved"

    def test_declined_notification(self):
        """Test resolved payload for declined request."""
        payload = NotificationPayloadBuilder.request_resolved(
            request_id="test-id",
            tool_name="delete_database",
            resolved_by="admin@example.com",
            decision="declined",
        )

        assert (
            "admin@example.com declined this request" in payload["aps"]["alert"]["body"]
        )
        assert payload["decision"] == "declined"

    def test_badge_cleared_on_resolution(self):
        """Test that badge is cleared when request is resolved."""
        payload = NotificationPayloadBuilder.request_resolved(
            request_id="test-id",
            tool_name="create_issue",
            resolved_by="user@example.com",
            decision="approved",
        )

        assert payload["aps"]["badge"] == 0


class TestQuestionPayloads:
    """`ask_user` questions must be pushed as QUESTIONS, not approvals.

    Clients branch on `is_question` / the aps category to show option buttons
    and an inline dictated answer instead of Approve/Decline.
    """

    def _question_payload(self, options=None, allow_free_text=True):
        from preloop.services.push_notifications.notification_payloads import (
            NotificationPayloadBuilder,
        )

        return NotificationPayloadBuilder.new_approval_request(
            request_id="req-1",
            tool_name="ask_user",
            tool_args={
                "is_question": True,
                "question": "Which rollout color?",
                "options": options if options is not None else ["blue", "green"],
                "allow_free_text": allow_free_text,
            },
            summary="Which rollout color?",
        )

    def test_question_uses_compatible_category_and_title(self) -> None:
        payload = self._question_payload()
        assert payload["aps"]["category"] == "QUESTION_2_OPTIONS"
        assert payload["aps"]["alert"]["title"] == "Agent question"
        assert payload["aps"]["alert"]["body"] == "Which rollout color?"

    def test_question_carries_options_and_free_text_flag(self):
        payload = self._question_payload()
        assert payload["is_question"] is True
        assert payload["question_options"] == ["blue", "green"]
        assert payload["allow_free_text"] is True
        assert payload["type"] == "question"
        # Android/FCM reads the same fields from the data block.
        assert payload["data"]["question_options"] == ["blue", "green"]
        assert payload["data"]["is_question"] is True

    def test_quick_options_require_a_short_list(self) -> None:
        assert self._question_payload(["a"])["requires_open"] is False
        assert self._question_payload(["a", "b", "c", "d"])["requires_open"] is False
        assert (
            self._question_payload(["a", "b", "c", "d", "e"])["requires_open"] is True
        )

    @pytest.mark.parametrize("allow_free_text", [True, False])
    def test_question_without_options(self, allow_free_text: bool) -> None:
        """Only a question that accepts text offers an inline reply."""
        payload = self._question_payload([], allow_free_text=allow_free_text)
        assert payload["aps"]["category"] == "QUESTION_REQUEST"
        for fields in (payload, payload["data"]):
            assert fields["question_options"] == []
            assert fields["allow_free_text"] is allow_free_text
            assert fields["free_text_only"] is allow_free_text
            assert fields["requires_open"] is False

    @pytest.mark.parametrize("options", [[], ["Blue", "Green"]])
    def test_form_question_routes_to_the_authenticated_detail(
        self, options: list[str]
    ) -> None:
        """Form questions use the request page with or without choices."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="req-1",
            tool_name="ask_user",
            account_id="account-1",
            tool_args={
                "question": "Pick a team",
                "options": options,
                "input_schema": {"properties": {"team": {"type": "string"}}},
            },
        )
        assert payload["aps"]["category"] == "QUESTION_REQUEST"
        for fields in (payload, payload["data"]):
            assert fields["request_kind"] == "question"
            assert fields["account_id"] == "account-1"
            assert fields["request_path"] == "/console/approval/req-1"
            assert fields["has_answer_form"] is True
            assert fields["requires_open"] is True
            assert fields["free_text_only"] is False
            assert "input_schema" not in fields

    @pytest.mark.parametrize("options", [[], ["Blue", "Green"]])
    def test_question_with_items_requires_opening_the_request(
        self, options: list[str]
    ) -> None:
        """Items live on the detail page even when there is no input schema."""
        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="req-1",
            tool_name="ask_user",
            tool_args={
                "question": "What should we keep?",
                "options": options,
                "items": [{"id": "example", "title": "Example"}],
                "allow_free_text": True,
            },
        )
        assert payload["aps"]["category"] == "QUESTION_REQUEST"
        for fields in (payload, payload["data"]):
            assert fields["has_answer_form"] is False
            assert fields["requires_open"] is True
            assert fields["free_text_only"] is False
            assert "items" not in fields

    def test_free_text_disabled_is_reported(self):
        payload = self._question_payload(allow_free_text=False)
        assert payload["allow_free_text"] is False

    def test_approval_payload_unchanged(self):
        from preloop.services.push_notifications.notification_payloads import (
            NotificationPayloadBuilder,
        )

        payload = NotificationPayloadBuilder.new_approval_request(
            request_id="req-2",
            tool_name="Bash",
            tool_args={"command": "rm -rf /tmp/x"},
        )
        assert payload["aps"]["category"] == "APPROVAL_REQUEST"
        assert payload["aps"]["alert"]["title"] == "New Approval Request"
        assert payload["type"] == "new_approval_request"
        assert payload["request_path"] == "/console/approval/req-2"
        assert payload["data"]["request_path"] == payload["request_path"]
        assert "is_question" not in payload
        assert "question_options" not in payload
        assert "free_text_only" not in payload


def _large_runner_flow() -> dict:
    """A runner flow snapshot shaped like one with many repositories."""
    return {
        "runner": {
            "name": "Build runner",
            "device": {"hostname": "build.example.com", "os": "macOS"},
        },
        "scope": "this_run",
        "scope_label": "Approving allows this run only. " * 3,
        "harness": "Claude Code",
        "model": "model-x",
        "flow": {
            "id": "00000000-0000-0000-0000-000000000001",
            "name": "Daily review",
            "href": "https://app.example.com/console/flows/00000000",
        },
        "trigger": {"kind": "schedule", "label": "Scheduled run"},
        "repositories": [
            {"repository": f"https://example.com/org/repo-{i}.git", "branch": "main"}
            for i in range(12)
        ],
        "directory": "/home/jane/work/runner/workspaces/daily-review",
        "publication": {"can_push": True, "label": "Can push a branch"},
        "limits": {"timeout_seconds": 3600},
    }


def test_owner_consent_push_fits_apns_limit() -> None:
    """A large runner flow snapshot must not push the payload past 4 KB."""
    from preloop.services.push_notifications.notification_payloads import (
        APNS_MAX_PAYLOAD_BYTES,
        payload_size,
    )

    payload = NotificationPayloadBuilder.new_approval_request(
        request_id="00000000-0000-0000-0000-0000000000aa",
        tool_name="owner_consent",
        tool_args={"runner_id": "r", "execution_id": "e"},
        summary='Allow flow "Daily review" to run Claude Code on Build runner?',
        rule_context={"runner_flow": _large_runner_flow()},
    )

    assert payload_size(payload) < APNS_MAX_PAYLOAD_BYTES
    compact = payload["data"]["runner_flow"]
    assert compact["flow"]["name"] == "Daily review"
    assert compact["runner"] == {"name": "Build runner"}
    assert compact["harness"] == "Claude Code"
    assert "repositories" not in compact
    assert payload["approval_request_id"].endswith("aa")


def test_oversized_summary_is_clipped_to_budget() -> None:
    """Optional text is dropped or clipped rather than failing delivery."""
    from preloop.services.push_notifications.notification_payloads import (
        PUSH_PAYLOAD_BUDGET_BYTES,
        payload_size,
    )

    payload = NotificationPayloadBuilder.new_approval_request(
        request_id="00000000-0000-0000-0000-0000000000bb",
        tool_name="owner_consent",
        summary="x" * 6000,
    )

    assert payload_size(payload) <= PUSH_PAYLOAD_BUDGET_BYTES
    assert payload["type"] == "new_approval_request"
    assert payload["aps"]["alert"]["body"]


@pytest.mark.parametrize("count", [2, 100])
def test_oversized_question_options_require_opening_the_request(count: int) -> None:
    """ask_user pushes with many long options still fit the APNs limit."""
    from preloop.services.push_notifications.notification_payloads import (
        APNS_MAX_PAYLOAD_BYTES,
        payload_size,
    )

    options = [f"Option {i} " + "x" * 2000 for i in range(count)]
    payload = NotificationPayloadBuilder.new_approval_request(
        request_id="00000000-0000-0000-0000-0000000000cc",
        tool_name="ask_user",
        tool_args={"is_question": True, "question": "Pick one", "options": options},
    )

    assert payload_size(payload) < APNS_MAX_PAYLOAD_BYTES
    assert payload["aps"]["category"] == "QUESTION_REQUEST"
    for fields in (payload, payload["data"]):
        assert "question_options" not in fields
        assert fields["requires_open"] is True
        assert fields["is_question"] is True
        assert fields["allow_free_text"] is True
        assert fields["free_text_only"] is False


def test_fit_payload_terminates_when_text_cannot_shrink_enough() -> None:
    """Text at the floor does not spin; the fallback still fits the budget."""
    from preloop.services.push_notifications.notification_payloads import (
        _fit_payload,
        payload_size,
    )

    payload = {
        "aps": {"alert": {"title": "t" * 21, "subtitle": "s" * 21, "body": "b" * 25}},
        "approval_request_id": "00000000-0000-0000-0000-0000000000dd",
        "question": "q" * 3000,
        "data": {"title": "t" * 21, "body": "b" * 25, "question": "q" * 3000},
    }

    fitted = _fit_payload(payload, 1024)

    assert payload_size(fitted) <= 1024
    assert fitted["aps"]["alert"]["body"]
    assert fitted["approval_request_id"].endswith("dd")
