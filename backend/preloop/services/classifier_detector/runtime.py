"""Classifier enforcement for one model request (#2760 sections 3, 4, 6, 7, 10).

:func:`prepare_request_runtime` runs inside the gateway's policy-read window,
while the request's database session is still open: it resolves each
classifier the request's rules use (locality re-check, transport, config
hash). Everything after that, the account key included, uses short sessions
of its own, so the request session can be released before any slow call.

:meth:`ClassifierRuntime.evaluate` scans the request's segments for one rule
and returns a :class:`ClassifierOutcome`: the condition bindings, the
metadata written to audit rows and approval tickets, and the synthesised hit
excerpt. None of these carries scanned text.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.services.classifier_detector import classifier_detector_enabled
from preloop.services.classifier_detector.cache import (
    ClassifierBinding,
    DbVerdictStore,
    VerdictCache,
    VerdictStore,
    scan_segments,
    start_background_scan,
)
from preloop.services.classifier_detector.client import (
    UNAVAILABLE_DISABLED,
    UNAVAILABLE_MODEL_MISSING,
    UNAVAILABLE_NOT_CONFIGURED,
    UNAVAILABLE_NOT_LOCAL,
    ClassifierPool,
    ClassifierUnavailableError,
)
from preloop.services.classifier_detector.segments import (
    ROLE_LABELS,
    ROLE_TOOL,
    Segment,
    config_hash,
    content_text,
    derive_account_key,
    normalize_text,
    scanned_segments,
)
from preloop.services.policy.classifier_schema import ClassifierDefinition

logger = logging.getLogger(__name__)


class SegmentStateStore(Protocol):
    """Per runtime session approvals and first-hit marks."""

    def approved_keys(
        self, account_id: Any, session_id: UUID, rule_id: str, keys: Sequence[str]
    ) -> set[str]:
        """Keys approved in this session under ``rule_id``."""
        ...

    def mark_approved(
        self, account_id: Any, session_id: UUID, rule_id: str, keys: Sequence[str]
    ) -> None:
        """Record an approval for each key."""
        ...

    def mark_hit(
        self, account_id: Any, session_id: UUID, rule_id: str, keys: Sequence[str]
    ) -> set[str]:
        """Record a hit; return keys seen for the first time."""
        ...


class DbSegmentStateStore:
    """``classifier_segment_state`` through the CRUD layer, short sessions.

    Failures degrade safely: no standing approval (the hold asks again), and
    a hit is written (a duplicate hit row rather than a lost one).
    """

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        """Bind a session factory (the application's by default)."""
        self._factory = session_factory

    def _session(self) -> Any:
        if self._factory is not None:
            return self._factory()
        from preloop.models.db.session import get_session_factory

        return get_session_factory()()

    def approved_keys(
        self, account_id: Any, session_id: UUID, rule_id: str, keys: Sequence[str]
    ) -> set[str]:
        """Keys approved in this session under ``rule_id``."""
        from preloop.models.crud import crud_classifier_segment_state

        try:
            with self._session() as db:
                return crud_classifier_segment_state.approved_keys(
                    db,
                    account_id=account_id,
                    runtime_session_id=session_id,
                    rule_id=rule_id,
                    segment_keys=keys,
                )
        except Exception as exc:  # noqa: BLE001 - asking again is safe
            logger.warning("Classifier approval lookup failed: %s", type(exc).__name__)
            return set()

    def mark_approved(
        self, account_id: Any, session_id: UUID, rule_id: str, keys: Sequence[str]
    ) -> None:
        """Record an approval for each key."""
        from preloop.models.crud import crud_classifier_segment_state

        try:
            with self._session() as db:
                crud_classifier_segment_state.mark_approved(
                    db,
                    account_id=account_id,
                    runtime_session_id=session_id,
                    rule_id=rule_id,
                    segment_keys=keys,
                )
        except Exception as exc:  # noqa: BLE001 - the next turn asks again
            logger.warning("Classifier approval write failed: %s", type(exc).__name__)

    def mark_hit(
        self, account_id: Any, session_id: UUID, rule_id: str, keys: Sequence[str]
    ) -> set[str]:
        """Record a hit; return keys seen for the first time."""
        from preloop.models.crud import crud_classifier_segment_state

        try:
            with self._session() as db:
                return crud_classifier_segment_state.mark_hit(
                    db,
                    account_id=account_id,
                    runtime_session_id=session_id,
                    rule_id=rule_id,
                    segment_keys=keys,
                )
        except Exception as exc:  # noqa: BLE001 - a duplicate hit beats none
            logger.warning("Classifier hit mark failed: %s", type(exc).__name__)
            return set(keys)


@dataclass(frozen=True)
class FlaggedSegment:
    """Metadata of one flagged segment. No text.

    Attributes:
        key: Segment key.
        role: Segment role.
        index: 1-based position in the request.
        total: Segments in the request.
        chars: Normalized length.
        category: Verdict category.
        confidence: Verdict confidence.
        cached: True when the verdict came from a cache.
    """

    key: str
    role: str
    index: int
    total: int
    chars: int
    category: Optional[str]
    confidence: float
    cached: bool


@dataclass
class ClassifierOutcome:
    """What one classifier concluded about one request, as metadata.

    Attributes:
        name: Classifier name.
        model_alias: Classifier model alias.
        flagged_segments: Sensitive segments at or above the threshold that
            have no standing approval, highest confidence first.
        scanned: Segments judged (in ``scan_roles``).
        new_segments: Segments classified by a call in this evaluation.
        cache_hits: Segments answered from a cache.
        approved: Flagged segments skipped for a standing approval.
        latency_ms: Wall time of the scan.
        skipped_local: The destination is local and the classifier skips
            local destinations; nothing was classified.
    """

    name: str
    model_alias: Optional[str] = None
    flagged_segments: List[FlaggedSegment] = field(default_factory=list)
    scanned: int = 0
    new_segments: int = 0
    cache_hits: int = 0
    approved: int = 0
    latency_ms: float = 0.0
    skipped_local: bool = False
    #: ``(index, category)`` of every flagged position, duplicates of the
    #: same text included, so segment redaction rewrites each copy.
    positions: List[tuple[int, Optional[str]]] = field(default_factory=list)

    @property
    def flagged(self) -> bool:
        """True when any segment is flagged."""
        return bool(self.flagged_segments)

    @property
    def confidence(self) -> float:
        """Highest confidence among flagged segments (0 when none)."""
        return max((item.confidence for item in self.flagged_segments), default=0.0)

    @property
    def categories(self) -> List[str]:
        """Categories of the flagged segments, sorted."""
        return sorted(
            {item.category for item in self.flagged_segments if item.category}
        )

    @property
    def keys(self) -> List[str]:
        """Segment keys of the flagged segments."""
        return [item.key for item in self.flagged_segments]

    def bindings(self) -> Dict[str, Any]:
        """The ``classifier.*`` condition attributes."""
        return {
            "flagged": self.flagged,
            "categories": self.categories,
            "confidence": float(self.confidence),
            "new_segments": int(self.new_segments),
        }

    def summary(self) -> Dict[str, Any]:
        """Detector-summary keys for audit rows and approval tickets."""
        payload: Dict[str, Any] = {
            "classifier.name": self.name,
            "classifier.model_alias": self.model_alias,
            "classifier.flagged": self.flagged,
            "classifier.scanned_segments": self.scanned,
            "classifier.new_segments": self.new_segments,
            "classifier.cache_hits": self.cache_hits,
            "classifier.latency_ms": int(self.latency_ms),
        }
        if self.skipped_local:
            payload["classifier.skipped_local_destination"] = True
        if self.approved:
            payload["classifier.approved_segments"] = self.approved
        if self.flagged_segments:
            top = self.flagged_segments[0]
            payload.update(
                {
                    "classifier.category": top.category,
                    "classifier.categories": self.categories,
                    "classifier.confidence": round(top.confidence, 4),
                    "classifier.segment_role": top.role,
                    "classifier.segment_index": top.index,
                    "classifier.segment_count": top.total,
                    "classifier.segment_chars": top.chars,
                    "classifier.segment_key": top.key,
                    "classifier.cache_hit": top.cached,
                    "classifier.flagged_segments": len(self.flagged_segments),
                }
            )
        return payload

    def excerpt(self) -> Optional[str]:
        """Synthesised hit excerpt; never scanned text.

        Returns:
            For example ``classifier program_secrets: program_name (0.93),
            tool result, segment 14 of 22``, or None when nothing is flagged.
        """
        if not self.flagged_segments:
            return None
        top = self.flagged_segments[0]
        role = ROLE_LABELS.get(top.role, top.role)
        return (
            f"classifier {self.name}: {top.category or 'sensitive'} "
            f"({top.confidence:.2f}), {role}, segment {top.index} of {top.total}"
        )


@dataclass
class ClassifierRuntime:
    """Classifier state for one request.

    Attributes:
        account_id: Account.
        segments: The request's segments.
        bindings: Resolved classifiers by name.
        destination_local: The destination model is local.
        runtime_session_id: Runtime session, when the client sent one.
        store: Durable verdict cache.
        state: Per-session approvals and first-hit marks.
        cache: LRU and in-flight registry; process-wide by default.
        pool: Call pool; process-wide by default.
    """

    account_id: Any
    segments: List[Segment]
    bindings: Dict[str, ClassifierBinding]
    destination_local: bool = False
    runtime_session_id: Optional[UUID] = None
    store: VerdictStore = field(default_factory=DbVerdictStore)
    state: SegmentStateStore = field(default_factory=DbSegmentStateStore)
    cache: Optional[VerdictCache] = None
    pool: Optional[ClassifierPool] = None
    clock: Callable[[], float] = time.monotonic

    def evaluate(
        self,
        rule_id: str,
        classifier_name: Optional[str],
        *,
        segments: Optional[List[Segment]] = None,
    ) -> ClassifierOutcome:
        """Scan the request (or explicit segments) for one rule.

        Args:
            rule_id: The rule being evaluated (approvals are per rule).
            classifier_name: The classifier the rule binds.
            segments: Explicit segments to judge whatever ``scan_roles``
                says (a tool target names its payload itself). Defaults to
                the request's segments filtered by ``scan_roles``.

        Returns:
            The outcome.

        Raises:
            ClassifierUnavailableError: The classifier could not decide.
        """
        binding = self.bindings.get(classifier_name or "")
        if binding is None:
            raise ClassifierUnavailableError(UNAVAILABLE_NOT_CONFIGURED)
        if binding.config.skip_local_destinations and self.destination_local:
            return ClassifierOutcome(
                name=binding.name, model_alias=binding.model_alias, skipped_local=True
            )
        if segments is None:
            segments = scanned_segments(self.segments, binding.config.scan_roles)
        else:
            segments = scanned_segments(segments, ROLE_LABELS)
        scan = scan_segments(
            binding,
            segments,
            store=self.store,
            cache=self.cache,
            pool=self.pool,
            clock=self.clock,
        )
        threshold = binding.config.threshold
        seen: set[str] = set()
        flagged: List[FlaggedSegment] = []
        positions: Dict[str, List[tuple[int, Optional[str]]]] = {}
        for item in scan.results:
            if not item.verdict.flagged(threshold):
                continue
            positions.setdefault(item.key, []).append(
                (item.segment.index, item.verdict.category)
            )
            if item.key in seen:
                continue
            seen.add(item.key)
            flagged.append(
                FlaggedSegment(
                    key=item.key,
                    role=item.segment.role,
                    index=item.segment.index,
                    total=item.segment.total,
                    chars=item.segment.chars,
                    category=item.verdict.category,
                    confidence=float(item.verdict.confidence),
                    cached=item.cached,
                )
            )
        approved = 0
        if flagged and self.runtime_session_id is not None:
            standing = self.state.approved_keys(
                self.account_id, self.runtime_session_id, rule_id, list(seen)
            )
            approved = sum(1 for item in flagged if item.key in standing)
            flagged = [item for item in flagged if item.key not in standing]
        flagged.sort(key=lambda item: (-item.confidence, item.index))
        outcome = ClassifierOutcome(
            name=binding.name,
            model_alias=binding.model_alias,
            flagged_segments=flagged,
            scanned=len(segments),
            new_segments=scan.new_segments,
            cache_hits=scan.cache_hits,
            approved=approved,
            latency_ms=scan.elapsed_ms,
            positions=sorted(
                position for item in flagged for position in positions.get(item.key, [])
            ),
        )
        logger.info(
            "Classifier scan rule_id=%s classifier=%s scanned=%s new=%s "
            "cache_hits=%s flagged=%s approved=%s latency_ms=%.0f",
            rule_id,
            binding.name,
            outcome.scanned,
            outcome.new_segments,
            outcome.cache_hits,
            len(flagged),
            approved,
            outcome.latency_ms,
        )
        return outcome

    def record_approval(self, rule_id: str, outcome: ClassifierOutcome) -> None:
        """Remember an approved hold for its segments in this session.

        Without a runtime session id nothing is stored and every request asks.
        """
        if self.runtime_session_id is None or not outcome.keys:
            return
        self.state.mark_approved(
            self.account_id, self.runtime_session_id, rule_id, outcome.keys
        )

    def first_hit(self, rule_id: str, outcome: ClassifierOutcome) -> bool:
        """True when this is the first hit for any flagged segment in the session.

        Repeat denials of the same segments write an audit row but no new hit
        and no new notification. Without a session id every hit is first.
        """
        if self.runtime_session_id is None or not outcome.keys:
            return True
        fresh = self.state.mark_hit(
            self.account_id, self.runtime_session_id, rule_id, outcome.keys
        )
        return bool(fresh)


def account_key_loader(account_id: Any) -> Callable[[], bytes]:
    """A memoised loader of the account's classifier key.

    The key comes from the account's newest sensitive-data salt, read in a
    short session of its own. On a fresh account that read creates and
    commits the first salt, an ``UPDATE`` of the account row. The loader
    therefore runs on first use, after the gateway has released its request
    session, never inside the policy-read window: a request that opens a new
    runtime session holds the account row lock until that release (the
    access-generation trigger), and the salt write would wait on it until
    the statement timeout.

    Args:
        account_id: Account.

    Returns:
        A thread-safe loader that derives the key once.
    """
    from preloop.services.sensitive_data.reference import newest_salt_secret

    lock = threading.Lock()
    loaded: List[bytes] = []

    def load() -> bytes:
        with lock:
            if not loaded:
                loaded.append(derive_account_key(newest_salt_secret(account_id)))
            return loaded[0]

    return load


def resolve_binding(
    db: Session,
    account_id: Any,
    config: ClassifierDefinition,
    *,
    account_key: Optional[bytes] = None,
    key_loader: Optional[Callable[[], bytes]] = None,
) -> ClassifierBinding:
    """Resolve one classifier: locality, transport, config hash, account key.

    Never raises: a classifier that cannot run is returned with
    ``unavailable`` set, which fails closed at evaluation. The account key is
    not read here: it is derived on first use (see :func:`account_key_loader`).

    Args:
        db: Open session (the gateway's, inside its policy-read window).
        account_id: Account.
        config: The classifier definition.
        account_key: Precomputed account key (tests).
        key_loader: Shared key loader; one per account by default.

    Returns:
        The binding.
    """
    from preloop.services.classifier_detector.locality import (
        MODEL_NOT_FOUND,
        check_classifier_model,
    )
    from preloop.services.classifier_detector.transport import transport_for_model

    binding = ClassifierBinding(
        account_id=account_id,
        config=config,
        config_digest=config_hash(config, config.model),
        account_key=account_key or b"",
        model_alias=config.model,
        key_loader=(
            None if account_key else key_loader or account_key_loader(account_id)
        ),
    )
    if not classifier_detector_enabled():
        binding.unavailable = UNAVAILABLE_DISABLED
        return binding
    try:
        check = check_classifier_model(db, account_id, config.model)
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.warning("Classifier model lookup failed: %s", type(exc).__name__)
        binding.unavailable = UNAVAILABLE_MODEL_MISSING
        return binding
    if not check.ok or check.model is None:
        binding.unavailable = (
            UNAVAILABLE_MODEL_MISSING
            if check.problem == MODEL_NOT_FOUND
            else UNAVAILABLE_NOT_LOCAL
        )
        return binding
    identifier = str(getattr(check.model, "model_identifier", None) or config.model)
    binding.config_digest = config_hash(config, identifier)
    try:
        binding.transport = transport_for_model(db, check.model)
    except ClassifierUnavailableError as exc:
        binding.unavailable = exc.reason
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.warning("Classifier transport failed: %s", type(exc).__name__)
        binding.unavailable = "upstream_error"
    return binding


def resolve_bindings(
    db: Session,
    account_id: Any,
    sensitive: Any,
    names: Iterable[str],
) -> Dict[str, ClassifierBinding]:
    """Resolve every named classifier that the sensitive-data block defines.

    Args:
        db: Open session.
        account_id: Account.
        sensitive: The account's ``SensitiveDataConfig``.
        names: Classifier names the rules use.

    Returns:
        Bindings by name; unknown names are absent (and fail closed).
    """
    bindings: Dict[str, ClassifierBinding] = {}
    key_loader = account_key_loader(account_id)
    for name in dict.fromkeys(names):
        config = sensitive.classifier(name) if sensitive is not None else None
        if config is None:
            continue
        bindings[name] = resolve_binding(db, account_id, config, key_loader=key_loader)
    return bindings


def _rule_classifiers(rules: Iterable[Any], target: str) -> List[str]:
    names: List[str] = []
    for rule in rules:
        if not getattr(rule, "enabled", True) or str(rule.target) != target:
            continue
        name = rule.classifier_name()
        if name:
            names.append(name)
    return names


def prepare_request_runtime(
    db: Session,
    *,
    account_id: Any,
    rules: Sequence[Any],
    sensitive: Any,
    segments: List[Segment],
    destination_local: bool,
    runtime_session_id: Optional[UUID],
) -> Optional[ClassifierRuntime]:
    """Build the runtime for a ``model.request`` evaluation, if any rule needs it.

    Args:
        db: The request session, still open.
        account_id: Account.
        rules: Merged model I/O rules.
        sensitive: The account's ``SensitiveDataConfig``.
        segments: The request's segments.
        destination_local: Whether the destination model is local.
        runtime_session_id: Runtime session, when known.

    Returns:
        The runtime, or None when no enabled ``model.request`` rule uses one.
    """
    names = _rule_classifiers(rules, "model.request")
    if not names:
        return None
    return ClassifierRuntime(
        account_id=account_id,
        segments=segments,
        bindings=resolve_bindings(db, account_id, sensitive, names),
        destination_local=destination_local,
        runtime_session_id=runtime_session_id,
    )


def tool_result_text(result: Any) -> str:
    """Normalized text of an MCP tool result (its text content blocks).

    Args:
        result: A ``CallToolResult``-like object or a plain payload.

    Returns:
        The text the agent will forward in its next model request.
    """
    content = getattr(result, "content", None)
    if content is None and isinstance(result, dict):
        content = result.get("content")
    if content is None:
        content = result
    if isinstance(content, list):
        parts: List[Any] = []
        for item in content:
            text = getattr(item, "text", None)
            if isinstance(text, str):
                parts.append(text)
            elif isinstance(item, (dict, str)):
                parts.append(item)
        return normalize_text(content_text(parts))
    return normalize_text(content_text(content))


def preclassify_tool_result(
    db: Session,
    *,
    account_id: Any,
    rules: Sequence[Any],
    sensitive: Any,
    result: Any,
    store: Optional[VerdictStore] = None,
    cache: Optional[VerdictCache] = None,
    pool: Optional[ClassifierPool] = None,
    executor: Any = None,
) -> int:
    """Start classifying a tool result as it arrives (#2762 latency item 3).

    For every classifier used by an enabled ``model.request`` rule that scans
    ``tool`` segments, the result's key is claimed now and its verdict is
    computed in the background and cached, so the model request that carries
    the result is a cache hit (or waits on the in-flight call).

    Args:
        db: Open session.
        account_id: Account.
        rules: Merged model I/O rules.
        sensitive: The account's ``SensitiveDataConfig``.
        result: The tool result.
        store: Durable cache (the table by default).
        cache: LRU and in-flight registry.
        pool: Call pool.
        executor: Background executor.

    Returns:
        How many classifications were started.
    """
    names = _rule_classifiers(rules, "model.request")
    if not names:
        return 0
    text = tool_result_text(result)
    if not text:
        return 0
    segment = Segment(role=ROLE_TOOL, index=1, total=1, text=text)
    started = 0
    for binding in resolve_bindings(db, account_id, sensitive, names).values():
        if not scanned_segments([segment], binding.config.scan_roles):
            continue
        future = start_background_scan(
            binding,
            [segment],
            store=store or DbVerdictStore(),
            cache=cache,
            pool=pool,
            executor=executor,
        )
        if future is not None:
            started += 1
    return started


def tool_args_text(arguments: Any) -> str:
    """Normalized text of tool-call arguments: one ``path: value`` line per leaf.

    Args:
        arguments: The call's arguments (usually a dict).

    Returns:
        The text the classifier judges for ``tool.args``.
    """
    from preloop.services.sensitive_data.tool_policy import flatten_string_leaves

    lines = [f"{path}: {text}" for path, text in flatten_string_leaves(arguments)]
    return normalize_text("\n".join(lines))


def tool_target_segment(target: str, payload: Any) -> Optional[Segment]:
    """The single segment a tool target is judged as.

    A tool result is keyed exactly like the ``role: tool`` message that later
    carries it to the model, so pre-classification, ``tool.result`` and the
    next ``model.request`` share one verdict.

    Args:
        target: ``tool.args`` or ``tool.result``.
        payload: Arguments or result.

    Returns:
        The segment, or None when the payload has no text.
    """
    text = (
        tool_args_text(payload) if target == "tool.args" else tool_result_text(payload)
    )
    if not text:
        return None
    return Segment(role=ROLE_TOOL, index=1, total=1, text=text)


def prepare_tool_runtime(
    db: Session,
    *,
    account_id: Any,
    sensitive: Any,
    names: Iterable[str],
    runtime_session_id: Optional[UUID] = None,
) -> Optional[ClassifierRuntime]:
    """Build a runtime for ``tool.args`` / ``tool.result`` rules.

    Args:
        db: Open session (bindings resolve locality and transport with it).
        account_id: Account.
        sensitive: The account's ``SensitiveDataConfig``.
        names: Classifier names the tool rules in scope use.
        runtime_session_id: Runtime session, when known (approvals).

    Returns:
        The runtime, or None when no name was given.
    """
    names = list(dict.fromkeys(names))
    if not names:
        return None
    return ClassifierRuntime(
        account_id=account_id,
        segments=[],
        bindings=resolve_bindings(db, account_id, sensitive, names),
        runtime_session_id=runtime_session_id,
    )
