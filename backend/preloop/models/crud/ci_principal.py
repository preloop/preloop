"""Transactional restricted CI lifecycle and fresh authorization lookups."""

import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import NotRequired, Optional, TypedDict
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_flow
from preloop.plugins.ci_authorization import can_administer_ci, can_authorize_ci
from preloop.schemas.ci_principal import CiAction, CiGrant

from .api_key import CRUDApiKey
from .audit_log import CRUDAuditLog


class CiProjectMismatchError(ValueError):
    """The shared flow checkout and trigger lists disagree."""


def stored_binding(
    principal: models.CiPrincipal,
) -> tuple[UUID, str, dict[str, object]]:
    """The identity's provisioning snapshot, as compared with its flow today.

    The first release of platform-posted review (``platform_review``) wrote
    which provider writes the flow could cause into the snapshot. That key is
    ignored: the control plane posts with a token of its own, so the flow's
    posting settings give an identity no authority and must not invalidate it.
    Everything else in the snapshot is compared exactly.
    """
    snapshot = principal.repository_binding
    if isinstance(snapshot, dict):
        snapshot = {k: v for k, v in snapshot.items() if k != "platform_review"}
    return (principal.tracker_id, principal.repository_identifier, snapshot)


class CiRepositoryBinding(TypedDict):
    """Provider fields that determine the administrator-approved clone target."""

    slug: str
    tracker_type: str
    tracker_url: Optional[str]
    organization_id: str
    publication_mode: NotRequired[str]
    ci_project_selection: NotRequired[bool]


@dataclass(frozen=True)
class CiAuthorizationContext:
    """Machine identity without a human user or ambient owner permissions."""

    account_id: UUID
    principal_id: UUID
    key_id: UUID
    project_id: UUID
    flow_id: UUID
    tracker_id: UUID
    repository_identifier: str
    repository_slug: str
    tracker_type: str
    tracker_url: Optional[str]
    actions: frozenset[CiAction]
    credential_version: int = 1


@dataclass(frozen=True)
class CiTokenInspection:
    """Safe attribution distinct from a valid authorization context."""

    recognized: bool
    context: Optional[CiAuthorizationContext] = None
    account_id: Optional[UUID] = None
    principal_id: Optional[UUID] = None
    key_id: Optional[UUID] = None
    project_id: Optional[UUID] = None
    flow_id: Optional[UUID] = None
    denial_reason: Optional[str] = None


@dataclass(frozen=True)
class CiFlowBinding:
    """A CI identity bound to a flow, with its key lifetime metadata."""

    principal: models.CiPrincipal
    active_key_count: int
    key_expires_at: Optional[datetime]


