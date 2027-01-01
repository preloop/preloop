from copy import deepcopy
from dataclasses import dataclass, field as dataclass_field
from datetime import datetime, timezone
from typing import Any, List, Literal, Optional, Union
from typing import cast as type_cast
from uuid import UUID

from sqlalchemy import String, case, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql.expression import Grouping
from sqlalchemy.orm.attributes import InstrumentedAttribute, set_committed_value
from sqlalchemy.orm import Query, Session, joinedload, load_only

from preloop.models import models, schemas
from .account import active_account
from .base import CRUDBase
from .flow_list import FlowListQuery, listing_scope
from .flow_visibility import ordinary_flow
from .name_search import NameSearch


@dataclass(frozen=True)
class FlowReference:
    """One row that holds a restricting foreign key to a flow."""

    id: UUID
    name: str
    is_active: Optional[bool] = None


@dataclass(frozen=True)
class FlowDeleteBlockers:
    """Rows that stop a flow from being deleted.

    Names are only collected for rows in the caller's account; rows in
    other accounts are counted but never described.
    """

    ci_identities: List[FlowReference] = dataclass_field(default_factory=list)
    security_maintenance_releases: List[FlowReference] = dataclass_field(
        default_factory=list
    )
    security_maintenance_baselines: int = 0
    other_account_references: int = 0

    def __bool__(self) -> bool:
        return bool(
            self.ci_identities
            or self.security_maintenance_releases
            or self.security_maintenance_baselines
            or self.other_account_references
        )


