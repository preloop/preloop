"""Run risk checks of extension text: the setting, the estimate and the queue.

Nothing runs until a person presses the button that names the model, the
number of items and the cost, or an administrator turns automatic checks on.
Every model call is admitted by the account's budgets and metered like
Preloop's other internal calls. A check never approves or denies anything.

Log lines hold ids and fixed reason words, never text, names or findings.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import secrets
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import AbstractSet, Any, Callable, Mapping, Optional, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_audit_log,
    crud_extension_content,
    crud_extension_risk_check,
    crud_user,
)
from preloop.models.crud.extension_risk_check import PARALLEL, Key, Target
from preloop.models.db.session import get_db_session
from preloop.schemas.extension_risk import (
    RiskEntry,
    RiskEstimate,
    RiskInventory,
    RiskKey,
)
from preloop.services.model_gateway_budget import is_built_in_hosted_model
from preloop.services import extension_risk as risk
from preloop.services import runtime_session_summary as calls
from preloop.services.kill_switch import gateway_halted
from preloop.services.built_in_models import (
    built_in_models_enabled,
    is_available_built_in_model,
)
from preloop.services.hosted_spend_guard import hosted_model_selectable
from preloop.services.pricing_overrides import resolve_pricing_overrides_bulk
from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable
from preloop.services.model_gateway_auth import (
    NO_BEARER_TOKEN,
    ModelGatewayAuthContext,
)
from preloop.services.model_pricing import estimate_ai_model_usage_cost
from preloop.utils.permissions import user_holds_permission

logger = logging.getLogger(__name__)

META_KEY = "extension_risk"
USAGE_PURPOSE = "extension_risk_check"
USAGE_ENDPOINT = "extension-risk-check"
#: How the calls are named in Spend, where agents and flows are listed.
SPEND_PRINCIPAL = {
    "type": "preloop",
    "id": USAGE_PURPOSE,
    "name": "Extension risk checks",
}
#: The permission that reads the text and decides on it.
PERMISSION = "manage_agents"

AUDIT_STARTED = "extension_risk.started"
AUDIT_SETTINGS = "extension_risk.settings_updated"
AUDIT_SENT = "extension_content.sent_to_model"

OpenSession = Callable[[], Session]


# --- Setting ----------------------------------------------------------------


@dataclass(frozen=True)
class RiskSettings:
    """The account's choices. Both are off or empty until a person sets them."""

    auto_check: bool = False
    ai_model_id: Optional[str] = None
    ai_model_name: Optional[str] = None
    #: Who turned automatic checks on. They run and are metered as this person.
    auto_user_id: Optional[str] = None


@dataclass(frozen=True)
class RiskModel:
    """The model that checks now, and why it is that one."""

    model: Optional[models.AIModel]
    state: str
    chosen_name: Optional[str] = None


def resolve(meta_data: Optional[Mapping[str, Any]]) -> RiskSettings:
    """Read the setting. Only a literal True turns automatic checks on."""
    raw = (meta_data or {}).get(META_KEY)
    store = raw if isinstance(raw, Mapping) else {}
    return RiskSettings(
        auto_check=store.get("auto_check") is True,
        ai_model_id=store.get("ai_model_id"),
        ai_model_name=store.get("ai_model_name"),
        auto_user_id=store.get("auto_user_id"),
    )


def updated_meta(
    meta_data: Optional[Mapping[str, Any]],
    *,
    user_id: UUID,
    auto_check: Optional[bool] = None,
    model: Optional[models.AIModel] = None,
    clear_model: bool = False,
) -> dict[str, Any]:
    """Return new account metadata with the change. Other keys stay."""
    result = dict(meta_data or {})
    raw = result.get(META_KEY)
    store = dict(raw) if isinstance(raw, Mapping) else {}
    if auto_check is not None:
        store["auto_check"] = auto_check
        store["auto_user_id"] = str(user_id) if auto_check else None
    if clear_model:
        store["ai_model_id"] = store["ai_model_name"] = None
    elif model is not None:
        store["ai_model_id"], store["ai_model_name"] = str(model.id), model.name
    store["updated_at"] = datetime.now(UTC).isoformat()
    store["updated_by_user_id"] = str(user_id)
    result[META_KEY] = store
    return result


