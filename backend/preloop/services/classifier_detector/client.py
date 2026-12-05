"""Classifier client and bounded call pool (#2760 sections 2, 5 and 6).

The client turns texts into verdicts: it splits long text, batches short
text up to ``max_chunk_chars``, renders the fixed template, sends each batch
through a :data:`ClassifierTransport`, parses the reply strictly and retries
an invalid reply once.

Calls run on a dedicated pool, not the 4-thread deterministic detector pool.
Each classifier has its own concurrency cap (``max_concurrency``, default 2).
The deadline is ``timeout_ms`` from the start of :meth:`ClassifierClient.classify`
and covers time queued behind the cap, so a backlog turns into a timeout
instead of an unbounded wait.

Every failure is one outcome, :class:`ClassifierUnavailableError`. It is never a
clean verdict. Logs carry sizes, timings and verdict fields only, never text.
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, TypeVar

from preloop.services.classifier_detector import CLASSIFIER_PURPOSE
from preloop.services.classifier_detector.chunking import batch_items, split_text
from preloop.services.classifier_detector.parsing import (
    ClassifierReplyError,
    SegmentVerdict,
    parse_reply,
    worst_verdict,
)
from preloop.services.classifier_detector.template import (
    TEMPLATE_VERSION,
    build_prompt,
)
from preloop.services.policy.classifier_schema import ClassifierDefinition

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: Attempts per batch: the first call plus one retry on an invalid reply.
MAX_ATTEMPTS = 2

#: Reasons a classifier can be unavailable. All of them follow the rule's
#: ``on_detector_timeout`` fail mode; none of them is ``clean``.
UNAVAILABLE_TIMEOUT = "timeout"
UNAVAILABLE_UPSTREAM = "upstream_error"
UNAVAILABLE_INVALID_REPLY = "invalid_reply"
#: Every attempt came back with no answer text. The usual cause is a thinking
#: model whose server put the whole reply in ``reasoning_content``.
UNAVAILABLE_EMPTY_REPLY = "empty_reply"
UNAVAILABLE_NOT_LOCAL = "model_not_local"
UNAVAILABLE_MODEL_MISSING = "model_missing"
UNAVAILABLE_DISABLED = "disabled"
UNAVAILABLE_NOT_CONFIGURED = "not_configured"
UNAVAILABLE_NOT_ENFORCED = "not_enforced"

#: Operator-facing hint for :data:`UNAVAILABLE_EMPTY_REPLY`.
EMPTY_REPLY_HINT = (
    "The classifier model returned no answer text. Thinking models (Qwen 3 "
    "and later, DeepSeek R1, gpt-oss) can spend the reply on reasoning: turn "
    "thinking off for this model (llama.cpp: --reasoning-budget 0, or "
    "chat_template_kwargs enable_thinking=false on the model row) or pick a "
    "model without thinking."
)


class ClassifierUnavailableError(Exception):
    """The classifier could not produce a verdict.

    Attributes:
        reason: One of the ``UNAVAILABLE_*`` codes.
    """

    def __init__(self, reason: str, message: Optional[str] = None) -> None:
        """Store the reason code.

        Args:
            reason: Stable reason code.
            message: Detail for logs; never contains scanned text.
        """
        super().__init__(message or reason)
        self.reason = reason


class ClassifierTransportError(Exception):
    """The upstream call failed (network, HTTP error, runner offline).

    Transports raise this, or :class:`ClassifierUnavailableError` for a more
    specific reason such as a model that is no longer local.
    """


@dataclass(frozen=True)
class ClassifierCall:
    """One request to the classifier model.

    Attributes:
        model_alias: Gateway alias of the classifier model.
        messages: Chat messages from the template.
        response_format: ``json_schema`` response format, or ``None`` for a
            plain text reply (the keep-warm ping).
        max_tokens: Reply budget.
        timeout_s: Seconds left before the evaluation deadline.
        metadata: Non-content metadata (purpose, classifier, template).
        temperature: Always 0.
        cache_prompt: Ask the local server to reuse the cached prefill of
            the system message, which is identical across calls.
        disable_thinking: Ask the server to skip the reasoning phase
            (``chat_template_kwargs.enable_thinking=false``). A thinking
            model otherwise spends the token budget on ``reasoning_content``
            and returns an empty ``content``.
    """

    model_alias: str
    messages: List[Dict[str, str]]
    response_format: Optional[Dict[str, Any]]
    max_tokens: int
    timeout_s: float
    metadata: Dict[str, str]
    temperature: float = 0.0
    cache_prompt: bool = True
    disable_thinking: bool = True


@dataclass(frozen=True)
class TransportReply:
    """What a transport returns: the reply text and token usage if known.

    Attributes:
        content: The answer text.
        prompt_tokens: Reported prompt tokens.
        completion_tokens: Reported completion tokens.
        reasoning: True when the server returned reasoning text separately
            (``reasoning_content``). Only the flag is kept, never the text.
    """

    content: Optional[str]
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    reasoning: bool = False


#: Sends one :class:`ClassifierCall` and returns the reply. Real transports
#: live in :mod:`.transport`; tests pass a scripted fake.
ClassifierTransport = Callable[[ClassifierCall], TransportReply]


@dataclass
class CallStats:
    """Metadata of one upstream call, for the eval report and usage rows."""

    items: int
    chars: int
    latency_ms: float
    attempts: int
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None


@dataclass
class ClassificationResult:
    """Verdicts for the texts passed to :meth:`ClassifierClient.classify`.

    Attributes:
        verdicts: One verdict per input text, in order. A text split into
            chunks takes the worst verdict of its chunks.
        calls: Per-call metadata.
        elapsed_ms: Wall time of the whole classification, queue included.
    """

    verdicts: List[SegmentVerdict]
    calls: List[CallStats] = field(default_factory=list)
    elapsed_ms: float = 0.0

    @property
    def prompt_tokens(self) -> int:
        """Sum of reported prompt tokens (0 when unknown)."""
        return sum(call.prompt_tokens or 0 for call in self.calls)

    @property
    def completion_tokens(self) -> int:
        """Sum of reported completion tokens (0 when unknown)."""
        return sum(call.completion_tokens or 0 for call in self.calls)


class ClassifierPool:
    """Dedicated executor plus a concurrency cap per classifier.

    The pool is process-wide (see :func:`default_pool`). A call that times
    out is abandoned rather than joined; it keeps its slot until the
    transport's own timeout ends it, so the cap still bounds what reaches the
    model.
    """

    def __init__(self, max_workers: int = 32) -> None:
        """Create the executor.

        Args:
            max_workers: Threads shared by every classifier.
        """
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="policy-classifier"
        )
        self._lock = threading.Lock()
        self._caps: Dict[str, Tuple[int, threading.BoundedSemaphore]] = {}

    def _semaphore(self, key: str, cap: int) -> threading.BoundedSemaphore:
        with self._lock:
            current = self._caps.get(key)
            if current is None or current[0] != cap:
                current = (cap, threading.BoundedSemaphore(cap))
                self._caps[key] = current
            return current[1]

    def run(
        self,
        key: str,
        cap: int,
        fn: Callable[[], T],
        *,
        deadline: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> T:
        """Run ``fn`` under ``key``'s cap, giving up at ``deadline``.

        Args:
            key: Cap key, one per classifier.
            cap: Concurrent calls allowed for ``key``.
            fn: The call.
            deadline: ``clock()`` value after which the call is abandoned.
            clock: Monotonic clock (tests inject one).

        Returns:
            Whatever ``fn`` returns.

        Raises:
            ClassifierUnavailableError: Timed out queued or running.
            Exception: Whatever ``fn`` raises.
        """
        remaining = deadline - clock()
        if remaining <= 0:
            raise ClassifierUnavailableError(UNAVAILABLE_TIMEOUT, "deadline passed")
        semaphore = self._semaphore(key, cap)
        if not semaphore.acquire(timeout=remaining):
            raise ClassifierUnavailableError(
                UNAVAILABLE_TIMEOUT, "queued past deadline"
            )

        def job() -> T:
            try:
                return fn()
            finally:
                semaphore.release()

        try:
            future = self._executor.submit(job)
        except BaseException:
            semaphore.release()
            raise
        try:
            return future.result(timeout=max(deadline - clock(), 0.0))
        except concurrent.futures.TimeoutError as exc:
            raise ClassifierUnavailableError(
                UNAVAILABLE_TIMEOUT, "call exceeded deadline"
            ) from exc


_DEFAULT_POOL: Optional[ClassifierPool] = None
_DEFAULT_POOL_LOCK = threading.Lock()


def default_pool() -> ClassifierPool:
    """The process-wide classifier pool, created on first use."""
    global _DEFAULT_POOL
    with _DEFAULT_POOL_LOCK:
        if _DEFAULT_POOL is None:
            _DEFAULT_POOL = ClassifierPool()
        return _DEFAULT_POOL


class ClassifierClient:
    """Classify texts with one configured classifier.

    Args:
        config: The classifier definition.
        transport: Sends one call to the model.
        pool: Call pool; the process-wide one by default.
        pool_key: Cap key; defaults to the classifier name. Pass
            ``"<account>:<name>"`` when several accounts share a process.
        clock: Monotonic clock (tests inject one).
    """

    def __init__(
        self,
        config: ClassifierDefinition,
        transport: ClassifierTransport,
        *,
        pool: Optional[ClassifierPool] = None,
        pool_key: Optional[str] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind a classifier definition to a transport and pool."""
        self.config = config
        self.transport = transport
        self.pool = pool or default_pool()
        self.pool_key = pool_key or config.name
        self.clock = clock

    def classify(
        self, texts: Sequence[str], *, timeout_ms: Optional[int] = None
    ) -> ClassificationResult:
        """Judge each text; one verdict per text.

        Args:
            texts: Texts to judge, at least one.
            timeout_ms: Override for the classifier's ``timeout_ms`` (the
                eval harness uses it for cold-start measurements).

        Returns:
            The verdicts and call metadata.

        Raises:
            ClassifierUnavailableError: Any failure; never a silent clean.
            ValueError: ``texts`` is empty.
        """
        if not texts:
            raise ValueError("classify needs at least one text")
        started = self.clock()
        budget_ms = timeout_ms if timeout_ms is not None else self.config.timeout_ms
        deadline = started + budget_ms / 1000.0
        chunks: List[str] = []
        owners: List[int] = []
        for index, text in enumerate(texts):
            for chunk in split_text(text, self.config.max_chunk_chars):
                chunks.append(chunk)
                owners.append(index)
        chunk_verdicts: List[Optional[SegmentVerdict]] = [None] * len(chunks)
        calls: List[CallStats] = []
        for batch in batch_items(chunks, self.config.max_chunk_chars):
            batch_texts = [chunks[index] for index in batch]
            verdicts, stats = self._classify_batch(batch_texts, deadline)
            calls.append(stats)
            for index, verdict in zip(batch, verdicts, strict=False):
                chunk_verdicts[index] = verdict
        merged: List[SegmentVerdict] = []
        for index in range(len(texts)):
            mine = [
                verdict
                for owner, verdict in zip(owners, chunk_verdicts, strict=False)
                if owner == index and verdict is not None
            ]
            merged.append(worst_verdict(mine))
        return ClassificationResult(
            verdicts=merged,
            calls=calls,
            elapsed_ms=(self.clock() - started) * 1000.0,
        )

    def _classify_batch(
        self, items: Sequence[str], deadline: float
    ) -> Tuple[List[SegmentVerdict], CallStats]:
        categories = self.config.category_names()
        chars = sum(len(item) for item in items)
        started = self.clock()
        stats = CallStats(items=len(items), chars=chars, latency_ms=0.0, attempts=0)
        last_error: Optional[ClassifierReplyError] = None
        reasoning_seen = False
        all_empty = True
        for _attempt in range(MAX_ATTEMPTS):
            stats.attempts += 1
            prompt = build_prompt(self.config, items)
            call = ClassifierCall(
                model_alias=self.config.model,
                messages=prompt.messages,
                response_format=prompt.response_format,
                max_tokens=prompt.max_tokens,
                timeout_s=max(deadline - self.clock(), 0.0),
                metadata={
                    "purpose": CLASSIFIER_PURPOSE,
                    "classifier": self.config.name,
                    "template_version": TEMPLATE_VERSION,
                },
            )
            try:
                reply = self.pool.run(
                    self.pool_key,
                    self.config.max_concurrency,
                    lambda call=call: self.transport(call),  # type: ignore[misc]
                    deadline=deadline,
                    clock=self.clock,
                )
            except ClassifierUnavailableError as exc:
                self._log(stats, started, outcome=exc.reason)
                raise
            except ClassifierTransportError as exc:
                self._log(stats, started, outcome=UNAVAILABLE_UPSTREAM)
                raise ClassifierUnavailableError(
                    UNAVAILABLE_UPSTREAM, type(exc).__name__
                ) from exc
            stats.prompt_tokens = _add(stats.prompt_tokens, reply.prompt_tokens)
            stats.completion_tokens = _add(
                stats.completion_tokens, reply.completion_tokens
            )
            try:
                verdicts = parse_reply(
                    reply.content, categories=categories, expected=len(items)
                )
            except ClassifierReplyError as exc:
                last_error = exc
                all_empty = all_empty and exc.reason == "empty"
                reasoning_seen = reasoning_seen or reply.reasoning
                logger.info(
                    "Classifier reply rejected classifier=%s reason=%s attempt=%s "
                    "reasoning=%s",
                    self.config.name,
                    exc.reason,
                    stats.attempts,
                    reply.reasoning,
                )
                continue
            stats.latency_ms = (self.clock() - started) * 1000.0
            self._log(stats, started, outcome="ok")
            return verdicts, stats
        if last_error is not None and all_empty:
            # Every attempt was empty: report it apart from a reply that is
            # merely malformed, with the likely fix.
            self._log(stats, started, outcome=UNAVAILABLE_EMPTY_REPLY)
            logger.warning(
                "Classifier returned an empty reply classifier=%s model=%s "
                "reasoning=%s: %s",
                self.config.name,
                self.config.model,
                reasoning_seen,
                EMPTY_REPLY_HINT,
            )
            raise ClassifierUnavailableError(UNAVAILABLE_EMPTY_REPLY, EMPTY_REPLY_HINT)
        self._log(stats, started, outcome=UNAVAILABLE_INVALID_REPLY)
        raise ClassifierUnavailableError(
            UNAVAILABLE_INVALID_REPLY,
            last_error.reason if last_error is not None else "invalid reply",
        )

    def _log(self, stats: CallStats, started: float, *, outcome: str) -> None:
        logger.info(
            "Classifier call classifier=%s model=%s purpose=%s items=%s chars=%s "
            "attempts=%s latency_ms=%.0f prompt_tokens=%s completion_tokens=%s "
            "outcome=%s",
            self.config.name,
            self.config.model,
            CLASSIFIER_PURPOSE,
            stats.items,
            stats.chars,
            stats.attempts,
            (self.clock() - started) * 1000.0,
            stats.prompt_tokens,
            stats.completion_tokens,
            outcome,
        )


def _add(total: Optional[int], value: Optional[int]) -> Optional[int]:
    if value is None:
        return total
    return (total or 0) + value
