"""First-save tracking for drafts made from a preset."""

import pytest
from sqlalchemy.orm import Session

from preloop.models import schemas
from preloop.models.crud import crud_flow
from preloop.services.flow_presets_service import initialize_preset_tracking
from preloop.utils.hashing import compute_content_hash

_TEMPLATE = "Check examples. {{flow.review_instructions}}"


@pytest.mark.parametrize(
    ("template", "instructions", "client_flag", "customized"),
    [
        (_TEMPLATE, None, False, False),
        (_TEMPLATE, None, True, False),
        (_TEMPLATE, "Check spelling.", False, False),
        (_TEMPLATE + "\nCheck links.", None, False, True),
        (_TEMPLATE + " ", None, False, True),
        ("", None, False, True),
    ],
    ids=["unchanged", "stale-flag", "instructions", "edited", "whitespace", "cleared"],
)
def test_first_save_tracks_the_submitted_template(
    db_session: Session,
    template: str,
    instructions: str | None,
    client_flag: bool,
    customized: bool,
) -> None:
    """Keep the original baseline even when the draft was edited before save."""
    preset = crud_flow.create(
        db_session,
        flow_in=schemas.FlowCreate(
            name="Example preset",
            prompt_template=_TEMPLATE,
            agent_config={},
            is_preset=True,
            is_enabled=False,
        ),
        commit=False,
    )
    draft = schemas.FlowCreate(
        name="Draft",
        agent_config={},
        is_enabled=False,
        source_preset_id=preset.id,
        prompt_template=template,
        review_instructions=instructions,
        prompt_customized=client_flag,
        source_prompt_hash="client value",
        source_tools_hash="client value",
        preset_update_available=True,
    )

    initialize_preset_tracking(draft, preset)
    created = crud_flow.create(db_session, flow_in=draft, commit=False)
    saved = crud_flow.get(db_session, id=created.id, refresh=True)

    assert saved is not None
    assert saved.prompt_template == template
    assert saved.review_instructions == instructions
    assert saved.source_preset_id == preset.id
    assert saved.source_prompt_hash == compute_content_hash(_TEMPLATE)
    assert saved.prompt_customized is customized
    assert saved.preset_update_available is False
    assert saved.source_tools_hash == compute_content_hash([])
    assert saved.tools_customized is False