def usable_models(db: Session, account_id: UUID) -> list[models.AIModel]:
    """Models that can answer Preloop's own calls for this account."""
    return crud_ai_model.list_server_side_models(db, account_id=account_id)


def resolve_model(db: Session, account: models.Account) -> RiskModel:
    """The chosen model while it can be used, otherwise the default model."""
    setting = resolve(account.meta_data)
    state = "default"
    if setting.ai_model_id:
        for model in usable_models(db, account.id):
            if str(model.id) == setting.ai_model_id:
                return RiskModel(model, "chosen", model.name)
        state = "unavailable"
    return RiskModel(
        crud_ai_model.get_default_active_model(db, account_id=str(account.id)),
        state,
        setting.ai_model_name,
    )


# --- What waits and what it costs -------------------------------------------


def manual_models(db: Session, user: models.User) -> list[models.AIModel]:
    """Apply directory visibility and tariff checks to server-side models."""
    candidates = usable_models(db, user.account_id)
    visible = filter_viewable(
        db,
        user,
        VISIBLE_AI_MODEL,
        [m for m in candidates if m.account_id == user.account_id],
    )
    if built_in_models_enabled():
        visible.extend(m for m in candidates if is_available_built_in_model(m))
    return [
        m for m in visible if hosted_model_selectable(m) and not m.credentials_rejected
    ]


def destination(model: models.AIModel) -> str:
    """Bind consent to one provider and model, even if the default changes."""
    route = [
        str(model.id),
        model.name,
        model.provider_name,
        model.model_identifier,
        model.api_endpoint,
        str(model.credentials_secret_id),
    ]
    return hashlib.sha256(json.dumps(route).encode()).hexdigest()


def inventory_plan(
    db: Session,
    account: models.Account,
    user: models.User,
    *,
    selection: AbstractSet[Key] | None = None,
    only: AbstractSet[Key] | None = None,
) -> RiskInventory:
    """Price the selected present versions without decrypting or sending text.

    Args:
        db: Active session.
        account: Owner of the reports and model bindings.
        user: Person choosing the model.
        selection: Inventory identities to preview, or all present identities.
        only: Exact version keys from a confirmation. Never add new reports.
    """
    entries = []
    pending: dict[Key, tuple[str, int]] = {}
    for entry in crud_extension_risk_check.inventory(db, account_id=account.id):
        identity = (entry["agent_kind"], entry["extension_kind"], entry["extension_id"])
        if selection is not None and identity not in selection:
            continue
        key = (identity[1], entry["content_hash"], entry["baseline_hash"])
        if only is not None and key not in only:
            continue
        stored = entry.pop("stored_bytes")
        text_id = entry.pop("text_id")
        entries.append(RiskEntry(**entry))
        if entry["check"]["own"]:
            continue
        if not entry["problem"] and entry["check"]["status"] in ("unchecked", "failed"):
            pending[key] = (str(text_id), stored)

    sizes = [risk.estimate_tokens(size) for _, size in pending.values()]
    read = sum(size[0] for size in sizes)
    written = sum(size[1] for size in sizes)
    options = []
    batch = json.dumps(sorted(pending.items()))
    candidates = manual_models(db, user)
    prices = resolve_pricing_overrides_bulk(
        db, account_id=account.id, ai_models=candidates
    )
    for model in candidates:
        override = prices.get(str(model.id))
        cost = (
            estimate_ai_model_usage_cost(
                model,
                prompt_tokens=read,
                completion_tokens=written,
                pricing_override=override.to_pricing_dict() if override else None,
                total_tokens=read + written,
            )
            if pending
            else 0.0
        )
        confirmation = hashlib.sha256(
            f"{account.id}:{destination(model)}:{batch}:{cost}".encode()
        ).hexdigest()
        options.append(
            RiskEstimate(
                id=model.id,
                name=model.name,
                provider_name=model.provider_name,
                included_model=is_built_in_hosted_model(model),
                cost_usd=cost,
                confirmation=confirmation,
            )
        )
    chosen = resolve_model(db, account).model
    return RiskInventory(
        entries=entries,
        items=[
            RiskKey.model_validate(
                {
                    "extension_kind": kind,
                    "content_hash": digest,
                    "baseline_hash": base or None,
                }
            )
            for kind, digest, base in sorted(pending)
        ],
        models=options,
        model_id=chosen.id if chosen in candidates and chosen is not None else None,
        input_tokens=read,
        output_tokens=written,
        problem=risk.reason_text("halted") if gateway_halted(db, account.id) else None,
    )


