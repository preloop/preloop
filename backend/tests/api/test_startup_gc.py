"""Full garbage collections must not walk the loaded application."""

import gc

from preloop.api import app as app_module
from preloop.api.loop_safety import exempt_startup_objects_from_gc


class _Node:
    """An object that can only be freed by the collector."""

    alive = 0

    def __init__(self) -> None:
        """Create a reference cycle."""
        self.cycle = self
        type(self).alive += 1

    def __del__(self) -> None:
        """Count the release."""
        type(self).alive -= 1


def test_startup_objects_leave_the_collector_and_later_ones_do_not() -> None:
    """What startup loaded is exempt; garbage made afterwards is still freed."""
    before = gc.get_freeze_count()
    loaded = [{"startup": index} for index in range(100)]
    _Node()  # Startup garbage is released, not kept for good.
    try:
        exempt_startup_objects_from_gc()
        assert gc.get_freeze_count() >= before + 100
        assert _Node.alive == 0
        assert not any(item is loaded for item in gc.get_objects())
        _Node()
        gc.collect()
        assert _Node.alive == 0
    finally:
        gc.unfreeze()


def test_app_module_binds_the_helper_for_lifespan() -> None:
    """Startup skips the call under test, so a missing import would not show."""
    assert app_module.exempt_startup_objects_from_gc is exempt_startup_objects_from_gc
