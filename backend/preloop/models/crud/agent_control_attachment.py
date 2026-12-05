"""CRUD operations for AgentControlAttachment."""

from datetime import datetime
from typing import List, Optional, Sequence
from uuid import UUID

from sqlalchemy.orm import Session, undefer

from ..models.agent_control_attachment import AgentControlAttachment
from .base import CRUDBase


class CRUDAgentControlAttachment(CRUDBase[AgentControlAttachment]):
    """CRUD operations for AgentControlAttachment."""

    def create_attachment(
        self,
        db: Session,
        *,
        account_id: UUID,
        managed_agent_id: UUID,
        created_by_user_id: Optional[UUID],
        filename: str,
        content_type: str,
        kind: str,
        data: bytes,
        expires_at: datetime,
    ) -> AgentControlAttachment:
        """Store one uploaded file.

        Args:
            db: Sync database session.
            account_id: Owning account.
            managed_agent_id: Agent the file is for.
            created_by_user_id: Uploader.
            filename: Original file name.
            content_type: Media type.
            kind: ``image`` or ``file``.
            data: File bytes.
            expires_at: When the file is dropped.

        Returns:
            The stored attachment.
        """
        row = AgentControlAttachment(
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            created_by_user_id=created_by_user_id,
            filename=filename,
            content_type=content_type,
            kind=kind,
            size=len(data),
            data=data,
            expires_at=expires_at,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    def get_live(
        self,
        db: Session,
        *,
        account_id: UUID,
        managed_agent_id: UUID,
        ids: Sequence[UUID],
        now: datetime,
        with_data: bool = False,
    ) -> List[AgentControlAttachment]:
        """Unexpired attachments of one agent among ``ids``.

        Args:
            db: Sync database session.
            account_id: Owning account.
            managed_agent_id: Agent the files must belong to.
            ids: Requested ids.
            now: Reference time (naive UTC).
            with_data: Load the bytes too.

        Returns:
            The matching rows, in no particular order.
        """
        if not ids:
            return []
        query = db.query(self.model).filter(
            self.model.account_id == account_id,
            self.model.managed_agent_id == managed_agent_id,
            self.model.id.in_(list(ids)),
            self.model.expires_at > now,
        )
        if with_data:
            query = query.options(undefer(self.model.data))
        return list(query.all())

    def delete_expired(self, db: Session, *, now: datetime) -> int:
        """Drop expired attachments.

        Args:
            db: Sync database session.
            now: Reference time (naive UTC).

        Returns:
            Rows deleted.
        """
        count = (
            db.query(self.model)
            .filter(self.model.expires_at <= now)
            .delete(synchronize_session=False)
        )
        db.commit()
        return int(count)


crud_agent_control_attachment = CRUDAgentControlAttachment(AgentControlAttachment)