def overview(db: Session, account: models.Account) -> dict[str, Any]:
    """Count the waiting items by result and estimate what is left to check.

    Args:
        db: Active session.
        account: Account to describe.

    Returns:
        Counts over waiting items, the model, and the estimate for the items
        that have text and no result.
    """
    targets, others = crud_extension_risk_check.waiting(db, account_id=account.id)
    texts = crud_extension_risk_check.readable(
        db, account_id=account.id, targets=targets
    )
    rows = crud_extension_risk_check.rows_for(
        db, account_id=account.id, targets=targets
    )
    counts = dict.fromkeys(
        (
            "unchecked",
            "checking",
            "clear",
            "look",
            "high",
            "partial",
            "failed",
            "unreadable",
            "own",
        ),
        0,
    )
    own = crud_extension_risk_check.own_hooks(
        db, account.id, [target.key for target in targets]
    )
    counts["no_version"] = others
    left: dict[Any, int] = {}
    reasons: dict[str, int] = {}
    for target in targets:
        row = rows.get(target.key)
        text = texts.get(target.key[:2])
        if target.key[:2] in own:
            counts["own"] += 1
            continue
        if row is None or row.status == "failed":
            if text is None:
                counts["unreadable"] += 1
                continue
            counts["unchecked" if row is None else "failed"] += 1
            left[target.key] = text[1]
            if row is not None and row.failure_reason:
                reasons[row.failure_reason] = reasons.get(row.failure_reason, 0) + 1
        elif row.status != "done":
            counts["checking"] += 1
        elif row.risk != "none":
            counts[row.risk or "look"] += 1
        else:
            counts["clear" if row.coverage == "full" else "partial"] += 1
    chosen = resolve_model(db, account)
    sizes = [risk.estimate_tokens(size) for size in left.values()]
    read, written = sum(s[0] for s in sizes), sum(s[1] for s in sizes)
    cost = (
        estimate_ai_model_usage_cost(
            chosen.model,
            prompt_tokens=read,
            completion_tokens=written,
            total_tokens=read + written,
        )
        if chosen.model is not None and left
        else None
    )
    halted = gateway_halted(db, account.id)
    reason = max(reasons, key=lambda key: reasons[key]) if reasons else None
    return {
        "auto_check": resolve(account.meta_data).auto_check,
        "model": chosen,
        "counts": counts,
        "to_check": counts["unchecked"] + counts["failed"],
        "input_tokens": read,
        "output_tokens": written,
        "cost_usd": cost,
        "problem": risk.reason_text("halted")
        if halted
        else risk.reason_text(calls.REASON_NO_DEFAULT_MODEL)
        if chosen.model is None
        else None,
        "last_failure": risk.reason_text(reason) if reason else None,
    }


# --- The queue --------------------------------------------------------------


def _open_session() -> Session:
    return next(get_db_session())


#: One check spends nearly all its time waiting for a model. The number holds
#: for the whole process, however many accounts have a queue.
WORKERS = 4


