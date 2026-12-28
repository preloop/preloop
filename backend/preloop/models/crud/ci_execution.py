"""Fresh CI execution ownership and immutable accepted-review queries."""

from datetime import datetime, timezone
from typing import Any, List
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Query, Session, defer

from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_flow
from preloop.models.crud.ci_principal import CiAuthorizationContext, crud_ci_principal
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.models.schemas.flow_revision import (
    FlowRevisionMismatchError,
    RevisionCondition,
)
from preloop.schemas.ci_execution import (
    CiReviewBinding,
    EventReviewBinding,
    ci_review_event,
)
from preloop.schemas.ci_principal import CiAction

# Only existing controller-generated records may accompany canonical provenance.
# This is not an external trigger schema: the API accepts PR number/head only.
# Server-written records the orchestrator adds before dispatch is rechecked.
_TRUSTED_EVENT_EXTRAS = frozenset(
    {"_model_routing", "_native_result", "_subject", "test_mode"}
)


def _valid_event(binding: CiReviewBinding, event: Any) -> bool:
    expected = ci_review_event(binding)
    return (
        isinstance(event, dict)
        and not (set(event) - set(expected) - _TRUSTED_EVENT_EXTRAS)
        and all(event.get(name) == value for name, value in expected.items())
        and event.get("test_mode", False) is False
    )


def _identity(context: CiAuthorizationContext) -> dict[str, Any]:
    """The stable account/resource ceiling; a rotated key is not ownership."""
    return {
        "version": 1,
        "account_id": str(context.account_id),
        "principal_id": str(context.principal_id),
        "project_id": str(context.project_id),
        "flow_id": str(context.flow_id),
        "tracker_id": str(context.tracker_id),
        "repository_identifier": context.repository_identifier,
        "repository_slug": context.repository_slug,
        "tracker_type": context.tracker_type,
        "tracker_url": context.tracker_url,
    }


def context_from_binding(binding: CiReviewBinding) -> CiAuthorizationContext:
    """Only persisted, schema-validated snapshots reach dispatch attribution."""
    return CiAuthorizationContext(
        account_id=binding.account_id,
        principal_id=binding.principal_id,
        key_id=binding.key_id,
        project_id=binding.project_id,
        flow_id=binding.flow_id,
        tracker_id=binding.tracker_id,
        repository_identifier=binding.repository_identifier,
        repository_slug=binding.repository_slug,
        tracker_type=binding.tracker_type,
        tracker_url=binding.tracker_url,
        actions=frozenset({CiAction.TRIGGER}),
    )


