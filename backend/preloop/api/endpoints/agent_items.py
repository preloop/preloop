"""Human items for the CLI's local MCP bridge (``/agents/items``).

Every route authenticates as the agent's runtime credential, the same bearer
``/agents/permission-check`` takes, and is refused for an account without
``meta_data.human_items_enabled``.
"""

from __future__ import annotations

import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, status

from preloop.schemas.human_items import (
    HumanItemConflict,
    HumanItemCreate,
    HumanItemExpireResult,
    HumanItemFiled,
    HumanItemList,
    HumanItemState,
    HumanItemTerminalAnswer,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agents/items", tags=["Human Items"])

#: Header that carries an item's one-time token on reads.
ITEM_TOKEN_HEADER = "X-Preloop-Item-Token"


def _not_implemented() -> HTTPException:
    return HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED)


@router.post("", response_model=HumanItemFiled, status_code=201)
async def file_item(
    payload: HumanItemCreate, authorization: Optional[str] = Header(None)
) -> HumanItemFiled:
    """File a human item without blocking and return its one-time token."""
    raise _not_implemented()


@router.get("", response_model=HumanItemList)
async def list_items(
    status_filter: Optional[str] = Query(None, alias="status"),
    repo_key: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
) -> HumanItemList:
    """Open and answered-not-picked-up items for the credential's user."""
    raise _not_implemented()


@router.post("/expire", response_model=HumanItemExpireResult)
async def expire_items(
    authorization: Optional[str] = Header(None),
) -> HumanItemExpireResult:
    """Apply defaults and holds to the caller's past-due items."""
    raise _not_implemented()


@router.get("/{item_id}", response_model=HumanItemState)
async def get_item(
    item_id: UUID,
    authorization: Optional[str] = Header(None),
    item_token: Optional[str] = Header(None, alias=ITEM_TOKEN_HEADER),
) -> HumanItemState:
    """Status of one item, and the answer once decided."""
    raise _not_implemented()


@router.post(
    "/{item_id}/terminal-answer",
    response_model=HumanItemState,
    responses={409: {"model": HumanItemConflict}},
)
async def terminal_answer(
    item_id: UUID,
    payload: HumanItemTerminalAnswer,
    authorization: Optional[str] = Header(None),
) -> HumanItemState:
    """Answer from the terminal dialog; first answer wins."""
    raise _not_implemented()


@router.post("/{item_id}/ack", response_model=HumanItemState)
async def ack_item(
    item_id: UUID, authorization: Optional[str] = Header(None)
) -> HumanItemState:
    """Record that a session picked the answer up. Idempotent."""
    raise _not_implemented()