class RiskWorkers:
    """A fixed number of threads that take one item per account in turn.

    An account has at most ``PARALLEL`` places in the line, so the line is as
    short as the number of accounts with open checks. The claim of an item is
    made in the database: another process never checks the same one.
    """

    def __init__(
        self, *, run: Optional[Callable[..., int]] = None, workers: int = WORKERS
    ) -> None:
        """Create an idle set. Threads start with the first account.

        Args:
            run: Takes up to ``limit`` items of an account and returns how
                many. Tests pass their own.
            workers: Largest number of threads.
        """
        self._run = run or run_queue
        self._max_workers = workers
        self._threads = 0
        self._line: queue.SimpleQueue[tuple[UUID, Any]] = queue.SimpleQueue()
        self._lock = threading.Lock()
        #: Places each account has in the line or at a worker.
        self.running: dict[UUID, int] = {}
        #: Accounts to visit once more, and whether to queue new items first.
        self._again: dict[UUID, bool] = {}

    def start(
        self, account_id: UUID, budget_enforcer: Any, *, find_new: bool = False
    ) -> None:
        """Put an account in the line. Safe to call at any time."""
        with self._lock:
            self._again[account_id] = self._again.get(account_id, False) or find_new
            for _ in range(PARALLEL - self.running.get(account_id, 0)):
                self.running[account_id] = self.running.get(account_id, 0) + 1
                self._line.put((account_id, budget_enforcer))
            while self._threads < min(self._max_workers, sum(self.running.values())):
                self._threads += 1
                threading.Thread(
                    target=self._work, name="extension-risk", daemon=True
                ).start()

    def _work(self) -> None:
        while True:
            self._take_turn(*self._line.get())

    def _take_turn(self, account_id: UUID, budget_enforcer: Any) -> None:
        with self._lock:
            find_new = self._again.pop(account_id, False)
        taken = 0
        try:
            taken = self._run(
                account_id, budget_enforcer=budget_enforcer, find_new=find_new, limit=1
            )
        except Exception as exc:  # noqa: BLE001 - a worker outlives its accounts
            logger.warning(
                "Risk check queue stopped: account=%s error=%s",
                account_id,
                type(exc).__name__,
            )
        with self._lock:
            if taken or account_id in self._again:
                self._line.put((account_id, budget_enforcer))
            elif self.running[account_id] > 1:
                self.running[account_id] -= 1
            else:
                del self.running[account_id]


def start(account_id: UUID, budget_enforcer: Any, *, find_new: bool = False) -> None:
    """Work through the queue of an account on the threads of this process.

    Args:
        account_id: Account whose queue to run.
        budget_enforcer: The deployment's enforcer, from the request.
        find_new: First queue new items, when automatic checks are on.
    """
    if os.getenv("TESTING") != "true":
        _workers.start(account_id, budget_enforcer, find_new=find_new)


def queue_new(db: Session, account: models.Account) -> int:
    """Queue unchecked items when automatic checks are on. Commits."""
    setting = resolve(account.meta_data)
    if not setting.auto_check or not setting.auto_user_id:
        return 0
    queued = crud_extension_risk_check.enqueue(
        db,
        account_id=account.id,
        targets=crud_extension_risk_check.targets(db, account_id=account.id),
        user_id=UUID(setting.auto_user_id),
        retry_failed=False,
    )
    db.commit()
    return queued


def run_queue(
    account_id: UUID,
    *,
    budget_enforcer: Any = None,
    find_new: bool = False,
    limit: Optional[int] = None,
    open_session: OpenSession = _open_session,
    owns_sessions: bool = True,
) -> int:
    """Check the waiting items of one account until none is left.

    Args:
        account_id: Account whose queue to run.
        budget_enforcer: The deployment's enforcer.
        find_new: First queue new items, when automatic checks are on.
        limit: Most items to take. None takes all.
        open_session: Opens a session. Tests pass their own.
        owns_sessions: Whether sessions are closed here.

    Returns:
        How many items were taken.
    """
    taken = 0
    db = open_session()
    try:
        if find_new:
            account = crud_account.get(db, id=account_id)
            if account is not None:
                queue_new(db, account)
        while limit is None or taken < limit:
            row = crud_extension_risk_check.claim(db, account_id=account_id)
            if row is None:
                break
            taken += 1
            check_id, requested_by = row.id, row.requested_by
            try:
                check_item(
                    db,
                    row,
                    budget_enforcer=budget_enforcer,
                    open_session=open_session,
                    owns_sessions=owns_sessions,
                )
            except Exception as exc:  # noqa: BLE001 - said in the row, next item
                db.rollback()
                reason = _reason_of(exc)
                logger.info("Risk check failed: check=%s reason=%s", check_id, reason)
                crud_extension_risk_check.fail(db, check_id=check_id, reason=reason)
                if risk.stops_queue(reason):
                    crud_extension_risk_check.fail_waiting(
                        db,
                        account_id=account_id,
                        requested_by=requested_by,
                        reason=reason,
                    )
        return taken
    finally:
        if owns_sessions:
            db.close()


