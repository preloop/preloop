"""The names of the worker Inbox that an enterprise plugin imports."""

import inspect

from preloop.services import worker_inbox
from preloop.services.worker_inbox import failure_words, visible_rows


def test_names_an_enterprise_plugin_depends_on() -> None:
    """A rename or a new required argument breaks the worker push plugin."""
    assert list(inspect.signature(failure_words).parameters) == [
        "spawn",
        "outcome",
        "state",
    ]
    assert list(inspect.signature(visible_rows).parameters) == ["db", "user", "rows"]
    for name in (failure_words, visible_rows):
        assert "enterprise plugin depends on it" in (name.__doc__ or "")


def test_the_earlier_names_still_work() -> None:
    """An enterprise plugin may still import the names with the underscore."""
    assert worker_inbox._failure_words is failure_words
    assert worker_inbox._visible_rows is visible_rows


def test_worker_context_names_a_task_once() -> None:
    """An alias copied from the task should not repeat it."""
    from preloop.models import models

    spawn = models.SessionSpawn(alias="Check release", task="Check release")
    assert worker_inbox._where(spawn, None, worker=True) == "Check release"
