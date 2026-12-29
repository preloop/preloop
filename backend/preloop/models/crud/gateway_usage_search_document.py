"""CRUD helpers for gateway interaction search corpus rows."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import String, and_, case, cast, func, or_, select, true, tuple_
from sqlalchemy.orm import Session, defer

from preloop.models.crud.model_alias import usage_alias_is
from preloop.models.crud.report_visibility import ordinary_usage
from preloop.models.crud.spend_visibility import ordinary_interaction
from ..models.api_usage import ApiUsage
from ..models.api_key import ApiKey
from ..models.flow import Flow
from ..models.flow_execution import FlowExecution
from ..models.gateway_usage_search_document import GatewayUsageSearchDocument
from ..models.runtime_session import RuntimeSession
from .api_usage import ModelSessionScope, cache_split_for_usage_row
from .base import CRUDBase


_USAGE_AMOUNTS = {
    "estimated_cost",
    "estimated_cost_usd",
    "previous_estimated_cost",
    "api_equivalent_cost",
    "api_equivalent_cost_usd",
    "cost",
    "cost_usd",
    "total_cost",
    "cost_details",
    "upstream_inference_cost",
    "estimated_request_cost_usd",
    "pricing_snapshot",
    "budget",
    "budget_used",
    "current_spend_usd",
}
_USAGE_ENVELOPES = {
    "meta_data",
    "usage",
    "usage_details",
    "provider_usage",
    "provider_cost_lookup",
    "token_usage",
    "usage_metadata",
    "usageMetadata",
    "prompt_tokens_details",
    "completion_tokens_details",
    "input_tokens_details",
    "output_tokens_details",
    "cache_creation",
    "response_payload",
    "response",
    "stream_events",
    "choices",
    "delta",
    "message",
    "data",
}


def without_model_charges(value: Any) -> Any:
    """Filter metering envelopes only, preserving prompts, content and tools."""
    if isinstance(value, list):
        return [without_model_charges(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: without_model_charges(item) if key in _USAGE_ENVELOPES else item
        for key, item in value.items()
        if key not in _USAGE_AMOUNTS
    }


# The index encodes each provider field on a separate line with its full
# path. Match only generated response paths, never prose or request fields.
_CHARGE_LINE = (
    r"^response\.(?:(?:"
    + "|".join(sorted(_USAGE_ENVELOPES))
    + r"|[0-9]+)\.)*(?:"
    + "|".join(sorted(_USAGE_AMOUNTS))
    + r")([.:].*)$"
)


class CRUDGatewayUsageSearchDocument(CRUDBase[GatewayUsageSearchDocument]):
    """CRUD operations for `GatewayUsageSearchDocument`."""

    def get_by_api_usage_id(
        self, db: Session, *, api_usage_id: str
    ) -> Optional[GatewayUsageSearchDocument]:
        """Return the corpus row for a specific API usage record."""
        return (
            db.query(GatewayUsageSearchDocument)
            .filter(GatewayUsageSearchDocument.api_usage_id == api_usage_id)
            .first()
        )

    def upsert_for_api_usage(
        self,
        db: Session,
        *,
        api_usage: ApiUsage,
        searchable_text: str,
        meta_data: Optional[Dict[str, Any]] = None,
    ) -> GatewayUsageSearchDocument:
        """Create or update the search corpus row for one gateway interaction."""
        return self.upsert_for_api_usage_id(
            db,
            api_usage_id=str(api_usage.id),
            searchable_text=searchable_text,
            meta_data=meta_data,
        )

    def upsert_for_api_usage_id(
        self,
        db: Session,
        *,
        api_usage_id: str,
        searchable_text: str,
        meta_data: Optional[Dict[str, Any]] = None,
    ) -> GatewayUsageSearchDocument:
        """Upsert a corpus row from an id, without loading the usage row.

        The writer may be a background worker that only carries the id and a
        prepared document, so nothing here needs the ORM object or the
        payloads it was built from.
        """
        normalized_text = searchable_text.strip()
        content_hash = hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()
        existing = self.get_by_api_usage_id(db, api_usage_id=api_usage_id)

        if existing:
            existing.searchable_text = normalized_text
            existing.content_hash = content_hash
            existing.meta_data = meta_data
            db.add(existing)
            db.commit()
            db.refresh(existing)
            return existing

        db_obj = GatewayUsageSearchDocument(
            api_usage_id=api_usage_id,
            searchable_text=normalized_text,
            content_hash=content_hash,
            meta_data=meta_data,
        )
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def list_session_documents_page(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        before_timestamp: Optional[datetime] = None,
        before_api_usage_id: Optional[Any] = None,
        limit: int = 100,
    ) -> List[Tuple[ApiUsage, GatewayUsageSearchDocument]]:
        """Return one page of a session's indexed interactions, newest first.

        The join through usage rows is what makes this usable for a backfill:
        the corpus row holds the sanitised text and the usage row holds the
        account, the session and the timestamp the chunk is filed under.
        """
        stmt = (
            db.query(ApiUsage, GatewayUsageSearchDocument)
            .join(
                GatewayUsageSearchDocument,
                GatewayUsageSearchDocument.api_usage_id == ApiUsage.id,
            )
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.runtime_session_id == runtime_session_id,
            )
        )
        if before_timestamp is not None and before_api_usage_id is not None:
            stmt = stmt.filter(
                tuple_(ApiUsage.timestamp, ApiUsage.id)
                < tuple_(before_timestamp, before_api_usage_id)
            )
        return (
            stmt.order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
            .limit(max(1, int(limit)))
            .all()
        )

    def search_account_documents(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        query: Optional[str] = None,
        ai_model_id: Optional[str] = None,
        provider_name: Optional[str] = None,
        model_alias: Optional[str] = None,
        flow_id: Optional[str] = None,
        runtime_session_id: Optional[str] = None,
        flow_execution_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        session_source_type: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
        include_total: bool = True,
        api_usage_ids: Optional[List[Any]] = None,
        result: Optional[str] = None,
        usage_meta_keys: Optional[Sequence[str]] = None,
        withhold_cost: bool = False,
        session_scope: ModelSessionScope | None = None,
    ) -> Dict[str, Any]:
        """Return account-scoped gateway interaction search hits.

        ``usage_meta_keys`` limits each item's usage ``meta_data`` to those
        keys, picked in SQL. A usage row's metadata holds the captured
        request and response, about 114 KB a row on a long session: a
        timeline of 50 rows read 5.8 MB to use seven scalar keys (#1689).

        ``include_total=False`` skips the count, which joins every document
        in the window (a whole-table hash join on a busy account, #1582), and
        reports ``has_more`` from one extra row instead.
        """
        legacy_session_source_type = case(
            (ApiUsage.flow_execution_id.isnot(None), "flow_execution"),
            else_=None,
        )
        legacy_session_source_id = cast(ApiUsage.flow_execution_id, String)
        resolved_session_source_type = func.coalesce(
            RuntimeSession.session_source_type, legacy_session_source_type
        )
        resolved_session_source_id = func.coalesce(
            RuntimeSession.session_source_id, legacy_session_source_id
        )
        resolved_session_reference = func.coalesce(
            RuntimeSession.session_reference, FlowExecution.agent_session_reference
        )

        slim_usage_meta = None
        if usage_meta_keys:
            # One pass over the value with jsonb_each: a ``meta_data -> key``
            # per key detoasts the whole value once per key (~113 KB a row of
            # ``usage_details`` on a long session), which made this slower
            # than shipping it.
            # Only objects: a row can hold a JSON null or scalar, and
            # jsonb_each raises on those. NULL yields no entries.
            meta_object = case(
                (
                    func.jsonb_typeof(ApiUsage.meta_data) == "object",
                    ApiUsage.meta_data,
                ),
                else_=None,
            )
            entries = func.jsonb_each(meta_object).table_valued("key", "value")
            slim_usage_meta = (
                select(func.jsonb_object_agg(entries.c.key, entries.c.value))
                .where(entries.c.key.in_(list(usage_meta_keys)))
                .scalar_subquery()
            )
        extra_columns = (
            [slim_usage_meta.label("usage_meta_data")]
            if slim_usage_meta is not None
            else []
        )
        # Filtering after matching or clipping would still reveal a charge
        # through result counts, or an excerpt starting inside the amount.
        indexed_text = GatewayUsageSearchDocument.searchable_text
        text = (
            func.regexp_replace(indexed_text, _CHARGE_LINE, "", "gn")
            if withhold_cost
            else indexed_text
        )
        document_columns = (
            GatewayUsageSearchDocument.id.label("document_id"),
            func.substring(text, 1, 1000).label("text_preview"),
            GatewayUsageSearchDocument.meta_data.label("document_meta_data"),
        )
        columns = (
            ApiUsage,
            Flow.name.label("flow_name"),
            ApiKey.name.label("api_key_name"),
            RuntimeSession.id.label("resolved_runtime_session_id"),
            resolved_session_source_type.label("resolved_session_source_type"),
            resolved_session_source_id.label("resolved_session_source_id"),
            resolved_session_reference.label("resolved_session_reference"),
            *extra_columns,
        )
        base_query = (
            db.query(
                ApiUsage.id,
                ApiUsage.runtime_session_id,
                GatewayUsageSearchDocument.id.label("document_id"),
                ApiUsage.timestamp,
            )
            .join(
                GatewayUsageSearchDocument,
                GatewayUsageSearchDocument.api_usage_id == ApiUsage.id,
            )
            .filter(
                ApiUsage.action_type == "model_gateway",
                ApiUsage.account_id == account_id,
            )
        )
        if session_source_type:
            base_query = base_query.outerjoin(
                RuntimeSession, ApiUsage.runtime_session_id == RuntimeSession.id
            )
        if start_date:
            base_query = base_query.filter(ApiUsage.timestamp >= start_date)
        if end_date:
            base_query = base_query.filter(ApiUsage.timestamp < end_date)

        normalized_query = " ".join(query.strip().split()) if query else None
        if normalized_query:
            base_query = base_query.filter(
                func.to_tsvector("simple", text).op("@@")(
                    func.websearch_to_tsquery("simple", normalized_query)
                )
            )
        if ai_model_id:
            base_query = base_query.filter(ApiUsage.ai_model_id == ai_model_id)
        if provider_name:
            base_query = base_query.filter(ApiUsage.provider_name == provider_name)
        if model_alias:
            base_query = base_query.filter(usage_alias_is(db, account_id, model_alias))
        if flow_id:
            base_query = base_query.filter(ApiUsage.flow_id == flow_id)
        if runtime_principal_id:
            base_query = base_query.filter(
                ApiUsage.runtime_principal_id == runtime_principal_id
            )
        if api_key_id:
            base_query = base_query.filter(ApiUsage.api_key_id == api_key_id)
        # Result filter of Gateway traffic: rate limited is a 429 whatever its
        # cost; failed is any other error; no price is a success that used
        # tokens and has no rate.
        if result == "rate_limited":
            base_query = base_query.filter(ApiUsage.status_code == 429)
        elif result == "failed":
            base_query = base_query.filter(
                ApiUsage.status_code >= 400, ApiUsage.status_code != 429
            )
        elif result == "unpriced":
            base_query = base_query.filter(
                ApiUsage.status_code < 400,
                ApiUsage.estimated_cost.is_(None),
                ApiUsage.total_tokens > 0,
            )
        elif result == "allowed":
            base_query = base_query.filter(ApiUsage.status_code < 400)
        if runtime_session_id and flow_execution_id:
            base_query = base_query.filter(
                or_(
                    ApiUsage.runtime_session_id == runtime_session_id,
                    and_(
                        ApiUsage.runtime_session_id.is_(None),
                        ApiUsage.flow_execution_id == flow_execution_id,
                    ),
                )
            )
        elif runtime_session_id:
            base_query = base_query.filter(
                ApiUsage.runtime_session_id == runtime_session_id
            )
        elif flow_execution_id:
            base_query = base_query.filter(
                ApiUsage.flow_execution_id == flow_execution_id
            )
        if session_source_type:
            base_query = base_query.filter(
                resolved_session_source_type == session_source_type
            )
        if api_usage_ids is not None:
            # The caller already picked a bounded page of ids. Do not count
            # the window, and do not widen the join past those rows.
            if not api_usage_ids:
                return {"total": None, "has_more": False, "items": []}
            base_query = base_query.filter(ApiUsage.id.in_(list(api_usage_ids)))
            include_total = False

        order = (ApiUsage.timestamp.desc(), GatewayUsageSearchDocument.id.desc())
        bounded = not include_total and api_usage_ids is None
        total = None
        if not bounded:
            base_query = base_query.filter(
                ordinary_interaction(account_id)
                if api_usage_ids is not None
                else ordinary_usage(account_id)
            )
            if session_scope is not None:
                base_query = base_query.filter(session_scope.condition(account_id))
            if include_total:
                total = base_query.with_entities(
                    func.count(GatewayUsageSearchDocument.id)
                ).scalar()

        # Search only a prefix of narrow document keys for a lookahead page.
        # Each expansion independently authorizes, pages and hydrates in one
        # snapshot. No IDs or permissions carry over from an earlier attempt.
        size = offset + limit + 1
        while True:
            if bounded:
                prefix = (
                    base_query.order_by(*order).limit(size).cte("gateway_candidates")
                )
                candidates = select(prefix.c.runtime_session_id).where(
                    prefix.c.runtime_session_id.is_not(None)
                )
                # Keep the eligibility and document probes keyed. Without
                # OFFSET 0, PostgreSQL can flatten the subqueries into merge
                # joins that walk the entire receipt or document table.
                permitted = select(ApiUsage.id).where(
                    ApiUsage.id == prefix.c.id,
                    ordinary_usage(account_id, candidates=candidates),
                )
                if session_scope is not None:
                    permitted = permitted.where(
                        session_scope.condition(account_id, session_ids=candidates)
                    )
                page = (
                    select(prefix.c.id)
                    .where(permitted.correlate(prefix).offset(0).exists())
                    .order_by(prefix.c.timestamp.desc(), prefix.c.document_id.desc())
                    .offset(offset)
                    .limit(limit + 1)
                    .subquery()
                )
                # Retain the prefix size even when every hit is private.
                extent = (
                    select(func.count().label("size")).select_from(prefix).subquery()
                )
                document = (
                    select(*document_columns)
                    .where(GatewayUsageSearchDocument.api_usage_id == page.c.id)
                    .correlate(page)
                    .offset(0)
                    .lateral()
                )
                query_rows = (
                    db.query(*document.c, *columns, extent.c.size)
                    .select_from(extent)
                    .outerjoin(page, true())
                    .outerjoin(ApiUsage, ApiUsage.id == page.c.id)
                    .outerjoin(document, true())
                )
                page_order = (ApiUsage.timestamp.desc(), document.c.document_id.desc())
            else:
                page = (
                    base_query.order_by(*order)
                    .limit(limit if include_total else limit + 1)
                    .offset(offset)
                    .subquery()
                )
                query_rows = (
                    db.query(*document_columns, *columns)
                    .select_from(page)
                    .join(ApiUsage, ApiUsage.id == page.c.id)
                    .join(
                        GatewayUsageSearchDocument,
                        GatewayUsageSearchDocument.api_usage_id == ApiUsage.id,
                    )
                )
                page_order = order
            query_rows = (
                query_rows.outerjoin(Flow, ApiUsage.flow_id == Flow.id)
                .outerjoin(ApiKey, ApiUsage.api_key_id == ApiKey.id)
                .outerjoin(
                    FlowExecution, ApiUsage.flow_execution_id == FlowExecution.id
                )
                .outerjoin(
                    RuntimeSession, ApiUsage.runtime_session_id == RuntimeSession.id
                )
            )
            if slim_usage_meta is not None:
                query_rows = query_rows.options(defer(ApiUsage.meta_data))
            rows = query_rows.order_by(*page_order).all()
            if not bounded:
                break
            scanned = rows[0].size
            if rows[0].ApiUsage is None:
                rows = []
            if len(rows) > limit or scanned < size:
                break
            size *= 2
        has_more = (
            offset + len(rows) < total if total is not None else len(rows) > limit
        )
        rows = rows[:limit]
        items = []
        for row in rows:
            text_preview = row.text_preview
            usage = row.ApiUsage
            items.append(
                {
                    "api_usage_id": str(usage.id),
                    "ai_model_id": str(usage.ai_model_id)
                    if usage.ai_model_id
                    else None,
                    "timestamp": usage.timestamp,
                    "status_code": usage.status_code,
                    "error_class": usage.error_class,
                    "outcome": "error" if usage.status_code >= 400 else "success",
                    "endpoint": usage.endpoint,
                    "method": usage.method,
                    "provider_name": usage.provider_name,
                    "model_alias": usage.model_alias,
                    "flow_id": str(usage.flow_id) if usage.flow_id else None,
                    "flow_name": row.flow_name,
                    "flow_execution_id": (
                        str(usage.flow_execution_id)
                        if usage.flow_execution_id
                        else None
                    ),
                    "runtime_session_id": (
                        str(row.resolved_runtime_session_id)
                        if row.resolved_runtime_session_id
                        else None
                    ),
                    "session_source_type": row.resolved_session_source_type,
                    "session_source_id": row.resolved_session_source_id,
                    "session_reference": row.resolved_session_reference,
                    "runtime_principal_type": usage.runtime_principal_type,
                    "runtime_principal_id": usage.runtime_principal_id,
                    "runtime_principal_name": usage.runtime_principal_name,
                    "auth_subject_type": usage.auth_subject_type,
                    "api_key_id": str(usage.api_key_id) if usage.api_key_id else None,
                    "api_key_name": row.api_key_name,
                    "estimated_cost": float(usage.estimated_cost or 0.0),
                    "rate_source": usage.cost_source,
                    "unpriced": usage.estimated_cost is None
                    and int(usage.total_tokens or 0) > 0,
                    "cost_is_known": usage.estimated_cost is not None,
                    "prompt_tokens": int(usage.prompt_tokens or 0),
                    "completion_tokens": int(usage.completion_tokens or 0),
                    "total_tokens": int(usage.total_tokens or 0),
                    **cache_split_for_usage_row(usage),
                    "excerpt": self._build_excerpt(
                        text_preview, query=normalized_query
                    ),
                    "meta_data": {
                        **(row.document_meta_data or {}),
                        # Never touch the deferred column: it would load
                        # the whole capture back, one query per row.
                        **(
                            (row.usage_meta_data or {})
                            if slim_usage_meta is not None
                            else (usage.meta_data or {})
                        ),
                    },
                }
            )

        return {
            "total": int(total or 0) if include_total else None,
            "has_more": has_more,
            "items": items,
        }

    def list_model_interaction_page(
        self,
        db: Session,
        *,
        account_id: str,
        ai_model_id: str,
        start_date: datetime,
        end_date: datetime,
        limit: int = 20,
        offset: int = 0,
        withhold_cost: bool = False,
        session_scope: ModelSessionScope | None = None,
    ) -> Dict[str, Any]:
        """Newest indexed interactions for one model, without counting them.

        The id probe is ``ORDER BY timestamp DESC, id DESC LIMIT``. That
        matches ``ix_api_usage_account_model_ts``, so the database stops
        after the page instead of joining every document in the window
        (#1688). Rows without a search document are not interactions.

        Args:
            db: Database session.
            account_id: Account that owns the usage.
            ai_model_id: Model the page is about.
            start_date: Inclusive lower bound on ``api_usage.timestamp``.
            end_date: Exclusive upper bound on ``api_usage.timestamp``.
            limit: Page size.
            offset: Rows to skip.
            withhold_cost: Exclude generated charges from previews.
            session_scope: Restrict linked receipts before lookahead and hydration.

        Returns:
            ``total`` (exact only when the page is the last one, else None),
            ``has_more``, and the hydrated items.
        """
        has_document = (
            db.query(GatewayUsageSearchDocument.id)
            .filter(GatewayUsageSearchDocument.api_usage_id == ApiUsage.id)
            .exists()
        )
        probe = db.query(ApiUsage.id).filter(
            ApiUsage.account_id == account_id,
            ApiUsage.ai_model_id == ai_model_id,
            ApiUsage.action_type == "model_gateway",
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
            ordinary_interaction(account_id),
            has_document,
        )
        if session_scope is not None:
            probe = probe.filter(session_scope.condition(account_id))
        id_rows = (
            probe.order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
            .limit(limit + 1)
            .offset(offset)
            .all()
        )
        has_more = len(id_rows) > limit
        usage_ids = [row.id for row in id_rows[:limit]]
        if not usage_ids:
            return {
                "total": 0 if offset == 0 and not has_more else None,
                "has_more": has_more,
                "items": [],
            }
        hydrated = self.search_account_documents(
            db,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            ai_model_id=ai_model_id,
            limit=len(usage_ids),
            offset=0,
            include_total=False,
            api_usage_ids=usage_ids,
            withhold_cost=withhold_cost,
            session_scope=session_scope,
        )
        total = None if has_more else offset + len(hydrated["items"])
        return {
            "total": total,
            "has_more": has_more,
            "items": hydrated["items"],
        }

    @staticmethod
    def _build_excerpt(searchable_text: str, *, query: Optional[str]) -> str:
        """Return a short readable preview for a search hit."""
        normalized_text = " ".join((searchable_text or "").split())
        if not normalized_text:
            return ""

        if not query:
            return (
                normalized_text[:317] + "..."
                if len(normalized_text) > 320
                else normalized_text
            )

        lowered_text = normalized_text.lower()
        lowered_query = " ".join(query.strip().lower().split())
        match_index = lowered_text.find(lowered_query)
        if match_index < 0:
            return (
                normalized_text[:317] + "..."
                if len(normalized_text) > 320
                else normalized_text
            )

        start = max(match_index - 120, 0)
        end = min(match_index + len(lowered_query) + 200, len(normalized_text))
        excerpt = normalized_text[start:end]
        if start > 0:
            excerpt = "..." + excerpt
        if end < len(normalized_text):
            excerpt = excerpt + "..."
        return excerpt