_workers = RiskWorkers()


class CheckFailedError(Exception):
    """A check ended without a result. ``reason`` is a fixed word."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _reason_of(exc: BaseException) -> str:
    if isinstance(exc, CheckFailedError):
        return exc.reason
    if isinstance(exc, risk.AnswerError):
        return "bad_answer"
    if isinstance(exc, calls.SummaryUnavailableError) or hasattr(exc, "status_code"):
        return calls.failure_reason_for(exc)
    return "error"


def _name_of(db: Session, row: models.ExtensionRiskCheck) -> str:
    from preloop.models.crud import crud_discovered_extension

    return crud_discovered_extension.name_for_content(
        db,
        account_id=row.account_id,
        extension_kind=row.extension_kind,
        content_hash=row.content_hash,
    )


def check_item(
    db: Session,
    row: models.ExtensionRiskCheck,
    *,
    budget_enforcer: Any,
    open_session: OpenSession = _open_session,
    owns_sessions: bool = True,
) -> None:
    """Read one item, ask the model about every part and store the result.

    Args:
        db: Session of the worker. No connection is held during model calls.
        row: The claimed check.
        budget_enforcer: The deployment's enforcer.
        open_session: Opens the sessions of the metered calls.
        owns_sessions: Whether those sessions are closed here.

    Raises:
        CheckFailedError: The check cannot run now.
        AnswerError: The model did not answer in the required form twice.
    """
    key = (row.extension_kind, row.content_hash, row.baseline_hash)
    if crud_extension_risk_check.own_hooks(db, row.account_id, [key]):
        # Queued before its text was read as Preloop's own: nothing to ask.
        crud_extension_risk_check.forget(db, content_id=row.content_id)
        db.commit()
        return
    account = crud_account.get(db, id=row.account_id)
    user = crud_user.get(db, id=row.requested_by) if row.requested_by else None
    if (
        account is None
        or user is None
        or not user.is_active
        or user.account_id != account.id
        or not user_holds_permission(db, user, PERMISSION)
    ):
        raise CheckFailedError("not_allowed")
    if gateway_halted(db, account.id):
        raise CheckFailedError("halted")
    if row.destination:
        model = next(
            (
                candidate
                for candidate in manual_models(db, user)
                if destination(candidate) == row.destination
            ),
            None,
        )
        if model is None:
            raise CheckFailedError("model_changed")
    else:
        model = resolve_model(db, account).model
    if model is None:
        raise CheckFailedError(calls.REASON_NO_DEFAULT_MODEL)
    item = _load(db, row)
    parts, skipped = risk.parts_of(item)
    coverage = risk.coverage_of(item, skipped)
    code = risk.code_check(item.sources)
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=user.id,
        action=AUDIT_SENT,
        resource_type="extension_content",
        resource_id=row.content_hash,
        status="success",
        details={"extension_kind": row.extension_kind, "model": model.name},
        commit=False,
    )
    ask = _asker(user, model, budget_enforcer, open_session, owns_sessions)
    check_id, model_name = row.id, model.name
    db.commit()
    answers = []
    for index, part in enumerate(parts, start=1):
        if index > 1 and not crud_extension_risk_check.beat(db, check_id=check_id):
            return
        answers.append(ask_part(ask, item, part, index, len(parts)))
    verdict = risk.combine(answers, code)
    crud_extension_risk_check.finish(
        db,
        check_id=check_id,
        risk=verdict.risk,
        coverage=coverage,
        categories=list(dict.fromkeys(f["category"] for f in verdict.findings)),
        model_name=model_name,
        details={
            "summary": verdict.summary,
            "findings": verdict.findings,
            "unread": item.unread + skipped,
            "redacted": item.redacted,
            "baseline_missing": item.baseline_missing,
        },
    )


Ask = Callable[[list[dict[str, str]]], str]


def ask_part(
    ask: Ask, item: risk.Material, part: str, index: int, count: int
) -> risk.Verdict:
    """Ask about one part. One answer of another shape is asked again.

    Raises:
        AnswerError: Both answers had another shape.
    """
    for attempt in range(2):
        check_id = secrets.token_hex(4)
        try:
            return risk.read_answer(
                ask(risk.messages(item, part, index, count, check_id)),
                check_id=check_id,
                sources=item.sources,
            )
        except risk.AnswerError:
            if attempt:
                raise
    raise AssertionError("unreachable")


def _asker(
    user: models.User,
    model: models.AIModel,
    budget_enforcer: Any,
    open_session: OpenSession,
    owns_sessions: bool,
) -> Ask:
    """Bind the metered call to detached copies of the person and the model."""
    from preloop.services.openai_gateway import (
        GatewayModelSnapshot,
        OpenAIGatewayService,
    )

    context = ModelGatewayAuthContext(token=NO_BEARER_TOKEN, user=user)
    if owns_sessions:
        context = context.snapshot()
    target = GatewayModelSnapshot.from_model(model) if owns_sessions else model

    def ask(messages: list[dict[str, str]]) -> str:
        gateway = OpenAIGatewayService(
            open_session(),
            context,
            budget_enforcer=budget_enforcer,
            skip_runtime_session_resolution=True,
            owns_db_session=owns_sessions,
        )
        gateway.trusted_usage_principal = dict(SPEND_PRINCIPAL)
        response = gateway.complete_internal(
            target,
            messages=messages,
            payload={"temperature": 0, "max_tokens": risk.OUTPUT_TOKENS},
            usage_purpose=USAGE_PURPOSE,
            usage_endpoint=USAGE_ENDPOINT,
            call_purpose=USAGE_PURPOSE,
            timeout_seconds=risk.CALL_SECONDS,
        )
        return calls.summary_text_from_response(response)

    return ask


def _load(db: Session, row: models.ExtensionRiskCheck) -> risk.Material:
    """Decrypt the version and the approved one. Raises a fixed reason."""

    def stored(content_hash: str) -> Optional[models.ExtensionContent]:
        return crud_extension_content.get(
            db,
            account_id=row.account_id,
            extension_kind=row.extension_kind,
            content_hash=content_hash,
        )

    content = stored(row.content_hash)
    if content is None:
        raise CheckFailedError("text_gone")
    try:
        current = crud_extension_content.document(content)
    except ValueError:
        raise CheckFailedError("undecryptable") from None
    baseline = None
    if row.baseline_hash:
        try:
            before = stored(row.baseline_hash)
            baseline = crud_extension_content.document(before) if before else None
        except ValueError:
            baseline = None
        if baseline is not None and baseline.get("withheld"):
            baseline = None
    item = risk.material(
        kind=row.extension_kind,
        name=_name_of(db, row),
        document=current,
        baseline=baseline,
        changed=bool(row.baseline_hash),
    )
    # The text of each file can look complete while the server could not match
    # the whole with its hash. Then it is not known to be this version.
    item.redacted = item.redacted or content.redacted
    if content.verification != "verified" and not item.redacted and not item.unread:
        item.unread.append({"name": "", "reason": "unverified"})
    return item


def request_checks(
    db: Session,
    account: models.Account,
    user: models.User,
    *,
    only: Optional[Sequence[tuple[str, str, str]]] = None,
    model: models.AIModel | None = None,
) -> int:
    """Queue every unchecked item, or the named ones, for a person. No commit.

    Args:
        db: Active session.
        account: Owning account.
        user: Who pressed. The calls run and are metered as this person.
        only: Keys to check instead of all waiting items.
        model: Destination shown at confirmation.

    Returns:
        How many checks were queued.
    """
    targets: list[Target] = crud_extension_risk_check.targets(db, account_id=account.id)
    if only is not None:
        wanted = set(only)
        targets = [target for target in targets if target.key in wanted]
    return crud_extension_risk_check.enqueue(
        db,
        account_id=account.id,
        targets=targets,
        user_id=user.id,
        retry_failed=True,
        destination=destination(model) if model else None,
    )
