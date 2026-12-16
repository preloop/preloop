"""Request and response shapes of scoped work selections (console work-02)."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, Union
from uuid import UUID

from pydantic import BaseModel, Field

SelectionKind = Literal["run", "flow", "runner"]
SelectionAction = Literal["stop", "pause", "resume", "retire", "restore"]


class SelectionIdsScope(BaseModel):
    """Explicit targets."""

    type: Literal["ids"]
    ids: List[UUID] = Field(default_factory=list, max_length=10000)


class SelectionGroup(BaseModel):
    """One group of a grouped list."""

    by: str
    key: str


class SelectionQueryScope(BaseModel):
    """Every target the list filters (and optional group) match."""

    type: Literal["query"]
    filters: Dict[str, Any] = Field(default_factory=dict)
    group: Optional[SelectionGroup] = None
    as_of: Optional[datetime] = None


class SelectionPreviewRequest(BaseModel):
    """What to act on and how."""

    kind: SelectionKind
    action: SelectionAction
    scope: Union[SelectionIdsScope, SelectionQueryScope] = Field(
        discriminator="type"
    )
    exclude_ids: List[UUID] = Field(default_factory=list, max_length=10000)


class SelectionItem(BaseModel):
    """One frozen target and its current outcome."""

    target_id: UUID
    name: Optional[str] = None
    subject: Optional[str] = None
    outcome: str
    reason: Optional[str] = None


class SelectionPreview(BaseModel):
    """A frozen selection and the first page of its items."""

    id: UUID
    kind: str
    action: str
    expires_at: datetime
    query_hash: str
    eligible_count: int
    already_count: int
    blocked_count: int
    changed_count: int
    items_preview: List[SelectionItem]
    next_cursor: Optional[str] = None


class SelectionItemPage(BaseModel):
    """A page of selection items."""

    items: List[SelectionItem]
    next_cursor: Optional[str] = None


class SelectionApplyRequest(BaseModel):
    """Apply with a caller-chosen key; the same key replays the receipts."""

    idempotency_key: str = Field(min_length=1, max_length=200)


class SelectionCounts(BaseModel):
    """Item counts by outcome."""

    eligible: int = 0
    applied: int = 0
    already: int = 0
    changed: int = 0
    failed: int = 0
    rejected: int = 0
    blocked: int = 0


class SelectionProgress(BaseModel):
    """A selection's state and counts."""

    id: UUID
    kind: str
    action: str
    state: Literal["previewed", "applying", "applied", "expired"]
    counts: SelectionCounts
    expires_at: datetime
