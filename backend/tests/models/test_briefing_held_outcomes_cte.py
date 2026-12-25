"""An anonymous CTE name embeds id(); the object with that id must stay alive."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import _anonymous_label
from sqlalchemy.sql.selectable import CTE

from preloop.models.crud import briefing_traffic
from preloop.models.crud import overview_pulse as pulse


def test_held_outcome_ctes_cannot_share_a_name_with_a_later_cte() -> None:
    """A CTE named after a freed temporary can collide and fail to compile."""
    end = datetime.now(UTC)
    window = pulse.resolve_window(end - timedelta(days=30), end, "day")
    read = SimpleNamespace(account=uuid.uuid4())
    held, resolved = briefing_traffic._held_outcomes(read, window)
    ctes = {
        id(el): el
        for el in visitors.iterate(select(held.c.id, resolved.c.status))
        if isinstance(el, CTE)
    }
    assert len(ctes) == 3
    for cte in ctes.values():
        if not isinstance(cte.name, _anonymous_label):
            continue
        root = cte
        while root._restates is not None:
            root = root._restates
        # "%(<id> anon)s": a name taken from a freed temporary can be handed
        # to the next CTE allocated at that address, in the same statement.
        assert cte.name.startswith(f"%({id(root)} "), cte.name
