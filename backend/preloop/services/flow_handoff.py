"""Cooperative transfer of a live monitor at a transaction-free poll wait."""

import asyncio
from contextvars import ContextVar

# The pull loop supplies a worker-local event to its handler tasks. A signal in
# one pool must never interrupt another pool or an inline API execution.
worker_retiring: ContextVar[asyncio.Event | None] = ContextVar(
    "worker_retiring", default=None
)


class MonitorHandoff(asyncio.CancelledError):
    """The launching worker has already stored this agent's reference."""

    def __init__(self, reference: str) -> None:
        super().__init__("Flow monitor handed to a replacement worker")
        self.reference = reference


async def wait_for_poll(seconds: float, reference: str) -> None:
    """Yield ownership only between polls, never halfway through a side effect."""
    retiring = worker_retiring.get()
    if retiring is None:
        await asyncio.sleep(seconds)
        return
    try:
        await asyncio.wait_for(retiring.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        return
    raise MonitorHandoff(reference)
