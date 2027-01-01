"""CRUD operations for ApprovalWorkflow model."""

import re
from datetime import datetime, timedelta
from typing import Any, Collection, Dict, List, Optional, Set, Union
from uuid import UUID, uuid4, uuid5

from sqlalchemy import String, and_, cast, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, aliased
from sqlalchemy.future import select


from .. import models
from ..models.security_maintenance import SecurityMaintenanceRelease
from ..schemas.tool_configuration import ApprovalWorkflowCreate, ApprovalWorkflowUpdate
from .base import CRUDBase

from preloop.route_fields import LEGACY_DEFAULT


MEMBER_RULE = "member_rule"
MEMBER_LABEL = "The member this rule applies to"


#: A route made for one question to an owner carries this name and its own id.
CONSENT_ROUTE = "Owner consent "


def generated_consent_route(account_id: UUID | str) -> Any:
    """Match a one-question route that nothing in the account uses since.

    A tool, a rule, another route, a webhook, a maintenance setting, or an
    agent, flow or member setting (kept as JSON on the account) may name it.
    """
    flow = models.ApprovalWorkflow
    other = aliased(flow)
    return and_(
        flow.name.op("~")(f"^{CONSENT_ROUTE}[0-9a-f-]{{36}}$"),
        flow.is_default.is_not(True),
        *(
            ~select(user.id).where(user.approval_workflow_id == flow.id).exists()
            for user in (
                models.ToolConfiguration,
                models.ToolAccessRule,
                models.WebhookEndpoint,
                SecurityMaintenanceRelease,
            )
        ),
        ~select(other.id)
        .where(
            other.account_id == account_id,
            other.escalation_workflow_id == flow.id,
        )
        .exists(),
        cast(flow.id, String).not_in(
            select(
                func.unnest(
                    func.regexp_matches(
                        cast(models.Account.meta_data, String),
                        "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
                        "g",
                    )
                )
            ).where(models.Account.id == account_id)
        ),
    )


def expired_by_route(db: Session, account_id: UUID) -> dict[UUID, int]:
    """Count unanswered expirations in the last 30 days using the status index."""
    row = models.ApprovalRequest
    return dict(
        db.execute(
            select(row.approval_workflow_id, func.count())
            .where(
                row.account_id == account_id,
                row.status == "expired",
                row.requested_at >= datetime.utcnow() - timedelta(days=30),
                or_(
                    row.responses.is_(None),
                    func.jsonb_typeof(row.responses) == "null",
                    row.responses == [],
                ),
            )
            .group_by(row.approval_workflow_id)
        ).all()
    )


def workflow_label(workflow: models.ApprovalWorkflow) -> str:
    """Return a readable destination in request details and previews."""
    return (
        MEMBER_LABEL
        if getattr(workflow, "workflow_type", None) == MEMBER_RULE
        else workflow.name
    )


def member_route_id(account_id: UUID, member_id: UUID) -> UUID:
    """Bind the internal delivery route to exactly one account membership."""
    return uuid5(account_id, f"member-rule/{member_id}")


def member_route(account_id: UUID, member_id: UUID) -> models.ApprovalWorkflow:
    """Build the same single-recipient destination for preview and delivery."""
    return models.ApprovalWorkflow(
        id=member_route_id(account_id, member_id),
        account_id=account_id,
        name=MEMBER_LABEL,
        workflow_type=MEMBER_RULE,
        approval_type="standard",
        approval_mode="standard",
        approver_user_ids=[member_id],
        approvals_required=1,
        timeout_seconds=None,
        timeout_decision="decline",
        is_default=False,
    )


