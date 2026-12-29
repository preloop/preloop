"""CRUD operations for AIModel model."""

import copy
import json
import logging
import uuid
from typing import Any, Dict, Optional, Sequence

from sqlalchemy import case, or_, text
from sqlalchemy.orm import Session, joinedload

from preloop.models import models
from preloop.models.crud.secret_reference import crud_secret_reference
from preloop.schemas.openrouter import validate_model_routing
from preloop.services.secret_service import (
    PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES,
    get_secret_service,
)

from .base import CRUDBase

AIModel = models.AIModel

logger = logging.getLogger(__name__)


def _effective_gateway_alias_from_fields(
    provider_name: Optional[str],
    model_identifier: Optional[str],
    meta_data: Optional[Dict],
) -> Optional[str]:
    """Compute the alias a would-be model row answers to on the gateway.

    Mirrors ``model_runtime_resolver.effective_gateway_alias`` but works on
    raw field values so create/update payloads can be validated before a row
    exists. ``None`` when the row is not gateway-enabled.
    """
    gateway = meta_data.get("gateway") if isinstance(meta_data, dict) else None
    if not isinstance(gateway, dict) or not gateway.get("enabled"):
        return None
    alias = gateway.get("model_alias")
    if isinstance(alias, str) and alias.strip():
        return alias.strip()
    provider = (provider_name or "openai").strip().lower()
    identifier = (model_identifier or "").strip()
    return f"{provider}/{identifier}" if identifier else provider


def _previous_aliases_from_fields(meta_data: Optional[Dict]) -> list[str]:
    """Return the stored names a row had before, from raw field values."""
    gateway = meta_data.get("gateway") if isinstance(meta_data, dict) else None
    stored = gateway.get("previous_aliases") if isinstance(gateway, dict) else None
    if not isinstance(stored, list):
        return []
    return [name.strip() for name in stored if isinstance(name, str) and name.strip()]


_CREDENTIAL_MATERIAL_FIELDS = {
    "api_key",
    "credential_type",
    "credential_payload",
    "credentials_backend_type",
    "credentials_external_ref",
    "credentials_meta_data",
}


class SubscriptionCredentialConflictError(ValueError):
    """A model credential change needs an explicit subscription hand-back."""


class DefaultModelConflictError(ValueError):
    """The account default is not the one the caller expected."""