class CRUDCiExecution:
    """Never infer CI ownership from a flow, account, human or API key."""

    def create(
        self,
        db: Session,
        *,
        context: CiAuthorizationContext,
        binding: CiReviewBinding,
        event: dict[str, Any],
        expected_revision: RevisionCondition | None = None,
    ) -> models.FlowExecution:
        """Persist trusted acceptance and attribution in the initial insert.

        Args:
            db: Database session.
            context: The restricted CI principal.
            binding: The verified pull request binding.
            event: Routing-prepared trigger event.
            expected_revision: The caller's ``If-Match``, checked under a
                share lock on the flow in the inserting transaction.

        Returns:
            The committed execution.

        Raises:
            FlowRevisionMismatchError: The flow is at another revision; the
                transaction is rolled back and nothing is inserted.
        """
        from preloop.models import crud

        fresh = crud_ci_principal.authorize(
            db, context=context, action=CiAction.TRIGGER
        )
        binding = CiReviewBinding.model_validate(binding.model_dump())
        stored = binding.model_dump(mode="json")
        if (
            any(stored[name] != value for name, value in _identity(fresh).items())
            or binding.key_id != fresh.key_id
        ):
            raise PermissionError("Restricted CI execution binding denied")
        canonical = ci_review_event(binding)
        canonical.update(event)
        if not _valid_event(binding, canonical):
            raise PermissionError("Restricted CI execution provenance denied")
        if expected_revision is not None:
            revision = crud.crud_flow.lock_revision(db, flow_id=fresh.flow_id)
            if revision is None or not expected_revision.matches(revision):
                db.rollback()
                if revision is None:
                    raise PermissionError("Restricted CI flow unavailable")
                raise FlowRevisionMismatchError(revision)
        execution = crud.crud_flow_execution.create(
            db,
            obj_in=FlowExecutionCreate.model_validate(
                {
                    "flow_id": fresh.flow_id,
                    "status": "PENDING",
                    "ci_principal_id": fresh.principal_id,
                    "initiating_ci_key_id": fresh.key_id,
                    "ci_review_binding": stored,
                    "trigger_event_details": canonical,
                }
            ),
        )
        db.commit()
        db.refresh(execution)
        return execution

    def _owned_query(
        self, db: Session, *, context: CiAuthorizationContext, action: CiAction
    ) -> Query[models.FlowExecution]:
        if action not in {
            CiAction.READ_EXECUTION,
            CiAction.READ_RESULT,
            CiAction.READ_EVIDENCE,
            CiAction.STOP_EXECUTION,
            CiAction.PUBLISH_REVIEW,
        }:
            raise PermissionError("Restricted CI execution operation denied")
        fresh = crud_ci_principal.authorize(db, context=context, action=action)
        stored = models.FlowExecution.ci_review_binding
        query = (
            db.query(models.FlowExecution)
            .populate_existing()
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .filter(
                ordinary_flow(),
                models.Flow.account_id == fresh.account_id,
                models.FlowExecution.flow_id == fresh.flow_id,
                models.FlowExecution.ci_principal_id == fresh.principal_id,
                models.FlowExecution.ci_review_binding.contains(_identity(fresh)),
                stored.op("-")(array(list(CiReviewBinding.model_fields))) == {},
                stored["version"].astext == "1",
                *(
                    func.jsonb_typeof(stored[name])
                    == ("null" if value is None else "string")
                    for name, value in _identity(fresh).items()
                    if name != "version"
                ),
                func.jsonb_typeof(stored["pr_number"]) == "number",
                stored["pr_number"].astext.op("~")(r"^[1-9][0-9]*$"),
                func.jsonb_typeof(stored["head_sha"]) == "string",
                stored["head_sha"].astext.op("~")(r"^[0-9a-f]{40}([0-9a-f]{24})?$"),
                func.jsonb_typeof(stored["provider_pr_id"]) == "string",
                func.length(stored["provider_pr_id"].astext) > 0,
                func.jsonb_typeof(stored["key_id"]) == "string",
                stored["key_id"].astext.op("~")(
                    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
                ),
                func.jsonb_typeof(stored["base_branch"]) == "string",
                stored["base_branch"].astext.op("~")(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$"),
                stored["base_branch"].astext.op("!~")(
                    r"(\.\.|//|/\.|\.lock(/|$)|[./]$)"
                ),
                func.length(stored["base_branch"].astext) <= 255,
            )
        )
        # Read projections never expose the saved workspace. Keep fresh grant,
        # binding validation and populate_existing unchanged; stop retains its
        # existing full execution read for the mutation path.
        if action != CiAction.STOP_EXECUTION:
            query = query.options(
                defer(models.FlowExecution.workspace_snapshot, raiseload=True)
            )
        return query

    def get(
        self,
        db: Session,
        *,
        context: CiAuthorizationContext,
        execution_id: UUID,
        action: CiAction,
    ) -> models.FlowExecution | None:
        """Require the current grant and stable principal before object reads."""
        execution = (
            self._owned_query(db, context=context, action=action)
            .filter(models.FlowExecution.id == execution_id)
            .first()
        )
        if execution is not None:
            try:
                CiReviewBinding.model_validate(execution.ci_review_binding)
            except ValidationError:
                return None
        return execution

    def _list_query(
        self,
        db: Session,
        *,
        context: CiAuthorizationContext,
        statuses: List[str] | None = None,
        exclude_statuses: List[str] | None = None,
        started_after: datetime | None = None,
    ) -> Query[models.FlowExecution]:
        query = self._owned_query(db, context=context, action=CiAction.READ_EXECUTION)
        if statuses:
            query = query.filter(models.FlowExecution.status.in_(statuses))
        if exclude_statuses:
            query = query.filter(models.FlowExecution.status.notin_(exclude_statuses))
        if started_after is not None:
            query = query.filter(models.FlowExecution.start_time >= started_after)
        return query

    def list(
        self,
        db: Session,
        *,
        context: CiAuthorizationContext,
        skip: int = 0,
        limit: int = 25,
        statuses: List[str] | None = None,
        exclude_statuses: List[str] | None = None,
        started_after: datetime | None = None,
    ) -> list[models.FlowExecution]:
        """Apply account, binding and ownership before pagination."""
        return (
            self._list_query(
                db,
                context=context,
                statuses=statuses,
                exclude_statuses=exclude_statuses,
                started_after=started_after,
            )
            .order_by(
                models.FlowExecution.start_time.desc(), models.FlowExecution.id.desc()
            )
            .offset(max(skip, 0))
            .limit(max(1, min(limit, 100)))
            .all()
        )

    def count(
        self,
        db: Session,
        *,
        context: CiAuthorizationContext,
        statuses: List[str] | None = None,
        exclude_statuses: List[str] | None = None,
        started_after: datetime | None = None,
    ) -> int:
        """Count only the same owned set returned by the list."""
        return self._list_query(
            db,
            context=context,
            statuses=statuses,
            exclude_statuses=exclude_statuses,
            started_after=started_after,
        ).count()

    def authorize_dispatch(
        self,
        db: Session,
        *,
        execution: models.FlowExecution,
        action: CiAction = CiAction.TRIGGER,
    ) -> CiReviewBinding | None:
        """Recheck stable authority before launch; existing human work is unchanged.

        ``action`` is the grant the execution's identity must still hold. It
        is ``flow:trigger`` for a launch; the platform-posted review also
        accepts ``execution:review:publish``. The binding and provenance
        checks are the same for every action.
        """
        from preloop.services.review_context import requires_context_evidence

        db.refresh(execution)
        if requires_context_evidence(execution):
            from preloop.services.review_context_grants import (
                authorize_context_execution,
            )

            if action != CiAction.TRIGGER:
                raise PermissionError("Pinned review context unavailable")
            try:
                event = EventReviewBinding.model_validate(execution.ci_review_binding)
                authorize_context_execution(
                    db, execution_id=execution.id, account_id=event.account_id
                )
            except (ValueError, PermissionError):
                raise PermissionError("Pinned review context unavailable") from None
            # This is still an event dispatch. CI credentials cannot acquire it.
            return None
        if (
            execution.ci_principal_id is None
            and execution.ci_review_binding is None
            and execution.initiating_ci_key_id is None
        ):
            return None
        # A tracker-event review has a binding and no CI principal. It is not
        # a CI dispatch: callers that need it use authorize_event_review.
        # A principal paired with a version-2 document falls through and
        # fails closed on the version-1 parse.
        if execution.ci_principal_id is None and execution.initiating_ci_key_id is None:
            try:
                EventReviewBinding.model_validate(execution.ci_review_binding)
            except ValidationError:
                pass
            else:
                return None
        try:
            binding = CiReviewBinding.model_validate(execution.ci_review_binding)
        except ValidationError:
            raise PermissionError(
                "Restricted CI dispatch binding unavailable"
            ) from None
        if (
            execution.ci_principal_id != binding.principal_id
            or execution.flow_id != binding.flow_id
            or execution.initiating_ci_key_id not in (None, binding.key_id)
            or execution.parent_execution_id is not None
            or execution.root_execution_id is not None
            or execution.batch_id is not None
            or execution.retry_of_execution_id is not None
            or execution.delegation_depth != 0
        ):
            raise PermissionError("Restricted CI dispatch binding denied")
        if not _valid_event(binding, execution.trigger_event_details):
            raise PermissionError("Restricted CI dispatch provenance denied")
        if action not in {CiAction.TRIGGER, CiAction.PUBLISH_REVIEW}:
            raise PermissionError("Restricted CI dispatch denied")
        crud_ci_principal.authorize_principal(
            db, context=context_from_binding(binding), action=action
        )
        return binding

    def reject_dispatch(self, db: Session, *, execution: models.FlowExecution) -> None:
        """Persist a safe failure when pending work has lost launch authority."""
        db.query(models.FlowExecution).filter(
            models.FlowExecution.id == execution.id,
            models.FlowExecution.status.in_(["PENDING", "STARTING", "INITIALIZING"]),
        ).update(
            {
                "status": "FAILED",
                "failure_category": "verification_blocked",
                "error_message": "Restricted CI execution admission denied",
                "end_time": datetime.now(timezone.utc),
            },
            synchronize_session=False,
        )
        db.commit()
        db.refresh(execution)

    def reject_event_dispatch(
        self, db: Session, *, execution: models.FlowExecution
    ) -> None:
        """Fail a pending App review that lost launch admission.

        Only App bindings without a CI principal can use this transition.

        Args:
            db: Database session.
            execution: The execution that was refused.
        """
        stored = models.FlowExecution.ci_review_binding
        db.query(models.FlowExecution).filter(
            models.FlowExecution.id == execution.id,
            models.FlowExecution.status.in_(["PENDING", "STARTING", "INITIALIZING"]),
            models.FlowExecution.ci_principal_id.is_(None),
            models.FlowExecution.initiating_ci_key_id.is_(None),
            stored["source"].astext.in_(("tracker_event", "operator_recovery")),
            stored["version"].astext == "2",
        ).update(
            {
                "status": "FAILED",
                "failure_category": "verification_blocked",
                "error_message": "Event review admission denied",
                "end_time": datetime.now(timezone.utc),
            },
            synchronize_session=False,
        )
        db.commit()
        db.refresh(execution)

    def release_read(self, db: Session) -> None:
        """End materialized reads before asynchronous trusted provider I/O."""
        db.commit()


crud_ci_execution = CRUDCiExecution()
