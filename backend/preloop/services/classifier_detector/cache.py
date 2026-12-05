"""Verdict cache, in-flight dedupe and segment scanning (#2760 section 3).

Lookups go to a process-wide LRU first, then to the ``classifier_verdict``
table. Only misses are classified. Two scans that need the same uncached
segment share one in-flight call: the first claims the key, the second waits
on its result. Verdicts are written as each batch returns, so a scan that
times out leaves its finished segments cached and a retry starts further
along.

Every failure is :class:`ClassifierUnavailableError`, never a clean verdict.
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Protocol,
    Sequence,
    Set,
    Tuple,
)

from preloop.services.classifier_detector.chunking import batch_items
from preloop.services.classifier_detector.client import (
    UNAVAILABLE_TIMEOUT,
    UNAVAILABLE_UPSTREAM,
    CallStats,
    ClassifierClient,
    ClassifierPool,
    ClassifierTransport,
    ClassifierUnavailableError,
)
from preloop.services.classifier_detector.parsing import SegmentVerdict
from preloop.services.classifier_detector.segments import Segment, segment_key
from preloop.services.policy.classifier_schema import ClassifierDefinition

logger = logging.getLogger(__name__)

#: Entries kept in the process-wide LRU (keys and verdicts only, no text).
LRU_MAX_ENTRIES = 50_000

CacheKey = Tuple[str, str, str, str]


class VerdictStore(Protocol):
    """Durable verdict cache (the ``classifier_verdict`` table)."""

    def get_many(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        keys: Sequence[str],
    ) -> Dict[str, SegmentVerdict]:
        """Unexpired verdicts for ``keys``; refreshes their TTL."""
        ...

    def put(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        key: str,
        verdict: SegmentVerdict,
        *,
        model_alias: Optional[str],
        latency_ms: Optional[int],
    ) -> None:
        """Store one verdict."""
        ...

    def put_many(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        verdicts: Dict[str, SegmentVerdict],
        *,
        model_alias: Optional[str],
        latency_ms: Optional[int],
    ) -> None:
        """Store several verdicts in one write."""
        ...


class NullVerdictStore:
    """A store that remembers nothing (tests and the ``test`` endpoint)."""

    def get_many(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        keys: Sequence[str],
    ) -> Dict[str, SegmentVerdict]:
        """Always a miss."""
        return {}

    def put(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        key: str,
        verdict: SegmentVerdict,
        *,
        model_alias: Optional[str],
        latency_ms: Optional[int],
    ) -> None:
        """Drop the verdict."""
        return None

    def put_many(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        verdicts: Dict[str, SegmentVerdict],
        *,
        model_alias: Optional[str],
        latency_ms: Optional[int],
    ) -> None:
        """Drop the verdicts."""
        return None


class DbVerdictStore:
    """``classifier_verdict`` through the CRUD layer, one short session per op.

    The gateway releases its request session before slow work, so each
    operation opens its own. A database error degrades to a miss (the
    segment is classified again) or a dropped write; it never yields clean.
    """

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        """Bind a session factory (the application's by default)."""
        self._factory = session_factory

    def _session(self) -> Any:
        if self._factory is not None:
            return self._factory()
        from preloop.models.db.session import get_session_factory

        return get_session_factory()()

    def get_many(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        keys: Sequence[str],
    ) -> Dict[str, SegmentVerdict]:
        """Unexpired verdicts for ``keys``; refreshes their TTL."""
        from preloop.models.crud import crud_classifier_verdict

        if not keys:
            return {}
        try:
            with self._session() as db:
                rows = crud_classifier_verdict.get_many(
                    db,
                    account_id=account_id,
                    classifier_name=classifier_name,
                    config_hash=config_digest,
                    segment_keys=keys,
                )
        except Exception as exc:  # noqa: BLE001 - a miss is always safe
            logger.warning("Classifier verdict lookup failed: %s", type(exc).__name__)
            return {}
        return {
            key: SegmentVerdict(
                verdict=row.verdict, category=row.category, confidence=row.confidence
            )
            for key, row in rows.items()
        }

    def put(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        key: str,
        verdict: SegmentVerdict,
        *,
        model_alias: Optional[str],
        latency_ms: Optional[int],
    ) -> None:
        """Store one verdict; a failed write is logged and dropped."""
        self.put_many(
            account_id,
            classifier_name,
            config_digest,
            {key: verdict},
            model_alias=model_alias,
            latency_ms=latency_ms,
        )

    def put_many(
        self,
        account_id: Any,
        classifier_name: str,
        config_digest: str,
        verdicts: Dict[str, SegmentVerdict],
        *,
        model_alias: Optional[str],
        latency_ms: Optional[int],
    ) -> None:
        """Store a batch in one session and one commit; failures are dropped."""
        from preloop.models.crud import crud_classifier_verdict

        if not verdicts:
            return
        try:
            with self._session() as db:
                for key, verdict in verdicts.items():
                    crud_classifier_verdict.upsert(
                        db,
                        account_id=account_id,
                        classifier_name=classifier_name,
                        config_hash=config_digest,
                        segment_key=key,
                        verdict=verdict.verdict,
                        category=verdict.category,
                        confidence=verdict.confidence,
                        model_alias=model_alias,
                        latency_ms=latency_ms,
                        commit=False,
                    )
                db.commit()
        except Exception as exc:  # noqa: BLE001 - the verdicts still apply
            logger.warning("Classifier verdict write failed: %s", type(exc).__name__)


class VerdictCache:
    """Process-wide LRU of verdicts plus the in-flight registry."""

    def __init__(self, max_entries: int = LRU_MAX_ENTRIES) -> None:
        """Create an empty cache."""
        self._max = max_entries
        self._lock = threading.Lock()
        self._lru: "OrderedDict[CacheKey, SegmentVerdict]" = OrderedDict()
        self._inflight: Dict[CacheKey, "concurrent.futures.Future[SegmentVerdict]"] = {}

    def get(self, key: CacheKey) -> Optional[SegmentVerdict]:
        """A cached verdict, or None."""
        with self._lock:
            verdict = self._lru.get(key)
            if verdict is not None:
                self._lru.move_to_end(key)
            return verdict

    def put(self, key: CacheKey, verdict: SegmentVerdict) -> None:
        """Remember a verdict, evicting the oldest past the cap."""
        with self._lock:
            self._lru[key] = verdict
            self._lru.move_to_end(key)
            while len(self._lru) > self._max:
                self._lru.popitem(last=False)

    def claim(
        self, keys: Sequence[CacheKey]
    ) -> Tuple[
        Dict[CacheKey, "concurrent.futures.Future[SegmentVerdict]"],
        Dict[CacheKey, "concurrent.futures.Future[SegmentVerdict]"],
    ]:
        """Split ``keys`` into ones this caller must classify and ones to await.

        Args:
            keys: Keys missing from the LRU.

        Returns:
            ``(owned, waiting)``: futures this caller must resolve, and
            futures another caller is already resolving.
        """
        owned: Dict[CacheKey, concurrent.futures.Future[SegmentVerdict]] = {}
        waiting: Dict[CacheKey, concurrent.futures.Future[SegmentVerdict]] = {}
        with self._lock:
            for key in keys:
                if key in owned or key in waiting:
                    continue
                cached = self._lru.get(key)
                if cached is not None:
                    done: concurrent.futures.Future[SegmentVerdict] = (
                        concurrent.futures.Future()
                    )
                    done.set_result(cached)
                    waiting[key] = done
                    continue
                current = self._inflight.get(key)
                if current is not None:
                    waiting[key] = current
                    continue
                future: concurrent.futures.Future[SegmentVerdict] = (
                    concurrent.futures.Future()
                )
                self._inflight[key] = future
                owned[key] = future
        return owned, waiting

    def resolve(self, key: CacheKey, verdict: SegmentVerdict) -> None:
        """Publish a verdict for a claimed key."""
        self.put(key, verdict)
        with self._lock:
            future = self._inflight.pop(key, None)
        if future is not None and not future.done():
            future.set_result(verdict)

    def fail(self, keys: Sequence[CacheKey], exc: BaseException) -> None:
        """Release claimed keys that will not get a verdict."""
        with self._lock:
            futures = [self._inflight.pop(key, None) for key in keys]
        for future in futures:
            if future is not None and not future.done():
                future.set_exception(exc)

    def clear(self) -> None:
        """Forget everything (tests)."""
        with self._lock:
            self._lru.clear()
            self._inflight.clear()


_DEFAULT_CACHE = VerdictCache()


def default_cache() -> VerdictCache:
    """The process-wide verdict cache."""
    return _DEFAULT_CACHE


@dataclass
class ClassifierBinding:
    """A classifier resolved for one account: key material and transport.

    Attributes:
        account_id: Owning account.
        config: The classifier definition.
        config_digest: :func:`~.segments.config_hash` for the resolved model.
        account_key: Key for :func:`~.segments.segment_key`; empty until
            ``key_loader`` has run.
        transport: Sends calls to the local model; None when unavailable.
        unavailable: Reason code when the classifier cannot run.
        model_alias: The classifier's ``model``.
        key_loader: Derives ``account_key`` on first use. The gateway resolves
            bindings while its request transaction is open; on a fresh account
            deriving the key creates the account's first salt, an ``UPDATE``
            of the account row, which must not run while that transaction may
            hold the row lock (a new runtime session bumps the account's
            access generation in the same transaction).
    """

    account_id: Any
    config: ClassifierDefinition
    config_digest: str
    account_key: bytes
    transport: Optional[ClassifierTransport] = None
    unavailable: Optional[str] = None
    model_alias: Optional[str] = None
    key_loader: Optional[Callable[[], bytes]] = field(default=None, repr=False)

    @property
    def name(self) -> str:
        """Classifier name."""
        return self.config.name

    def resolved_account_key(self) -> bytes:
        """``account_key``, deriving it with ``key_loader`` on first use.

        Raises:
            ClassifierUnavailableError: No key and none can be derived.
        """
        if self.account_key:
            return self.account_key
        if self.key_loader is None:
            raise ClassifierUnavailableError(UNAVAILABLE_UPSTREAM, "no account key")
        try:
            key = self.key_loader()
        except ClassifierUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.warning("Classifier key unavailable: %s", type(exc).__name__)
            raise ClassifierUnavailableError(
                UNAVAILABLE_UPSTREAM, "account key unavailable"
            ) from exc
        if not key:
            raise ClassifierUnavailableError(UNAVAILABLE_UPSTREAM, "empty account key")
        self.account_key = key
        return key

    def key(self, segment: Segment) -> str:
        """The segment key of ``segment`` under this classifier.

        Raises:
            ClassifierUnavailableError: The account key cannot be derived.
        """
        return segment_key(
            self.resolved_account_key(),
            self.config_digest,
            segment.role,
            segment.text,
        )

    def cache_key(self, key: str) -> CacheKey:
        """LRU and in-flight key of a segment key."""
        return (str(self.account_id), self.config.name, self.config_digest, key)

    def client(self, pool: Optional[ClassifierPool] = None) -> ClassifierClient:
        """A client for this classifier.

        Raises:
            ClassifierUnavailableError: The classifier cannot run.
        """
        if self.unavailable is not None or self.transport is None:
            raise ClassifierUnavailableError(self.unavailable or "not_configured")
        return ClassifierClient(
            self.config,
            self.transport,
            pool=pool,
            pool_key=f"{self.account_id}:{self.config.name}",
        )


@dataclass
class SegmentResult:
    """The verdict of one scanned segment.

    Attributes:
        segment: The segment (its text never leaves the process).
        key: Its segment key.
        verdict: The verdict.
        cached: True when no classifier call was made for it in this scan.
    """

    segment: Segment
    key: str
    verdict: SegmentVerdict
    cached: bool


@dataclass
class ScanResult:
    """Verdicts for every scanned segment of one evaluation.

    Attributes:
        results: One entry per scanned segment, in request order.
        new_segments: Segments classified by a call this scan made.
        calls: Metadata of those calls.
        elapsed_ms: Wall time of the scan, waits included.
    """

    results: List[SegmentResult] = field(default_factory=list)
    new_segments: int = 0
    calls: List[CallStats] = field(default_factory=list)
    elapsed_ms: float = 0.0

    @property
    def cache_hits(self) -> int:
        """Segments answered without a call from this scan."""
        return sum(1 for item in self.results if item.cached)


def _remaining_ms(deadline: float, clock: Callable[[], float]) -> int:
    remaining = int((deadline - clock()) * 1000)
    if remaining <= 0:
        raise ClassifierUnavailableError(UNAVAILABLE_TIMEOUT, "deadline passed")
    return remaining


def _resolve_owned(
    binding: ClassifierBinding,
    owned: Dict[CacheKey, Segment],
    *,
    store: VerdictStore,
    cache: VerdictCache,
    pool: Optional[ClassifierPool],
    deadline: float,
    clock: Callable[[], float],
) -> Tuple[Set[CacheKey], List[CallStats]]:
    """Resolve claimed keys from the store, then the model.

    Returns:
        Keys classified by a call, and the call metadata.

    Raises:
        ClassifierUnavailableError: Any failure; unresolved keys are released
            with the same error so waiters fail closed too.
    """
    pending = dict(owned)
    calls: List[CallStats] = []
    classified: Set[CacheKey] = set()
    try:
        stored = store.get_many(
            binding.account_id,
            binding.name,
            binding.config_digest,
            [key[3] for key in pending],
        )
        for cache_key in list(pending):
            verdict = stored.get(cache_key[3])
            if verdict is not None:
                cache.resolve(cache_key, verdict)
                del pending[cache_key]
        if not pending:
            return classified, calls
        client = binding.client(pool)
        order = list(pending)
        texts = [pending[key].text for key in order]
        for batch in batch_items(texts, binding.config.max_chunk_chars):
            batch_keys = [order[index] for index in batch]
            result = client.classify(
                [texts[index] for index in batch],
                timeout_ms=_remaining_ms(deadline, clock),
            )
            calls.extend(result.calls)
            latency = int(result.elapsed_ms)
            written: Dict[str, SegmentVerdict] = {}
            for cache_key, verdict in zip(batch_keys, result.verdicts, strict=True):
                cache.resolve(cache_key, verdict)
                classified.add(cache_key)
                del pending[cache_key]
                written[cache_key[3]] = verdict
            # One write per batch, not per segment.
            store.put_many(
                binding.account_id,
                binding.name,
                binding.config_digest,
                written,
                model_alias=binding.model_alias,
                latency_ms=latency,
            )
        return classified, calls
    except ClassifierUnavailableError as exc:
        cache.fail(list(pending), exc)
        raise
    except Exception as exc:  # noqa: BLE001 - every failure is unavailable
        error = ClassifierUnavailableError("upstream_error", type(exc).__name__)
        cache.fail(list(pending), error)
        raise error from exc


def scan_segments(
    binding: ClassifierBinding,
    segments: Sequence[Segment],
    *,
    store: Optional[VerdictStore] = None,
    cache: Optional[VerdictCache] = None,
    pool: Optional[ClassifierPool] = None,
    clock: Callable[[], float] = time.monotonic,
) -> ScanResult:
    """Verdicts for ``segments``, classifying only what no cache knows.

    The whole scan, lookups and waits included, runs under the classifier's
    ``timeout_ms``.

    Args:
        binding: The resolved classifier.
        segments: Segments to judge (already filtered by role).
        store: Durable cache; nothing durable by default.
        cache: LRU and in-flight registry; the process-wide one by default.
        pool: Call pool; the process-wide one by default.
        clock: Monotonic clock (tests inject one).

    Returns:
        One result per segment.

    Raises:
        ClassifierUnavailableError: Any failure, including the classifier
            being unavailable before a call is made.
    """
    started = clock()
    deadline = started + binding.config.timeout_ms / 1000.0
    store = store or NullVerdictStore()
    cache = cache or default_cache()
    if binding.unavailable is not None and segments:
        raise ClassifierUnavailableError(binding.unavailable)
    keyed = [(segment, binding.key(segment)) for segment in segments]
    by_cache_key: Dict[CacheKey, Segment] = {}
    for segment, key in keyed:
        by_cache_key.setdefault(binding.cache_key(key), segment)
    verdicts: Dict[CacheKey, SegmentVerdict] = {}
    for cache_key in by_cache_key:
        hit = cache.get(cache_key)
        if hit is not None:
            verdicts[cache_key] = hit
    misses = [key for key in by_cache_key if key not in verdicts]
    owned, waiting = cache.claim(misses)
    classified: Set[CacheKey] = set()
    calls: List[CallStats] = []
    if owned:
        classified, calls = _resolve_owned(
            binding,
            {key: by_cache_key[key] for key in owned},
            store=store,
            cache=cache,
            pool=pool,
            deadline=deadline,
            clock=clock,
        )
        for owned_key, future in owned.items():
            verdicts[owned_key] = future.result(timeout=0)
    for waited_key, future in waiting.items():
        try:
            verdicts[waited_key] = future.result(
                timeout=max(_remaining_ms(deadline, clock) / 1000.0, 0.0)
            )
        except concurrent.futures.TimeoutError as exc:
            raise ClassifierUnavailableError(
                UNAVAILABLE_TIMEOUT, "waited past deadline on an in-flight call"
            ) from exc
        except ClassifierUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001 - every failure is unavailable
            raise ClassifierUnavailableError(
                "upstream_error", type(exc).__name__
            ) from exc
    results = [
        SegmentResult(
            segment=segment,
            key=key,
            verdict=verdicts[binding.cache_key(key)],
            cached=binding.cache_key(key) not in classified,
        )
        for segment, key in keyed
    ]
    return ScanResult(
        results=results,
        new_segments=len(classified),
        calls=calls,
        elapsed_ms=(clock() - started) * 1000.0,
    )


#: Sized like the call pool: a queued pre-classification holds a claim that
#: model requests wait on, so it must not queue behind other tool results.
#: The per-classifier cap in :class:`ClassifierPool` still bounds model calls.
_BACKGROUND = concurrent.futures.ThreadPoolExecutor(
    max_workers=32, thread_name_prefix="classifier-preclassify"
)


def start_background_scan(
    binding: ClassifierBinding,
    segments: Sequence[Segment],
    *,
    store: Optional[VerdictStore] = None,
    cache: Optional[VerdictCache] = None,
    pool: Optional[ClassifierPool] = None,
    executor: Optional[concurrent.futures.Executor] = None,
    clock: Callable[[], float] = time.monotonic,
) -> Optional["concurrent.futures.Future[Any]"]:
    """Start classifying ``segments`` now; a later scan reuses the result.

    The keys are claimed before this returns, so a model request that
    arrives while the call runs waits on it instead of starting a second
    one (latency requirement 3 of #2762). Failures are logged and dropped:
    the request path then classifies the segment itself.

    Args:
        binding: The resolved classifier.
        segments: Segments to pre-classify.
        store: Durable cache.
        cache: LRU and in-flight registry.
        pool: Call pool.
        executor: Where the call runs; a small dedicated pool by default.
        clock: Monotonic clock.

    Returns:
        The background future, or None when nothing needed classifying.
    """
    if binding.unavailable is not None or not segments:
        return None
    store = store or NullVerdictStore()
    cache = cache or default_cache()
    by_cache_key: Dict[CacheKey, Segment] = {}
    try:
        for segment in segments:
            by_cache_key.setdefault(binding.cache_key(binding.key(segment)), segment)
    except ClassifierUnavailableError:
        return None  # the request path classifies (and fails closed) itself
    owned, _waiting = cache.claim(list(by_cache_key))
    if not owned:
        return None
    work = {key: by_cache_key[key] for key in owned}
    deadline = clock() + binding.config.timeout_ms / 1000.0

    def run() -> None:
        try:
            _resolve_owned(
                binding,
                work,
                store=store,
                cache=cache,
                pool=pool,
                deadline=deadline,
                clock=clock,
            )
        except ClassifierUnavailableError as exc:
            logger.info(
                "Classifier pre-classification unavailable classifier=%s reason=%s",
                binding.name,
                exc.reason,
            )

    try:
        return (executor or _BACKGROUND).submit(run)
    except Exception as exc:  # noqa: BLE001 - release the claim, never block
        cache.fail(list(work), ClassifierUnavailableError("upstream_error", str(exc)))
        return None
