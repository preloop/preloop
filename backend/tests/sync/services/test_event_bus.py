import asyncio
import json
import logging
from unittest.mock import AsyncMock, Mock, patch

import pytest
from nats.aio.errors import ErrTimeout
from nats.aio.subscription import Subscription
from nats.errors import SlowConsumerError
from nats.js.errors import APIError
from tenacity import wait_none

from preloop.sync.services.event_bus import EventBus


@pytest.fixture
def event_bus():
    """Provides an EventBus instance for testing."""
    bus = EventBus()
    # Mock settings for the test environment
    bus.nats_url = "nats://test-server:4222"
    return bus


@pytest.mark.asyncio
async def test_slow_consumer_logs_safe_subscription_metadata(
    event_bus: EventBus, caplog: pytest.LogCaptureFixture
) -> None:
    """Derive family from the subscription and keep identifier values private."""
    subscription = Mock(
        spec=Subscription,
        subject="flow-updates.*",
        queue="log-persisters",
        pending_msgs=7,
        pending_bytes=51,
    )
    await event_bus._error_cb(
        SlowConsumerError("flow-updates.example-id", "example-reply", 17, subscription)
    )
    subscription = Mock(
        spec=Subscription,
        subject="example-subscription",
        queue="example-queue",
        pending_msgs=4,
        pending_bytes=32,
    )
    await event_bus._error_cb(
        SlowConsumerError("flow-updates.example-id", "example-reply", 18, subscription)
    )

    assert caplog.messages == [
        "NATS client error: SlowConsumerError consumer_family=flow_log_persistence "
        "pending_msgs=7 pending_bytes=51",
        "NATS client error: SlowConsumerError consumer_family=unknown "
        "pending_msgs=4 pending_bytes=32",
    ]
    assert all(record.levelno == logging.ERROR for record in caplog.records)


@pytest.mark.asyncio
async def test_slow_consumer_reports_repeats_per_family_across_clients(
    event_bus: EventBus, caplog: pytest.LogCaptureFixture
) -> None:
    """Report each family's burst on the timer, even if traffic stops."""
    loop = asyncio.get_running_loop()
    subscription = Mock(
        spec=Subscription,
        subject="flow-updates.example-first",
        queue="",
        pending_msgs=8,
        pending_bytes=30,
    )
    error = SlowConsumerError("flow-updates.example-first", "", 1, subscription)
    other_bus = EventBus()

    with patch.object(loop, "call_later") as call_later:
        await event_bus._error_cb(error)
        subscription.subject = "flow-updates.example-second"
        subscription.pending_msgs = 7
        subscription.pending_bytes = 12
        await other_bus._error_cb(error)
        subscription.pending_msgs = 6
        subscription.pending_bytes = 24
        await other_bus._error_cb(error)
        subscription.subject = "auth.revoked"
        await event_bus._error_cb(error)

        assert call_later.call_count == 2
        assert len(caplog.messages) == 2
        interval, report, *args = call_later.call_args_list[0].args
        assert interval == 60.0
        report(*args)

        assert caplog.messages == [
            "NATS client error: SlowConsumerError consumer_family=flow_execution_updates "
            "pending_msgs=8 pending_bytes=30",
            "NATS client error: SlowConsumerError consumer_family=auth_revocations "
            "pending_msgs=6 pending_bytes=24",
            "NATS client error: SlowConsumerError consumer_family=flow_execution_updates "
            "suppressed=2 peak_pending_msgs=8 peak_pending_bytes=30",
        ]
        _, report, *args = call_later.call_args.args
        report(*args)  # Expire the idle cooldown without logging.
        subscription.subject = "flow-updates.example-third"
        await event_bus._error_cb(error)
        assert len(caplog.messages) == 4
        assert call_later.call_count == 4


@pytest.mark.asyncio
async def test_recovered_overflow_warns_without_hiding_a_later_error(
    event_bus: EventBus, caplog: pytest.LogCaptureFixture
) -> None:
    """Only an overflow its owner repairs is a warning, repeats included."""
    loop = asyncio.get_running_loop()
    subscription = Mock(
        spec=Subscription,
        subject="flow-updates.*",
        queue="",
        pending_msgs=8,
        pending_bytes=30,
    )
    error = SlowConsumerError("flow-updates.example-id", "", 1, subscription)
    event_bus.recover_overflow = Mock(side_effect=[True, True, False])
    broadcaster = EventBus()

    with patch.object(loop, "call_later") as call_later:
        await event_bus._error_cb(error)
        await event_bus._error_cb(error)
        _, report, *args = call_later.call_args.args
        report(*args)
        # The same subject elsewhere has no recovery and reports at once.
        await broadcaster._error_cb(error)
        # A repair that could not be arranged counts for the plain family.
        await event_bus._error_cb(error)
        _, report, *args = call_later.call_args.args
        report(*args)

    assert [
        (row.levelno, row.getMessage().split("consumer_family=")[1].split()[0])
        for row in caplog.records
    ] == [
        (logging.WARNING, "flow_lifecycle"),
        (logging.WARNING, "flow_lifecycle"),
        (logging.ERROR, "flow_updates"),
        (logging.ERROR, "flow_updates"),
    ]