def stage_member_route(db: Session, account_id: UUID, member_id: UUID) -> None:
    """Persist only on apply, under the rule writer's existing account lock.

    Approval requests require a workflow foreign key. Keep it stable for past
    decisions even after the last rule using this destination is removed.
    """
    route = member_route(account_id, member_id)
    existing = db.get(models.ApprovalWorkflow, route.id)
    if existing is None:
        # The public label can also be the name of a user-created workflow.
        # Use a unique storage name without exposing a membership identifier.
        route.name = f"Member approval {uuid4()}"
        db.add(route)
        db.flush()
    elif (
        existing.account_id != account_id
        or existing.workflow_type != MEMBER_RULE
        or existing.approver_user_ids != [member_id]
        or existing.approver_team_ids
        or existing.is_default
    ):
        raise ValueError("The member approval destination changed.")


class CRUDApprovalWorkflow(CRUDBase[models.ApprovalWorkflow]):
    """CRUD operations for ApprovalWorkflow model."""

    def __init__(self):
        """Initialize with the ApprovalWorkflow model."""
        super().__init__(model=models.ApprovalWorkflow)

    def get(
        self, db: Session, id: UUID, account_id: str, *, include_member: bool = False
    ) -> Optional[models.ApprovalWorkflow]:
        """Retrieve a reusable workflow, or an existing request’s private route.

        Args:
            db: The database session.
            id: The ID of the approval workflow to retrieve.
            account_id: The ID of the account associated with the workflow.
            include_member: Include internal destinations for delivery and status.

        Returns:
            The approval workflow object if found, otherwise None.
        """
        query = db.query(self.model).filter(
            self.model.id == id, self.model.account_id == account_id
        )
        if not include_member:
            query = query.filter(self.model.workflow_type != MEMBER_RULE)
        return query.first()

    def preview_reference(
        self, db: Session, account_id: str | UUID, *, name: str | None = None
    ) -> Optional[models.ApprovalWorkflow]:
        """Resolve the same default or named route without delivery credentials."""
        from sqlalchemy.orm import load_only

        flow = self.model
        return db.scalar(
            select(flow)
            .options(load_only(flow.id, flow.name, raiseload=True))
            .where(
                flow.account_id == account_id,
                flow.workflow_type != MEMBER_RULE,
                flow.is_default
                if name in (None, LEGACY_DEFAULT)
                else flow.name == name,
            )
            .limit(1)
        )

    def get_by_name(
        self, db: Session, account_id: str, name: str
    ) -> Optional[models.ApprovalWorkflow]:
        """Retrieve an approval workflow by name and account.

        Args:
            db: The database session.
            account_id: The ID of the account.
            name: The name of the approval workflow.

        Returns:
            The approval workflow object if found, otherwise None.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.is_default
                if name == LEGACY_DEFAULT
                else self.model.name == name,
                self.model.workflow_type != MEMBER_RULE,
            )
            .first()
        )

    def get_multi_by_account(
        self,
        db: Session,
        account_id: str,
        skip: int = 0,
        limit: Optional[int] = 100,
        *,
        include_generated: bool = True,
    ) -> List[models.ApprovalWorkflow]:
        """Retrieve approval workflows for a specific account.

        Args:
            db: The database session.
            account_id: The ID of the account.
            skip: Number of records to skip.
            limit: Maximum number of records to return; ``None`` returns all.
            include_generated: Also return the routes made for one owner
                question each.

        Returns:
            List of approval workflow objects.
        """
        query = db.query(self.model).filter(
            self.model.account_id == account_id,
            self.model.workflow_type != MEMBER_RULE,
        )
        if not include_generated:
            query = query.filter(~generated_consent_route(account_id))
        return query.offset(skip).limit(limit).all()

    def get_names_by_account(self, db: Session, account_id: str) -> Set[str]:
        """Return the names of every approval workflow in an account.

        Unpaginated on purpose: reference validation needs every name, and
        ``get_multi_by_account`` caps results at its page size.
        """
        rows = (
            db.query(self.model.name, self.model.is_default)
            .filter(
                self.model.account_id == account_id,
                self.model.workflow_type != MEMBER_RULE,
            )
            .all()
        )
        names = {name for name, _ in rows if name != LEGACY_DEFAULT}
        if any(default for _, default in rows):
            names.add(LEGACY_DEFAULT)
        return names

    def get_default(
        self, db: Session, account_id: str
    ) -> Optional[models.ApprovalWorkflow]:
        """Retrieve the default approval workflow for an account.

        Args:
            db: The database session.
            account_id: The ID of the account.

        Returns:
            The default approval workflow if found, otherwise None.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.is_default,
            )
            .first()
        )

    def find_legacy_default_workflows(self, db: Session) -> List[UUID]:
        """Return ``account_id``s whose default workflow needs repair.

        A default workflow is considered "legacy" / broken when it either:

        * was created with ``approval_type="manual"`` (the older synonym
          for the in-UI human-approval flow that the dialog dropdown can
          no longer render — the type field appears blank), or
        * has no ``approver_user_ids`` *and* no ``approver_team_ids`` —
          which makes any approval request routed through it impossible
          to act on.

        The startup repair pass uses this to find accounts that still
        carry pre-fix data and heal them on boot.
        """
        rows = (
            db.query(self.model.account_id)
            .filter(
                self.model.is_default.is_(True),
                (
                    (self.model.approval_type == "manual")
                    | (
                        (
                            (self.model.approver_user_ids.is_(None))
                            | (self.model.approver_user_ids == [])
                        )
                        & (
                            (self.model.approver_team_ids.is_(None))
                            | (self.model.approver_team_ids == [])
                        )
                    )
                ),
            )
            .all()
        )
        return [row[0] for row in rows]

    def find_accounts_missing_workflows(self, db: Session) -> List[UUID]:
        """Return active ``account_id``s that have no approval workflows at all.

        Every account is expected to get a default workflow seeded at signup,
        but that seeding runs as a background task and can fail (deploy
        restart, transient DB error). The startup repair pass uses this to
        find such accounts and seed the default workflow retroactively so
        approval requests always have a workflow (and approver) to route to.
        """
        rows = (
            db.query(models.Account.id)
            .outerjoin(
                self.model,
                (self.model.account_id == models.Account.id)
                & (self.model.workflow_type != MEMBER_RULE),
            )
            .filter(
                models.Account.is_active.is_(True),
                self.model.id.is_(None),
            )
            .all()
        )
        return [row[0] for row in rows]

    def find_startup_repair_targets(self, db: Session) -> tuple[List[UUID], List[UUID]]:
        """Return ``(legacy_default_ids, missing_workflow_ids)`` in one DB pass.

        Combines :meth:`find_legacy_default_workflows` and
        :meth:`find_accounts_missing_workflows` via ``UNION ALL`` so the
        startup repair scan pays one round-trip instead of two.
        """
        from sqlalchemy import literal

        broken_q = db.query(
            literal("broken").label("kind"),
            self.model.account_id.label("account_id"),
        ).filter(
            self.model.is_default.is_(True),
            (
                (self.model.approval_type == "manual")
                | (
                    (
                        (self.model.approver_user_ids.is_(None))
                        | (self.model.approver_user_ids == [])
                    )
                    & (
                        (self.model.approver_team_ids.is_(None))
                        | (self.model.approver_team_ids == [])
                    )
                )
            ),
        )
        missing_q = (
            db.query(
                literal("missing").label("kind"),
                models.Account.id.label("account_id"),
            )
            .outerjoin(
                self.model,
                (self.model.account_id == models.Account.id)
                & (self.model.workflow_type != MEMBER_RULE),
            )
            .filter(
                models.Account.is_active.is_(True),
                self.model.id.is_(None),
            )
        )
        broken: List[UUID] = []
        missing: List[UUID] = []
        for kind, account_id in broken_q.union_all(missing_q).all():
            if kind == "broken":
                broken.append(account_id)
            else:
                missing.append(account_id)
        return broken, missing

    def resolve_import_recipients(
        self,
        db: Session,
        *,
        account_id: str,
        data: Dict[str, Any],
        existing: Optional[models.ApprovalWorkflow] = None,
        actor_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resolve YAML names within the account before any import mutation."""
        resolved: Dict[str, Any] = {}
        for source, target, model, name_field in (
            ("approver_users", "approver_user_ids", models.User, models.User.username),
            ("approver_teams", "approver_team_ids", models.Team, models.Team.name),
            (
                "escalation_users",
                "escalation_user_ids",
                models.User,
                models.User.username,
            ),
            ("escalation_teams", "escalation_team_ids", models.Team, models.Team.name),
        ):
            names = data.get(source)
            if names is None:
                resolved[target] = list(getattr(existing, target, None) or [])
                continue
            rows = (
                db.query(model.id, name_field)
                .filter(model.account_id == account_id, name_field.in_(names))
                .all()
            )
            by_name = {name: str(identifier) for identifier, name in rows}
            missing = set(names) - by_name.keys()
            if missing:
                raise ValueError(
                    f"Unknown account {source}: {', '.join(sorted(missing))}"
                )
            resolved[target] = list(dict.fromkeys(by_name[name] for name in names))
        if data.get("approval_type", "standard") == "standard" and not (
            resolved["approver_user_ids"] or resolved["approver_team_ids"]
        ):
            if actor_id is None:
                account = (
                    db.query(models.Account)
                    .filter(models.Account.id == account_id)
                    .one()
                )
                actor_id = (
                    str(account.primary_user_id) if account.primary_user_id else None
                )
            if actor_id is None:
                raise ValueError("A human approval route requires an account approver")
            resolved["approver_user_ids"] = [str(actor_id)]
        self.validate_configuration_references(db, account_id=account_id, data=resolved)
        return resolved

    def export_recipient_names(
        self, db: Session, *, workflow: models.ApprovalWorkflow
    ) -> Dict[str, Any]:
        """Export portable account-scoped recipient names without dropping routing."""
        result: Dict[str, Any] = {}
        for source, target, model, name_field in (
            ("approver_user_ids", "approver_users", models.User, models.User.username),
            ("approver_team_ids", "approver_teams", models.Team, models.Team.name),
            (
                "escalation_user_ids",
                "escalation_users",
                models.User,
                models.User.username,
            ),
            ("escalation_team_ids", "escalation_teams", models.Team, models.Team.name),
        ):
            ids = getattr(workflow, source) or []
            rows = (
                db.query(model.id, name_field)
                .filter(model.account_id == workflow.account_id, model.id.in_(ids))
                .all()
                if ids
                else []
            )
            by_id = {str(identifier): name for identifier, name in rows}
            result[target] = [
                by_id[str(identifier)] for identifier in ids if str(identifier) in by_id
            ]
        return result

    def stage_import(
        self,
        db: Session,
        *,
        account_id: str,
        workflow_id: UUID,
        data: Dict[str, Any],
    ) -> models.ApprovalWorkflow:
        """Stage an imported workflow in the caller's transaction."""
        workflow = self.get(
            db, id=workflow_id, account_id=account_id, include_member=True
        )
        if (workflow and workflow.workflow_type == MEMBER_RULE) or data.get(
            "workflow_type"
        ) == MEMBER_RULE:
            raise ValueError("Member rule destinations cannot be imported.")
        if data.get("is_default"):
            self._unmark_default(db, account_id)
        if workflow is None:
            workflow = self.model(
                id=workflow_id, account_id=account_id, approval_type="manual"
            )
            db.add(workflow)
        for field, value in data.items():
            setattr(workflow, field, value)
        db.flush()
        return workflow

    def has_protected_tool_binding(
        self,
        db: Session,
        *,
        workflow_id: UUID,
        account_id: str,
        protected_tools: Collection[str],
    ) -> bool:
        """Check tool defaults and conditional rules for explicit bindings."""
        tool = models.ToolConfiguration
        rule = models.ToolAccessRule
        name = func.lower(tool.tool_name)
        protected = or_(
            name.in_(protected_tools),
            *(name.endswith(f"__{item}", autoescape=True) for item in protected_tools),
        )
        conditional = (
            select(rule.id)
            .where(
                rule.account_id == account_id,
                rule.tool_configuration_id == tool.id,
                rule.approval_workflow_id == workflow_id,
                rule.action == "require_approval",
            )
            .exists()
        )
        return (
            db.scalar(
                select(tool.id)
                .where(
                    tool.account_id == account_id,
                    protected,
                    or_(tool.approval_workflow_id == workflow_id, conditional),
                )
                .limit(1)
            )
            is not None
        )

    def validate_configuration_references(
        self, db: Session, *, account_id: str, data: Dict[str, Any]
    ) -> None:
        """Only account members and workflows may receive approval routing."""
        if data.get("workflow_type") == MEMBER_RULE:
            raise ValueError("Choose a supported approval route type.")
        destination = (data.get("channel_configs") or {}).get("slack_bot")
        if destination is not None:
            if not isinstance(destination, dict):
                raise ValueError("Invalid Slack destination")
            channel = destination.get("channel_id", "")
            dms = destination.get("dms", False)
            if (
                not isinstance(dms, bool)
                or not isinstance(channel, str)
                or (channel and not re.fullmatch(r"[CG][A-Z0-9]{2,30}", channel))
                or not (channel or dms)
            ):
                raise ValueError("Choose a Slack channel or approvers' DMs")
            from .chat import crud_chat

            # Serialize Slack destination edits with replacing a connection.
            db.query(models.Account.id).filter_by(id=account_id).with_for_update().one()
            connection = crud_chat.connections.get(
                db, UUID(str(destination.get("connection_id"))), account_id=account_id
            )
            if (
                not connection
                or not connection.enabled
                or connection.provider != "slack"
            ):
                raise ValueError("Connect the Slack workspace before selecting it")
        for field, model in (
            ("approver_user_ids", models.User),
            ("escalation_user_ids", models.User),
            ("approver_team_ids", models.Team),
            ("escalation_team_ids", models.Team),
        ):
            ids = set(data.get(field) or [])
            if not ids:
                continue
            found = {
                str(row[0])
                for row in db.query(model.id)
                .filter(model.id.in_(ids), model.account_id == account_id)
                .all()
            }
            if found != set(map(str, ids)):
                raise ValueError("Approval recipients must belong to this account")
        escalation = data.get("escalation_workflow_id")
        if escalation and self.get(db, id=escalation, account_id=account_id) is None:
            raise ValueError("Escalation route must belong to this account")

    def create(
        self,
        db: Session,
        *,
        obj_in: Union[ApprovalWorkflowCreate, Dict[str, Any]],
        account_id: str,
    ) -> models.ApprovalWorkflow:
        """Create a new approval workflow.

        If this is the first workflow for the account, it will be marked as default.
        If is_default is explicitly set to True, any existing default will be unmarked.

        Args:
            db: The database session.
            obj_in: The approval workflow data.
            account_id: The ID of the account.

        Returns:
            The created approval workflow.
        """
        # Convert to dict if it's a Pydantic model
        if isinstance(obj_in, ApprovalWorkflowCreate):
            obj_data = obj_in.model_dump(exclude_unset=True)
        else:
            obj_data = obj_in.copy()

        if obj_data.get("workflow_type") == MEMBER_RULE:
            raise ValueError("Choose a supported approval route type.")

        # Ensure account_id is set
        obj_data["account_id"] = account_id

        # Check if this is the first workflow for the account
        existing_count = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.workflow_type != MEMBER_RULE,
            )
            .count()
        )

        # If no policies exist, make this one default
        if existing_count == 0:
            obj_data["is_default"] = True
        elif obj_data.get("is_default", False):
            # If explicitly setting as default, unmark existing default
            self._unmark_default(db, account_id)

        # Create the workflow
        close_on_decline = obj_data.pop("close_on_decline", True)
        wake = obj_data.pop("wake_after_approval", True)
        policy = obj_data.pop("notification_policy", None)
        question_defaults = obj_data.pop("question_defaults_on_timeout", None)
        if "timeout_decision" in obj_data:
            obj_data["timeout_decision_set"] = True
        db_obj = self.model(**obj_data)
        db_obj.close_on_decline = close_on_decline
        db_obj.wake_after_approval = wake
        if policy:
            db_obj.notification_policy = policy
        if question_defaults is not None:
            db_obj.question_defaults_on_timeout = question_defaults
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def update(
        self,
        db: Session,
        *,
        db_obj: models.ApprovalWorkflow,
        obj_in: Union[ApprovalWorkflowUpdate, Dict[str, Any]],
    ) -> models.ApprovalWorkflow:
        """Update an approval workflow.

        If is_default is set to True, any existing default will be unmarked.

        Args:
            db: The database session.
            db_obj: The existing approval workflow object.
            obj_in: The update data.

        Returns:
            The updated approval workflow.
        """
        # Convert to dict if it's a Pydantic model
        if isinstance(obj_in, ApprovalWorkflowUpdate):
            update_data = obj_in.model_dump(exclude_unset=True)
        else:
            update_data = obj_in.copy()

        if (
            db_obj.workflow_type == MEMBER_RULE
            or update_data.get("workflow_type") == MEMBER_RULE
        ):
            raise ValueError("Member rule destinations cannot be edited.")
        # If setting as default, unmark existing default
        if update_data.get("is_default", False) and not db_obj.is_default:
            self._unmark_default(db, db_obj.account_id)

        if "timeout_decision" in update_data:
            update_data["timeout_decision_set"] = True
        # Update the object
        wake = update_data.pop("wake_after_approval", db_obj.wake_after_approval)
        close_on_decline = update_data.pop("close_on_decline", db_obj.close_on_decline)
        question_defaults = update_data.pop(
            "question_defaults_on_timeout", db_obj.question_defaults_on_timeout
        )
        for field, value in update_data.items():
            setattr(db_obj, field, value)
        if db_obj.wake_after_approval != wake:
            db_obj.wake_after_approval = wake
        if db_obj.close_on_decline != close_on_decline:
            db_obj.close_on_decline = close_on_decline
        if db_obj.question_defaults_on_timeout != question_defaults:
            db_obj.question_defaults_on_timeout = question_defaults

        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def _unmark_default(self, db: Session, account_id: str) -> None:
        """Unmark any existing default workflow for the account.

        Args:
            db: The database session.
            account_id: The ID of the account.
        """
        existing_default = self.get_default(db, account_id)
        if existing_default:
            existing_default.is_default = False
            db.add(existing_default)
            db.flush()  # Flush but don't commit yet

    def remove(
        self, db: Session, *, id: UUID, account_id: str
    ) -> Optional[models.ApprovalWorkflow]:
        """Remove an approval workflow by its ID.

        If removing the default workflow and other policies exist, the most recently
        created remaining workflow will be marked as default.

        Args:
            db: The database session.
            id: The ID of the approval workflow to remove.
            account_id: The ID of the account.

        Returns:
            The removed approval workflow object if found and deleted, otherwise None.
        """
        db_workflow = (
            db.query(self.model)
            .filter(
                self.model.id == id,
                self.model.account_id == account_id,
            )
            .order_by(self.model.created_at.desc())
            .first()
        )
        if db_workflow and db_workflow.workflow_type == MEMBER_RULE:
            raise ValueError("Member rule destinations cannot be removed.")
        if db_workflow:
            was_default = db_workflow.is_default
            db.delete(db_workflow)
            db.flush()

            # If we deleted the default workflow, make another one default
            if was_default:
                replacement = (
                    db.query(self.model)
                    .filter(
                        self.model.account_id == account_id,
                        self.model.workflow_type != MEMBER_RULE,
                    )
                    .order_by(self.model.created_at.desc())
                    .first()
                )
                if replacement:
                    replacement.is_default = True
                    db.add(replacement)

            db.commit()
        return db_workflow


