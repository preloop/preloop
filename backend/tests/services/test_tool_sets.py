"""Security boundaries shared by tool-set discovery and execution."""

from uuid import UUID, uuid4

import pytest

from preloop.models.crud.tool_sets import ToolSurface


def test_upstream_identity_and_whole_server() -> None:
    """A same-named tool from another server must never inherit membership."""
    support, eng, other = (uuid4() for _ in range(3))
    surface = ToolSurface(
        True, False, frozenset({(support, None), (eng, "read"), (None, "ask_user")})
    )
    assert surface.allows(support, "added_later")
    assert surface.allows(eng, "read")
    assert surface.allows(None, "ask_user")
    assert not surface.allows(eng, "eng_read")
    assert not surface.allows(other, "read")
    assert not surface.allows(eng, "ask_user")
    assert not surface.allows(None, "read")


@pytest.mark.parametrize("server", [None, uuid4()])
def test_disabled_set_denies_every_member(server: UUID | None) -> None:
    """Disabling a bound set closes both explicit and implicit membership."""
    surface = ToolSurface(False, True, frozenset({(server, "read")}))
    assert not surface.allows(server, "read")