class CRUDAIModel(CRUDBase[AIModel]):
    """CRUD class for AIModel operations."""

    def get_by_ids(self, db: Session, ids: Sequence[Any]) -> Dict[str, AIModel]:
        """Load several models in one query, keyed by string id.

        Args:
            db: Database session.
            ids: Model ids; unparseable ids are ignored.

        Returns:
            The models found, keyed by ``str(model.id)``.
        """
        parsed = []
        for value in ids:
            try:
                parsed.append(
                    value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
                )
            except (TypeError, ValueError):
                continue
        if not parsed:
            return {}
        rows = db.query(AIModel).filter(AIModel.id.in_(parsed)).all()
        return {str(row.id): row for row in rows}

    def _inherit_reused_credential_routing(
        self,
        db: Session,
        *,
        obj_data: dict[str, Any],
        account_id: Any,
        existing: AIModel | None = None,
    ) -> None:
        """Fill missing routing configuration from an account-owned shared key.

        Only provider routing metadata is inherited. The target keeps its model
        identity, explicit settings and pricing, and receives its own alias.
        Ownership is checked before any source model configuration is read.
        """
        secret_id = obj_data.get("credentials_secret_id")
        if (
            secret_id is None
            or obj_data.get("credential_payload") is not None
            or any(
                obj_data.get(field)
                for field in (
                    "api_key",
                    "credential_type",
                    "credentials_backend_type",
                    "credentials_external_ref",
                    "credentials_meta_data",
                )
            )
        ):
            return
        secret = crud_secret_reference.get(db, id=secret_id)
        if secret is None:
            raise ValueError("Referenced credential secret does not exist")
        crud_secret_reference.validate_model_reuse(
            db, secret=secret, account_id=account_id
        )
        provider = obj_data.get(
            "provider_name", getattr(existing, "provider_name", None)
        )
        identifier = obj_data.get(
            "model_identifier", getattr(existing, "model_identifier", None)
        )
        source = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.credentials_secret_id == secret_id,
                self.model.provider_name == provider,
            )
            .order_by(self.model.created_at, self.model.id)
            .first()
        )
        if source is None:
            return
        if not obj_data.get("api_endpoint") and source.api_endpoint:
            obj_data["api_endpoint"] = source.api_endpoint
        source_meta = source.meta_data or {}
        if existing is not None and "meta_data" not in obj_data:
            meta = copy.deepcopy(existing.meta_data or {})
            meta.pop("provider_runtime", None)
            gateway = meta.pop("gateway", {})
            if isinstance(gateway, dict) and gateway.get("enabled"):
                kept = {
                    name: gateway[name]
                    for name in ("model_alias", "previous_aliases")
                    if gateway.get(name)
                }
                if kept:
                    meta["gateway"] = kept
        else:
            meta = copy.deepcopy(obj_data.get("meta_data") or {})
        for key in ("provider_runtime", "gateway"):
            inherited = copy.deepcopy(source_meta.get(key) or {})
            if key == "gateway":
                inherited.pop("model_alias", None)
                inherited.pop("previous_aliases", None)
            inherited.update(meta.get(key) or {})
            if inherited:
                meta[key] = inherited
        gateway = meta.get("gateway")
        if isinstance(gateway, dict) and gateway.get("enabled"):
            gateway.setdefault(
                "model_alias",
                f"{provider.strip().lower()}/{identifier.strip()}",
            )
        obj_data["meta_data"] = meta

    def update_gateway_bootstrap_metadata(
        self, db: Session, *, db_obj: models.AIModel, meta_data: dict
    ) -> models.AIModel:
        """Persist bootstrap defaults without rejecting legacy duplicate aliases.

        Only deployment bootstrap uses this metadata-only path. Existing aliases
        retain their deterministic runtime resolution; normal model mutations
        still enforce uniqueness through ``update``.
        """
        return super().update(db, db_obj=db_obj, obj_in={"meta_data": meta_data})

    def get_gateway_bootstrap_candidates(self, db: Session) -> list[models.AIModel]:
        """Return credentialed models for deployment-wide bootstrap defaults."""
        return (
            db.query(models.AIModel)
            .filter(models.AIModel.credentials_secret_id.isnot(None))
            .order_by(models.AIModel.id)
            .all()
        )

    @staticmethod
    def _is_retired_system_model(ai_model: AIModel) -> bool:
        """Retain historical global rows without selecting them for new work."""
        from preloop.services.built_in_models import is_retired_system_model

        return is_retired_system_model(ai_model)

    @staticmethod
    def _model_kind(ai_model: AIModel) -> str:
        return getattr(ai_model, "model_kind", "llm")

    @staticmethod
    def _normalize_model_kind_fields(obj_data: Dict[str, Any]) -> Dict[str, Any]:
        """Return a copy with service-kind stored in metadata (no schema migration)."""
        normalized = dict(obj_data)
        if "model_kind" not in normalized:
            return normalized
        model_kind = str(normalized.pop("model_kind") or "llm").strip().lower()
        if model_kind not in {"llm", "stt", "tts"}:
            raise ValueError("model_kind must be one of: llm, stt, tts")
        meta_data = normalized.get("meta_data")
        normalized_meta = dict(meta_data) if isinstance(meta_data, dict) else {}
        normalized_meta["service_kind"] = model_kind
        normalized["meta_data"] = normalized_meta
        return normalized

    @staticmethod
    def _validate_qwen_api_endpoint(
        obj_data: Dict[str, Any],
        existing: Optional[AIModel] = None,
    ) -> None:
        """Reject a Qwen chat endpoint outside DashScope / Model Studio."""
        provider = (
            str(
                obj_data.get("provider_name")
                or (existing.provider_name if existing is not None else "")
                or ""
            )
            .strip()
            .lower()
        )
        if provider != "qwen":
            return
        if "api_endpoint" in obj_data:
            endpoint = obj_data.get("api_endpoint")
        elif existing is not None:
            endpoint = existing.api_endpoint
        else:
            return
        if not isinstance(endpoint, str) or not endpoint.strip():
            return
        from preloop.services.ai_model_provider import validate_qwen_endpoint

        validate_qwen_endpoint(endpoint)

    @staticmethod
    def _validate_runner_endpoint(
        db: Session,
        obj_data: Dict[str, Any],
        *,
        account_id: Any,
        existing: Optional[AIModel] = None,
    ) -> None:
        """Validate complete runner routing identity on creates and partial writes."""
        from preloop.models.crud.flow_runner import crud_flow_runner
        from preloop.services.runner_model_proxy import normalize_local_base_url

        def value(key: str, default: Any = None) -> Any:
            return obj_data.get(key, getattr(existing, key, default))

        endpoint_type = value("endpoint_type", "direct")
        runner_id = value("runner_id")
        if endpoint_type == "direct":
            if runner_id is not None:
                raise ValueError("Direct models cannot be bound to a runner")
            return
        if endpoint_type != "runner" or not runner_id:
            raise ValueError("Runner endpoint requires runner_id")
        if value("provider_name") != "openai":
            raise ValueError("Runner models require the openai provider")
        endpoint = normalize_local_base_url(value("api_endpoint") or "")
        if any(
            value(key)
            for key in (
                "api_key",
                "credentials_secret_id",
                "credential_type",
                "credential_payload",
                "credentials_backend_type",
                "credentials_external_ref",
            )
        ):
            raise ValueError("Runner models do not accept upstream credentials")
        if not account_id or not crud_flow_runner.get(
            db, id=runner_id, account_id=str(account_id)
        ):
            raise ValueError("Runner not found in this account")
        obj_data["api_endpoint"] = endpoint

    @staticmethod
    def _validate_local_api_endpoint(
        obj_data: Dict[str, Any],
        existing: Optional[AIModel] = None,
    ) -> None:
        """Reject a new loopback or private endpoint before it is stored.

        A partial update that does not change ``api_endpoint`` is left
        alone, so a legacy localhost row can still be renamed. The live
        call refuses that stored endpoint until it is replaced.
        """
        if (
            obj_data.get("endpoint_type", getattr(existing, "endpoint_type", "direct"))
            == "runner"
        ):
            return
        if "api_endpoint" not in obj_data:
            return
        endpoint = obj_data.get("api_endpoint")
        if not isinstance(endpoint, str) or not endpoint.strip():
            return
        from preloop.services.ai_model_provider import validate_gateway_api_endpoint

        validate_gateway_api_endpoint(endpoint)

    @staticmethod
    def _normalize_azure_auth_fields(
        obj_data: Dict, *, existing: Optional[AIModel] = None
    ) -> None:
        """Keep Azure Entra metadata on Azure models only.

        A partial update that omits ``provider_name`` is normalized against
        the stored provider. Switching a row off Azure drops an Entra flag
        that would otherwise leave ``ambient_credentials`` set.
        """
        from preloop.services.azure_openai import normalize_azure_auth_meta

        provider = obj_data.get("provider_name")
        if not provider and existing is not None:
            provider = existing.provider_name
        provider_changed = False
        if existing is not None and "provider_name" in obj_data:
            old_provider = (existing.provider_name or "").strip().lower()
            new_provider = (obj_data.get("provider_name") or "").strip().lower()
            provider_changed = old_provider != new_provider

        if "meta_data" in obj_data:
            meta = obj_data.get("meta_data")
        elif (
            existing is not None
            and provider_changed
            and isinstance(existing.meta_data, dict)
        ):
            runtime = existing.meta_data.get("provider_runtime")
            if not isinstance(runtime, dict) or "azure_auth" not in runtime:
                return
            meta = copy.deepcopy(existing.meta_data)
        else:
            return
        provider_name = provider if isinstance(provider, str) else None
        obj_data["meta_data"] = normalize_azure_auth_meta(
            meta, provider_name=provider_name
        )

    @staticmethod
    def _apply_secret_reference_fields(
        db: Session,
        *,
        obj_data: Dict,
        account_id,
        secret_name: str,
        existing_secret_id=None,
    ) -> None:
        """Resolve incoming credential fields into a SecretReference.

        When ``obj_data`` already carries a ``credentials_secret_id`` and no new
        credential material, the existing secret is reused as-is. This is what lets
        several models share one provider key. The secret is verified to belong to
        ``account_id`` first, so a caller cannot attach another account's key.
        A legacy ownerless secret requires at least one model reference and all
        references must belong to this account. Global or mixed-account model
        references are refused even when explicit ownership matches.

        Raises:
            ValueError: If the referenced secret does not exist, belongs to a
                different account, or has ambiguous/unprovable model ownership.
        """
        api_key = obj_data.pop("api_key", None) if "api_key" in obj_data else None
        credential_type = obj_data.pop("credential_type", None)
        hint = obj_data.pop("credential_identity_hint", None)
        credential_payload = obj_data.pop("credential_payload", None)
        credentials_backend_type = obj_data.pop("credentials_backend_type", None)
        credentials_external_ref = obj_data.pop("credentials_external_ref", None)
        credentials_meta_data = obj_data.pop("credentials_meta_data", None)

        reuse_secret_id = obj_data.get("credentials_secret_id")
        has_new_credential_material = bool(
            api_key
            or credential_type
            or credential_payload is not None
            or credentials_backend_type
            or credentials_external_ref
            or credentials_meta_data
        )
        service = get_secret_service()
        if reuse_secret_id is not None:
            secret_ref = crud_secret_reference.get(db, id=reuse_secret_id)
            if secret_ref is None:
                raise ValueError("Referenced credential secret does not exist")
            crud_secret_reference.validate_model_reuse(
                db, secret=secret_ref, account_id=account_id
            )
            if not has_new_credential_material:
                if service.oauth_repair_required(secret_ref):
                    raise ValueError(
                        service.subscription_repair_message(
                            (secret_ref.meta_data or {}).get("credential_type", "")
                        )
                    )
                return
            if (
                credential_type not in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
                or credential_type
                != (secret_ref.meta_data or {}).get("credential_type")
                or credential_payload is None
                or api_key
                or credentials_backend_type
                or credentials_external_ref
                or credentials_meta_data
            ):
                raise ValueError(
                    "Shared credential repair requires a matching subscription payload"
                )
            existing_secret_id = reuse_secret_id

        if api_key:
            secret_ref = get_secret_service().create_local_secret_reference(
                db,
                account_id=account_id,
                name=secret_name,
                secret_kind="ai_model_api_key",
                secret_value=api_key,
                existing_secret_id=existing_secret_id,
            )
            obj_data["credentials_secret_id"] = secret_ref.id
            return

        if credential_type or credential_payload is not None:
            payload = dict(credential_payload or {})
            payload["type"] = credential_type
            secret_ref = get_secret_service().create_local_secret_reference(
                db,
                account_id=account_id,
                name=secret_name,
                secret_kind="ai_model_credentials",
                secret_value=json.dumps(payload),
                existing_secret_id=existing_secret_id,
                meta_data={"credential_type": credential_type},
                preserve_healthy_oauth=reuse_secret_id is not None,
                identity_hint=hint,
            )
            obj_data["credentials_secret_id"] = secret_ref.id
            return

        if (
            credentials_backend_type
            or credentials_external_ref
            or credentials_meta_data
        ):
            secret_ref = get_secret_service().create_external_secret_reference(
                db,
                account_id=account_id,
                name=secret_name,
                secret_kind="ai_model_api_key",
                backend_type=credentials_backend_type,
                external_ref=credentials_external_ref,
                meta_data=credentials_meta_data,
                existing_secret_id=existing_secret_id,
            )
            obj_data["credentials_secret_id"] = secret_ref.id

    def get_default_active_model(
        self,
        db: Session,
        *,
        account_id: Optional[str] = None,
        model_kind: str = "llm",
    ) -> Optional[AIModel]:
        """
        Get the default, active AIModel for a given account.

        If account_id is None, gets the system-wide default.
        If account_id is provided, returns account-specific default or falls back to system-wide default.

        Principal-bound OAuth models (Claude Code / Codex subscription
        credentials) are never returned: they only authorize their owner's
        interactive traffic and fail on server-side generation. When the
        flagged default is such a model — or nothing is flagged — the first
        BYOK/API-key-backed model of the same kind wins instead.

        Args:
            db: Active database session.
            account_id: Owning account identifier, or None for system-wide.
            model_kind: Service kind to resolve ("llm", "stt", or "tts").

        Returns:
            A model usable for server-side generation, or None when the
            account has no BYOK-backed model of that kind.
        """
        candidates = self.list_server_side_models(
            db, account_id=account_id, model_kind=model_kind
        )
        for ai_model in candidates:
            if ai_model.is_default:
                return ai_model
        return candidates[0] if candidates else None

    def list_server_side_models(
        self,
        db: Session,
        *,
        account_id: Optional[uuid.UUID | str] = None,
        model_kind: str = "llm",
    ) -> list[AIModel]:
        """List the models Preloop can use for its own generation calls.

        Args:
            db: Active database session.
            account_id: Owning account identifier, or None for system-wide.
            model_kind: Service kind to list ("llm", "stt", or "tts").

        Returns:
            Own models first, then deployment built-ins. Principal-bound
            subscription credentials, models without credentials and retired
            built-ins are left out.
        """
        normalized_model_kind = model_kind.strip().lower()
        # Eager-load the credential secret: resolving credential_type per
        # candidate would otherwise issue one query per model.
        query = db.query(self.model).options(joinedload(self.model.credentials_secret))
        if account_id is not None:
            query = query.filter(
                or_(
                    self.model.account_id.is_(None), self.model.account_id == account_id
                )
            )
        else:
            query = query.filter(self.model.account_id.is_(None))

        return [
            ai_model
            for ai_model in query.order_by(
                self.model.account_id,
                self.model.created_at.asc(),
                self.model.id.asc(),
            ).all()
            if self._model_kind(ai_model) == normalized_model_kind
            and ai_model.supports_server_side_generation
            and not self._is_retired_system_model(ai_model)
        ]

    def _enforce_unique_gateway_alias(
        self,
        db: Session,
        *,
        obj_data: Dict,
        provider_name: Optional[str],
        model_identifier: Optional[str],
        account_id,
        exclude_id: Optional[uuid.UUID] = None,
        previous_aliases: Sequence[str] = (),
    ) -> None:
        """Keep gateway aliases unique per account at write time.

        Two bindings answering to the same alias make routing and usage
        attribution ambiguous (an alias resolves to exactly one
        ``ai_model_id``). Explicit user writes that would collide are
        rejected; agent-onboarding imports (rows carrying
        ``meta_data.managed_by``) are auto-suffixed instead — an import must
        never fail onboarding, but it must never silently take over a user's
        alias either.

        This is deliberately an application-level read-then-write check with
        no backing DB constraint, so two writes racing each other can both
        pass and land a collision. A partial unique index cannot express the
        *effective* alias — it is a conditional over
        ``meta_data->'gateway'->>'model_alias'`` and the computed
        ``provider/model_identifier`` default (an indexed expression would
        need a backfilled generated column) — and creating one would abort
        ``alembic upgrade`` on accounts holding legacy user-created
        collisions, which the audit migration intentionally reports but
        never rewrites. The residual race is tolerated because the runtime
        resolver keeps colliding aliases deterministic (user-created wins,
        else stable inventory order) and every multi-match is logged and
        surfaced via ``X-Preloop-Warning``, so a raced-in collision is
        visible instead of silently misrouting.

        Args:
            db: Active session.
            obj_data: Normalized column values about to be written. Mutated
                in place (deep-copied ``meta_data``) when auto-suffixing.
            provider_name: Effective provider for default-alias computation.
            model_identifier: Effective identifier for default-alias
                computation.
            account_id: Owning account; ``None`` (system rows) is exempt.
            exclude_id: Row being updated, excluded from the taken-alias set.
            previous_aliases: Previous aliases this write adds to the row.

        Raises:
            ValueError: When a non-import write would create a collision.
        """
        meta_data = obj_data.get("meta_data")
        alias = _effective_gateway_alias_from_fields(
            provider_name, model_identifier, meta_data
        )
        if not alias:
            return
        if account_id is None:
            self._warn_system_alias_shadowed(db, alias=alias, exclude_id=exclude_id)
            return

        from preloop.services.model_runtime_resolver import (
            effective_gateway_alias,
            previous_gateway_aliases,
        )

        # NOTE: read-then-write without a DB-level uniqueness guard; see the
        # docstring for why no partial unique index backs this and why the
        # concurrent-write window is acceptable.
        taken: set[str] = set()
        for existing in (
            db.query(self.model).filter(self.model.account_id == account_id).all()
        ):
            if exclude_id is not None and existing.id == exclude_id:
                continue
            existing_alias = effective_gateway_alias(existing)
            if existing_alias:
                taken.add(existing_alias)
            # A renamed model still answers to its old names.
            taken.update(previous_gateway_aliases(existing))
        clash = next((name for name in previous_aliases if name in taken), None)
        if clash:
            raise ValueError(
                f"Previous alias '{clash}' is already used by another AI model "
                "in this account."
            )
        if alias not in taken:
            return

        managed_by = (
            str((meta_data or {}).get("managed_by") or "").strip()
            if isinstance(meta_data, dict)
            else ""
        )
        if not managed_by:
            raise ValueError(
                f"Gateway alias '{alias}' is already used by another AI model "
                "in this account. Choose a different alias (or remove the "
                "other binding) so gateway routing and usage attribution stay "
                "unambiguous."
            )

        suffix = 2
        while f"{alias}-{suffix}" in taken:
            suffix += 1
        suffixed = f"{alias}-{suffix}"
        new_meta = copy.deepcopy(meta_data)
        new_meta.setdefault("gateway", {})["model_alias"] = suffixed
        obj_data["meta_data"] = new_meta
        logger.warning(
            "gateway_alias_collision_autosuffix account=%s managed_by=%r "
            "requested_alias=%r assigned_alias=%r",
            account_id,
            managed_by,
            alias,
            suffixed,
        )

    @staticmethod
    def _keep_previous_aliases(obj_data: Dict[str, Any], *, existing: AIModel) -> None:
        """Carry stored previous aliases into a write that does not mention them.

        Clients rebuild ``meta_data.gateway`` from the fields they know. One
        that does not know this field would silently cut off everything still
        using an old name. An explicit list, also an empty one, is respected.
        """
        incoming = obj_data.get("meta_data")
        gateway = incoming.get("gateway") if isinstance(incoming, dict) else None
        if not isinstance(gateway, dict) or "previous_aliases" in gateway:
            return
        stored = _previous_aliases_from_fields(existing.meta_data)
        if stored:
            obj_data["meta_data"] = {
                **incoming,
                "gateway": {**gateway, "previous_aliases": stored},
            }

    def _warn_system_alias_shadowed(
        self, db: Session, *, alias: str, exclude_id: Optional[uuid.UUID]
    ) -> None:
        """Warn when a system row takes an alias account rows already use.

        A system row (``account_id`` NULL) may share an alias with account
        rows: the gateway serves each account its own row first. The write
        is allowed, but it is logged so an operator notices that those
        accounts will not reach the new system row by that alias.
        """
        from preloop.services.model_runtime_resolver import effective_gateway_alias

        shadowing = [
            existing
            for existing in db.query(self.model)
            .filter(self.model.account_id.is_not(None))
            .all()
            if existing.id != exclude_id and effective_gateway_alias(existing) == alias
        ]
        if shadowing:
            logger.warning(
                "gateway_system_alias_shadowed alias=%r account_rows=%d "
                "accounts=%d: those accounts keep resolving the alias to "
                "their own model",
                alias,
                len(shadowing),
                len({str(row.account_id) for row in shadowing}),
            )

    def system_alias_collision_counts(
        self, db: Session, *, alias: str
    ) -> dict[str, int]:
        """Return aggregate warning counts without disclosing tenant identities."""
        from preloop.services.model_runtime_resolver import effective_gateway_alias

        rows = db.query(self.model).filter(self.model.account_id.is_not(None)).all()
        matching = [row for row in rows if effective_gateway_alias(row) == alias]
        return {
            "model_count": len(matching),
            "account_count": len({str(row.account_id) for row in matching}),
        }

    def register_runner_model(
        self, db: Session, *, obj_in: Dict[str, Any], account_id: Any
    ) -> AIModel:
        """Recover an existing exact binding after lost native registration state."""
        data = dict(obj_in)
        self._validate_runner_endpoint(db, data, account_id=account_id)
        for model in self.get_by_account(db, account_id=account_id):
            if (
                model.endpoint_type == "runner"
                and str(model.runner_id) == str(data["runner_id"])
                and model.api_endpoint == data["api_endpoint"]
                and model.model_identifier == data["model_identifier"]
            ):
                return model
        return self.create_with_account(db, obj_in=data, account_id=account_id)

    @staticmethod
    def _lock_default(db: Session, account_id: Any) -> None:
        """Serialize changes of one account's default until the transaction ends.

        Every write that makes a model the default takes this lock. Without a
        default there is no row to lock, so a row lock could not hold an
        "expect no default" precondition.
        """
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"ai_model_default:{account_id}"},
        )

    def _account_defaults(
        self, db: Session, *, account_id: Any, model_kind: str
    ) -> list[AIModel]:
        """Read the account's own defaults of one kind as the database has them."""
        rows = (
            db.query(self.model)
            .populate_existing()
            .filter(self.model.account_id == account_id, self.model.is_default)
            .all()
        )
        return [row for row in rows if self._model_kind(row) == model_kind]

    def create_with_account(
        self,
        db: Session,
        *,
        obj_in: Dict,
        account_id: Optional[str] = None,
        commit: bool = True,
    ) -> AIModel:
        """Create a new AIModel, assigning it to an account.

        Args:
            db: Database session.
            obj_in: Column values for the new row.
            account_id: Owning account.
            commit: When False, flush only so callers can batch several
                writes into one atomic transaction (e.g. under a savepoint)
                and commit themselves.
        """
        obj_data = self._normalize_model_kind_fields(dict(obj_in))
        if obj_data.get("is_default"):
            self._lock_default(db, account_id)
        if "model_parameters" in obj_data:
            obj_data["model_parameters"] = validate_model_routing(
                obj_data["model_parameters"]
            )
        self._inherit_reused_credential_routing(
            db, obj_data=obj_data, account_id=account_id
        )
        self._validate_runner_endpoint(db, obj_data, account_id=account_id)
        self._validate_qwen_api_endpoint(obj_data)
        self._validate_local_api_endpoint(obj_data)
        self._normalize_azure_auth_fields(obj_data)
        self._enforce_unique_gateway_alias(
            db,
            obj_data=obj_data,
            provider_name=obj_data.get("provider_name"),
            model_identifier=obj_data.get("model_identifier"),
            account_id=account_id,
            previous_aliases=_previous_aliases_from_fields(obj_data.get("meta_data")),
        )
        if obj_in.get("is_default"):
            for existing_model in self._account_defaults(
                db,
                account_id=account_id,
                model_kind=(obj_data.get("meta_data") or {}).get("service_kind", "llm"),
            ):
                existing_model.is_default = False

        self._apply_secret_reference_fields(
            db,
            obj_data=obj_data,
            account_id=account_id,
            secret_name=f"AI Model Credential: {obj_data.get('name', 'Unnamed Model')}",
        )

        db_obj = self.model(**obj_data, account_id=account_id)
        db.add(db_obj)
        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(db_obj)
        return db_obj

    def get_by_account(
        self, db: Session, *, account_id: uuid.UUID | str
    ) -> list[AIModel]:
        """Get all AIModels for a specific account.

        Eager-loads ``credentials_secret`` so callers that inspect
        ``is_principal_bound_oauth`` (credential type via the secret) do not
        issue one query per row. This is a relationship load, not a decrypt.
        """
        return (
            db.query(self.model)
            .options(joinedload(self.model.credentials_secret))
            .filter(self.model.account_id == account_id)
            .all()
        )

    def get_selectable_for_account(
        self,
        db: Session,
        *,
        account_id: uuid.UUID | str,
        include_built_in: bool = False,
    ) -> list[AIModel]:
        """List account models plus the enabled deployment built-ins, when enabled.

        Retired system rows remain stored for historical references, but cannot
        be selected for new work. OSS callers opt out by default.
        """
        own = self.model.account_id == account_id
        visible = own
        if include_built_in:
            built_in = self.model.account_id.is_(None) & (
                self.model.meta_data["gateway"]["enabled"].astext == "true"
            )
            visible = or_(own, built_in)
        candidates = (
            db.query(self.model)
            .options(joinedload(self.model.credentials_secret))
            .filter(visible)
            .order_by(
                self.model.account_id.is_(None).desc(),
                self.model.created_at.asc(),
                self.model.id.asc(),
            )
            .all()
        )
        return [
            model for model in candidates if not self._is_retired_system_model(model)
        ]

    def get_for_account(
        self,
        db: Session,
        *,
        id: uuid.UUID,
        account_id: uuid.UUID,
    ) -> Optional[AIModel]:
        """Load one account-owned AI model with its credential secret eager-loaded.

        Used by live model listing so stored keys can be decrypted without a
        second query. Returns None when the id is missing or belongs to
        another account.
        """
        # Deliberately own-account only, even when a model is shared here
        # (account hook H3): callers decrypt the stored credential and some
        # send it to a caller-chosen endpoint.
        return (
            db.query(self.model)
            .options(joinedload(self.model.credentials_secret))
            .filter(self.model.id == id, self.model.account_id == account_id)
            .first()
        )

    def resolve_listing_secret(self, ai_model: AIModel) -> Optional[str]:
        """Decrypt stored provider credentials for server-side listing only.

        The plaintext must never be returned to API clients. Callers use it
        only to authenticate a live list-models request.

        Args:
            ai_model: Row previously loaded by :meth:`get_for_account`.

        Returns:
            The decrypted secret string, or None when the model has no
            resolvable credential.
        """
        resolved = get_secret_service().resolve_ai_model_credentials(ai_model)
        if resolved is None:
            return None
        value = (resolved.value or "").strip()
        return value or None

    def get_for_managed_agent_enrichment(
        self,
        db: Session,
        *,
        account_id: uuid.UUID | str,
        agent_ids: Sequence[str],
        gateway_aliases: Sequence[str] | None = None,
    ) -> list[AIModel]:
        """Load only AI models needed to enrich a page of managed agents.

        Prefers models tagged with ``meta_data.managed_agent_id`` for the given
        agents, and optionally models whose gateway alias matches a legacy
        configured alias. Avoids loading the full account model catalog when
        list pages only need a handful of agents.

        Args:
            db: Active database session.
            account_id: Owning account identifier.
            agent_ids: Managed agent ids that need model resolution.
            gateway_aliases: Optional gateway aliases for legacy alias→id match.

        Returns:
            Matching AI models for the account, or an empty list when no
            agent/alias filters are provided.
        """
        normalized_agent_ids = [
            str(agent_id).strip() for agent_id in agent_ids if str(agent_id).strip()
        ]
        normalized_aliases = [
            str(alias).strip()
            for alias in (gateway_aliases or [])
            if str(alias).strip()
        ]
        if not normalized_agent_ids and not normalized_aliases:
            return []

        clauses = []
        gateway = self.model.meta_data["gateway"]
        if normalized_agent_ids:
            clauses.append(
                self.model.meta_data["managed_agent_id"].astext.in_(
                    normalized_agent_ids
                )
            )
        if normalized_aliases:
            clauses.append(gateway["model_alias"].astext.in_(normalized_aliases))
            clauses.extend(
                gateway["previous_aliases"].contains([alias])
                for alias in normalized_aliases
            )
        return (
            db.query(self.model)
            .filter(self.model.account_id == account_id, or_(*clauses))
            .all()
        )

    def get_all_for_account(
        self,
        db: Session,
        *,
        account_id: uuid.UUID | str,
        include_retired: bool = False,
    ) -> list[AIModel]:
        """Get account models and non-retired system defaults.

        Global rows explicitly retired via ``meta_data.retired=true`` or the
        existing ``meta_data.gateway.enabled=false`` marker remain available through
        ``get`` for historical references but cannot serve new model discovery.
        Historical pricing and spend accounting can opt into retired rows with
        ``include_retired=True``. New routing and discovery keep the default.
        Account-owned models ignore this operator-only retirement marker.

        Results are ordered deterministically: account-owned models before system
        defaults, then oldest-first by ``created_at``, with ``id`` as a final
        tiebreak. Model resolution and therefore pricing depend on this ordering
        being stable across requests, so it must not be removed.
        """
        from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, extra_visible_ids

        shared_ids = extra_visible_ids(db, account_id, VISIBLE_AI_MODEL)
        if not shared_ids:
            rows = (
                db.query(self.model)
                .filter(
                    or_(
                        self.model.account_id == account_id,
                        self.model.account_id.is_(None),
                    )
                )
                .order_by(
                    self.model.account_id.is_(None).asc(),
                    self.model.created_at.asc(),
                    self.model.id.asc(),
                )
                .all()
            )
            return [
                row
                for row in rows
                if include_retired or not self._is_retired_system_model(row)
            ]
        # Models shared from another account (account hook H3) sit between
        # the account's own models and system defaults, so an own alias
        # shadows a shared one and a shared alias shadows a system one.
        own = self.model.account_id == account_id
        system = self.model.account_id.is_(None)
        rank = case((own, 0), (system, 2), else_=1)
        rows = (
            db.query(self.model)
            .filter(or_(own, system, self.model.id.in_(shared_ids)))
            .order_by(
                rank.asc(),
                self.model.created_at.asc(),
                self.model.id.asc(),
            )
            .all()
        )
        return [
            row
            for row in rows
            if include_retired or not self._is_retired_system_model(row)
        ]

    def _guard_subscription_change(
        self, db: Session, model: AIModel, changes: dict[str, Any] | None = None
    ) -> None:
        """Serialize destructive edits with hand-back and keep its recovery route."""
        secret_id = model.credentials_secret_id
        if secret_id is not None:
            crud_secret_reference.get_for_update(
                db, account_id=model.account_id, secret_id=secret_id
            )
        db.refresh(model, with_for_update={"of": self.model})
        if model.credentials_secret_id != secret_id:
            raise SubscriptionCredentialConflictError(
                "The model credential changed. Retry."
            )
        if not model.is_principal_bound_oauth:
            return
        if (
            changes is not None
            and not model.credentials_secret.subscription_return_started
        ):
            destination = changes.get("credentials_secret_id")
            same_secret = destination is None or str(destination) == str(secret_id)
            same_kind = changes.get("credential_type") == model.credential_type
            no_material = not any(
                changes.get(field) for field in _CREDENTIAL_MATERIAL_FIELDS
            )
            if same_secret and (same_kind or no_material):
                return
        raise SubscriptionCredentialConflictError(
            "Hand back the subscription login before removing or replacing its credential."
        )

    def update(
        self,
        db: Session,
        *,
        db_obj: AIModel,
        obj_in: Dict,
        model_only: bool = False,
    ) -> AIModel:
        """Update an AIModel. If setting a model as default, ensure others are not.

        Args:
            db: Database session.
            db_obj: Row to change.
            obj_in: Changed values. ``expected_default_model_id``, when present,
                is a precondition and not a column: the id of the account's own
                default of this model's kind, or ``None`` for no such default.
                It is checked under the lock that every new default takes, so
                it still holds when this change commits.
            model_only: Keep a credential shared with other models unchanged.

        Returns:
            The updated row.

        Raises:
            DefaultModelConflictError: If the precondition does not hold.
        """
        obj_data = self._normalize_model_kind_fields(dict(obj_in))
        checks_default = "expected_default_model_id" in obj_data
        expected_default = obj_data.pop("expected_default_model_id", None)
        if checks_default or obj_data.get("is_default"):
            self._lock_default(db, db_obj.account_id)
            # Loaded before the lock, so another request may have changed it.
            db.refresh(db_obj, ["is_default"])
        if checks_default:
            current = {
                str(row.id)
                for row in self._account_defaults(
                    db, account_id=db_obj.account_id, model_kind=db_obj.model_kind
                )
            }
            if (
                str(expected_default) not in current
                if expected_default is not None
                else current
            ):
                raise DefaultModelConflictError(
                    "The default model changed meanwhile. Reload and try again."
                )
        if "model_parameters" in obj_data:
            obj_data["model_parameters"] = validate_model_routing(
                obj_data["model_parameters"]
            )
        if (
            "credentials_secret_id" in obj_data
            or obj_data.keys() & _CREDENTIAL_MATERIAL_FIELDS
        ):
            self._guard_subscription_change(db, db_obj, obj_data)
        expected_login = obj_data.pop("expected_login_id", None)
        if (
            obj_data.get("credential_payload") is not None
            and (
                (
                    db_obj.merged_login_id
                    and db_obj.merged_login_id == db_obj.credentials_secret_id
                )
                or expected_login is not None
            )
            and str(expected_login) != str(db_obj.credentials_secret_id)
        ):
            raise SubscriptionCredentialConflictError(
                "The model now uses a different login. Sync again."
            )
        secret_id = obj_data.get("credentials_secret_id")
        if secret_id is not None and str(secret_id) != str(
            db_obj.credentials_secret_id
        ):
            self._inherit_reused_credential_routing(
                db, obj_data=obj_data, account_id=db_obj.account_id, existing=db_obj
            )
        self._validate_runner_endpoint(
            db, obj_data, account_id=db_obj.account_id, existing=db_obj
        )
        self._validate_qwen_api_endpoint(obj_data, existing=db_obj)
        self._validate_local_api_endpoint(obj_data, existing=db_obj)
        self._normalize_azure_auth_fields(obj_data, existing=db_obj)

        self._keep_previous_aliases(obj_data, existing=db_obj)

        # Preserve the gateway alias when provider_name changes so that
        # in-flight agents configured with the old alias can still resolve
        # the model. Only applies to gateway-enabled models using the
        # computed default alias (no explicit model_alias configured).
        from preloop.services.model_runtime_resolver import effective_gateway_alias

        old_alias = effective_gateway_alias(db_obj)
        if old_alias and "provider_name" in obj_data:
            old_provider = (db_obj.provider_name or "").strip().lower()
            new_provider = (obj_data["provider_name"] or "").strip().lower()
            if old_provider != new_provider:
                old_meta = (
                    db_obj.meta_data if isinstance(db_obj.meta_data, dict) else {}
                )
                old_gw = (
                    old_meta.get("gateway")
                    if isinstance(old_meta.get("gateway"), dict)
                    else {}
                )
                configured_alias = old_gw.get("model_alias")
                incoming_meta = (
                    obj_data.get("meta_data")
                    if isinstance(obj_data.get("meta_data"), dict)
                    else {}
                )
                incoming_gw = (
                    incoming_meta.get("gateway")
                    if isinstance(incoming_meta.get("gateway"), dict)
                    else {}
                )
                incoming_alias = incoming_gw.get("model_alias")
                # An alias the admin sets in this same update wins over the
                # pin: they chose the new address deliberately.
                has_explicit_alias = any(
                    isinstance(alias, str) and alias.strip()
                    for alias in (configured_alias, incoming_alias)
                )
                if not has_explicit_alias:
                    # No explicit alias -- pin the current default so the
                    # address in-flight agents know stays stable.
                    merged_meta_for_pin = dict(
                        obj_data["meta_data"]
                        if "meta_data" in obj_data
                        else (old_meta or {})
                    )
                    gw_block = dict(merged_meta_for_pin.get("gateway") or {})
                    gw_block["model_alias"] = old_alias
                    merged_meta_for_pin["gateway"] = gw_block
                    obj_data["meta_data"] = merged_meta_for_pin

        # Enforce alias uniqueness only when this update changes the effective
        # gateway alias; pre-existing rows (including legacy collisions being
        # cleaned up) must remain updatable for unrelated fields.
        merged_provider = obj_data.get("provider_name", db_obj.provider_name)
        merged_identifier = obj_data.get("model_identifier", db_obj.model_identifier)
        merged_meta = (
            obj_data["meta_data"] if "meta_data" in obj_data else db_obj.meta_data
        )
        new_alias = _effective_gateway_alias_from_fields(
            merged_provider, merged_identifier, merged_meta
        )
        known = set(_previous_aliases_from_fields(db_obj.meta_data))
        added = [
            name
            for name in _previous_aliases_from_fields(merged_meta)
            if name not in known and name != old_alias
        ]
        if new_alias and (added or new_alias != effective_gateway_alias(db_obj)):
            check_data = {"meta_data": merged_meta}
            self._enforce_unique_gateway_alias(
                db,
                obj_data=check_data,
                provider_name=merged_provider,
                model_identifier=merged_identifier,
                account_id=db_obj.account_id,
                exclude_id=db_obj.id,
                previous_aliases=added,
            )
            if check_data["meta_data"] is not merged_meta:
                # Import row was auto-suffixed; persist the rewritten alias.
                obj_data["meta_data"] = check_data["meta_data"]

        target_model_kind = (obj_data.get("meta_data") or {}).get(
            "service_kind"
        ) or db_obj.model_kind
        if obj_in.get("is_default") and not db_obj.is_default:
            # Set all other models for this account to not be default
            for existing_model in self._account_defaults(
                db, account_id=db_obj.account_id, model_kind=target_model_kind
            ):
                if existing_model.id != db_obj.id:
                    existing_model.is_default = False

        # An explicit ``credentials_secret_id: null`` survives ``exclude_unset``
        # and would otherwise NULL the column and garbage-collect the secret
        # it pointed at. Detaching a credential is not an update operation;
        # treat null as "unchanged" so a stray PUT cannot destroy a live
        # OAuth lineage shared by sibling rows.
        if "credentials_secret_id" in obj_data and (
            obj_data["credentials_secret_id"] is None
        ):
            obj_data.pop("credentials_secret_id")

        previous_secret_id = db_obj.credentials_secret_id
        self._apply_secret_reference_fields(
            db,
            obj_data=obj_data,
            account_id=db_obj.account_id,
            secret_name=f"AI Model Credential: {obj_data.get('name', db_obj.name)}",
            # A reviewed single-model replacement must never mutate a sibling.
            existing_secret_id=None if model_only else db_obj.credentials_secret_id,
        )

        updated = super().update(db, db_obj=db_obj, obj_in=obj_data)
        if previous_secret_id is not None and str(updated.credentials_secret_id) != str(
            previous_secret_id
        ):
            self._delete_unreferenced_credential_secret(db, previous_secret_id)
            db.commit()
        return updated

    def remove_credential(self, db: Session, *, db_obj: AIModel) -> None:
        """Detach a model and collect its secret only when no consumers remain."""
        self._guard_subscription_change(db, db_obj)
        previous_secret_id = db_obj.credentials_secret_id
        db_obj.credentials_secret_id = None
        db_obj.credentials_secret = None
        db.add(db_obj)
        db.flush()
        if previous_secret_id is not None:
            self._delete_unreferenced_credential_secret(db, previous_secret_id)
        db.commit()

    def agent_subscription_models(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        agent_id: uuid.UUID,
        for_update: bool = False,
    ) -> list[AIModel]:
        """Find bound and legacy imported subscriptions before removing an agent."""
        binding = models.ManagedAgentAIModelBinding
        bound = db.query(binding.ai_model_id).filter(
            binding.account_id == account_id, binding.managed_agent_id == agent_id
        )
        query = (
            db.query(self.model)
            .join(self.model.credentials_secret)
            .filter(
                self.model.account_id == account_id,
                models.SecretReference.meta_data["credential_type"].astext.in_(
                    PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
                ),
                or_(
                    self.model.id.in_(bound),
                    self.model.meta_data["managed_agent_id"].astext == str(agent_id),
                    self.model.meta_data["onboarding_subscription_owner"].astext
                    == str(agent_id),
                ),
            )
            .order_by(self.model.id)
        )
        if for_update:
            query = query.with_for_update(of=self.model).populate_existing()
        return query.all()

    def detach_agent_subscription_tags(
        self, *, agent_id: uuid.UUID, subscriptions: list[AIModel]
    ) -> None:
        """Clear this agent's legacy ownership tags on locked subscription rows."""
        for subscription in subscriptions:
            metadata = dict(subscription.meta_data or {})
            for key in ("managed_agent_id", "onboarding_subscription_owner"):
                if metadata.get(key) == str(agent_id):
                    del metadata[key]
            if subscription.meta_data != metadata:
                subscription.meta_data = metadata

    def remove_subscription_family(
        self,
        db: Session,
        *,
        secret: models.SecretReference,
        family: list[AIModel],
        user_id: uuid.UUID,
        discarded: bool = False,
    ) -> None:
        """Finish a verified local hand-back and collect every alias atomically."""
        crud_secret_reference.record_subscription_event(
            db,
            secret=secret,
            action="discarded" if discarded else "handed_back",
            user_id=user_id,
        )
        # Erase the material even if another kind of reference prevents garbage collection.
        secret.status = "handed_back"
        secret.encrypted_value = None
        for model in family:
            db.delete(model)
        db.flush()
        self._delete_unreferenced_credential_secret(db, secret.id)
        db.commit()

    def first_using_login(
        self, db: Session, *, secret_id: uuid.UUID
    ) -> Optional[AIModel]:
        """Return one account-owned model that uses the given login, if any.

        Args:
            db: Database session.
            secret_id: The credential secret.

        Returns:
            The oldest model, so every pass names the same one.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.credentials_secret_id == secret_id,
                self.model.account_id.is_not(None),
            )
            .order_by(self.model.created_at.asc(), self.model.id.asc())
            .first()
        )

    def count_sharing_secret(
        self, db: Session, *, secret_id: uuid.UUID, account_id: uuid.UUID
    ) -> int:
        """Count an account's models that resolve the given credential secret."""
        return (
            db.query(self.model)
            .filter(
                self.model.credentials_secret_id == secret_id,
                self.model.account_id == account_id,
            )
            .count()
        )

    def list_sharing_secret(
        self,
        db: Session,
        *,
        secret_id: uuid.UUID,
        account_id: uuid.UUID,
        for_update: bool = False,
    ) -> list[AIModel]:
        """List the account's consumers, locking against repoints during hand-back."""
        query = (
            db.query(self.model)
            .filter(
                self.model.credentials_secret_id == secret_id,
                self.model.account_id == account_id,
            )
            .order_by(self.model.name.asc(), self.model.id.asc())
        )
        if for_update:
            query = query.populate_existing().with_for_update()
        return query.all()

    def _delete_unreferenced_credential_secret(
        self, db: Session, secret_id: uuid.UUID
    ) -> None:
        """Delete a SecretReference when nothing still points at it.

        ``secret_reference`` is also FK'd from Tracker (API key and webhook)
        and ProviderBillingConnection. Those use different ``secret_kind``
        values, so sharing is not expected; still check them so a missed
        reference cannot CASCADE-delete a billing connection or NULL a
        tracker secret.
        """
        from preloop.models.models.provider_billing import (
            ProviderBillingConnection,
        )
        from preloop.models.models.tracker import Tracker

        remaining_reference = (
            db.query(self.model.id)
            .filter(self.model.credentials_secret_id == secret_id)
            .first()
        )
        if remaining_reference is not None:
            return
        tracker_reference = (
            db.query(Tracker.id)
            .filter(
                or_(
                    Tracker.credentials_secret_id == secret_id,
                    Tracker.webhook_secret_id == secret_id,
                )
            )
            .first()
        )
        if tracker_reference is not None:
            return
        billing_reference = (
            db.query(ProviderBillingConnection.id)
            .filter(ProviderBillingConnection.secret_reference_id == secret_id)
            .first()
        )
        if billing_reference is not None:
            return
        secret_ref = crud_secret_reference.get(db, id=secret_id)
        if secret_ref is not None:
            if (secret_ref.meta_data or {}).get(
                "credential_type"
            ) in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES:
                crud_secret_reference.record_subscription_event(
                    db, secret=secret_ref, action="deleted"
                )
            db.delete(secret_ref)

    def remove(
        self, db: Session, *, id: uuid.UUID, commit: bool = True
    ) -> Optional[AIModel]:
        """Delete an AIModel and any unreferenced credential secret.

        Args:
            db: Database session.
            id: AI model id.
            commit: When False, flush only so the caller can commit the
                delete together with related writes.

        Returns:
            The deleted model, or ``None`` when it does not exist.
        """
        obj = db.get(self.model, id)
        if obj is None:
            return None

        self._guard_subscription_change(db, obj)
        secret_id = obj.credentials_secret_id
        db.delete(obj)
        db.flush()

        if secret_id is not None:
            self._delete_unreferenced_credential_secret(db, secret_id)

        if commit:
            db.commit()
        else:
            db.flush()
        return obj

    @staticmethod
    def configured_account_default_kinds(ai_models: Sequence[AIModel]) -> set[str]:
        """Find configured defaults by kind without considering credentials."""
        return {
            model.model_kind
            for model in ai_models
            if model.account_id is not None and model.is_default
        }

    def account_default_model_exists(
        self, db: Session, *, account_id: uuid.UUID | str, model_kind: str
    ) -> bool:
        """Check for a configured account default of the requested service kind."""
        defaults = (
            db.query(self.model)
            .filter(self.model.is_default, self.model.account_id == account_id)
            .all()
        )
        return model_kind in self.configured_account_default_kinds(defaults)

    def default_model_exists(self, db: Session) -> bool:
        """Check if a system-wide default model exists."""
        return (
            db.query(self.model.id)
            .filter(self.model.is_default, self.model.account_id.is_(None))
            .first()
            is not None
        )

    def set_owner_flow_use(
        self, db: Session, *, db_obj: AIModel, user_id: Optional[uuid.UUID | str]
    ) -> AIModel:
        """Record (or clear) the owner-flow subscription opt-in.

        Callers must have verified that ``user_id`` owns the subscription;
        this method only persists the choice.

        Args:
            db: Active database session.
            db_obj: Subscription-OAuth model row.
            user_id: Opting-in user, or ``None`` to turn the opt-in off.

        Returns:
            The refreshed model row.
        """
        db_obj.owner_flow_use_user_id = (
            uuid.UUID(str(user_id)) if user_id is not None else None
        )
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj


ai_model = CRUDAIModel(AIModel)
