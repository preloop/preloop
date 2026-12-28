"""Owner-bound, append-only Code Mode definitions separate from public flows."""

from uuid import UUID

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from preloop.models.db.encrypted_types import EncryptedText

from .base import Base


class MCPCodeFlowVersion(Base):
    """One encrypted definition, never an execution or a credential."""

    __tablename__ = "mcp_code_flow_version"
    __table_args__ = (UniqueConstraint("flow_id", "version"),)

    flow_id: Mapped[UUID] = mapped_column(ForeignKey("flow.id", ondelete="CASCADE"))
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    version: Mapped[int]
    definition: Mapped[str] = mapped_column(EncryptedText())