class CRUDFlow(CRUDBase[models.Flow]):
    """CRUD operations for Flow model."""

    def __init__(self):
        """Initialize with the Flow model."""
        super().__init__(model=models.Flow)

    def _ordinary(self, db: Session) -> Query:
        """Start all flow lookups with the same resource boundary."""
        return db.query(self.model).filter(ordinary_flow())

    def lock_review_pair(
        self, db: Session, *, account_id: UUID, caller_id: UUID, target_id: UUID
    ) -> None:
        """Share-lock both flows in the UUID order used by human decisions."""
        db.execute(
            select(models.Flow.id)
            .where(
                ordinary_flow(),
                models.Flow.account_id == account_id,
                models.Flow.id.in_([caller_id, target_id]),
            )
            .order_by(models.Flow.id)
            .with_for_update(read=True)
        ).all()

    def review_caller(
        self,
        db: Session,
        *,
        account_id: UUID,
        flow_id: UUID,
        execution_id: UUID,
        proposing: bool,
        own_history: bool,
    ) -> tuple[models.Flow, datetime] | None:
        """Bind grants to the authenticated execution's launch revision."""
        run = models.FlowExecution
        query = (
            select(models.Flow, run.start_time)
            .join(run, run.flow_id == models.Flow.id)
            .where(
                ordinary_flow(),
                models.Flow.id == flow_id,
                models.Flow.account_id == account_id,
                run.id == execution_id,
            )
            .with_for_update(read=True, of=models.Flow)
        )
        if not own_history:
            query = query.where(run.flow_revision == models.Flow.config_revision)
        if proposing:
            # Serialize the per-execution quota without taking exclusive locks
            # on multiple flows (two reviewers can be one another's targets).
            db.execute(
                select(run.id)
                .where(run.id == execution_id, run.flow_id == flow_id)
                .with_for_update()
            ).one_or_none()
        row = db.execute(query).one_or_none()
        return (row[0], row[1]) if row else None

    def review_targets(
        self,
        db: Session,
        *,
        account_id: UUID,
        project_id: UUID | None,
        ids: list[UUID] | None,
        flow_id: UUID | None = None,
        after: UUID | None = None,
        limit: int = 1,
        lock: bool = False,
        exclude_ids: list[UUID] | None = None,
        enabled_only: bool = False,
    ) -> list[models.Flow]:
        """Resolve the intersection of account, grant and requested target."""
        query = select(models.Flow).where(
            ordinary_flow(), models.Flow.account_id == account_id
        )
        if exclude_ids:
            query = query.where(models.Flow.id.not_in(exclude_ids))
        if enabled_only:
            query = query.where(models.Flow.is_enabled.is_(True))
        if project_id:
            query = query.where(models.Flow.trigger_project_ids == [str(project_id)])
        if ids is not None:
            query = query.where(models.Flow.id.in_(ids))
        if flow_id:
            query = query.where(models.Flow.id == flow_id)
        else:
            query = query.options(
                load_only(
                    models.Flow.id,
                    models.Flow.name,
                    models.Flow.config_revision,
                    models.Flow.trigger_project_ids,
                )
            )
        if after:
            query = query.where(models.Flow.id > after)
        if lock:
            query = query.with_for_update(read=True, of=models.Flow)
        return list(db.scalars(query.order_by(models.Flow.id).limit(limit)))

    def set_review_grant(
        self, db: Session, *, flow: models.Flow, grant: dict[str, Any]
    ) -> None:
        """Flush the operator-selected scope in the audit transaction."""
        flow.review_grant = grant
        db.flush()

    def lock_revision(
        self,
        db: Session,
        *,
        flow_id: Union[str, UUID],
        account_id: Union[str, UUID, None] = None,
    ) -> Optional[int]:
        """Share-lock a flow row and return its configuration revision.

        ``FOR SHARE`` blocks configuration writers (which take ``FOR UPDATE``)
        until this transaction ends, so an execution inserted in the same
        transaction records exactly the revision returned here.

        Args:
            db: Database session; the lock lasts until it commits or rolls back.
            flow_id: Flow to lock.
            account_id: Restrict the lookup to this account when given.

        Returns:
            The current ``config_revision``, or None when the flow is not found.
        """
        query = select(self.model.config_revision).where(
            ordinary_flow(), self.model.id == UUID(str(flow_id))
        )
        if account_id is not None:
            query = query.where(self.model.account_id == UUID(str(account_id)))
        return db.execute(query.with_for_update(read=True)).scalar_one_or_none()

    def rotate_webhook_secret(
        self,
        db: Session,
        *,
        db_obj: models.Flow,
        secret: str,
    ) -> models.Flow:
        """Replace only the ingress credential, preserving the latest settings.

        Args:
            db: Active database session.
            db_obj: Account-scoped flow resolved by the caller.
            secret: Newly generated ingress token.

        Returns:
            The refreshed flow after the rotation has committed.
        """
        db.refresh(db_obj, with_for_update=True)
        db_obj.webhook_config = {
            **(db_obj.webhook_config or {}),
            "webhook_secret": secret,
        }
        db_obj.webhook_secret_rotated_at = datetime.now(timezone.utc)
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def _model_selection_filter(self, model_id: str, config: Any = None) -> Any:
        """Match every supported flow model slot, including routing and retry."""
        if config is None:
            config = cast(self.model.agent_config, JSONB)
        model_ref = {"ai_model_id": model_id}
        return or_(
            self.model.ai_model_id == model_id,
            config["model_routing"]["rules"].contains([model_ref]),
            config["model_by_label"].contains([model_ref]),
            config["retry_on_no_progress"].contains({"enabled": True, **model_ref}),
        )

    def _offboard_agent_config(self) -> Any:
        """Unwrap the legacy single-key agent_config object as the executor does."""
        config = cast(self.model.agent_config, JSONB)
        inner = config["agent_config"]
        return Grouping(
            case(
                (
                    (func.jsonb_typeof(inner) == "object")
                    & (
                        config
                        == func.jsonb_build_object(cast("agent_config", String), inner)
                    ),
                    inner,
                ),
                else_=config,
            )
        )

    @staticmethod
    def _fallback_selection_filter(
        config: Any, keys: set[str], *, normalize: bool = False
    ) -> Any:
        """Match an explicitly selected hosted fallback model."""
        identifier = config["fallback_model_identifier"].astext
        if normalize:
            # The executor strips surrounding whitespace. Keep the existing
            # exact slot matching for edits to ordinary configurations.
            # Match Python str.strip() independently of the database locale.
            whitespace = (
                " \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680"
                "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009"
                "\u200a\u2028\u2029\u202f\u205f\u3000"
            )
            identifier = func.btrim(identifier, whitespace)
        return (config["harness_fallback"].astext == "fallback_server") & (
            identifier.in_(keys)
        )

    def _dependency_filter(
        self,
        *,
        agent_id: UUID | None,
        model_ids: set[str] | None,
        fallback_keys: set[str] | None,
        normalize_fallback: bool = False,
    ) -> Any:
        """Match explicit dependencies, including wrapped legacy selections."""
        config = self._offboard_agent_config()
        matches = [
            self._model_selection_filter(key, config) for key in sorted(model_ids or ())
        ]
        if agent_id is not None:
            matches.append(config["target_agent_id"].astext == str(agent_id))
        if fallback_keys:
            matches.append(
                self._fallback_selection_filter(
                    config, fallback_keys, normalize=normalize_fallback
                )
            )
        return or_(False, *matches)

    def has_unsupported_dependency(
        self,
        db: Session,
        *,
        account_id: UUID | str,
        agent_id: UUID | None = None,
        model_ids: set[str] | None = None,
        fallback_keys: set[str] | None = None,
    ) -> bool:
        """Check even disabled dependencies without projecting a protected row."""
        predicate = self._dependency_filter(
            agent_id=agent_id,
            model_ids=model_ids,
            fallback_keys=fallback_keys,
            normalize_fallback=True,
        )
        blocked = (
            select(self.model.id)
            .where(self.model.account_id == account_id, predicate, ~ordinary_flow())
            .exists()
        )
        return bool(db.scalar(select(blocked)))

    def list_offboard_dependencies(
        self,
        db: Session,
        *,
        account_id: UUID,
        agent_id: UUID,
        model_ids: set[str],
        fallback_keys: set[str],
        for_update: bool = False,
    ) -> list[models.Flow]:
        """Find or lock flows that select the agent or any affected model."""
        query = (
            self._ordinary(db)
            .filter(
                self.model.account_id == account_id,
                self._dependency_filter(
                    agent_id=agent_id, model_ids=model_ids, fallback_keys=fallback_keys
                ),
            )
            .order_by(self.model.id)
        )
        if for_update:
            query = query.populate_existing().with_for_update()
        return query.all()

    def without_model(
        self, db: Session, *, account_id: str, limit: int
    ) -> list[models.Flow]:
        """List non-preset flows with no pinned primary model for default review."""
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.ai_model_id.is_(None),
                self.model.is_preset.is_(False),
            )
            .order_by(self.model.name, self.model.id)
            .limit(limit)
            .all()
        )

    def list_configured_for_model(
        self,
        db: Session,
        *,
        account_id: str,
        model_id: str,
        limit: Optional[int] = 5001,
        with_agent_config: bool = False,
        for_update: bool = False,
        offboard_fallback_keys: set[str] | None = None,
    ) -> List[models.Flow]:
        """Find saved default, label-routing and enabled retry model selections.

        Match only supported configuration fields, never arbitrary JSON strings
        or historical execution snapshots. Disabled flows retain configuration.
        ``limit=None`` returns every ordinary match. Destructive callers must
        check has_unsupported_dependency first, even on a forced operation.
        """
        columns = [
            self.model.id,
            self.model.name,
            self.model.account_id,
            self.model.ai_model_id,
            self.model.is_enabled,
        ]
        if with_agent_config:
            columns.append(self.model.agent_config)
        predicate = self._model_selection_filter(model_id)
        if offboard_fallback_keys is not None:
            config = self._offboard_agent_config()
            predicate = or_(
                self._model_selection_filter(model_id, config),
                self._fallback_selection_filter(config, offboard_fallback_keys),
            )
        query = (
            self._ordinary(db)
            .options(load_only(*columns))
            .filter(
                self.model.account_id == account_id,
                predicate,
            )
            .order_by(self.model.name.asc(), self.model.id.asc())
        )
        if limit is not None:
            query = query.limit(limit)
        if for_update:
            query = query.populate_existing().with_for_update()
        return query.all()

    def mark_model_orphaned(
        self, db: Session, *, flows: List[models.Flow], model: models.AIModel
    ) -> None:
        """Record on each flow that its selected model is being deleted.

        The database clears ``flow.ai_model_id`` when the model row goes, so
        the flow keeps ``agent_config.orphaned_model`` to say which model it
        lost. Deleted routing targets are also recorded, without rewriting
        routing policy or silently falling back to another model. Health reads
        match those ids against the current configuration, so repairing a
        reference clears its warning. Flushes only; the caller's delete commits.

        Args:
            db: Database session.
            flows: Flows that select the model in any supported field.
            model: The model being deleted.
        """
        marker = {"id": str(model.id), "name": model.name}
        for flow in flows:
            config = dict(flow.agent_config or {})
            if str(flow.ai_model_id) == marker["id"]:
                config["orphaned_model"] = marker
            previous = config.get("orphaned_model_ids")
            deleted_ids = (
                [item for item in previous if isinstance(item, str)]
                if isinstance(previous, list)
                else []
            )
            config["orphaned_model_ids"] = list(
                dict.fromkeys([*deleted_ids, marker["id"]])
            )
            flow.agent_config = config
            db.add(flow)
        db.flush()

    @staticmethod
    def _health_secret_option() -> Any:
        """Join only the secret columns ``Flow.model_health`` reads."""
        return joinedload(models.AIModel.credentials_secret).load_only(
            models.SecretReference.id,
            models.SecretReference.status,
            models.SecretReference.meta_data,
            raiseload=True,
        )

    def _query_with_ai_model(self, db: Session) -> Query:
        """List queries that serialize ``ai_model_name`` and ``model_health``.

        Join the model and the credential columns its health reads, so a page
        of flows does not load one secret per model.
        """
        return self._ordinary(db).options(
            joinedload(self.model.ai_model).options(self._health_secret_option())
        )

    def private_ids(self, db: Session, ids: List[UUID]) -> set[UUID]:
        """Tell which of these flows are hosts of the built-in agent."""
        if not ids:
            return set()
        flow = self.model
        return set(
            db.scalars(
                select(flow.id).where(flow.id.in_(ids), flow.builtin_agent.is_(True))
            )
        )

    def get(
        self,
        db: Session,
        id: Union[str, UUID],
        account_id: Union[str, UUID, None] = None,
        *,
        refresh: bool = False,
        for_update: bool = False,
        active_only: bool = False,
        for_execution: bool = False,
        include_builtin: bool = False,
    ) -> Optional[models.Flow]:
        """
        Retrieve a flow by its ID.

        Args:
            db: The database session.
            id: The ID of the flow to retrieve (string or UUID).
            account_id: The ID of the account associated with the flow (string or UUID). Optional.
            refresh: Reload the flow and its selected model from storage.
            active_only: Require an active account for trigger admission.
            for_execution: Return stable flow values across execution commits.
            for_update: Refresh and lock the flow until this transaction ends.

        Returns:
            The flow object if found, otherwise None.
        """
        # Convert to string if UUID
        id_str = str(id) if isinstance(id, UUID) else id

        query = db.query(self.model).filter(cast(self.model.id, String) == id_str)
        if active_only or for_execution:
            query = query.filter(active_account(self.model.account_id))
        if account_id and not (include_builtin or for_execution):
            query = query.filter(self.model.builtin_agent.is_(False))
        if refresh or for_execution:
            query = query.populate_existing().options(joinedload(self.model.ai_model))
        if for_update:
            query = query.populate_existing().with_for_update(of=self.model)

        if account_id:
            account_id_str = (
                str(account_id) if isinstance(account_id, UUID) else account_id
            )
            query = query.filter(cast(self.model.account_id, String) == account_id_str)

        row = query.first()
        if row is None or not for_execution:
            return row
        # An ORM commit expires a managed flow and its next scalar read can
        # observe a concurrent edit. Use the values from this single SELECT
        # throughout launch. Access checks still query current authority.
        selected = models.Flow(
            **{
                c.key: deepcopy(getattr(row, c.key))
                for c in models.Flow.__table__.columns
            }
        )
        set_committed_value(selected, "ai_model", row.ai_model)
        return selected

    def get_multi(
        self,
        db: Session,
        *,
        skip: int = 0,
        limit: Optional[int] = 100,
        account_id: Optional[str] = None,
        include_shared: bool = False,
        lightweight: bool = False,
        lookup: Literal["ci", "chat", "select", "trigger"] | None = None,
        catalogue: FlowListQuery | None = None,
        include_retired: bool = True,
        name_query: str = "",
        **filters: Any,
    ) -> List[models.Flow]:
        """List flows with ``ai_model`` joined so ``ai_model_name`` is not N+1.

        ``include_retired=False`` leaves retired flows out (the default lists).

        ``include_shared`` adds flows another account shares with
        ``account_id`` (account hook H3); only the flows list asks for them.
        ``limit=None`` returns every matching row, for callers that must
        filter visibility before paging.
        """
        if lookup:
            # Load binding inputs together, without model joins or prompt bodies.
            fields = (
                [
                    self.model.chat_alias,
                    self.model.source_preset_id,
                    self.model.publication_mode,
                ]
                if lookup == "chat"
                else [self.model.agent_type]
                if lookup == "select"
                else [
                    self.model.trigger_event_source,
                    self.model.trigger_event_types,
                    self.model.schedule_config,
                ]
                if lookup == "trigger"
                else [
                    self.model.git_clone_config,
                    self.model.trigger_project_ids,
                    self.model.runner_pool,
                    self.model.agent_type,
                    self.model.agent_config,
                    self.model.allowed_mcp_servers,
                    self.model.allowed_mcp_tools,
                ]
            )
            query = self._ordinary(db).options(
                load_only(
                    self.model.id,
                    self.model.account_id,
                    self.model.name,
                    self.model.is_enabled,
                    *fields,
                    raiseload=True,
                )
            )
        else:
            query = self._query_with_ai_model(db)
        if lightweight:
            query = query.options(
                load_only(
                    self.model.id,
                    self.model.account_id,
                    type_cast(
                        InstrumentedAttribute[UUID | None],
                        self.model.created_by_user_id,
                    ),
                    self.model.name,
                    self.model.description,
                    self.model.icon,
                    self.model.created_at,
                    self.model.updated_at,
                    self.model.trigger_event_source,
                    self.model.trigger_event_types,
                    self.model.ai_model_id,
                    self.model.config_revision,
                    self.model.agent_type,
                    self.model.is_enabled,
                    self.model.is_preset,
                    self.model.retired_at,
                    self.model.source_preset_id,
                    self.model.prompt_customized,
                    self.model.tools_customized,
                    self.model.preset_update_available,
                    self.model.schedule_config,
                    # A short SQL-derived string, not the clone config JSON:
                    # the summary's ci_only flag needs only this key.
                    self.model.publication_mode,
                    self.model.orphaned_model_id,
                    self.model.orphaned_routing_model_id,
                    raiseload=True,
                ),
                joinedload(self.model.ai_model)
                .load_only(
                    models.AIModel.id,
                    models.AIModel.name,
                    models.AIModel.credentials_secret_id,
                    raiseload=True,
                )
                # model_health reads the credential state from the secret.
                .options(self._health_secret_option()),
            )
        if account_id:
            query = query.filter(
                listing_scope(
                    db,
                    account_id,
                    include_shared=include_shared,
                    include_retired=include_retired,
                )
            )
        else:
            query = query.filter(self.model.builtin_agent.is_(False))
            if not include_retired:
                query = query.filter(self.model.retired_at.is_(None))
        if name_query:
            name = NameSearch(self.model.name, name_query)
            query = query.filter(name.matches)
            if not catalogue:
                query = query.order_by(name.exact_first)
        for key, value in filters.items():
            if hasattr(self.model, key):
                query = query.filter(getattr(self.model, key) == value)
        # A stable order keeps consecutive pages from repeating or skipping rows.
        if catalogue:
            query = catalogue.apply(query)
        else:
            query = query.order_by(self.model.created_at, self.model.id)
        return query.offset(skip).limit(limit).all()

    def count_multi(
        self,
        db: Session,
        *,
        account_id: str | UUID,
        include_shared: bool = False,
        name_query: str = "",
        catalogue: FlowListQuery | None = None,
        include_retired: bool = True,
    ) -> int:
        """How many rows ``get_multi`` pages over for the same account scope.

        Args:
            db: Database session.
            account_id: Account whose flows are counted.
            include_shared: Also count flows shared with the account.
            catalogue: Apply the same predicates as the interactive page.
            include_retired: Also count retired flows.
            name_query: Literal substring of the display name.

        Returns:
            The number of matching flows before authorizer filtering.
        """
        query: Query = db.query(func.count(self.model.id)).filter(
            listing_scope(
                db,
                account_id,
                include_shared=include_shared,
                include_retired=include_retired,
            )
        )
        if name_query:
            query = query.filter(NameSearch(self.model.name, name_query).matches)
        if catalogue:
            query = catalogue.apply(query, count=True)
        return int(query.scalar() or 0)

    # -- Grouping, retirement and dependencies (console work-02) ------------

    def grouping_rows(
        self,
        db: Session,
        *,
        account_id: Any,
        include_shared: bool = False,
        ids: list[Any] | None = None,
    ) -> List[models.Flow]:
        """Project just the columns used by grouping and selection.

        Args:
            db: Database session.
            account_id: Account whose flows and saved presets are listed.
            include_shared: Include visible shares for the catalogue only.
            ids: Restrict the projection to a selection or receipt page.

        Returns:
            Flows ordered by name then id.
        """
        owned = self.model.account_id == account_id
        if include_shared:
            from preloop.plugins.account_hooks import VISIBLE_FLOW, extra_visible_ids

            shared = extra_visible_ids(db, account_id, VISIBLE_FLOW)
            if shared:
                owned = or_(owned, self.model.id.in_(shared))
        query = (
            db.query(self.model)
            .options(
                load_only(
                    self.model.id,
                    self.model.account_id,
                    self.model.name,
                    # Retirement matches dependents on this name too.
                    self.model.chat_alias,
                    self.model.agent_type,
                    self.model.is_enabled,
                    self.model.is_preset,
                    self.model.retired_at,
                    self.model.config_revision,
                    self.model.trigger_event_source,
                    self.model.trigger_event_types,
                    self.model.schedule_config,
                    self.model.source_preset_id,
                    self.model.runner_pool,
                    self.model.git_clone_config,
                    self.model.created_by_user_id,
                    raiseload=True,
                )
            )
            .filter(owned, self.model.builtin_agent.is_(False))
        )
        if ids is not None:
            query = query.filter(self.model.id.in_(ids))
        return query.order_by(func.lower(self.model.name), self.model.id).all()

    def catalogue_presets(self, db: Session, *, account_id: UUID) -> list[models.Flow]:
        """Load global and account preset labels for authorization and search."""
        fields: tuple[Any, ...] = (
            self.model.id,
            self.model.account_id,
            self.model.name,
        )
        return (
            db.query(self.model)
            .options(load_only(*fields))
            .filter(
                self.model.is_preset.is_(True),
                self.model.builtin_agent.is_(False),
                or_(
                    self.model.account_id.is_(None), self.model.account_id == account_id
                ),
            )
            .all()
        )

    def dependents(self, db: Session, *, flow: models.Flow) -> List[models.Flow]:
        """Unretired flows of the same account that depend on ``flow``.

        Two dependencies exist: a flow chained on this flow's executions
        (``trigger_config.flow_execution.upstream_flow_id``, #1417), and a
        flow whose delegation allowlist (``callable_flows``) names it. A
        retired flow would silently break either, so retirement is refused
        while one exists. Paused dependents still count: resuming them
        would bring the dependency back.

        Args:
            db: Database session.
            flow: The flow about to be retired.

        Returns:
            The dependent flows, ordered by id.
        """
        rows = (
            db.query(self.model)
            .filter(
                self.model.account_id == flow.account_id,
                self.model.id != flow.id,
                self.model.is_preset.is_(False),
                self.model.retired_at.is_(None),
                or_(
                    self.model.trigger_event_source == "flow_execution",
                    self.model.callable_flows.isnot(None),
                ),
            )
            .order_by(self.model.id)
            .all()
        )
        wanted = str(flow.id)
        names = {str(flow.name or "").lower()}
        if getattr(flow, "chat_alias", None):
            names.add(str(flow.chat_alias).lower())
        found: List[models.Flow] = []
        for row in rows:
            config = row.trigger_config if isinstance(row.trigger_config, dict) else {}
            block = config.get("flow_execution")
            if (
                row.trigger_event_source == "flow_execution"
                and isinstance(block, dict)
                and str(block.get("upstream_flow_id")) == wanted
            ):
                found.append(row)
                continue
            entries = row.callable_flows if isinstance(row.callable_flows, list) else []
            for entry in entries:
                target = entry.get("flow") if isinstance(entry, dict) else None
                if isinstance(target, str) and (
                    target == wanted or target.lower() in names
                ):
                    found.append(row)
                    break
        return found

    def set_lifecycle(
        self,
        db: Session,
        *,
        flow: models.Flow,
        is_enabled: Optional[bool] = None,
        retired: Optional[bool] = None,
        user_id: Any = None,
        commit: bool = True,
    ) -> models.Flow:
        """Pause, resume, retire or restore one flow.

        Retiring also pauses; restoring clears retirement and leaves the
        flow paused, so it runs again only after an explicit resume. Each
        change is a configuration change and bumps ``config_revision``.

        Args:
            db: Database session.
            flow: The flow (locked by the caller when it must be).
            is_enabled: New enabled state, or None to keep it.
            retired: True to retire, False to restore, None to keep.
            user_id: Who retired it, recorded in ``retired_by``.
            commit: Commit and refresh; False only flushes.

        Returns:
            The flow.
        """
        if is_enabled and flow.agent_type == "mcp_code":
            from fastapi import HTTPException

            raise HTTPException(409, "Review this Code Mode version before activation.")
        if retired is True:
            flow.retired_at = datetime.now(timezone.utc)
            flow.retired_by = user_id
            flow.is_enabled = False
        elif retired is False:
            flow.retired_at = None
            flow.retired_by = None
            flow.is_enabled = False
        if is_enabled is not None and retired is None:
            flow.is_enabled = is_enabled
        db.add(flow)
        if commit:
            db.commit()
            db.refresh(flow)
        else:
            db.flush()
        return flow

    def get_system_created(
        self, db: Session, *, account_id: Optional[Union[str, UUID]] = None
    ) -> List[models.Flow]:
        """Account flows no user created (``created_by_user_id`` is NULL).

        Args:
            db: Database session.
            account_id: Limit to one account; all accounts when omitted.

        Returns:
            Matching account-owned, non-preset flows, oldest first.
        """
        query = self._ordinary(db).filter(
            self.model.account_id.isnot(None),
            self.model.is_preset.is_(False),
            self.model.created_by_user_id.is_(None),
        )
        if account_id is not None:
            query = query.filter(cast(self.model.account_id, String) == str(account_id))
        return query.order_by(self.model.created_at, self.model.id).all()

    def get_by_account(
        self,
        db: Session,
        account_id: Union[str, UUID],
        skip: int = 0,
        limit: int = 100,
    ) -> List[models.Flow]:
        """
        Retrieve flows for a specific account with pagination.
        """
        account_id_str = str(account_id) if isinstance(account_id, UUID) else account_id
        query = self._query_with_ai_model(db).filter(
            cast(self.model.account_id, String) == account_id_str
        )
        return query.offset(skip).limit(limit).all()

    def get_governed(
        self,
        db: Session,
        *,
        account_id: Union[str, UUID],
        limit: Optional[int] = None,
    ) -> List[models.Flow]:
        """Flows of an account whose pre-check obeys the governor (#2542).

        Args:
            db: Database session.
            account_id: Account to read.
            limit: Most flows returned, ordered by name; None for all.

        Returns:
            The account's non-preset flows with ``precheck.governor`` ``obey``.
        """
        query = (
            self._query_with_ai_model(db)
            .filter(
                self.model.account_id == account_id,
                self.model.is_preset.is_(False),
                self.model.precheck.isnot(None),
                self.model.precheck["governor"].astext == "obey",
            )
            .order_by(self.model.name, self.model.id)
        )
        if limit is not None:
            query = query.limit(limit)
        return query.all()

    def get_global_presets(
        self,
        db: Session,
        skip: int = 0,
        limit: int = 100,
    ) -> List[models.Flow]:
        """
        Retrieve global flow presets (presets with no account_id).

        Global presets are system-wide templates that are available to all accounts.
        """
        query = self._ordinary(db).filter(
            self.model.is_preset,
            self.model.account_id.is_(None),
        )
        return query.offset(skip).limit(limit).all()

    def get_presets_for_account(
        self,
        db: Session,
        account_id: Union[str, UUID],
        skip: int = 0,
        limit: int = 100,
        *,
        summary: bool = False,
    ) -> List[models.Flow]:
        """
        Retrieve flow presets available to an account.

        Returns global presets (account_id=None) plus account-specific presets.
        """
        from sqlalchemy import or_

        account_id_str = str(account_id) if isinstance(account_id, UUID) else account_id
        query = self._ordinary(db).filter(
            self.model.is_preset,
            or_(
                self.model.account_id.is_(None),
                cast(self.model.account_id, String) == account_id_str,
            ),
        )
        if summary:
            query = query.options(
                load_only(
                    self.model.id,
                    self.model.name,
                    self.model.description,
                    self.model.icon,
                    self.model.account_id,
                    self.model.source_preset_id,
                    self.model.trigger_event_source,
                    self.model.trigger_event_types,
                    self.model.allowed_mcp_tools,
                    self.model.git_clone_config,
                )
            )
        return query.offset(skip).limit(limit).all()

    def get_by_name_case_insensitive(
        self, db: Session, *, name: str, account_id: str | UUID | None
    ) -> models.Flow | None:
        """Resolve a delegation reference during allowlist validation."""
        return (
            self._ordinary(db)
            .filter(
                func.lower(self.model.name) == name.lower(),
                cast(self.model.account_id, String) == str(account_id),
            )
            .order_by(self.model.created_at.asc())
            .first()
        )

    def get_by_name_and_account(
        self,
        db: Session,
        name: str,
        account_id: Optional[Union[str, UUID]] = None,
    ) -> Optional[models.Flow]:
        """
        Retrieve a flow by name within an account scope.

        Args:
            db: Database session
            name: Flow name to search for
            account_id: Account ID (None for global presets)

        Returns:
            Flow if found, None otherwise
        """
        query = self._ordinary(db).filter(self.model.name == name)
        if account_id is None:
            query = query.filter(self.model.account_id.is_(None))
        else:
            account_id_str = (
                str(account_id) if isinstance(account_id, UUID) else account_id
            )
            query = query.filter(cast(self.model.account_id, String) == account_id_str)
        return query.first()

    def existing_global_preset_names(
        self, db: Session, *, names: list[str]
    ) -> set[str]:
        """Return the requested global preset names without loading flow bodies."""
        if not names:
            return set()
        query = select(self.model.name).where(
            ordinary_flow(),
            self.model.is_preset,
            self.model.account_id.is_(None),
            self.model.name.in_(names),
        )
        return set(db.scalars(query))

    def get_global_preset_by_name(
        self,
        db: Session,
        name: str,
    ) -> Optional[models.Flow]:
        """
        Retrieve a global preset by name.
        """
        return (
            self._ordinary(db)
            .filter(
                self.model.name == name,
                self.model.is_preset,
                self.model.account_id.is_(None),
            )
            .first()
        )

    def get_by_source_preset(
        self,
        db: Session,
        account_id: Union[str, UUID],
        source_preset_id: Union[str, UUID],
    ) -> Optional[models.Flow]:
        """Return the account flow cloned from ``source_preset_id``.

        Enabled flows win, then the oldest ``created_at``. A disabled clone
        is still returned so callers can refuse a second create.
        """
        account_id_str = str(account_id) if isinstance(account_id, UUID) else account_id
        preset_id_str = (
            str(source_preset_id)
            if isinstance(source_preset_id, UUID)
            else source_preset_id
        )
        return (
            self._ordinary(db)
            .filter(
                cast(self.model.account_id, String) == account_id_str,
                cast(self.model.source_preset_id, String) == preset_id_str,
                self.model.is_preset.is_(False),
            )
            .order_by(self.model.is_enabled.desc(), self.model.created_at.asc())
            .first()
        )

    def get_flow_execution_subscribers(
        self,
        db: Session,
        *,
        account_id: Union[str, UUID],
        upstream_flow_id: Union[str, UUID],
    ) -> List[models.Flow]:
        """Enabled flows of one account chained on ``upstream_flow_id`` (#1417).

        The upstream id lives inside the ``trigger_config`` JSON, so the
        account's ``flow_execution`` flows are read and filtered in Python;
        that set is small. Ordered by id so the firing order is stable.

        Args:
            db: Database session.
            account_id: Account that owns the upstream flow. A flow of another
                account that stores the same upstream id is never returned.
            upstream_flow_id: Flow whose execution just finished.

        Returns:
            The subscribed flows, possibly empty.
        """
        rows = (
            self._ordinary(db)
            .filter(
                cast(self.model.account_id, String) == str(account_id),
                self.model.trigger_event_source == "flow_execution",
                self.model.is_enabled.is_(True),
            )
            .order_by(self.model.id)
            .all()
        )
        wanted = str(upstream_flow_id)
        subscribers: List[models.Flow] = []
        for row in rows:
            if getattr(row, "is_preset", False):
                continue
            config: dict[str, Any] = (
                row.trigger_config if isinstance(row.trigger_config, dict) else {}
            )
            block = config.get("flow_execution")
            if isinstance(block, dict) and str(block.get("upstream_flow_id")) == wanted:
                subscribers.append(row)
        return subscribers

    def get_by_trigger(
        self,
        db: Session,
        *,
        event_source: str,
        event_type: str,
        project_id: Optional[str] = None,
        account_id: Optional[Union[str, UUID]] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> List[models.Flow]:
        """
        Retrieve flows that match a specific trigger event.

        Matching rules:
        - trigger_event_source: Must match exactly, OR be null (meaning "any source")
        - trigger_event_types: Event type must be in the array
        - trigger_project_ids: Project must match (if specified):
          - trigger_project_ids is null/empty (any project in org), OR
          - trigger_project_ids array contains project_id
        """
        from sqlalchemy import func, or_

        from preloop.sync.event_normalizer import matching_event_types

        # Event type matching: canonical name or a documented alias
        # (legacy dotted clones such as issue.opened).
        event_type_match = or_(
            *[
                self.model.trigger_event_types.any(name)
                for name in matching_event_types(event_type)
            ]
        )

        # Project matching: NULL or empty array both mean "any project"
        wildcard_project = or_(
            self.model.trigger_project_ids.is_(None),
            func.coalesce(func.array_length(self.model.trigger_project_ids, 1), 0) == 0,
        )
        if project_id:
            project_match = or_(
                # Flow accepts any project (no project filter or empty array)
                wildcard_project,
                # project_id is in trigger_project_ids array
                self.model.trigger_project_ids.any(project_id),
            )
        else:
            # No project_id provided - match flows with no project filter
            project_match = wildcard_project

        query = self._ordinary(db).filter(
            active_account(self.model.account_id),
            # Source matches exactly OR flow accepts any source (null)
            or_(
                self.model.trigger_event_source == event_source,
                self.model.trigger_event_source.is_(None),
            ),
            event_type_match,
            project_match,
        )
        if account_id:
            account_id_str = (
                str(account_id) if isinstance(account_id, UUID) else account_id
            )
            query = query.filter(cast(self.model.account_id, String) == account_id_str)
        return query.offset(skip).limit(limit).all()

    def get_scheduled(self, db: Session) -> List[models.Flow]:
        """
        Retrieve all flows with an active schedule (cron) trigger.

        Returns enabled, non-preset flows with
        ``trigger_event_source == 'schedule'`` and a schedule_config set.
        Used by the scheduler to reconcile cron jobs.
        """
        return (
            self._ordinary(db)
            .filter(
                active_account(self.model.account_id),
                self.model.trigger_event_source == "schedule",
                self.model.is_enabled.is_(True),
                self.model.is_preset.is_(False),
                self.model.schedule_config.isnot(None),
            )
            .all()
        )

    def _check_native_result(self, db: Session, flow: Any) -> None:
        """Validate the effective result mode, including inherited preset defaults."""
        from preloop.flow_presets import PRESET_SLUGS_BY_NAME
        from preloop.services.flow_result_schema import (
            check_native_result_schema,
            uses_openai_strict_results,
        )
        from preloop.models.crud import crud_ai_model
        from preloop.services.native_result import resolve_native_result

        preset = flow if getattr(flow, "is_preset", False) else None
        if getattr(flow, "source_preset_id", None):
            preset = self.get(db, id=flow.source_preset_id)
        slug = PRESET_SLUGS_BY_NAME.get(getattr(preset, "name", ""))
        enabled, _ = resolve_native_result(flow, preset_slug=slug)
        if enabled and flow.validate_result is not False and flow.result_schema:
            from preloop.services.model_routing import (
                parse_model_by_label,
                parse_model_routing,
            )

            model_ids = (
                {flow.ai_model_id}
                if flow.agent_type == "codex" and flow.ai_model_id
                else set()
            )
            routing = parse_model_routing(flow.agent_config)
            if routing:
                model_ids.update(
                    rule.ai_model_id
                    for rule in routing.rules
                    if rule.agent_type == "codex"
                )
            by_label = parse_model_by_label(flow.agent_config)
            if by_label and flow.agent_type == "codex":
                model_ids.update(
                    rule.ai_model_id for rule in by_label.root if rule.ai_model_id
                )
            config = flow.agent_config if isinstance(flow.agent_config, dict) else {}
            retry = config.get("retry_on_no_progress")
            if (
                isinstance(retry, dict)
                and retry.get("enabled")
                and retry.get("ai_model_id")
            ):
                model_ids.add(retry["ai_model_id"])
            for model_id in model_ids:
                model = crud_ai_model.get(db, id=model_id)
                if model is not None and uses_openai_strict_results(model):
                    check_native_result_schema(flow.result_schema)
                    break

    def check_chat_alias(
        self, db: Session, account_id: Any, alias: str | None, flow_id: Any = None
    ) -> None:
        """Serialize alias assignments and give a useful duplicate error."""
        if alias is None:
            return
        db.query(models.Account).filter_by(id=account_id).with_for_update().one()
        query = db.query(models.Flow).filter_by(account_id=account_id, chat_alias=alias)
        if flow_id is not None:
            query = query.filter(models.Flow.id != flow_id)
        if query.first() is not None:
            from fastapi import HTTPException

            raise HTTPException(409, "Chat alias is already used by another flow")

    def create(
        self,
        db: Session,
        *,
        flow_in: schemas.FlowCreate,
        account_id: Optional[Union[str, UUID]] = None,
        commit: bool = True,
        created_by_user_id: Optional[Union[str, UUID]] = None,
    ) -> models.Flow:
        """
        Create a new flow.

        Args:
            db: The database session.
            flow_in: The data for the new flow.
            account_id: Account ID (string or UUID).
            commit: Commit the new flow, or only flush it in a caller's transaction.
            created_by_user_id: User creating the flow, recorded as its owner.

        Returns:
            The created flow object.
        """
        if (flow_in.agent_type or "").strip().lower() == "mcp_code":
            from fastapi import HTTPException

            from preloop.services.mcp_code_flows import CodeFlowCreate

            if not isinstance(flow_in, CodeFlowCreate) or flow_in.is_enabled:
                raise HTTPException(409, "Create a draft from a completed execution.")
        self.check_chat_alias(db, account_id, flow_in.chat_alias)
        db_flow = self.model(**flow_in.model_dump())
        if created_by_user_id is not None:
            db_flow.created_by_user_id = UUID(str(created_by_user_id))
        if account_id:
            db_flow.account_id = (
                str(account_id) if isinstance(account_id, UUID) else account_id
            )
        self._check_native_result(db, db_flow)
        db.add(db_flow)
        if commit:
            db.commit()
            db.refresh(db_flow)
        else:
            db.flush()
        return db_flow

    def update(
        self,
        db: Session,
        *,
        db_obj: models.Flow,
        flow_in: schemas.FlowUpdate,
        account_id: Union[str, UUID],
        commit: bool = True,
    ) -> models.Flow:
        """
        Update an existing flow.

        Args:
            db: The database session.
            db_obj: The existing flow object to update.
            flow_in: The new data for the flow.
            account_id: Account ID (string or UUID).
            commit: Commit and refresh; False only flushes, so the caller
                can make this update part of a larger transaction.

        Returns:
            The updated flow object.
        """
        self.check_chat_alias(db, account_id, flow_in.chat_alias, db_obj.id)
        update_data = flow_in.model_dump(exclude_unset=True)
        from preloop.services.review_context import context_requested

        if "git_clone_config" in update_data and any(
            isinstance(repo, dict) and context_requested(repo)
            for repo in (db_obj.git_clone_config or {}).get("repositories", [])
        ):
            raise ValueError(
                "Remove pinned review configuration through owner administration first"
            )
        if (
            db_obj.agent_type == "mcp_code"
            or (flow_in.agent_type or "").strip().lower() == "mcp_code"
        ) and update_data != {"is_enabled": False}:
            from fastapi import HTTPException

            raise HTTPException(409, "Use the Code Mode draft and review controls.")
        previous_hook = db_obj.webhook_config or {}
        replacement_hook = update_data.get("webhook_config")
        if isinstance(previous_hook, dict) and isinstance(replacement_hook, dict):
            previous_secret = previous_hook.get("webhook_secret")
            replacement_secret = replacement_hook.get("webhook_secret")
            if (
                previous_secret
                and replacement_secret
                and replacement_secret != previous_secret
            ):
                update_data["webhook_secret_rotated_at"] = datetime.now(timezone.utc)
        update_data["account_id"] = (
            str(account_id) if isinstance(account_id, UUID) else account_id
        )
        from types import SimpleNamespace

        relevant = (
            "agent_type",
            "agent_config",
            "git_clone_config",
            "result_schema",
            "ai_model_id",
            "validate_result",
            "source_preset_id",
            "is_preset",
            "name",
        )
        effective = SimpleNamespace(
            **{key: update_data.get(key, getattr(db_obj, key)) for key in relevant}
        )
        mode_fields = {
            "agent_type",
            "result_schema",
            "ai_model_id",
            "validate_result",
            "source_preset_id",
            "is_preset",
            "git_clone_config",
        }
        changed_mode = any(
            key in update_data and update_data[key] != getattr(db_obj, key)
            for key in mode_fields
        )
        config_keys = (
            "native_result",
            "model_routing",
            "model_by_label",
            "retry_on_no_progress",
        )
        old_config = (
            db_obj.agent_config if isinstance(db_obj.agent_config, dict) else {}
        )
        new_config = (
            effective.agent_config if isinstance(effective.agent_config, dict) else {}
        )
        changed_mode = changed_mode or any(
            old_config.get(key) != new_config.get(key) for key in config_keys
        )
        if effective.is_preset and effective.name != db_obj.name:
            changed_mode = True
        enabling = update_data.get("is_enabled") is True and not db_obj.is_enabled
        # Always permit stopping a legacy flow; re-enabling validates its mode.
        if update_data.get("is_enabled") is not False and (changed_mode or enabling):
            self._check_native_result(db, effective)
        for field, value in update_data.items():
            setattr(db_obj, field, value)
        db.add(db_obj)
        if not commit:
            db.flush()
            return db_obj
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def get_delete_blockers(
        self, db: Session, *, flow_id: UUID, account_id: UUID
    ) -> FlowDeleteBlockers:
        """Return rows whose ON DELETE RESTRICT keys would block deleting a flow.

        Covers CI identities bound to the flow, security maintenance releases
        that name it as their audit, implementation or recheck flow, and
        security maintenance baselines whose audit evidence is one of the
        flow's executions (deleting the flow would delete that execution).

        Args:
            db: The database session.
            flow_id: The flow that would be deleted.
            account_id: The caller's account; only its rows are named.

        Returns:
            The blocking references. Falsy when the flow can be deleted.
        """
        ci_rows = (
            db.query(
                models.CiPrincipal.id,
                models.CiPrincipal.name,
                models.CiPrincipal.is_active,
                models.CiPrincipal.account_id,
            )
            .filter(models.CiPrincipal.flow_id == flow_id)
            .order_by(models.CiPrincipal.name, models.CiPrincipal.id)
            .all()
        )
        release = models.SecurityMaintenanceRelease
        release_rows = (
            db.query(release.id, release.display_name, release.account_id)
            .filter(
                or_(
                    release.audit_flow_id == flow_id,
                    release.implementation_flow_id == flow_id,
                    release.recheck_flow_id == flow_id,
                )
            )
            .order_by(release.display_name, release.id)
            .all()
        )
        baseline = models.SecurityMaintenanceBaseline
        baseline_rows = (
            db.query(baseline.account_id)
            .join(
                models.FlowExecution,
                models.FlowExecution.id == baseline.audit_execution_id,
            )
            .filter(models.FlowExecution.flow_id == flow_id)
            .all()
        )
        own = str(account_id)
        others = sum(
            1
            for row in (*ci_rows, *release_rows, *baseline_rows)
            if str(row.account_id) != own
        )
        return FlowDeleteBlockers(
            ci_identities=[
                FlowReference(id=row.id, name=row.name, is_active=row.is_active)
                for row in ci_rows
                if str(row.account_id) == own
            ],
            security_maintenance_releases=[
                FlowReference(id=row.id, name=row.display_name)
                for row in release_rows
                if str(row.account_id) == own
            ],
            security_maintenance_baselines=sum(
                1 for row in baseline_rows if str(row.account_id) == own
            ),
            other_account_references=others,
        )

    def lock_for_delete(
        self,
        db: Session,
        *,
        flow_id: Union[str, UUID],
        account_id: Union[str, UUID],
    ) -> bool:
        """Lock a flow row so that checks made before its delete stay true.

        Starting a run takes a share lock on its flow row, so this waits for
        runs being started and holds back new ones until the transaction ends.

        Args:
            db: Database session; the lock lasts until it commits or rolls back.
            flow_id: Flow to lock.
            account_id: The account that owns the flow.

        Returns:
            False when the flow no longer exists in the account.
        """
        query = select(self.model.id).where(
            ordinary_flow(),
            self.model.id == UUID(str(flow_id)),
            self.model.account_id == UUID(str(account_id)),
        )
        return db.execute(query.with_for_update()).scalar_one_or_none() is not None

    def remove(
        self, db: Session, *, id: Union[str, UUID], account_id: Union[str, UUID]
    ) -> Optional[models.Flow]:
        """Remove a flow with its runs, in a fixed number of statements.

        The database removes or unlinks what points at the runs. They are not
        loaded: a run carries its evidence and workspace archives.

        Args:
            db: The database session.
            id: The ID of the flow to remove (string or UUID).
            account_id: The ID of the account (string or UUID).

        Returns:
            The removed flow object if found and deleted, otherwise None.
        """
        db_flow: Optional[models.Flow] = (
            self._ordinary(db)
            .filter(
                self.model.id == UUID(str(id)),
                self.model.account_id == UUID(str(account_id)),
            )
            .first()
        )
        if db_flow is None:
            return None
        flow_id = db_flow.id
        run, usage = models.FlowExecution, models.ApiUsage
        # Usage rows outlive the flow. Clear both links in one write: the keys
        # would write each row twice, and a statement trigger on the table
        # moves every written row out of the usage totals and back. A row that
        # also names another flow keeps that link, so the keys handle it.
        db.query(usage).filter(
            usage.flow_execution_id.in_(select(run.id).where(run.flow_id == flow_id)),
            or_(usage.flow_id == flow_id, usage.flow_id.is_(None)),
        ).update(
            {usage.flow_id: None, usage.flow_execution_id: None},
            synchronize_session=False,
        )
        # Runs of one flow point at each other through two foreign keys
        # without ON DELETE (a parked run at its resume, a retry at the run it
        # retried), so clear the links first.
        db.query(run).filter(
            run.flow_id == flow_id,
            or_(
                run.resume_execution_id.isnot(None),
                run.retry_of_execution_id.isnot(None),
            ),
        ).update(
            {run.resume_execution_id: None, run.retry_of_execution_id: None},
            synchronize_session=False,
        )
        db.query(run).filter(run.flow_id == flow_id).delete(synchronize_session=False)
        # The ORM cascade must not act on runs that were loaded earlier.
        db.expire(db_flow, ["executions"])
        db.delete(db_flow)
        db.commit()
        return db_flow