async def reusable_workflow_async(
    db: AsyncSession,
    account_id: UUID | str,
    *,
    name: str | None = None,
    default_only: bool = False,
    pin: Any = None,
) -> models.ApprovalWorkflow | None:
    """Resolve an account pin or fallback without borrowing a private route."""
    flow = models.ApprovalWorkflow
    query = select(flow).where(
        flow.account_id == account_id, flow.workflow_type != MEMBER_RULE
    )
    if name is not None:
        query = query.where(
            flow.is_default if name == LEGACY_DEFAULT else flow.name == name
        )
    if default_only:
        query = query.where(flow.is_default.is_(True))
    if pin is not None:
        query = query.join(models.Account, flow.account_id == models.Account.id).where(
            cast(flow.id, String) == pin
        )
    result = await db.execute(query.limit(1))
    return result.scalars().first()


async def subject_workflow_async(
    db: AsyncSession, account_id: UUID | str, pin: Any
) -> tuple[models.Account, models.ApprovalWorkflow | None] | None:
    """Read the account and its reusable subject workflow in one round trip."""
    flow = models.ApprovalWorkflow
    result = await db.execute(
        select(models.Account, flow)
        .select_from(models.Account)
        .outerjoin(
            flow,
            and_(
                flow.account_id == models.Account.id,
                flow.workflow_type != MEMBER_RULE,
                cast(flow.id, String) == pin,
            ),
        )
        .where(models.Account.id == account_id)
        .limit(1)
    )
    row = result.first()
    return (row[0], row[1]) if row else None


