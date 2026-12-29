"""Collect the jobs the scheduler registers, without running the scheduler."""

import asyncio
import signal
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

from pytest_mock import MockerFixture

#: Only a hung scheduler gets this far. Registration takes milliseconds, plus a
#: database read on another thread that a busy runner can hold up for seconds.
REGISTRATION_LIMIT_SECONDS = 60


async def registered_jobs(mocker: MockerFixture) -> dict[str, Any]:
    """Run the scheduler start-up to its end and return what it registered.

    The stop signal arrives as soon as the scheduler starts. The coroutine only
    looks at it after its last ``add_job``, so it returns by itself with every
    job registered, however long that took. A fixed sleep could end earlier.

    Args:
        mocker: Fixture that undoes the replaced connection and signal handlers.

    Returns:
        The ``add_job`` calls by job id, in registration order.
    """
    from preloop.sync.cli import scheduler_commands

    mocker.patch.object(
        scheduler_commands.event_bus_service, "connect", mocker.AsyncMock()
    )
    handlers: dict[int, Callable[[], None]] = {}

    def add_signal_handler(sig: int, callback: Callable[..., None], *args: Any) -> None:
        handlers[sig] = lambda: callback(*args)

    mocker.patch.object(
        asyncio.get_running_loop(), "add_signal_handler", add_signal_handler
    )
    scheduler = MagicMock()
    scheduler.start.side_effect = lambda: handlers[signal.SIGTERM]()
    await asyncio.wait_for(
        scheduler_commands.run_scheduler_async(scheduler, 60, MagicMock(), 1),
        timeout=REGISTRATION_LIMIT_SECONDS,
    )
    return {call.kwargs.get("id"): call for call in scheduler.add_job.call_args_list}