@pytest.mark.asyncio
async def test_other_client_errors_keep_the_existing_error_signal(
    event_bus: EventBus, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep distinct client failures visible without rendering error text."""
    for _ in range(2):
        await event_bus._error_cb(RuntimeError("synthetic details"))

    assert caplog.messages == ["NATS client error: RuntimeError"] * 2
    assert all(record.levelno == logging.ERROR for record in caplog.records)


@pytest.mark.asyncio
async def test_transient_publish_failure_retries_until_actual_ack(
    event_bus: EventBus,
) -> None:
    ack = Mock(stream="tasks", seq=1)
    event_bus.js = AsyncMock()
    event_bus.js.publish.side_effect = [ErrTimeout(), ErrTimeout(), ack]
    publish = event_bus.publish_task.retry_with(wait=wait_none())
    assert await publish(event_bus, "process_webhook_event") is ack
    assert event_bus.js.publish.await_count == 3


@pytest.mark.asyncio
async def test_transient_publish_failure_is_bounded_and_not_silently_successful(
    event_bus: EventBus,
) -> None:
    event_bus.js = AsyncMock()
    event_bus.js.publish.side_effect = ErrTimeout()
    publish = event_bus.publish_task.retry_with(wait=wait_none())
    with pytest.raises(ErrTimeout):
        await publish(event_bus, "process_webhook_event")
    assert event_bus.js.publish.await_count == 3


@pytest.mark.asyncio
@patch("preloop.sync.services.event_bus.nats.connect")
async def test_publish_task_success(mock_nats_connect, event_bus: EventBus):
    """
    Tests that a task is successfully published with the correct payload format.
    """
    # Arrange
    mock_nc = AsyncMock()
    mock_js = AsyncMock()
    mock_ack = AsyncMock()
    mock_ack.stream = "tasks"
    mock_ack.seq = 1

    # Configure the mock connect to return our NATS client mock
    mock_nats_connect.return_value = mock_nc

    # Configure jetstream() to be a regular method returning the jetstream mock
    mock_nc.jetstream = Mock(return_value=mock_js)

    # Mock stream interaction
    mock_js.stream_info.side_effect = APIError(err_code=10059)  # Stream not found
    mock_js.add_stream = AsyncMock()

    # Configure the async method on the jetstream mock
    mock_js.publish.return_value = mock_ack

    # Connect the publisher, which should now use our mocks
    await event_bus.connect()

    # Act
    task_name = "my_test_function"
    task_args = [1, "hello"]
    task_kwargs = {"test": True}

    result_ack = await event_bus.publish_task(task_name, *task_args, **task_kwargs)

    # Assert
    mock_js.publish.assert_called_once()
    assert mock_js.publish.call_args.kwargs == {}
    call_args = mock_js.publish.call_args

    # Check subject and payload
    assert call_args.args[0] == f"preloop.sync.tasks.{task_name}"
    payload = json.loads(call_args.args[1].decode("utf-8"))

    assert payload["function"] == task_name
    assert payload["args"] == task_args
    assert payload["kwargs"] == task_kwargs

    assert result_ack is not None
    assert result_ack.stream == "tasks"
    assert result_ack.seq == 1


@pytest.mark.asyncio
@patch("preloop.sync.services.event_bus.nats.connect")
async def test_publish_task_reconnects_if_not_connected(
    mock_nats_connect, event_bus: EventBus
):
    """
    Tests that the publisher attempts to reconnect if publish is called without a connection.
    """
    # Arrange
    # Publisher is not connected initially
    assert event_bus.js is None

    # Set up mocks for a successful connection on the second attempt
    mock_nc = AsyncMock()
    mock_js = AsyncMock()
    mock_ack = AsyncMock()
    mock_ack.stream = "tasks"
    mock_ack.seq = 1
    mock_nats_connect.return_value = mock_nc
    mock_nc.jetstream = Mock(return_value=mock_js)
    mock_js.publish.return_value = mock_ack

    # Act
    result = await event_bus.publish_task("some_task")

    # Assert
    mock_nats_connect.assert_called_once()  # Should be called inside publish_task
    mock_js.stream_info.side_effect = APIError(err_code=10059)
    mock_js.publish.assert_called_once_with(
        "preloop.sync.tasks.some_task",
        b'{"function": "some_task", "args": [], "kwargs": {}}',
    )
    assert result is not None


@pytest.mark.asyncio
@patch("preloop.sync.services.event_bus.nats.connect")
async def test_publish_task_handles_publish_failure(
    mock_nats_connect, event_bus: EventBus
):
    """
    Tests that a failure during the publish call is handled gracefully.
    """
    # Arrange
    mock_nc = AsyncMock()
    mock_js = AsyncMock()
    mock_nats_connect.return_value = mock_nc
    mock_nc.jetstream = Mock(return_value=mock_js)

    # Configure publish to raise an exception
    mock_js.publish.side_effect = Exception("NATS publish error")
    mock_js.stream_info.side_effect = APIError(err_code=10059)

    await event_bus.connect()

    # Act
    result = await event_bus.publish_task("failing_task")

    # Assert
    assert result is None
    mock_js.publish.assert_called_once()


@pytest.mark.asyncio
@patch("preloop.sync.services.event_bus.nats.connect")
async def test_connect_when_already_connected(mock_nats_connect, event_bus: EventBus):
    """
    Tests that connect() does not try to reconnect if already connected.
    """
    # Arrange
    mock_nc = AsyncMock()
    mock_nc.is_connected = True
    event_bus.nc = mock_nc

    # Act
    await event_bus.connect()

    # Assert
    mock_nats_connect.assert_not_called()


@pytest.mark.asyncio
@patch("preloop.sync.services.event_bus.nats.connect")
async def test_connect_handles_connection_failure(
    mock_nats_connect, event_bus: EventBus
):
    """
    Tests that a failure during connection is handled gracefully.
    """
    # Arrange
    mock_nats_connect.side_effect = Exception("NATS connection error")

    # Act
    await event_bus.connect()

    # Assert
    assert event_bus.nc is None
    assert event_bus.js is None


@pytest.mark.asyncio
@patch("preloop.sync.services.event_bus.nats.connect")
async def test_connect_updates_stream_with_different_subjects(
    mock_nats_connect, event_bus: EventBus
):
    """
    Tests that connect() updates the stream if it exists with different subjects.
    """
    # Arrange
    mock_nc = AsyncMock()
    mock_js = AsyncMock()
    mock_nats_connect.return_value = mock_nc
    mock_nc.jetstream = Mock(return_value=mock_js)

    # Mock stream_info to return a stream with different subjects
    mock_stream_info = Mock()
    mock_stream_info.config.retention = "workqueue"
    mock_stream_info.config.subjects = ["old.subject"]
    mock_js.stream_info.return_value = mock_stream_info

    mock_js.update_stream = AsyncMock()

    # Act
    await event_bus.connect()

    # Assert
    mock_js.update_stream.assert_called_once()


@pytest.mark.asyncio
async def test_close_connection(event_bus: EventBus):
    """
    Tests that the close() method drains the NATS connection.
    """
    # Arrange
    mock_nc = AsyncMock()
    mock_nc.is_closed = False
    event_bus.nc = mock_nc

    # Act
    await event_bus.close()

    # Assert
    mock_nc.drain.assert_called_once()
    assert event_bus.nc is None
    assert event_bus.js is None


@pytest.mark.asyncio
async def test_execute_flow_publish_sets_nats_msg_id(event_bus: EventBus):
    """Reaper republish of the same execution collapses in the 2m duplicate window."""
    event_bus.js = AsyncMock()
    ack = Mock(stream="tasks", seq=2)
    event_bus.js.publish.return_value = ack
    execution_id = "11111111-2222-3333-4444-555555555555"

    result = await event_bus.publish_task("execute_flow", execution_id=execution_id)

    assert result is ack
    headers = event_bus.js.publish.call_args.kwargs["headers"]
    assert headers["Nats-Msg-Id"] == f"execute_flow:{execution_id}"


@pytest.mark.asyncio
async def test_resume_flow_publish_sets_nats_msg_id(event_bus: EventBus):
    event_bus.js = AsyncMock()
    ack = Mock(stream="tasks", seq=3)
    event_bus.js.publish.return_value = ack
    execution_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    await event_bus.publish_task("resume_flow_execution", execution_id=execution_id)

    headers = event_bus.js.publish.call_args.kwargs["headers"]
    assert headers["Nats-Msg-Id"] == f"resume_flow_execution:{execution_id}"