# Async helper functions
async def timeout_decision_chosen_async(
    db: AsyncSession, account_id: UUID | str
) -> bool:
    """Whether the account chose what happens when nobody answers in time.

    One route is enough: an account that made this choice anywhere knows the
    setting, so no route of it changes behaviour behind its back.

    Args:
        db: The async database session.
        account_id: The account to check.

    Returns:
        True when any approval route of the account carries a chosen decision.
    """
    route = models.ApprovalWorkflow
    result = await db.execute(
        select(route.id)
        .where(
            route.account_id == account_id,
            or_(
                route.timeout_decision_set.is_(True),
                route.timeout_decision != "decline",
            ),
        )
        .limit(1)
    )
    return result.first() is not None


async def get_approval_workflow_async(
    db: Session, workflow_id: UUID, *, account_id: UUID | str
) -> Optional[models.ApprovalWorkflow]:
    """Async: Retrieve an approval workflow by its ID.

    Args:
        db: The async database session.
        workflow_id: The ID of the approval workflow.
        account_id: The account that owns the workflow.

    Returns:
        The approval workflow object if found, otherwise None.
    """
    result = await db.execute(
        select(models.ApprovalWorkflow).where(
            models.ApprovalWorkflow.id == workflow_id,
            models.ApprovalWorkflow.account_id == account_id,
        )
    )
    return result.scalar_one_or_none()


async def get_default_approval_workflow_async(
    db: Session, account_id: UUID
) -> Optional[models.ApprovalWorkflow]:
    """Async: Retrieve the default approval workflow for an account.

    Args:
        db: The async database session.
        account_id: The ID of the account.

    Returns:
        The default approval workflow if one is configured, otherwise None.
    """
    result = await db.execute(
        select(models.ApprovalWorkflow).where(
            models.ApprovalWorkflow.account_id == account_id,
            models.ApprovalWorkflow.is_default.is_(True),
        )
    )
    return result.scalars().first()