class CRUDCiPrincipal:
    """CI-only entry points. There is deliberately no generic delete/update."""

    def get(
        self, db: Session, *, account_id: UUID, principal_id: UUID, lock: bool = False
    ) -> Optional[models.CiPrincipal]:
        """Read current account-local state, bypassing identity-map snapshots."""
        query = (
            db.query(models.CiPrincipal)
            .populate_existing()
            .filter(
                models.CiPrincipal.account_id == account_id,
                models.CiPrincipal.id == principal_id,
            )
        )
        if lock:
            query = query.with_for_update()
        return query.first()

    def list_bound_to_flows(
        self, db: Session, *, account_id: UUID, flow_ids: list[UUID]
    ) -> list[CiFlowBinding]:
        """Read the account's CI identities bound to flows, with key lifetimes.

        Two queries regardless of the number of flows. Only metadata is read:
        key counts and the soonest expiry among active, unexpired keys.

        Args:
            db: Database session.
            account_id: Account whose identities are listed.
            flow_ids: Flows to look up.

        Returns:
            One binding per identity, ordered by name.
        """
        if not flow_ids:
            return []
        principals = (
            db.query(models.CiPrincipal)
            .filter(
                models.CiPrincipal.account_id == account_id,
                models.CiPrincipal.flow_id.in_(flow_ids),
            )
            .order_by(models.CiPrincipal.name.asc(), models.CiPrincipal.id.asc())
            .all()
        )
        if not principals:
            return []
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        keys = (
            db.query(models.ApiKey.ci_principal_id, models.ApiKey.expires_at)
            .filter(
                models.ApiKey.account_id == account_id,
                models.ApiKey.ci_principal_id.in_([p.id for p in principals]),
                models.ApiKey.credential_type == "restricted_ci",
                models.ApiKey.is_active.is_(True),
            )
            .all()
        )
        counts: dict[UUID, int] = {}
        soonest: dict[UUID, datetime] = {}
        for principal_id, expires_at in keys:
            if expires_at is not None and expires_at <= now:
                continue
            counts[principal_id] = counts.get(principal_id, 0) + 1
            if expires_at is not None and (
                principal_id not in soonest or expires_at < soonest[principal_id]
            ):
                soonest[principal_id] = expires_at
        return [
            CiFlowBinding(
                principal=principal,
                active_key_count=counts.get(principal.id, 0),
                key_expires_at=soonest.get(principal.id),
            )
            for principal in principals
        ]

    def _binding(
        self, db: Session, *, account_id: UUID, grant: CiGrant
    ) -> tuple[UUID, str, CiRepositoryBinding]:
        """Require local resources and an explicit single-repository binding."""
        row = (
            db.query(models.Project, models.Organization, models.Tracker)
            .join(
                models.Organization,
                models.Project.organization_id == models.Organization.id,
            )
            .join(models.Tracker, models.Organization.tracker_id == models.Tracker.id)
            .populate_existing()
            .filter(
                models.Project.id == grant.project_id,
                models.Tracker.account_id == account_id,
                models.Project.is_active.is_(True),
                models.Organization.is_active.is_(True),
                models.Tracker.is_active.is_(True),
            )
            .first()
        )
        flow = (
            db.query(models.Flow)
            .populate_existing()
            .filter(
                ordinary_flow(),
                models.Flow.id == grant.flow_id,
                models.Flow.account_id == account_id,
                models.Flow.is_enabled.is_(True),
            )
            .first()
        )
        if row is None or flow is None:
            raise ValueError("CI binding requires active account-local resources")
        project, _organization, tracker = row
        configuration = flow.git_clone_config
        if (
            not isinstance(configuration, dict)
            or configuration.get("enabled") is not True
        ):
            raise ValueError("CI flow requires an enabled repository binding")
        repositories = configuration.get("repositories", [])
        shared = configuration.get("ci_project_selection") is True
        selected = (
            [
                repo
                for repo in repositories
                if isinstance(repo, dict) and repo.get("project_id") == str(project.id)
            ]
            if isinstance(repositories, list)
            else []
        )
        projects = flow.trigger_project_ids or []
        from preloop.services.read_only_review import (
            read_only_private_runner,
            read_only_review,
        )

        if (
            shared
            and selected
            and set(projects)
            != {
                repo.get("project_id")
                for repo in repositories
                if isinstance(repo, dict)
            }
        ):
            raise CiProjectMismatchError("Shared flow project mismatch")

        # Read-only review may also run on a named private runner pool with a
        # Codex host profile; every other CI flow is hosted.
        private_review = read_only_review(configuration) and read_only_private_runner(
            flow
        )
        if (
            (flow.runner_pool != "server" and not private_review)
            or not isinstance(repositories, list)
            or len(selected) != 1
            or selected[0].get("tracker_id") != str(tracker.id)
            or selected[0].get("repository_url")
            or (
                not shared and (projects != [str(project.id)] or len(repositories) != 1)
            )
            or (
                shared
                and (
                    configuration.get("publication_mode") != "read_only"
                    or str(project.id) not in projects
                    or len(projects) != len(set(projects))
                )
            )
        ):
            raise ValueError(
                "CI flow must bind exactly the selected project repository"
            )
        if not project.slug or not project.identifier:
            raise ValueError(
                "CI repository requires a provider identifier and clone slug"
            )
        from preloop.services.read_only_review import (
            read_only_review,
            validate_read_only_flow,
        )
        from preloop.services.review_context import require_primary_only

        require_primary_only(selected[0])
        validate_read_only_flow(flow)
        extra = {}
        if read_only_review(configuration):
            from preloop.services.publication_credentials import (
                validate_publication_tracker,
            )

            validate_publication_tracker(tracker)
            # Preserve legacy snapshots exactly. Opted-in identities cannot be
            # silently changed to a write-capable mode (or vice versa).
            extra["publication_mode"] = "read_only"
            if shared:
                extra["ci_project_selection"] = True
        return (
            tracker.id,
            project.identifier,
            {
                "slug": project.slug,
                "tracker_type": tracker.tracker_type,
                "tracker_url": tracker.url,
                "organization_id": str(project.organization_id),
                **extra,
            },
        )

    def _authorize(
        self, db: Session, *, actor: models.User, operation: str, grant: CiGrant | None
    ) -> None:
        """Require a current human and edition-specific resource authority."""
        if grant is None and operation not in {"capabilities", "manage_capabilities"}:
            raise PermissionError("CI administration requires a resource grant")
        key = getattr(actor, "_auth_api_key", None)
        if key is not None and key.requires_machine_authorization is True:
            raise PermissionError("CI credentials cannot administer identities")
        # populate_existing may refresh actor itself. Preserve the request's
        # account scope before that refresh so stale objects cannot pivot a
        # previously selected principal into another account's owner authority.
        expected_user_id = actor.id
        expected_account_id = actor.account_id
        human = (
            db.query(models.User)
            .populate_existing()
            .filter(models.User.id == expected_user_id)
            .first()
        )
        account = (
            db.query(models.Account)
            .populate_existing()
            .filter(models.Account.id == expected_account_id)
            .first()
        )
        if (
            human is None
            or not human.is_active
            or account is None
            or not account.is_active
            or human.account_id != account.id
            or not can_administer_ci(
                human, operation, grant, is_owner=account.primary_user_id == human.id
            )
        ):
            raise PermissionError("CI administration denied")
        if grant is not None and operation not in {
            "disable",
            "revoke",
            "narrow",
            "view",
        }:
            self._binding(db, account_id=account.id, grant=grant)

    def _audit(
        self,
        db: Session,
        *,
        actor: models.User,
        principal: models.CiPrincipal,
        operation: str,
        key_id: Optional[UUID] = None,
    ) -> None:
        """Write safe attribution atomically with lifecycle changes."""
        CRUDAuditLog(models.AuditLog).log_action(
            db,
            account_id=principal.account_id,
            user_id=actor.id,
            action=f"ci_identity_{operation}",
            resource_type="ci_principal",
            resource_id=str(principal.id),
            status="success",
            commit=False,
            details={
                "principal_id": str(principal.id),
                "key_id": str(key_id) if key_id else None,
                "grant": principal.grant,
            },
        )

    def _issue_key(
        self,
        db: Session,
        *,
        actor: models.User,
        principal: models.CiPrincipal,
        actions: tuple[CiAction, ...],
        expires_at: Optional[datetime],
    ) -> tuple[models.ApiKey, str]:
        """Disclose a high-entropy token once; persist only its fingerprint."""
        grant = CiGrant.model_validate(principal.grant)
        if (
            not actions
            or len(set(actions)) != len(actions)
            or not set(actions) <= set(grant.actions)
        ):
            raise ValueError(
                "Key actions must be a nonempty subset of the principal grant"
            )
        stored_expiry = None
        if expires_at is not None:
            expiry = (
                expires_at.replace(tzinfo=timezone.utc)
                if expires_at.tzinfo is None
                else expires_at
            )
            if expiry <= datetime.now(timezone.utc):
                raise ValueError("CI key expiry must be in the future")
            # ApiKey's timestamp column is naive UTC. Never let the database
            # session timezone extend validity when an aware value is supplied.
            stored_expiry = expiry.astimezone(timezone.utc).replace(tzinfo=None)
        token = f"ci_{secrets.token_urlsafe(32)}"
        api_keys = CRUDApiKey(models.ApiKey)
        key = models.ApiKey(
            name=f"CI {principal.id} {secrets.token_hex(4)}",
            account_id=principal.account_id,
            user_id=actor.id,
            key=None,
            key_hash=api_keys.build_key_hash(token),
            key_prefix=api_keys.build_key_prefix(token),
            is_active=True,
            expires_at=stored_expiry,
            scopes=[],
            credential_type="restricted_ci",
            credential_version=1,
            ci_principal_id=principal.id,
            ci_actions=[action.value for action in actions],
        )
        db.add(key)
        db.flush()
        return key, token

    def _new_identity(
        self, db: Session, *, actor: models.User, name: str, grant: CiGrant
    ) -> models.CiPrincipal:
        """Create the immutable repository binding inside the caller's transaction."""
        tracker_id, identifier, repository_binding = self._binding(
            db, account_id=actor.account_id, grant=grant
        )
        principal = models.CiPrincipal(
            name=name,
            account_id=actor.account_id,
            administered_by_user_id=actor.id,
            is_active=True,
            credential_version=1,
            project_id=grant.project_id,
            flow_id=grant.flow_id,
            tracker_id=tracker_id,
            repository_identifier=identifier,
            repository_binding=repository_binding,
            grant=grant.model_dump(mode="json"),
        )
        db.add(principal)
        db.flush()
        return principal

    def provision_identity(
        self, db: Session, *, actor: models.User, name: str, grant: CiGrant
    ) -> models.CiPrincipal:
        """Reserve a human-reviewed binding without generating any credentials."""
        if not name.strip() or len(name) > 100:
            raise ValueError("Invalid CI identity name")
        self._authorize(db, actor=actor, operation="provision", grant=grant)
        principal = self._new_identity(db, actor=actor, name=name, grant=grant)
        self._audit(db, actor=actor, principal=principal, operation="provision")
        return principal

    def provision(
        self,
        db: Session,
        *,
        actor: models.User,
        name: str,
        grant: CiGrant,
        key_actions: Optional[tuple[CiAction, ...]] = None,
        expires_at: Optional[datetime] = None,
        commit: bool = True,
    ) -> tuple[models.CiPrincipal, models.ApiKey, str]:
        """Internal provisioning only; no usable public setup during rollout."""
        grant = CiGrant.model_validate(grant)
        if not name.strip() or len(name) > 100:
            raise ValueError("CI identity name must contain 1 to 100 characters")
        self._authorize(db, actor=actor, operation="provision", grant=grant)
        actions = grant.actions if key_actions is None else key_actions
        if not actions or not set(actions) <= set(grant.actions):
            raise ValueError("Invalid key action ceiling")
        try:
            principal = self._new_identity(db, actor=actor, name=name, grant=grant)
            key, token = self._issue_key(
                db,
                actor=actor,
                principal=principal,
                actions=actions,
                expires_at=expires_at,
            )
            self._audit(
                db,
                actor=actor,
                principal=principal,
                operation="provision",
                key_id=key.id,
            )
            if commit:
                db.commit()
            return principal, key, token
        except Exception:
            db.rollback()
            raise

    def change(
        self,
        db: Session,
        *,
        actor: models.User,
        principal_id: UUID,
        grant: Optional[CiGrant] = None,
        enabled: Optional[bool] = None,
        extend_keys: bool = False,
    ) -> models.CiPrincipal:
        """Change actions or enabled state; resource identity remains immutable.

        A key carries its own action list, so widening the grant alone does
        not widen a key that is already in use. With ``extend_keys`` the
        actions this change adds to the grant are also added to the
        identity's active keys, in place: no new identity, no rotation, the
        token in the caller's CI keeps working and gains exactly those
        actions. Requires a grant. When the grant adds nothing (a repeated
        call, a narrowing) no key is touched.
        """
        principal = self.get(
            db, account_id=actor.account_id, principal_id=principal_id, lock=True
        )
        if principal is None:
            raise ValueError("CI identity not found")
        if principal.flow_id is None:
            raise ValueError("CI identity is retired; provision a new identity")
        current = CiGrant.model_validate(principal.grant)
        if grant is not None:
            grant = CiGrant.model_validate(grant)
        operation = "change"
        if enabled is False and grant is None:
            operation = "disable"
        elif (
            enabled is not True
            and grant is not None
            and set(grant.actions) <= set(current.actions)
        ):
            operation = "narrow"
        self._authorize(db, actor=actor, operation=operation, grant=grant or current)
        if grant is not None and (
            grant.project_id != principal.project_id
            or grant.flow_id != principal.flow_id
        ):
            raise ValueError("CI binding is immutable; provision a new identity")
        if extend_keys and grant is None:
            raise ValueError("Extending keys requires a grant")
        # What this change adds to the grant. Empty for a repeated call or a
        # narrowing one: extending keys is then a no-op, never an error, and
        # a non-empty list always went through the widening authorization.
        added = (
            [a for a in grant.actions if a not in current.actions]
            if grant is not None
            else []
        )
        try:
            if grant is not None:
                principal.grant = grant.model_dump(mode="json")
            if enabled is not None:
                principal.is_active = enabled
            operation = "disable" if enabled is False else "change"
            self._audit(db, actor=actor, principal=principal, operation=operation)
            if extend_keys and added:
                keys = (
                    db.query(models.ApiKey)
                    .populate_existing()
                    .filter(
                        models.ApiKey.ci_principal_id == principal.id,
                        models.ApiKey.account_id == principal.account_id,
                        models.ApiKey.is_active.is_(True),
                        models.ApiKey.credential_type == "restricted_ci",
                    )
                    .with_for_update()
                    .all()
                )
                for key in keys:
                    held = list(key.ci_actions or [])
                    extra = [a.value for a in added if a.value not in held]
                    if extra:
                        key.ci_actions = held + extra
                        self._audit(
                            db,
                            actor=actor,
                            principal=principal,
                            operation="extend_key",
                            key_id=key.id,
                        )
            db.commit()
            return principal
        except Exception:
            db.rollback()
            raise

    def retire(
        self, db: Session, *, actor: models.User, principal_id: UUID
    ) -> models.CiPrincipal:
        """Permanently disable an identity and release its flow binding.

        Disables the identity, revokes all of its keys and clears ``flow_id``
        so the bound flow can be deleted. The grant (including the original
        flow id), execution attribution and audit history are kept. A retired
        identity cannot be re-enabled; provision a new one instead. Retiring
        an already retired identity is a no-op.

        Raises:
            ValueError: The identity does not exist in the actor's account.
            PermissionError: The actor may not disable this identity.
        """
        principal = self.get(
            db, account_id=actor.account_id, principal_id=principal_id, lock=True
        )
        if principal is None:
            raise ValueError("CI identity not found")
        # Retiring only removes capability, so the disable authority applies.
        self._authorize(
            db,
            actor=actor,
            operation="disable",
            grant=CiGrant.model_validate(principal.grant),
        )
        if principal.flow_id is None:
            return principal
        try:
            db.query(models.ApiKey).filter(
                models.ApiKey.ci_principal_id == principal.id,
                models.ApiKey.account_id == principal.account_id,
                models.ApiKey.is_active.is_(True),
            ).update({models.ApiKey.is_active: False}, synchronize_session="fetch")
            principal.is_active = False
            principal.flow_id = None
            self._audit(db, actor=actor, principal=principal, operation="retire")
            db.commit()
            return principal
        except Exception:
            db.rollback()
            raise

    def rotate(
        self,
        db: Session,
        *,
        actor: models.User,
        principal_id: UUID,
        key_id: UUID,
        expires_at: Optional[datetime] = None,
    ) -> tuple[models.ApiKey, str]:
        """Replace one key atomically without altering principal-owned objects."""
        principal = self.get(
            db, account_id=actor.account_id, principal_id=principal_id, lock=True
        )
        if principal is None or not principal.is_active:
            raise ValueError("Active CI identity required")
        grant = CiGrant.model_validate(principal.grant)
        self._authorize(db, actor=actor, operation="rotate", grant=grant)
        old = (
            db.query(models.ApiKey)
            .populate_existing()
            .filter(
                models.ApiKey.id == key_id,
                models.ApiKey.ci_principal_id == principal.id,
                models.ApiKey.account_id == actor.account_id,
            )
            .with_for_update()
            .first()
        )
        if (
            old is None
            or not old.is_valid()
            or old.credential_type != "restricted_ci"
            or old.credential_version != 1
        ):
            raise ValueError("Valid CI key required")
        if old.scopes != [] or old.key is not None or not old.key_hash:
            raise ValueError("Valid CI key required")
        try:
            old_actions = (
                tuple(CiAction(action) for action in old.ci_actions)
                if isinstance(old.ci_actions, list)
                else ()
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("Valid CI key required") from exc
        if not old_actions or len(set(old_actions)) != len(old_actions):
            raise ValueError("Valid CI key required")
        ceiling = tuple(action for action in grant.actions if action in old_actions)
        try:
            key, token = self._issue_key(
                db,
                actor=actor,
                principal=principal,
                actions=ceiling,
                expires_at=expires_at if expires_at is not None else old.expires_at,
            )
            old.is_active = False
            self._audit(
                db, actor=actor, principal=principal, operation="rotate", key_id=key.id
            )
            self._audit(
                db, actor=actor, principal=principal, operation="revoke", key_id=old.id
            )
            db.commit()
            return key, token
        except Exception:
            db.rollback()
            raise

    def revoke_key(
        self, db: Session, *, actor: models.User, principal_id: UUID, key_id: UUID
    ) -> None:
        """Revocation changes only key authentication, never resource ownership."""
        principal = self.get(
            db, account_id=actor.account_id, principal_id=principal_id, lock=True
        )
        if principal is None:
            raise ValueError("CI identity not found")
        self._authorize(
            db,
            actor=actor,
            operation="revoke",
            grant=CiGrant.model_validate(principal.grant),
        )
        key = (
            db.query(models.ApiKey)
            .filter(
                models.ApiKey.id == key_id,
                models.ApiKey.ci_principal_id == principal.id,
                models.ApiKey.account_id == actor.account_id,
            )
            .first()
        )
        if key is None:
            raise ValueError("CI key not found")
        try:
            key.is_active = False
            self._audit(
                db, actor=actor, principal=principal, operation="revoke", key_id=key.id
            )
            db.commit()
        except Exception:
            db.rollback()
            raise

    def authenticate(
        self, db: Session, *, token: str
    ) -> Optional[CiAuthorizationContext]:
        """Intersect fresh account, principal, key, binding and typed grant state."""
        # No optional audit/off scope mode applies to this credential type.
        key = CRUDApiKey(models.ApiKey).get_by_key(
            db, key=token, include_restricted=True
        )
        return self._context_for_key(db, key=key)

    def inspect_tokens(
        self, db: Session, *, tokens: tuple[str, ...]
    ) -> CiTokenInspection:
        """Recognize machine markers, retaining safe IDs on invalid credentials.

        Attribution cannot authorize: a disabled principal or revoked key still
        has an audit identity, but no valid context. Ambiguous transports never
        authorize and use the first recognized key solely for denial attribution.
        """
        inspection = CiTokenInspection(recognized=False)
        context = None
        for token in tokens:
            key = CRUDApiKey(models.ApiKey).get_by_key(
                db, key=token, include_restricted=True
            )
            if key is not None and key.requires_machine_authorization is True:
                if not inspection.recognized:
                    principal = (
                        self.get(
                            db,
                            account_id=key.account_id,
                            principal_id=key.ci_principal_id,
                        )
                        if key.ci_principal_id is not None
                        else None
                    )
                    inspection = CiTokenInspection(
                        recognized=True,
                        account_id=key.account_id,
                        principal_id=key.ci_principal_id,
                        key_id=key.id,
                        project_id=principal.project_id if principal else None,
                        flow_id=principal.flow_id if principal else None,
                        denial_reason=(
                            "ci_key_inactive"
                            if not key.is_active
                            else "ci_key_expired"
                            if key.is_expired
                            else "ci_principal_inactive"
                            if principal and not principal.is_active
                            else "ci_credential_invalid"
                        ),
                    )
                context = self._context_for_key(db, key=key)
        return replace(inspection, context=context if len(tokens) == 1 else None)

    def authorize(
        self, db: Session, *, context: CiAuthorizationContext, action: CiAction
    ) -> CiAuthorizationContext:
        """Revalidate machine authority at every downstream operation boundary.

        A request context conveys attribution, never a durable permission cache.
        The stored key, principal, account, grant and binding are reread before
        any protected CRUD or side effect. Extensions can only deny this ceiling.
        """
        key = CRUDApiKey(models.ApiKey).get(
            db, id=context.key_id, account_id=str(context.account_id)
        )
        fresh = self._context_for_key(db, key=key)
        if (
            fresh is None
            or replace(context, actions=fresh.actions) != fresh
            or action not in fresh.actions
            or not can_authorize_ci(fresh, action)
        ):
            raise PermissionError("Restricted CI authorization denied")
        return fresh

    def record_key_usage(self, db: Session, *, context: CiAuthorizationContext) -> None:
        """Persist authorized request activity at most once per minute.

        Called by the authentication boundary after authorization succeeds.
        The conditional update also throttles concurrent requests across workers.
        """
        from sqlalchemy import or_

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        changed = (
            db.query(models.ApiKey)
            .filter(
                models.ApiKey.id == context.key_id,
                models.ApiKey.account_id == context.account_id,
                models.ApiKey.ci_principal_id == context.principal_id,
                models.ApiKey.is_active.is_(True),
                or_(
                    models.ApiKey.last_used_at.is_(None),
                    models.ApiKey.last_used_at < now - timedelta(minutes=1),
                ),
            )
            .update({models.ApiKey.last_used_at: now}, synchronize_session=False)
        )
        if changed:
            db.commit()

    def authorize_principal(
        self, db: Session, *, context: CiAuthorizationContext, action: CiAction
    ) -> CiAuthorizationContext:
        """Authorize future dispatch without tying stable work to one API key.

        The accepted execution snapshot supplies attribution. Key revocation
        affects API use; account, principal, grant and binding still govern
        every future launch. This entry point is not request authentication.
        """
        principal = self.get(
            db, account_id=context.account_id, principal_id=context.principal_id
        )
        account = (
            db.query(models.Account)
            .populate_existing()
            .filter(models.Account.id == context.account_id)
            .first()
        )
        if (
            principal is None
            or not principal.is_active
            or principal.credential_version != 1
            or account is None
            or not account.is_active
        ):
            raise PermissionError("Restricted CI dispatch denied")
        try:
            grant = CiGrant.model_validate(principal.grant)
            binding = self._binding(db, account_id=context.account_id, grant=grant)
            if (
                grant.project_id != principal.project_id
                or grant.flow_id != principal.flow_id
                or binding != stored_binding(principal)
            ):
                raise ValueError("CI binding changed")
            fresh = CiAuthorizationContext(
                account_id=principal.account_id,
                principal_id=principal.id,
                key_id=context.key_id,
                project_id=grant.project_id,
                flow_id=grant.flow_id,
                tracker_id=principal.tracker_id,
                repository_identifier=principal.repository_identifier,
                repository_slug=binding[2]["slug"],
                tracker_type=binding[2]["tracker_type"],
                tracker_url=binding[2]["tracker_url"],
                actions=frozenset(grant.actions),
            )
        except (ValidationError, ValueError, TypeError):
            raise PermissionError("Restricted CI dispatch denied") from None
        if (
            replace(context, actions=fresh.actions) != fresh
            or action not in fresh.actions
            or not can_authorize_ci(fresh, action)
        ):
            raise PermissionError("Restricted CI dispatch denied")
        return fresh

    def _context_for_key(
        self, db: Session, *, key: Optional[models.ApiKey]
    ) -> Optional[CiAuthorizationContext]:
        """Build an independent current context, without invoking human auth."""
        if key is None:
            return None
        db.refresh(key)
        if (
            key.credential_type != "restricted_ci"
            or key.credential_version != 1
            or key.ci_principal_id is None
            or key.scopes != []
            or not key.is_valid()
            or key.key is not None
            or not key.key_hash
        ):
            return None
        principal = self.get(
            db,
            account_id=key.account_id,
            principal_id=key.ci_principal_id,
        )
        account = (
            db.query(models.Account)
            .populate_existing()
            .filter(models.Account.id == key.account_id)
            .first()
        )
        if (
            principal is None
            or not principal.is_active
            or principal.credential_version != 1
            or account is None
            or not account.is_active
        ):
            return None
        try:
            grant = CiGrant.model_validate(principal.grant)
            if (
                grant.project_id != principal.project_id
                or grant.flow_id != principal.flow_id
            ):
                return None
            actions = (
                tuple(CiAction(action) for action in key.ci_actions)
                if isinstance(key.ci_actions, list)
                else ()
            )
            if not actions or len(set(actions)) != len(actions):
                return None
            effective = frozenset(actions) & frozenset(grant.actions)
            if not effective:
                return None
            binding = self._binding(db, account_id=key.account_id, grant=grant)
            if binding != stored_binding(principal):
                return None
        except (ValidationError, ValueError, TypeError):
            return None
        return CiAuthorizationContext(
            account_id=key.account_id,
            principal_id=principal.id,
            key_id=key.id,
            project_id=grant.project_id,
            flow_id=grant.flow_id,
            tracker_id=principal.tracker_id,
            repository_identifier=principal.repository_identifier,
            repository_slug=binding[2]["slug"],
            tracker_type=binding[2]["tracker_type"],
            tracker_url=binding[2]["tracker_url"],
            actions=effective,
        )


crud_ci_principal = CRUDCiPrincipal()
