"""CRUD helpers for the chunked runtime session search corpus.

The corpus is written per source: every write replaces the chunks of exactly
one source row (one gateway interaction, one transcript message, one tool
call, one operator note, one summary, one log excerpt) and touches nothing
else. Writes are idempotent on the content hash, so re-indexing an unchanged
source is a no op rather than a delete and insert.

Reading has two shapes. :meth:`CRUDSessionSearchDocument.search_account_chunks`
lists chunks newest first, which is what a timeline wants.
:meth:`CRUDSessionSearchDocument.search_sessions_ranked` answers the other
question, "where did an agent do this": it ranks chunks by relevance, fuses the
chunk scores of one session into a single session score, and returns database
generated snippets for the best chunks. A third shape,
:meth:`CRUDSessionSearchDocument.similar_chunks`, answers "has an agent
already done something like this" with the session itself as the query: it
reads vectors that already exist and never embeds anything. All of them bind
``account_id`` in the query itself, never in a serialiser.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy import (
    Float,
    String,
    Text,
    and_,
    case,
    cast,
    delete,
    func,
    literal,
    null,
    or_,
    select,
    text,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from preloop.services.artifact_access import (
    audited_search,
    search_document_conditions as artifact_conditions,
)

from preloop.config import settings

from ..models.api_usage import ApiUsage
from ..models.flow import Flow
from ..models.flow_execution import FlowExecution
from ..models.runtime_session import RuntimeSession
from ..models.session_search_document import (
    EMBEDDING_STATE_EMBEDDED,
    EMBEDDING_STATE_FAILED,
    EMBEDDING_STATE_IN_PROGRESS,
    EMBEDDING_STATE_PENDING,
    REDACTION_STATE_CLEAR,
    REDACTION_STATE_WITHHELD,
    SOURCE_KIND_ARTIFACT,
    SOURCE_KIND_GATEWAY_INTERACTION,
    TEXT_RETURNABLE_REDACTION_STATES,
    SessionSearchDocument,
)
from .base import CRUDBase
from .gateway_usage_search_document import _CHARGE_LINE
from .session_supervision import _owned_sessions
from preloop.models.crud.flow_visibility import ordinary_session_id

#: Text search configuration. This has to be the configuration the corpus is
#: indexed with (``session_search_document.search_vector`` is generated as
#: ``to_tsvector('simple', content)``), otherwise the query would be parsed
#: with one lexeme set and matched against another.
SEARCH_CONFIG = "simple"

#: Documented ceiling on how many sessions one search may return. Fifty is a
#: screenful and a half; past that a caller wants a narrower query, not a
#: longer page.
MAX_SESSION_RESULTS = 50

#: Documented ceiling on snippets returned per session. Snippets are the
#: expensive part of the response (one ``ts_headline`` call each), so the cap
#: is deliberately low.
MAX_SNIPPETS_PER_SESSION = 10

#: How much a matching chunk counts for once it is not the best one in its
#: session. Fusing with the plain sum would let a long, weakly matching session
#: outrank a short, exactly matching one; fusing with the plain maximum would
#: throw away the signal that the session matched repeatedly. Half weight on
#: the rest is the compromise.
CHUNK_FUSION_SECONDARY_WEIGHT = 0.5

#: Additive bonus for a session that matches in several distinct chunks,
#: damped by a logarithm so the tenth match is worth much less than the
#: second. A session that matches in five places is almost always the one the
#: operator wanted.
MULTI_CHUNK_BONUS_WEIGHT = 0.15

#: ``ts_headline`` options. ``MaxFragments`` above zero selects the fragment
#: based headline generator, which picks the densest window rather than simply
#: truncating from the start of the chunk. A chunk that carries none of the
#: query terms (which is every chunk a vector found and keyword did not) gets
#: its opening words instead, which is what a semantic hit has to show.
HEADLINE_OPTIONS = (
    "StartSel=<mark>, StopSel=</mark>, "
    "MaxWords=35, MinWords=10, ShortWord=3, "
    "MaxFragments=2, FragmentDelimiter= ... "
)

#: Hit markers of :meth:`CRUDSessionSearchDocument.artifact_excerpts`. Control
#: characters rather than ``<mark>`` so a caller can turn them into offsets
#: without confusing them with markup that is part of the artifact text.
EXCERPT_START = "\x02"
EXCERPT_STOP = "\x03"
EXCERPT_HEADLINE_OPTIONS = (
    f"StartSel={EXCERPT_START}, StopSel={EXCERPT_STOP}, "
    "MaxWords=35, MinWords=10, ShortWord=3, "
    "MaxFragments=2, FragmentDelimiter= ... "
)

#: Chunks the vector pass reads before anything is grouped into sessions.
#: This is the requested nearest-neighbour depth, not a guarantee of the
#: closest N. The HNSW index cannot carry the equality filters
#: (``account_id``, ``embedding_model``, ``redaction_state``), so pgvector
#: post-filters candidates inside the ``hnsw.ef_search`` window. On a
#: multi-tenant corpus, or mid re-embedding sweep, that filter is selective:
#: the scan can return fewer qualifying chunks than this depth while closer
#: matches for this account were never visited. ``search_vector_chunks``
#: raises ``hnsw.ef_search`` to at least this depth for the statement. A
#: full page is still treated as "maybe more" rather than complete coverage.
VECTOR_CANDIDATE_CHUNKS = 200

#: Sessions the vector pass hands to fusion, after grouping.
MAX_VECTOR_SESSIONS = MAX_SESSION_RESULTS

#: Cosine similarity a chunk needs before it counts as a semantic match at
#: all. Without a floor every query returns the whole corpus in nearest
#: neighbour order, which reads as an answer and is not one.
MIN_SEMANTIC_SIMILARITY = 0.20

#: Chunks of one session used to represent it when looking for sessions like
#: it. A session is many chunks and a request cannot compare all of them, so
#: the comparison is made from a sample: this is how large that sample is.
SIMILAR_PROBE_CHUNKS = 8

#: Nearest neighbours each probe chunk reads from the index. The probes share
#: one candidate pool afterwards, so this is the depth per probe and not the
#: size of the answer.
SIMILAR_NEIGHBOURS_PER_PROBE = 25

#: Sessions a similarity answer may return. A list on a session detail page is
#: read, not paged: past twenty entries the question has become a search.
MAX_SIMILAR_SESSIONS = 20

#: Matching chunks returned per similar session, so an entry can say what
#: matched without carrying a transcript.
MAX_SIMILAR_MATCHES_PER_SESSION = 5

#: Cosine similarity two chunks need before one counts as a neighbour of the
#: other. Higher than :data:`MIN_SEMANTIC_SIMILARITY` on purpose: that floor
#: compares a short query with a chunk, while this compares two pieces of
#: agent transcript, which share boilerplate (tool preambles, system text,
#: stack traces) and are therefore close to each other by default. A floor
#: that low here would call every session similar to every other one.
MIN_SIMILAR_SIMILARITY = 0.35

#: Weight of the breadth bonus in a session's similarity score, damped by a
#: logarithm. The best matching pair of chunks decides the order; matching in
#: several distinct places only breaks near ties. See
#: :meth:`CRUDSessionSearchDocument.similar_chunks` for the stated bias.
SIMILAR_BREADTH_WEIGHT = 0.02

#: Characters of a matching chunk returned as its preview. Enough to read what
#: matched, short enough that a list of twenty entries is not a transcript.
SIMILAR_PREVIEW_CHARS = 280

#: How a result matched: on the words, on the vector, or on both. Published
#: per result and per snippet, because a hybrid answer that does not say which
#: half produced a row is asking the reader to guess.
MatchReason = Literal["keyword", "semantic", "both"]

MATCH_REASON_KEYWORD: MatchReason = "keyword"
MATCH_REASON_SEMANTIC: MatchReason = "semantic"
MATCH_REASON_BOTH: MatchReason = "both"

MATCH_REASONS = (MATCH_REASON_KEYWORD, MATCH_REASON_SEMANTIC, MATCH_REASON_BOTH)

#: The constants above are tunable and unvalidated: they were chosen to make
#: the documented orderings hold on the fixtures in
#: ``backend/tests/models/crud/test_session_search_ranking.py`` and
#: ``backend/tests/models/crud/test_session_search_vector.py``, not from
#: measured relevance on real corpora. Treat a change to them as a product
#: change, not a refactor. The fusion weights live beside them in
#: ``preloop.services.session_search_fusion``, and the similarity constants
#: (``SIMILAR_*``, ``MIN_SIMILAR_SIMILARITY``) are unvalidated in exactly the
#: same way; ``docs/architecture/similar-sessions.md`` records what they mean.


def search_document_conditions(db: Session, account_id: Any) -> list[Any]:
    """Apply the runtime boundary to every search and similarity projection."""
    return [
        ordinary_session_id(SessionSearchDocument.runtime_session_id, account_id),
        *artifact_conditions(db, account_id),
    ]


def _held_session_exists() -> Any:
    """True when the chunk's session is under legal hold.

    Shared by the usage-purge delete, the released-orphan sweep, and the
    usage-orphan count so those paths cannot disagree about which chunks a
    hold is allowed to keep after the usage row they quote is gone.
    """
    return (
        select(RuntimeSession.id)
        .where(RuntimeSession.id == SessionSearchDocument.runtime_session_id)
        .where(RuntimeSession.legal_hold.is_(True))
        .exists()
    )


def _source_row_gone(source_model: Any) -> Any:
    """True when no row of ``source_model`` matches the chunk's source id."""
    return ~(
        select(source_model.id)
        .where(func.cast(source_model.id, String) == SessionSearchDocument.source_id)
        .exists()
    )


def content_hash_for(text: str) -> str:
    """Return the stable content hash used to detect an unchanged chunk."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_query(query: Optional[str]) -> Optional[str]:
    """Collapse a raw query to the string handed to ``websearch_to_tsquery``."""
    if not query:
        return None
    collapsed = " ".join(query.strip().split())
    return collapsed or None


@dataclass
class SessionSearchFilters:
    """Filters over the denormalised columns the corpus carries.

    Chunk filters use writer snapshots. Optional session selection filters
    apply an account-bounded subquery before ranking, never after paging.
    """

    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
    model_alias: Optional[str] = None
    provider_name: Optional[str] = None
    runtime_principal_id: Optional[str] = None
    api_key_id: Optional[Any] = None
    flow_id: Optional[Any] = None
    source_kind: Optional[str] = None
    #: Artifact kind (``transcript``, ``document``, ...). Setting it, or
    #: ``artifact_labels``, restricts the search to artifact chunks.
    artifact_kind: Optional[str] = None
    #: JSONB containment terms over the artifact labels, ANDed: each one is
    #: ``{key: value}`` or ``{"tags": [value]}``.
    artifact_labels: Optional[List[Dict[str, Any]]] = None

    session_ids: Optional[List[Any]] = None
    session_principals: Optional[List[tuple[str, str]]] = None
    owner_user_id: UUID | None = None
    session_source_types: Optional[List[str]] = None
    session_source_type: Optional[str] = None
    session_status: Optional[str] = None
    session_has_artifacts: Optional[str] = None
    session_workspace_id: Optional[str] = None
    withhold_gateway_cost: bool = False
    owner_user_id: UUID | None = None


def _gateway_text() -> Any:
    """Apply the gateway index's generated-path filter to its second copy."""
    from preloop.services.session_search_index import CHUNK_OVERLAP_CHARS

    # A chunk can start midway through a generated line. Reconstruct only
    # that path from the previous chunk when the writer's overlap matches.
    # This is an indexed existence check in the same statement. An identical
    # number in a request or ordinary output must stay searchable.
    doc = SessionSearchDocument
    previous = aliased(SessionSearchDocument)
    first = func.split_part(doc.content, "\n", 1)
    overlap = func.ltrim(func.right(previous.content, CHUNK_OVERLAP_CHARS), " \n")
    prefix = func.split_part(
        func.left(previous.content, -func.length(overlap)), "\n", -1
    )
    repeated_charge = (
        select(1)
        .where(
            previous.account_id == doc.account_id,
            previous.runtime_session_id == doc.runtime_session_id,
            previous.source_kind == doc.source_kind,
            previous.source_id == doc.source_id,
            previous.chunk_index == doc.chunk_index - 1,
            func.starts_with(doc.content, overlap),
            func.concat(prefix, first).op("~")(_CHARGE_LINE),
        )
        .correlate(doc)
        .exists()
    )
    content = case(
        (
            and_(doc.chunk_index > 0, repeated_charge),
            func.substr(doc.content, func.length(first) + 1),
        ),
        else_=doc.content,
    )
    return func.regexp_replace(content, _CHARGE_LINE, "", "gn")


def _reader_content(withhold_gateway_cost: bool) -> Any:
    """Remove indexed model charges before clipping or highlighting gateway text."""
    document = SessionSearchDocument
    if not withhold_gateway_cost:
        return document.content
    return case(
        (document.source_kind == SOURCE_KIND_GATEWAY_INTERACTION, _gateway_text()),
        else_=document.content,
    )


def _reader_vector(filters: SessionSearchFilters | None) -> Any:
    """Use the same visible text for matching, counts and keyword scores."""
    document = SessionSearchDocument
    if not filters or not filters.withhold_gateway_cost:
        return document.search_vector
    return case(
        (
            document.source_kind == SOURCE_KIND_GATEWAY_INTERACTION,
            func.to_tsvector(SEARCH_CONFIG, _gateway_text()),
        ),
        else_=document.search_vector,
    )


@dataclass
class RankedSnippet:
    """One matching chunk, with the identity needed to reopen that turn.

    ``match_reason`` and ``similarity`` say which half of a hybrid search
    produced the chunk. A keyword snippet carries no similarity, because it
    was never compared with a vector, and reporting one would be inventing a
    number.
    """

    document_id: Any
    runtime_session_id: Any
    source_kind: str
    source_id: str
    chunk_index: int
    occurred_at: datetime
    role: Optional[str]
    rank: float
    redaction_state: str
    text: Optional[str] = None
    meta_data: Optional[Dict[str, Any]] = None
    match_reason: MatchReason = MATCH_REASON_KEYWORD
    similarity: Optional[float] = None


@dataclass
class VectorChunkHit:
    """One chunk a vector query found, with its cosine similarity.

    Deliberately not a session: the vector pass answers in chunks, and the
    grouping into sessions is a ranking decision that belongs to the service
    that also owns fusion.
    """

    document_id: Any
    runtime_session_id: Any
    source_kind: str
    source_id: str
    chunk_index: int
    occurred_at: datetime
    role: Optional[str]
    redaction_state: str
    similarity: float
    meta_data: Optional[Dict[str, Any]] = None


@dataclass
class SessionIdentity:
    """The session columns a search result names, without its content."""

    runtime_session_id: Any
    session_source_type: Optional[str] = None
    session_source_id: Optional[str] = None
    session_reference: Optional[str] = None
    title: Optional[str] = None
    started_at: Optional[datetime] = None
    last_activity_at: Optional[datetime] = None


@dataclass
class EmbeddingCoverage:
    """What the corpus can answer semantically, for one account and model.

    Every field exists to make a degraded marker specific rather than vague.
    ``vectors`` with no ``model_vectors`` is a model mismatch, no vectors at
    all is a corpus that was never embedded, and ``pending`` is a backfill
    that has not reached this far yet.
    """

    vectors: int = 0
    model_vectors: int = 0
    pending: int = 0
    embedded_through: Optional[datetime] = None


@dataclass
class ProbeChunk:
    """One chunk of the session a similarity search is being run from.

    It carries its own vector, because the "query" of a similarity search is
    the session itself and there is nothing to embed: the vectors already
    exist, written by the indexing worker, and this read spends no money and
    reaches no provider.
    """

    document_id: Any
    source_kind: str
    source_id: str
    chunk_index: int
    occurred_at: datetime
    role: Optional[str]
    embedding_model: str
    embedding: List[float] = field(default_factory=list)


@dataclass
class SimilarChunkHit:
    """One chunk of another session, and the probe chunk it is near.

    Both ends are named so a result can say why it is here: ``probe_*`` is the
    passage of the session being viewed, the rest is the passage of the other
    session that matched it.
    """

    document_id: Any
    runtime_session_id: Any
    source_kind: str
    source_id: str
    chunk_index: int
    occurred_at: datetime
    role: Optional[str]
    redaction_state: str
    similarity: float
    probe_document_id: Any


@dataclass
class SessionEmbeddingState:
    """What one session has in the corpus, and in whose vector space.

    A similarity answer that returns nothing has to say which of the reasons
    it was: this session has no chunks at all, its chunks are still waiting
    for vectors, or its vectors were produced by a model that nothing else in
    the account was embedded with.
    """

    chunks: int = 0
    embedded: int = 0
    pending: int = 0
    #: Model identity the comparison will run in, chosen by
    #: :meth:`CRUDSessionSearchDocument.session_embedding_state`.
    model_identity: Optional[str] = None
    #: Chunks of this session carrying a vector of ``model_identity``.
    model_chunks: int = 0
    #: How many distinct models this one session's vectors came from. More
    #: than one means a re-embedding sweep passed through it.
    models: int = 0


@dataclass
class RankedSession:
    """One session, its fused score and its best snippets."""

    runtime_session_id: Any
    session_source_type: Optional[str]
    session_source_id: Optional[str]
    session_reference: Optional[str]
    title: Optional[str]
    started_at: Optional[datetime]
    last_activity_at: Optional[datetime]
    score: float
    best_chunk_rank: float
    matched_chunk_count: int
    first_match_at: Optional[datetime]
    last_match_at: Optional[datetime]
    snippets: List[RankedSnippet] = field(default_factory=list)


@dataclass
class SessionSearchChunk:
    """One chunk offered to the corpus by a writer."""

    content: str
    chunk_index: int = 0
    role: Optional[str] = None
    redaction_state: str = REDACTION_STATE_CLEAR
    embedding_state: str = EMBEDDING_STATE_PENDING
    model_alias: Optional[str] = None
    provider_name: Optional[str] = None
    runtime_principal_id: Optional[str] = None
    api_key_id: Optional[Any] = None
    flow_id: Optional[Any] = None
    status: Optional[str] = None
    meta_data: Optional[Dict[str, Any]] = field(default=None)


@dataclass
class SessionSearchHit:
    """One chunk as a search response may see it.

    The difference between this and the row is ``content``: a hit built by
    :meth:`CRUDSessionSearchDocument.search_account_hits` carries text only
    when the chunk's redaction state allows it, and the decision is made by
    the database in the projection rather than by the caller after the fact.
    A caller that forgets to check ``text_withheld`` still cannot leak, which
    is the only property that makes this safe to hand to an endpoint.
    """

    id: Any
    runtime_session_id: Any
    source_kind: str
    source_id: str
    chunk_index: int
    occurred_at: datetime
    role: Optional[str]
    content: str
    redaction_state: str
    text_withheld: bool
    model_alias: Optional[str] = None
    provider_name: Optional[str] = None
    flow_id: Optional[Any] = None
    status: Optional[str] = None
    meta_data: Optional[Dict[str, Any]] = None


class CRUDSessionSearchDocument(CRUDBase[SessionSearchDocument]):
    """CRUD operations for `SessionSearchDocument`."""

    def list_for_source(
        self, db: Session, *, source_kind: str, source_id: str
    ) -> List[SessionSearchDocument]:
        """Return every stored chunk of one source, in chunk order."""
        return (
            db.query(SessionSearchDocument)
            .filter(
                SessionSearchDocument.source_kind == source_kind,
                SessionSearchDocument.source_id == str(source_id),
            )
            .order_by(SessionSearchDocument.chunk_index.asc())
            .all()
        )

    def delete_for_source(
        self, db: Session, *, source_kind: str, source_id: str
    ) -> int:
        """Delete every chunk of one source and return how many went."""
        deleted = (
            db.query(SessionSearchDocument)
            .filter(
                SessionSearchDocument.source_kind == source_kind,
                SessionSearchDocument.source_id == str(source_id),
            )
            .delete(synchronize_session=False)
        )
        db.flush()
        return int(deleted or 0)

    def delete_for_sources(
        self,
        db: Session,
        *,
        source_kind: str,
        source_ids: Sequence[Any],
        excluding_held_sessions: bool = False,
    ) -> int:
        """Delete every chunk of many sources of one kind in one statement.

        Used by the purge, which removes its rows in id batches and has to
        take the chunks quoting them in the same pass. An empty batch is a no
        op rather than an unbounded ``IN ()``.

        ``excluding_held_sessions`` keeps chunks whose session is under legal
        hold. The usage purge sets this so a hold outranks a cutoff on a
        different class; the same predicate is used by
        :meth:`count_orphans_for_sources`.
        """
        wanted = [str(value) for value in source_ids]
        if not wanted:
            return 0
        stmt = delete(SessionSearchDocument).where(
            SessionSearchDocument.source_kind == source_kind,
            SessionSearchDocument.source_id.in_(wanted),
        )
        if excluding_held_sessions:
            stmt = stmt.where(~_held_session_exists())
        result = db.execute(stmt.execution_options(synchronize_session=False))
        return int(result.rowcount or 0)

    def delete_orphans_for_sources(
        self,
        db: Session,
        *,
        source_kind: str,
        source_model: Any,
        excluding_held_sessions: bool = False,
        account_id: Optional[Any] = None,
    ) -> int:
        """Delete chunks of one kind whose source row is gone.

        The usage pass calls this after its batch delete. A held session's
        gateway chunks survive the pass that removed the usage row they
        quote; once the hold is released those usage ids never appear in a
        later batch, so only this sweep can reclaim them. The hold
        exclusion is the same EXISTS predicate as
        :meth:`delete_for_sources` and :meth:`count_orphans_for_sources`.
        """
        clauses: List[Any] = [
            SessionSearchDocument.source_kind == source_kind,
            _source_row_gone(source_model),
        ]
        if excluding_held_sessions:
            clauses.append(~_held_session_exists())
        if account_id is not None:
            clauses.append(SessionSearchDocument.account_id == account_id)
        result = db.execute(
            delete(SessionSearchDocument)
            .where(*clauses)
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount or 0)

    def delete_for_sessions(
        self, db: Session, *, runtime_session_ids: Sequence[Any]
    ) -> int:
        """Delete every chunk of many sessions in one statement.

        The foreign key cascades, so the purge's ``DELETE FROM
        runtime_session`` would take these rows anyway. This runs first and
        returns the count, which turns the cascade from something the schema
        happens to do into something the purge states and audits. It also
        keeps the guarantee true on a database whose constraint was created
        before the cascade existed.
        """
        wanted = [value for value in runtime_session_ids if value is not None]
        if not wanted:
            return 0
        result = db.execute(
            delete(SessionSearchDocument)
            .where(SessionSearchDocument.runtime_session_id.in_(wanted))
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount or 0)

    def withhold_source_text(
        self, db: Session, *, source_kind: str, source_id: str
    ) -> int:
        """Clear the stored text of one source's chunks and mark them withheld.

        The rows stay so that a search still knows the content existed, when
        it happened and in which session, which is what makes a redaction
        legible rather than indistinguishable from a gap. The text itself is
        overwritten, because a redaction that only hides a column from one
        query is not a redaction.
        """
        result = db.execute(
            update(SessionSearchDocument)
            .where(
                SessionSearchDocument.source_kind == source_kind,
                SessionSearchDocument.source_id == str(source_id),
            )
            .values(
                content="",
                content_hash=content_hash_for(""),
                redaction_state=REDACTION_STATE_WITHHELD,
            )
            .execution_options(synchronize_session=False)
        )
        db.flush()
        return int(result.rowcount or 0)

    def count_orphans_for_sessions(self, db: Session) -> int:
        """Chunks whose runtime session is gone. Always zero, by construction."""
        return int(
            db.execute(
                select(func.count(SessionSearchDocument.id)).where(
                    ~select(RuntimeSession.id)
                    .where(
                        RuntimeSession.id == SessionSearchDocument.runtime_session_id
                    )
                    .exists()
                )
            ).scalar_one()
        )

    def count_orphans_for_sources(
        self,
        db: Session,
        *,
        source_kind: str,
        source_model: Any,
        excluding_held_sessions: bool = False,
    ) -> int:
        """Chunks of one kind whose source row is gone.

        ``source_id`` is text because the corpus indexes sources with
        different key types, so the join casts the source id to text rather
        than the chunk's id to a uuid: a malformed id then fails to match
        instead of failing the statement.

        ``excluding_held_sessions`` matches :meth:`delete_for_sources`: a
        chunk whose session is under legal hold is not an orphan of a
        purged usage row. The operator check after a usage pass would
        otherwise fail on the state the hold is designed to produce.
        """
        clauses: List[Any] = [
            SessionSearchDocument.source_kind == source_kind,
            _source_row_gone(source_model),
        ]
        if excluding_held_sessions:
            clauses.append(~_held_session_exists())
        return int(
            db.execute(
                select(func.count(SessionSearchDocument.id)).where(*clauses)
            ).scalar_one()
        )

    def replace_source_chunks(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        source_kind: str,
        source_id: str,
        occurred_at: datetime,
        chunks: Sequence[SessionSearchChunk],
        commit: bool = False,
        existing: Optional[Sequence[SessionSearchDocument]] = None,
    ) -> List[SessionSearchDocument]:
        """Store the chunks of one source, skipping an unchanged rewrite.

        The stored chunks are compared with the offered ones by content hash,
        position, ``occurred_at``, ``role`` and ``status``. An identical set
        is left alone (no delete, no insert, no changed row count). A
        metadata-only change (same text, new timestamp or status) still
        replaces the rows so filter columns and the session-timeline index
        stay current. Anything else replaces the source's chunks wholesale,
        which is what keeps a shrinking source from leaving orphans behind.

        ``existing`` is the already-fetched row set for this source, used by
        the backfill walk so it does not pay ``list_for_source`` twice.
        ``None`` means look them up here. An empty sequence means they were
        looked up and there were none.
        """
        if existing is None:
            existing_rows = self.list_for_source(
                db, source_kind=source_kind, source_id=str(source_id)
            )
        else:
            existing_rows = list(existing)
        new_hashes = [content_hash_for(chunk.content) for chunk in chunks]
        if [row.content_hash for row in existing_rows] == new_hashes and all(
            row.occurred_at == occurred_at
            and row.role == chunk.role
            and row.status == chunk.status
            for row, chunk in zip(existing_rows, chunks, strict=False)
        ):
            return existing_rows

        if existing_rows:
            self.delete_for_source(
                db, source_kind=source_kind, source_id=str(source_id)
            )

        stored: List[SessionSearchDocument] = []
        for chunk, chunk_hash in zip(chunks, new_hashes, strict=False):
            db_obj = SessionSearchDocument(
                account_id=account_id,
                runtime_session_id=runtime_session_id,
                source_kind=source_kind,
                source_id=str(source_id),
                chunk_index=chunk.chunk_index,
                occurred_at=occurred_at,
                role=chunk.role,
                content=chunk.content,
                content_hash=chunk_hash,
                redaction_state=chunk.redaction_state,
                embedding_state=chunk.embedding_state,
                model_alias=chunk.model_alias,
                provider_name=chunk.provider_name,
                runtime_principal_id=chunk.runtime_principal_id,
                api_key_id=chunk.api_key_id,
                flow_id=chunk.flow_id,
                status=chunk.status,
                meta_data=chunk.meta_data,
            )
            db.add(db_obj)
            stored.append(db_obj)

        db.flush()
        if commit:
            db.commit()
        return stored

    @staticmethod
    def _search_filters(
        *,
        db: Session,
        account_id: Any,
        query: Optional[str] = None,
        runtime_session_id: Optional[Any] = None,
        source_kind: Optional[str] = None,
        role: Optional[str] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> List[Any]:
        """Predicates shared by the row query and the guarded hit query.

        One builder, so the guarded read cannot drift away from the raw one
        and start matching a wider set of rows than the query it is meant to
        be the safe version of.
        """
        clauses: List[Any] = [
            SessionSearchDocument.account_id == account_id,
            *search_document_conditions(db, account_id),
        ]
        if runtime_session_id is not None:
            clauses.append(
                SessionSearchDocument.runtime_session_id == runtime_session_id
            )
        if source_kind:
            clauses.append(SessionSearchDocument.source_kind == source_kind)
        if role:
            clauses.append(SessionSearchDocument.role == role)
        if start_date:
            clauses.append(SessionSearchDocument.occurred_at >= start_date)
        if end_date:
            clauses.append(SessionSearchDocument.occurred_at < end_date)

        normalized_query = " ".join(query.strip().split()) if query else None
        if normalized_query:
            clauses.append(
                SessionSearchDocument.search_vector.op("@@")(
                    func.websearch_to_tsquery("simple", normalized_query)
                )
            )
        return clauses

    @audited_search
    def search_account_chunks(
        self,
        db: Session,
        *,
        account_id: Any,
        query: Optional[str] = None,
        runtime_session_id: Optional[Any] = None,
        source_kind: Optional[str] = None,
        role: Optional[str] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> List[SessionSearchDocument]:
        """Return account scoped chunk rows, newest first, optionally matched.

        The account filter is applied to the corpus table itself rather than
        to a joined source row, so a session id belonging to another account
        matches nothing whatever else is passed.

        This returns whole rows, withheld text included, and is therefore an
        internal accessor: a search response is built from
        :meth:`search_account_hits`.
        """
        return (
            db.query(SessionSearchDocument)
            .filter(
                *self._search_filters(
                    db=db,
                    account_id=account_id,
                    query=query,
                    runtime_session_id=runtime_session_id,
                    source_kind=source_kind,
                    role=role,
                    start_date=start_date,
                    end_date=end_date,
                )
            )
            .order_by(
                SessionSearchDocument.occurred_at.desc(),
                SessionSearchDocument.chunk_index.asc(),
            )
            .limit(limit)
            .offset(offset)
            .all()
        )

    @audited_search
    def search_account_hits(
        self,
        db: Session,
        *,
        account_id: Any,
        query: Optional[str] = None,
        runtime_session_id: Optional[Any] = None,
        source_kind: Optional[str] = None,
        role: Optional[str] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> List[SessionSearchHit]:
        """The read seam a search response is built from.

        Same filters as :meth:`search_account_chunks`, but the projection
        replaces ``content`` with the empty string for any chunk whose
        redaction state is not in
        :data:`~preloop.models.models.session_search_document.TEXT_RETURNABLE_REDACTION_STATES`.
        The withheld text is therefore not merely unread: it never leaves the
        database, so nothing downstream, including a log line or an exception
        rendering the row, can spill it.

        Every surface that answers a user with corpus content is expected to
        call this. :meth:`search_account_chunks` returns rows and stays for
        internal callers that need the whole record.
        """
        returnable = SessionSearchDocument.redaction_state.in_(
            TEXT_RETURNABLE_REDACTION_STATES
        )
        guarded_content = case(
            (returnable, SessionSearchDocument.content),
            else_="",
        ).label("content")
        stmt = (
            select(
                SessionSearchDocument.id,
                SessionSearchDocument.runtime_session_id,
                SessionSearchDocument.source_kind,
                SessionSearchDocument.source_id,
                SessionSearchDocument.chunk_index,
                SessionSearchDocument.occurred_at,
                SessionSearchDocument.role,
                guarded_content,
                SessionSearchDocument.redaction_state,
                SessionSearchDocument.model_alias,
                SessionSearchDocument.provider_name,
                SessionSearchDocument.flow_id,
                SessionSearchDocument.status,
                SessionSearchDocument.meta_data,
            )
            .where(
                *self._search_filters(
                    db=db,
                    account_id=account_id,
                    query=query,
                    runtime_session_id=runtime_session_id,
                    source_kind=source_kind,
                    role=role,
                    start_date=start_date,
                    end_date=end_date,
                )
            )
            .order_by(
                SessionSearchDocument.occurred_at.desc(),
                SessionSearchDocument.chunk_index.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        return [
            SessionSearchHit(
                id=row.id,
                runtime_session_id=row.runtime_session_id,
                source_kind=row.source_kind,
                source_id=row.source_id,
                chunk_index=row.chunk_index,
                occurred_at=row.occurred_at,
                role=row.role,
                content=row.content or "",
                redaction_state=row.redaction_state,
                text_withheld=row.redaction_state
                not in TEXT_RETURNABLE_REDACTION_STATES,
                model_alias=row.model_alias,
                provider_name=row.provider_name,
                flow_id=row.flow_id,
                status=row.status,
                meta_data=row.meta_data,
            )
            for row in db.execute(stmt).all()
        ]

    def _scoped_conditions(
        self,
        *,
        db: Session,
        account_id: Any,
        filters: Optional[SessionSearchFilters],
    ) -> List[ColumnElement[bool]]:
        """The account bound and the caller's filters, without a match term.

        ``account_id`` is first and unconditional. The account bound lives
        here, in the query, so there is no code path that can produce a row
        from another account for a serialiser to have to remember to drop.
        Shared by the keyword passes and the vector pass, so the two halves of
        a hybrid answer cannot end up searching different sets of rows.
        """
        conditions: List[ColumnElement[bool]] = [
            SessionSearchDocument.account_id == account_id,
            *search_document_conditions(db, account_id),
        ]
        active = filters or SessionSearchFilters()
        if any(
            value is not None
            for value in (
                active.session_ids,
                active.session_principals,
                active.owner_user_id,
                active.session_source_types,
                active.session_source_type,
                active.session_status,
                active.session_has_artifacts,
                active.session_workspace_id,
            )
        ):
            from preloop.models.crud.session_discovery import selection_ids

            conditions.append(
                SessionSearchDocument.runtime_session_id.in_(
                    selection_ids(
                        db,
                        account_id=account_id,
                        session_ids=active.session_ids,
                        principals=active.session_principals,
                        owner_user_id=active.owner_user_id,
                        source_types=active.session_source_types,
                        source_type=active.session_source_type,
                        status=active.session_status,
                        has_artifacts=active.session_has_artifacts,
                        workspace_id=active.session_workspace_id,
                    )
                )
            )
        if active.start_date is not None:
            conditions.append(SessionSearchDocument.occurred_at >= active.start_date)
        if active.end_date is not None:
            conditions.append(SessionSearchDocument.occurred_at < active.end_date)
        if active.model_alias:
            conditions.append(SessionSearchDocument.model_alias == active.model_alias)
        if active.provider_name:
            conditions.append(
                SessionSearchDocument.provider_name == active.provider_name
            )
        if active.runtime_principal_id:
            conditions.append(
                SessionSearchDocument.runtime_principal_id
                == active.runtime_principal_id
            )
        if active.api_key_id is not None:
            conditions.append(SessionSearchDocument.api_key_id == active.api_key_id)
        if active.flow_id is not None:
            conditions.append(SessionSearchDocument.flow_id == active.flow_id)
        if active.source_kind:
            conditions.append(SessionSearchDocument.source_kind == active.source_kind)
        if active.artifact_kind or active.artifact_labels:
            conditions.append(SessionSearchDocument.source_kind == SOURCE_KIND_ARTIFACT)
        if active.artifact_kind:
            conditions.append(
                SessionSearchDocument.meta_data["kind"].astext == active.artifact_kind
            )
        for term in active.artifact_labels or ():
            conditions.append(SessionSearchDocument.meta_data["labels"].contains(term))
        return conditions

    def _match_conditions(
        self,
        *,
        db: Session,
        account_id: Any,
        tsquery: ColumnElement[Any],
        normalized: str,
        filters: Optional[SessionSearchFilters],
    ) -> List[ColumnElement[bool]]:
        """The scoped conditions plus the full text match term."""
        conditions = self._scoped_conditions(
            db=db, account_id=account_id, filters=filters
        )
        if (
            filters
            and filters.withhold_gateway_cost
            and not any(term in normalized for term in ('"', "-"))
        ):
            # Plain positive terms can use the index to narrow candidates.
            # Removing a line can create a phrase or a negated match, so
            # those queries must only consult the projected text.
            conditions.append(SessionSearchDocument.search_vector.op("@@")(tsquery))
        conditions.insert(1, _reader_vector(filters).op("@@")(tsquery))
        return conditions

    def indexed_through(self, db: Session, *, account_id: Any) -> Optional[datetime]:
        """Return the newest ``occurred_at`` this account has in the corpus.

        A search answer is only as fresh as the corpus behind it, and the
        corpus fills forward from deploy. Publishing the marker lets a caller
        tell "no session did that" apart from "nothing that old is indexed".
        """
        marker = (
            db.query(func.max(SessionSearchDocument.occurred_at))
            .filter(
                and_(
                    SessionSearchDocument.account_id == account_id,
                    *search_document_conditions(db, account_id),
                )
            )
            .scalar()
        )
        return marker if isinstance(marker, datetime) else None

    @audited_search
    def search_sessions_ranked(
        self,
        db: Session,
        *,
        account_id: Any,
        query: str,
        filters: Optional[SessionSearchFilters] = None,
        limit: int = 20,
        offset: int = 0,
        max_snippets_per_session: int = 3,
        include_snippet_text: bool = True,
    ) -> Tuple[List[RankedSession], int]:
        """Rank sessions by relevance to ``query`` and return their snippets.

        The query text goes through ``websearch_to_tsquery``, so a quoted
        phrase stays a phrase, ``or`` alternates and a leading ``-`` excludes,
        parsed with the same text search configuration the corpus is indexed
        with.

        Chunk ranks are fused into one session score as::

            score = best
                  + CHUNK_FUSION_SECONDARY_WEIGHT * (total - best)
                  + MULTI_CHUNK_BONUS_WEIGHT * ln(matching_chunks)

        so a session that matched once scores exactly its chunk rank, and a
        session that matched in several distinct chunks is lifted above an
        equally good single match. The constants are tunable and unvalidated;
        see the module header.

        Returns:
            The page of ranked sessions and the total number of distinct
            sessions matching, which is the number a caller pages through.
        """
        normalized = normalize_query(query)
        if not normalized:
            return [], 0

        limit = max(1, min(int(limit), MAX_SESSION_RESULTS))
        offset = max(0, int(offset))
        snippet_budget = max(
            0, min(int(max_snippets_per_session), MAX_SNIPPETS_PER_SESSION)
        )

        tsquery = func.websearch_to_tsquery(SEARCH_CONFIG, normalized)
        conditions = self._match_conditions(
            db=db,
            account_id=account_id,
            tsquery=tsquery,
            normalized=normalized,
            filters=filters,
        )

        chunk_rank = cast(func.ts_rank(_reader_vector(filters), tsquery), Float)
        best_rank = func.max(chunk_rank)
        matched_chunks = func.count(SessionSearchDocument.id)
        score = (
            best_rank
            + CHUNK_FUSION_SECONDARY_WEIGHT * (func.sum(chunk_rank) - best_rank)
            + MULTI_CHUNK_BONUS_WEIGHT * func.ln(cast(matched_chunks, Float))
        )
        last_match_at = func.max(SessionSearchDocument.occurred_at)

        ranks = (
            db.query(
                SessionSearchDocument.runtime_session_id.label("session_id"),
                score.label("score"),
                best_rank.label("best_chunk_rank"),
                matched_chunks.label("matched_chunk_count"),
                func.min(SessionSearchDocument.occurred_at).label("first_match_at"),
                last_match_at.label("last_match_at"),
            )
            .filter(*conditions)
            .group_by(SessionSearchDocument.runtime_session_id)
            .subquery()
        )
        prefix = re.fullmatch(r"[a-fA-F0-9][a-fA-F0-9-]{3,35}", normalized)
        active = filters or SessionSearchFilters()
        content_filters = (
            active.source_kind,
            active.artifact_kind,
            active.artifact_labels,
            active.api_key_id,
            active.flow_id,
            active.model_alias,
            active.provider_name,
            active.runtime_principal_id,
        )
        include_identity = bool(prefix) and not any(content_filters)
        ranked = (
            db.query(
                RuntimeSession.id.label("runtime_session_id"),
                RuntimeSession.session_source_type,
                RuntimeSession.session_source_id,
                RuntimeSession.session_reference,
                RuntimeSession.title,
                RuntimeSession.started_at,
                RuntimeSession.last_activity_at,
                ranks.c.score,
                ranks.c.best_chunk_rank,
                ranks.c.matched_chunk_count,
                ranks.c.first_match_at,
                ranks.c.last_match_at,
            )
            .join(
                ranks, ranks.c.session_id == RuntimeSession.id, isouter=include_identity
            )
            .filter(RuntimeSession.account_id == account_id)
        )
        if prefix:
            pattern = normalized.lower() + "%"
            id_match = or_(
                cast(RuntimeSession.id, String).like(pattern),
                RuntimeSession.session_reference.ilike(pattern),
                RuntimeSession.session_source_id.ilike(pattern),
                func.split_part(RuntimeSession.session_source_id, ":", 2).ilike(
                    pattern
                ),
            )
            if include_identity:
                from preloop.models.crud.session_discovery import selection_ids

                scope = selection_ids(
                    db,
                    account_id=account_id,
                    session_ids=active.session_ids,
                    principals=active.session_principals,
                    owner_user_id=active.owner_user_id,
                    source_types=active.session_source_types,
                    source_type=active.session_source_type,
                    status=active.session_status,
                    has_artifacts=active.session_has_artifacts,
                    workspace_id=active.session_workspace_id,
                )
                identity = and_(id_match, RuntimeSession.id.in_(scope))
                observed = func.coalesce(
                    RuntimeSession.last_activity_at, RuntimeSession.started_at
                )
                if active.start_date:
                    identity = and_(identity, observed >= active.start_date)
                if active.end_date:
                    identity = and_(
                        identity, RuntimeSession.started_at < active.end_date
                    )
                ranked = ranked.filter(or_(identity, ranks.c.session_id.isnot(None)))
            ranked = ranked.order_by(case((id_match, 0), else_=1))
        total = ranked.order_by(None).count()
        ranked_rows = (
            ranked.order_by(
                ranks.c.score.desc().nullslast(),
                ranks.c.last_match_at.desc().nullslast(),
                RuntimeSession.id,
            )
            .limit(limit)
            .offset(offset)
            .all()
        )
        if not ranked_rows:
            return [], total

        sessions = [
            RankedSession(
                runtime_session_id=row.runtime_session_id,
                session_source_type=row.session_source_type,
                session_source_id=row.session_source_id,
                session_reference=row.session_reference,
                title=row.title,
                started_at=row.started_at,
                last_activity_at=row.last_activity_at,
                score=float(row.score or 0.0),
                best_chunk_rank=float(row.best_chunk_rank or 0.0),
                matched_chunk_count=int(row.matched_chunk_count or 0),
                first_match_at=row.first_match_at,
                last_match_at=row.last_match_at,
            )
            for row in ranked_rows
        ]

        if snippet_budget:
            snippets = self._snippets_for_sessions(
                db,
                conditions=conditions,
                filters=filters,
                tsquery=tsquery,
                session_ids=[row.runtime_session_id for row in ranked_rows],
                max_per_session=snippet_budget,
                include_text=include_snippet_text,
            )
            for session in sessions:
                session.snippets = snippets.get(str(session.runtime_session_id), [])

        return sessions, total

    def _snippets_for_sessions(
        self,
        db: Session,
        *,
        conditions: Sequence[ColumnElement[bool]],
        filters: SessionSearchFilters | None,
        tsquery: ColumnElement[Any],
        session_ids: Sequence[Any],
        max_per_session: int,
        include_text: bool,
    ) -> Dict[str, List[RankedSnippet]]:
        """Return the best chunks per session, keyed by session id as text.

        The window runs over the same predicate as the ranking pass, so a
        snippet can only ever come from a chunk that was counted. ``ts_headline``
        is applied in the outer query, after the window has cut the candidate
        set down to ``max_per_session`` rows per session, because a headline
        costs a re-parse of the chunk text.
        """
        chunk_rank = cast(func.ts_rank(_reader_vector(filters), tsquery), Float)
        columns: List[Any] = [
            SessionSearchDocument.id.label("document_id"),
            SessionSearchDocument.runtime_session_id.label("runtime_session_id"),
            SessionSearchDocument.source_kind.label("source_kind"),
            SessionSearchDocument.source_id.label("source_id"),
            SessionSearchDocument.chunk_index.label("chunk_index"),
            SessionSearchDocument.occurred_at.label("occurred_at"),
            SessionSearchDocument.role.label("role"),
            SessionSearchDocument.redaction_state.label("redaction_state"),
            SessionSearchDocument.meta_data.label("meta_data"),
            chunk_rank.label("rank"),
            func.row_number()
            .over(
                partition_by=SessionSearchDocument.runtime_session_id,
                order_by=(
                    chunk_rank.desc(),
                    SessionSearchDocument.occurred_at.asc(),
                    SessionSearchDocument.chunk_index.asc(),
                ),
            )
            .label("position"),
        ]
        if include_text:
            # Only projected when a headline will actually be built from it, so
            # "no snippet text" means the content column is never read at all,
            # not read and then dropped on the way out. Withheld text is the
            # empty string in this projection, the same rule as
            # search_account_hits: the database never returns the stored body.
            returnable = SessionSearchDocument.redaction_state.in_(
                TEXT_RETURNABLE_REDACTION_STATES
            )
            guarded_content = case(
                (
                    returnable,
                    _reader_content(bool(filters and filters.withhold_gateway_cost)),
                ),
                else_="",
            )
            columns.append(guarded_content.label("content"))

        windowed = (
            select(*columns)
            .where(*conditions)
            .where(SessionSearchDocument.runtime_session_id.in_(list(session_ids)))
            .subquery()
        )

        headline: Any
        if include_text:
            headline = func.ts_headline(
                SEARCH_CONFIG, windowed.c.content, tsquery, HEADLINE_OPTIONS
            )
        else:
            headline = cast(null(), Text)

        rows = (
            db.query(
                windowed.c.document_id,
                windowed.c.runtime_session_id,
                windowed.c.source_kind,
                windowed.c.source_id,
                windowed.c.chunk_index,
                windowed.c.occurred_at,
                windowed.c.role,
                windowed.c.redaction_state,
                windowed.c.meta_data,
                windowed.c.rank,
                headline.label("snippet"),
            )
            .filter(windowed.c.position <= max_per_session)
            .order_by(
                windowed.c.runtime_session_id.asc(),
                windowed.c.position.asc(),
            )
            .all()
        )

        grouped: Dict[str, List[RankedSnippet]] = {}
        for row in rows:
            grouped.setdefault(str(row.runtime_session_id), []).append(
                RankedSnippet(
                    document_id=row.document_id,
                    runtime_session_id=row.runtime_session_id,
                    source_kind=row.source_kind,
                    source_id=row.source_id,
                    chunk_index=int(row.chunk_index or 0),
                    occurred_at=row.occurred_at,
                    role=row.role,
                    rank=float(row.rank or 0.0),
                    redaction_state=row.redaction_state,
                    meta_data=row.meta_data,
                    text=(
                        row.snippet
                        if include_text
                        and row.redaction_state in TEXT_RETURNABLE_REDACTION_STATES
                        else None
                    ),
                )
            )
        return grouped

    def earliest_occurred_at(
        self, db: Session, *, account_id: Any
    ) -> Optional[datetime]:
        """Return the oldest chunk timestamp an account holds, if any.

        This is how far back the corpus currently reaches for content indexed
        on write; the backfill watermark is what moves it further back.
        """
        return (
            db.query(func.min(SessionSearchDocument.occurred_at))
            .filter(
                and_(
                    SessionSearchDocument.account_id == account_id,
                    *search_document_conditions(db, account_id),
                )
            )
            .scalar()
        )

    def snippets_for_sessions(
        self,
        db: Session,
        *,
        account_id: Any,
        query: str,
        session_ids: Sequence[Any],
        filters: Optional[SessionSearchFilters] = None,
        max_per_session: int = 3,
        include_text: bool = True,
    ) -> Dict[str, List[RankedSnippet]]:
        """Keyword snippets for a named set of sessions.

        The ranking pass fetches its own snippets, but a fused answer cannot:
        the page it ends up showing is only known after the two candidate
        lists have been merged. This is the same window and the same headline
        as the ranking pass, over the sessions that actually made the page, so
        snippets are never generated for rows nobody will read.
        """
        normalized = normalize_query(query)
        wanted = [value for value in session_ids if value is not None]
        budget = max(0, min(int(max_per_session), MAX_SNIPPETS_PER_SESSION))
        if not normalized or not wanted or not budget:
            return {}
        tsquery = func.websearch_to_tsquery(SEARCH_CONFIG, normalized)
        return self._snippets_for_sessions(
            db,
            filters=filters,
            conditions=self._match_conditions(
                db=db,
                account_id=account_id,
                tsquery=tsquery,
                normalized=normalized,
                filters=filters,
            ),
            tsquery=tsquery,
            session_ids=wanted,
            max_per_session=budget,
            include_text=include_text,
        )

    @audited_search
    def search_vector_chunks(
        self,
        db: Session,
        *,
        account_id: Any,
        embedding: Sequence[float],
        embedding_model: str,
        filters: Optional[SessionSearchFilters] = None,
        limit: int = VECTOR_CANDIDATE_CHUNKS,
        min_similarity: float = MIN_SEMANTIC_SIMILARITY,
    ) -> List[VectorChunkHit]:
        """Return the chunks nearest to ``embedding``, nearest first.

        Two restrictions are not optional and are both in the query:

        ``embedding_model`` pins the candidates to vectors produced by the
        same model as the query vector. A corpus can legitimately hold
        vectors from more than one model (a provider change, a dimension
        change, a half finished re-embedding sweep), and a cosine distance
        between two models' spaces is a number with no meaning. A query
        therefore never scores across models: it sees the part of the corpus
        that speaks its own language and the degraded block says so.

        ``redaction_state`` is pinned to ``clear``, which is the only state
        the worker embeds. It matters after the fact too: a chunk withheld
        *after* it was embedded keeps its vector, and without this term a
        semantic query would still surface the row whose text was taken away.

        Args:
            db: Request scoped session.
            account_id: The caller's account, bound in the query.
            embedding: The query vector.
            embedding_model: Model identity of ``embedding``.
            filters: The same filter block the keyword pass uses.
            limit: Nearest neighbour depth.
            min_similarity: Cosine similarity floor a chunk must clear.

        Returns:
            Candidate chunks ordered by similarity, then by chunk id so the
            ordering is stable when two vectors are equally close.
        """
        if not embedding or not embedding_model:
            return []
        depth = max(1, min(int(limit), VECTOR_CANDIDATE_CHUNKS))
        # Filtered ANN: equality predicates are applied after the HNSW scan.
        # Raise ef_search to the requested depth so the window is at least as
        # large as the page we intend to return. Recall is still approximate.
        ef_search = max(depth, VECTOR_CANDIDATE_CHUNKS)
        db.execute(text(f"SET LOCAL hnsw.ef_search = {int(ef_search)}"))
        distance = SessionSearchDocument.embedding.cosine_distance(list(embedding))
        similarity = (literal(1.0) - distance).label("similarity")
        conditions = self._scoped_conditions(
            db=db, account_id=account_id, filters=filters
        )
        conditions.extend(
            [
                SessionSearchDocument.embedding.isnot(None),
                SessionSearchDocument.embedding_model == embedding_model,
                SessionSearchDocument.redaction_state == REDACTION_STATE_CLEAR,
                distance <= (1.0 - float(min_similarity)),
            ]
        )
        rows = db.execute(
            select(
                SessionSearchDocument.id.label("document_id"),
                SessionSearchDocument.runtime_session_id.label("runtime_session_id"),
                SessionSearchDocument.source_kind.label("source_kind"),
                SessionSearchDocument.source_id.label("source_id"),
                SessionSearchDocument.chunk_index.label("chunk_index"),
                SessionSearchDocument.occurred_at.label("occurred_at"),
                SessionSearchDocument.role.label("role"),
                SessionSearchDocument.redaction_state.label("redaction_state"),
                SessionSearchDocument.meta_data.label("meta_data"),
                similarity,
            )
            .where(*conditions)
            .order_by(distance.asc(), SessionSearchDocument.id.asc())
            .limit(depth)
        ).all()
        return [
            VectorChunkHit(
                document_id=row.document_id,
                runtime_session_id=row.runtime_session_id,
                source_kind=row.source_kind,
                source_id=row.source_id,
                chunk_index=int(row.chunk_index or 0),
                occurred_at=row.occurred_at,
                role=row.role,
                redaction_state=row.redaction_state,
                similarity=float(row.similarity or 0.0),
                meta_data=row.meta_data,
            )
            for row in rows
        ]

    def snippet_text_for_documents(
        self,
        db: Session,
        *,
        account_id: Any,
        withhold_gateway_cost: bool = False,
        document_ids: Sequence[Any],
        query: str,
    ) -> Dict[str, Optional[str]]:
        """Headline text for named chunks, keyed by chunk id as text.

        This is how a semantically matched chunk gets something to show. The
        same ``ts_headline`` call is used as for a keyword snippet, so a chunk
        that happens to carry a query term still gets it marked, and a chunk
        that carries none gets its opening words. Withheld text is the empty
        string in the projection, the same rule as everywhere else in this
        module: the stored body never leaves the database.
        """
        normalized = normalize_query(query)
        wanted = [value for value in document_ids if value is not None]
        if not normalized or not wanted:
            return {}
        tsquery = func.websearch_to_tsquery(SEARCH_CONFIG, normalized)
        returnable = SessionSearchDocument.redaction_state.in_(
            TEXT_RETURNABLE_REDACTION_STATES
        )
        guarded_content = case(
            (returnable, _reader_content(withhold_gateway_cost)),
            else_="",
        )
        rows = db.execute(
            select(
                SessionSearchDocument.id.label("document_id"),
                SessionSearchDocument.redaction_state.label("redaction_state"),
                func.ts_headline(
                    SEARCH_CONFIG, guarded_content, tsquery, HEADLINE_OPTIONS
                ).label("snippet"),
            ).where(
                and_(
                    SessionSearchDocument.account_id == account_id,
                    *search_document_conditions(db, account_id),
                ),
                SessionSearchDocument.id.in_(wanted),
            )
        ).all()
        return {
            str(row.document_id): (
                row.snippet
                if row.redaction_state in TEXT_RETURNABLE_REDACTION_STATES
                else None
            )
            for row in rows
        }

    def session_identities(
        self, db: Session, *, account_id: Any, session_ids: Sequence[Any]
    ) -> Dict[str, SessionIdentity]:
        """Identity columns for named sessions, keyed by session id as text.

        The keyword pass joins these columns while it ranks. The vector pass
        answers in chunks, so the sessions it found need them looked up, and
        the lookup is account scoped for the same reason every other read
        here is: a session id from another account must resolve to nothing.
        """
        from .agent_settings import private_aliases

        wanted = [value for value in session_ids if value is not None]
        if not wanted:
            return {}
        rows = db.execute(
            select(
                RuntimeSession.id,
                RuntimeSession.session_source_type,
                RuntimeSession.session_source_id,
                RuntimeSession.session_reference,
                RuntimeSession.title,
                RuntimeSession.started_at,
                RuntimeSession.last_activity_at,
            ).where(
                RuntimeSession.account_id == account_id,
                ordinary_session_id(RuntimeSession.id, account_id),
                RuntimeSession.id.in_(wanted),
                *(
                    RuntimeSession.id.notin_(hidden)
                    for hidden in private_aliases(db, account_id)
                ),
            )
        ).all()
        return {
            str(row.id): SessionIdentity(
                runtime_session_id=row.id,
                session_source_type=row.session_source_type,
                session_source_id=row.session_source_id,
                session_reference=row.session_reference,
                title=row.title,
                started_at=row.started_at,
                last_activity_at=row.last_activity_at,
            )
            for row in rows
        }

    def embedding_coverage(
        self,
        db: Session,
        *,
        account_id: Any,
        embedding_model: str,
        source_kinds: Optional[Sequence[str]] = None,
    ) -> EmbeddingCoverage:
        """What one account's corpus can answer with vectors of one model.

        One statement, four conditional aggregates, because a search should
        not pay four round trips to be able to say why its semantic half
        returned little. The counts are what turn "no semantic results" into
        one of "nothing is embedded", "everything is embedded with a
        different model" or "the backfill has not got there yet".

        ``source_kinds`` is the account's embedding scope, applied only to the
        ``waiting`` aggregate. A transcript chunk an account has chosen not
        to embed is not backlog, so it must not keep the search's backfill
        marker permanently on. ``None`` means every kind, matching
        ``source_kinds_for_scope("full")``.
        """
        embedded = SessionSearchDocument.embedding.isnot(None)
        same_model = and_(
            embedded, SessionSearchDocument.embedding_model == embedding_model
        )
        waiting = and_(
            SessionSearchDocument.embedding.is_(None),
            SessionSearchDocument.redaction_state == REDACTION_STATE_CLEAR,
            SessionSearchDocument.content != "",
        )
        if source_kinds is not None:
            waiting = and_(
                waiting, SessionSearchDocument.source_kind.in_(list(source_kinds))
            )
        row = db.execute(
            select(
                func.count(SessionSearchDocument.id).filter(embedded).label("vectors"),
                func.count(SessionSearchDocument.id)
                .filter(same_model)
                .label("model_vectors"),
                func.count(SessionSearchDocument.id).filter(waiting).label("pending"),
                func.max(SessionSearchDocument.occurred_at)
                .filter(same_model)
                .label("embedded_through"),
            ).where(
                and_(
                    SessionSearchDocument.account_id == account_id,
                    *search_document_conditions(db, account_id),
                )
            )
        ).one()
        return EmbeddingCoverage(
            vectors=int(row.vectors or 0),
            model_vectors=int(row.model_vectors or 0),
            pending=int(row.pending or 0),
            embedded_through=(
                row.embedded_through
                if isinstance(row.embedded_through, datetime)
                else None
            ),
        )

    def session_embedding_state(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        preferred_model: Optional[str] = None,
    ) -> SessionEmbeddingState:
        """What one session holds, and the model its comparison will run in.

        The model is chosen rather than assumed. ``preferred_model`` (the
        account's current embedding model) wins when this session actually has
        vectors from it, because comparing in the space the rest of the corpus
        is being written in is what finds neighbours. When it does not, the
        model that produced most of this session's vectors is used instead, so
        a session embedded before a provider change can still be compared with
        its own contemporaries rather than answering with nothing. Ties break
        on the model identity, so the choice is the same on every request.
        """
        scope = [
            and_(
                SessionSearchDocument.account_id == account_id,
                *search_document_conditions(db, account_id),
            ),
            SessionSearchDocument.runtime_session_id == runtime_session_id,
        ]
        totals = db.execute(
            select(
                func.count(SessionSearchDocument.id).label("chunks"),
                func.count(SessionSearchDocument.id)
                .filter(SessionSearchDocument.embedding.isnot(None))
                .label("embedded"),
                func.count(SessionSearchDocument.id)
                .filter(
                    and_(
                        SessionSearchDocument.embedding.is_(None),
                        SessionSearchDocument.redaction_state == REDACTION_STATE_CLEAR,
                        SessionSearchDocument.content != "",
                    )
                )
                .label("pending"),
            ).where(*scope)
        ).one()

        model_rows = db.execute(
            select(
                SessionSearchDocument.embedding_model.label("model_identity"),
                func.count(SessionSearchDocument.id).label("chunks"),
            )
            .where(
                *scope,
                SessionSearchDocument.embedding.isnot(None),
                SessionSearchDocument.embedding_model.isnot(None),
            )
            .group_by(SessionSearchDocument.embedding_model)
            .order_by(
                func.count(SessionSearchDocument.id).desc(),
                SessionSearchDocument.embedding_model.asc(),
            )
        ).all()

        by_model = {str(row.model_identity): int(row.chunks or 0) for row in model_rows}
        chosen: Optional[str] = None
        if preferred_model and by_model.get(preferred_model):
            chosen = preferred_model
        elif model_rows:
            chosen = str(model_rows[0].model_identity)
        return SessionEmbeddingState(
            chunks=int(totals.chunks or 0),
            embedded=int(totals.embedded or 0),
            pending=int(totals.pending or 0),
            model_identity=chosen,
            model_chunks=by_model.get(chosen or "", 0),
            models=len(by_model),
        )

    @audited_search
    def session_probe_chunks(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        embedding_model: str,
        limit: int = SIMILAR_PROBE_CHUNKS,
    ) -> List[ProbeChunk]:
        """Read the chunks that will represent one session, spread over it.

        The sample is taken at an even stride through the session in time
        order rather than from its head, so a long session is represented by
        its beginning, middle and end. Reading every chunk instead is not an
        option worth having: a thousand chunk session is a megabyte of vectors
        per request, and the extra probes buy less than the stride costs.

        The bias this creates is stated rather than hidden: a session whose
        one distinctive passage falls between two stride positions is
        compared without it, so a similar session can be missed. The caller
        publishes how many chunks of how many were used.
        """
        budget = max(1, min(int(limit), SIMILAR_PROBE_CHUNKS))
        conditions = [
            and_(
                SessionSearchDocument.account_id == account_id,
                *search_document_conditions(db, account_id),
            ),
            SessionSearchDocument.runtime_session_id == runtime_session_id,
            SessionSearchDocument.embedding.isnot(None),
            SessionSearchDocument.embedding_model == embedding_model,
            SessionSearchDocument.redaction_state == REDACTION_STATE_CLEAR,
        ]
        available = int(
            db.execute(
                select(func.count(SessionSearchDocument.id)).where(*conditions)
            ).scalar()
            or 0
        )
        if not available:
            return []
        stride = max(1, -(-available // budget))  # ceiling division

        ordered = (
            select(
                SessionSearchDocument.id.label("document_id"),
                SessionSearchDocument.source_kind.label("source_kind"),
                SessionSearchDocument.source_id.label("source_id"),
                SessionSearchDocument.chunk_index.label("chunk_index"),
                SessionSearchDocument.occurred_at.label("occurred_at"),
                SessionSearchDocument.role.label("role"),
                SessionSearchDocument.embedding.label("embedding"),
                SessionSearchDocument.embedding_model.label("embedding_model"),
                (
                    func.row_number().over(
                        order_by=(
                            SessionSearchDocument.occurred_at.asc(),
                            SessionSearchDocument.chunk_index.asc(),
                            SessionSearchDocument.id.asc(),
                        )
                    )
                    - 1
                ).label("position"),
            )
            .where(*conditions)
            .subquery()
        )
        rows = db.execute(
            select(ordered)
            .where(ordered.c.position % stride == 0)
            .order_by(ordered.c.position.asc())
            .limit(budget)
        ).all()
        return [
            ProbeChunk(
                document_id=row.document_id,
                source_kind=row.source_kind,
                source_id=row.source_id,
                chunk_index=int(row.chunk_index or 0),
                occurred_at=row.occurred_at,
                role=row.role,
                embedding_model=str(row.embedding_model),
                embedding=[float(value) for value in (row.embedding or [])],
            )
            for row in rows
        ]

    @audited_search
    def similar_chunks(
        self,
        db: Session,
        *,
        account_id: Any,
        probes: Sequence[ProbeChunk],
        exclude_session_id: Any,
        owner_user_id: UUID | None = None,
        neighbours_per_probe: int = SIMILAR_NEIGHBOURS_PER_PROBE,
        min_similarity: float = MIN_SIMILAR_SIMILARITY,
        start_date: Optional[datetime] = None,
    ) -> List[SimilarChunkHit]:
        """Nearest neighbours of a session's probe chunks, in other sessions.

        Every restriction that makes the answer legitimate is in the SQL, not
        in the caller:

        * ``account_id`` bounds the search to the caller's own corpus;
        * ``exclude_session_id`` removes the session being viewed, which would
          otherwise be its own nearest neighbour in every position;
        * ``embedding_model`` pins each probe to vectors of its own model,
          because a cosine distance between two models' spaces is not a
          similarity;
        * ``redaction_state`` is pinned to ``clear``, so a chunk withheld
          after it was embedded cannot answer with the text it no longer has.

        One statement, one branch per probe, each with its own index scan and
        its own depth, unioned. The alternative (one round trip per probe)
        multiplies latency by the probe count for the same rows.

        Returns:
            Chunk pairs ordered by similarity, then by chunk id so two equally
            close neighbours come back in the same order every time.
        """
        usable = [
            probe for probe in probes if probe.embedding and probe.embedding_model
        ]
        if not usable:
            return []
        depth = max(1, min(int(neighbours_per_probe), SIMILAR_NEIGHBOURS_PER_PROBE))
        floor = float(min_similarity)

        scope_conditions = search_document_conditions(db, account_id)
        if owner_user_id is not None:
            scope_conditions.append(
                SessionSearchDocument.runtime_session_id.in_(
                    _owned_sessions(str(account_id), owner_user_id)
                )
            )
        branches = []
        for probe in usable:
            distance = SessionSearchDocument.embedding.cosine_distance(
                list(probe.embedding)
            )
            conditions = [
                and_(
                    SessionSearchDocument.account_id == account_id,
                    *scope_conditions,
                ),
                SessionSearchDocument.runtime_session_id != exclude_session_id,
                SessionSearchDocument.embedding.isnot(None),
                SessionSearchDocument.embedding_model == probe.embedding_model,
                SessionSearchDocument.redaction_state == REDACTION_STATE_CLEAR,
                distance <= (1.0 - floor),
            ]
            if start_date is not None:
                conditions.append(SessionSearchDocument.occurred_at >= start_date)
            branches.append(
                select(
                    SessionSearchDocument.id.label("document_id"),
                    SessionSearchDocument.runtime_session_id.label(
                        "runtime_session_id"
                    ),
                    SessionSearchDocument.source_kind.label("source_kind"),
                    SessionSearchDocument.source_id.label("source_id"),
                    SessionSearchDocument.chunk_index.label("chunk_index"),
                    SessionSearchDocument.occurred_at.label("occurred_at"),
                    SessionSearchDocument.role.label("role"),
                    SessionSearchDocument.redaction_state.label("redaction_state"),
                    (literal(1.0) - distance).label("similarity"),
                    literal(str(probe.document_id)).label("probe_document_id"),
                )
                .where(*conditions)
                .order_by(distance.asc(), SessionSearchDocument.id.asc())
                .limit(depth)
            )

        statement = branches[0] if len(branches) == 1 else union_all(*branches)
        rows = db.execute(statement).all()
        hits = [
            SimilarChunkHit(
                document_id=row.document_id,
                runtime_session_id=row.runtime_session_id,
                source_kind=row.source_kind,
                source_id=row.source_id,
                chunk_index=int(row.chunk_index or 0),
                occurred_at=row.occurred_at,
                role=row.role,
                redaction_state=row.redaction_state,
                similarity=float(row.similarity or 0.0),
                probe_document_id=row.probe_document_id,
            )
            for row in rows
        ]
        hits.sort(key=lambda hit: (-hit.similarity, str(hit.document_id)))
        return hits

    def chunk_previews(
        self,
        db: Session,
        *,
        account_id: Any,
        withhold_gateway_cost: bool = False,
        document_ids: Sequence[Any],
        max_chars: int = SIMILAR_PREVIEW_CHARS,
    ) -> Dict[str, Optional[str]]:
        """Opening text of named chunks, keyed by chunk id as text.

        A similarity search has no query terms, so there is nothing for
        ``ts_headline`` to mark and the honest preview is the start of the
        chunk. The truncation happens in the projection, so a chunk longer
        than the preview never travels, and a chunk whose redaction state
        forbids text resolves to nothing at all rather than to a prefix of it.
        """
        wanted = [value for value in document_ids if value is not None]
        if not wanted:
            return {}
        width = max(1, int(max_chars))
        returnable = SessionSearchDocument.redaction_state.in_(
            TEXT_RETURNABLE_REDACTION_STATES
        )
        rows = db.execute(
            select(
                SessionSearchDocument.id.label("document_id"),
                SessionSearchDocument.redaction_state.label("redaction_state"),
                case(
                    (
                        returnable,
                        func.left(_reader_content(withhold_gateway_cost), width),
                    ),
                    else_=null(),
                ).label("preview"),
            ).where(
                and_(
                    SessionSearchDocument.account_id == account_id,
                    *search_document_conditions(db, account_id),
                ),
                SessionSearchDocument.id.in_(wanted),
            )
        ).all()
        return {
            str(row.document_id): (
                row.preview
                if row.redaction_state in TEXT_RETURNABLE_REDACTION_STATES
                else None
            )
            for row in rows
        }

    def count_for_session(
        self, db: Session, *, account_id: Any, runtime_session_id: Any
    ) -> int:
        """Return how many chunks one session holds inside one account."""
        return int(
            db.query(func.count(SessionSearchDocument.id))
            .filter(
                and_(
                    SessionSearchDocument.account_id == account_id,
                    *search_document_conditions(db, account_id),
                ),
                SessionSearchDocument.runtime_session_id == runtime_session_id,
            )
            .scalar()
            or 0
        )

    # ------------------------------------------------------------------
    # Embedding queue
    #
    # The corpus is written by the request path and embedded by a worker.
    # Everything below is the worker's half: which chunks it is allowed to
    # take, how it takes them exactly once, and how a vector gets written
    # back with the identity of whatever produced it.
    # ------------------------------------------------------------------

    def held_runtime_session_ids(self, db: Session, *, account_id: Any) -> set[str]:
        """Sessions frozen by an active legal hold, for this account.

        A session is held when ``runtime_session.legal_hold`` is true, or
        when any of its metered gateway rows belongs to a flow execution
        under hold. The column is the stronger check (issue #650); the
        execution path covers sessions whose hold was recorded only on the
        flow.

        Evaluated as a set rather than a join in the claim query because the
        common case is an empty set, and an empty set costs one cheap index
        lookup instead of a correlated subquery per candidate chunk.
        """
        held: set[str] = {
            str(value)
            for value in db.execute(
                select(RuntimeSession.id).where(
                    RuntimeSession.account_id == account_id,
                    RuntimeSession.legal_hold.is_(True),
                )
            ).scalars()
            if value is not None
        }
        held_executions = select(FlowExecution.id).where(
            FlowExecution.legal_hold.is_(True),
            FlowExecution.flow_id.in_(
                select(Flow.id).where(Flow.account_id == account_id)
            ),
        )
        rows = db.execute(
            select(ApiUsage.runtime_session_id)
            .where(
                ApiUsage.account_id == account_id,
                ApiUsage.runtime_session_id.isnot(None),
                ApiUsage.flow_execution_id.in_(held_executions),
            )
            .distinct()
        ).scalars()
        held.update(str(value) for value in rows if value is not None)
        return held

    def _stale_claim_cutoff(self, now: Optional[datetime] = None) -> datetime:
        """When an ``in_progress`` claim is old enough to reclaim.

        The window is twice the provider timeout plus a 30s margin, so a
        live call cannot be stolen by another worker, but a daemon-thread
        death or unexpected exception cannot strand the batch forever.
        Compared as naive UTC to match ``Base.updated_at``.
        """
        timeout = float(getattr(settings, "session_embedding_timeout_seconds", 30.0))
        window = timedelta(seconds=max(1.0, (2.0 * timeout) + 30.0))
        stamp = now or datetime.now(UTC)
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(UTC).replace(tzinfo=None)
        return stamp - window

    def _embeddable_filters(
        self,
        *,
        account_id: Any,
        now: Optional[datetime] = None,
        source_kinds: Optional[Sequence[str]] = None,
    ) -> list[Any]:
        """Conditions every embeddable chunk must satisfy.

        Only ``clear`` chunks qualify. A redacted chunk has had a credential
        masked and a metadata-only chunk never captured content at all;
        embedding either would put a vector of the mask, or of a descriptor,
        into a corpus that a semantic query then treats as the real thing.

        ``pending`` rows are always claimable. ``in_progress`` rows whose
        ``updated_at`` is older than the reclaim window are claimable too,
        so a worker crash between the claim commit and store cannot hide
        the backlog from the pending count or from the next run.

        ``source_kinds`` narrows the corpus to the kinds the account's
        embedding scope admits; ``None`` means every kind. Narrowing is a
        filter on the claim rather than a state written onto the rows, so
        widening the scope later needs no sweep: the chunks were pending all
        along and the next pass sees them.
        """
        stale_before = self._stale_claim_cutoff(now)
        claimable_state = or_(
            SessionSearchDocument.embedding_state == EMBEDDING_STATE_PENDING,
            and_(
                SessionSearchDocument.embedding_state == EMBEDDING_STATE_IN_PROGRESS,
                SessionSearchDocument.updated_at < stale_before,
            ),
        )
        filters = [
            SessionSearchDocument.account_id == account_id,
            ordinary_session_id(SessionSearchDocument.runtime_session_id, account_id),
            claimable_state,
            SessionSearchDocument.redaction_state == REDACTION_STATE_CLEAR,
            SessionSearchDocument.embedding.is_(None),
            SessionSearchDocument.content != "",
        ]
        if source_kinds is not None:
            filters.append(SessionSearchDocument.source_kind.in_(list(source_kinds)))
        return filters

    def count_pending_embeddings(
        self,
        db: Session,
        *,
        account_id: Any,
        excluded_session_ids: Optional[Iterable[Any]] = None,
        now: Optional[datetime] = None,
        source_kinds: Optional[Sequence[str]] = None,
    ) -> int:
        """How many chunks this account still has waiting for a vector.

        ``source_kinds`` is the account's embedding scope: a transcript chunk
        an account has chosen not to embed is not backlog, so it is not
        counted as pending either.
        """
        stmt = db.query(func.count(SessionSearchDocument.id)).filter(
            *self._embeddable_filters(
                account_id=account_id, now=now, source_kinds=source_kinds
            )
        )
        excluded = [str(value) for value in (excluded_session_ids or [])]
        if excluded:
            stmt = stmt.filter(
                SessionSearchDocument.runtime_session_id.notin_(excluded)
            )
        return int(stmt.scalar() or 0)

    def claim_pending_chunks(
        self,
        db: Session,
        *,
        account_id: Any,
        limit: int,
        excluded_session_ids: Optional[Iterable[Any]] = None,
        now: Optional[datetime] = None,
        source_kinds: Optional[Sequence[str]] = None,
        commit: bool = False,
    ) -> List[SessionSearchDocument]:
        """Claim the oldest waiting chunks of one session, oldest first.

        A batch never spans sessions. One batch produces one purpose tagged
        usage row, and a row that covered several sessions could not be
        attributed to any of them honestly; keeping the batch inside one
        session is what lets the spend be named and then excluded from that
        session's rollup.

        Claiming moves the rows to ``in_progress`` and commits, so a provider
        call that takes seconds does not hold row locks for its duration and
        a second worker skips these rows instead of waiting behind them.
        A claim left ``in_progress`` past the reclaim window is treated as
        pending again, so a restart cannot strand the batch.

        ``source_kinds`` carries the account's embedding scope into the
        claim, which is the only place the scope is enforced: rows outside it
        are never claimed, so they are never sent to a provider and never
        cost anything.
        """
        if limit <= 0:
            return []
        excluded = [str(value) for value in (excluded_session_ids or [])]
        filters = self._embeddable_filters(
            account_id=account_id, now=now, source_kinds=source_kinds
        )

        oldest_stmt = db.query(SessionSearchDocument.runtime_session_id).filter(
            *filters
        )
        if excluded:
            oldest_stmt = oldest_stmt.filter(
                SessionSearchDocument.runtime_session_id.notin_(excluded)
            )
        oldest = (
            oldest_stmt.order_by(
                SessionSearchDocument.occurred_at.asc(),
                SessionSearchDocument.chunk_index.asc(),
            )
            .limit(1)
            .first()
        )
        if oldest is None:
            return []
        runtime_session_id = oldest[0]

        claimed = (
            db.query(SessionSearchDocument)
            .filter(
                *filters,
                SessionSearchDocument.runtime_session_id == runtime_session_id,
            )
            .order_by(
                SessionSearchDocument.occurred_at.asc(),
                SessionSearchDocument.chunk_index.asc(),
            )
            .limit(limit)
            .with_for_update(skip_locked=True)
            .all()
        )
        for row in claimed:
            row.embedding_state = EMBEDDING_STATE_IN_PROGRESS
            row.embedding_attempts = int(row.embedding_attempts or 0) + 1
        db.flush()
        if commit:
            db.commit()
            for row in claimed:
                db.refresh(row)
        return claimed

    def store_embeddings(
        self,
        db: Session,
        *,
        vectors: Sequence[Tuple[SessionSearchDocument, Sequence[float]]],
        model_identity: str,
        now: Optional[datetime] = None,
        commit: bool = False,
    ) -> int:
        """Write vectors back with the identity of the model that made them."""
        stamp = now or datetime.now(UTC)
        written = 0
        for row, vector in vectors:
            row.embedding = list(vector)
            row.embedding_model = model_identity
            row.embedded_at = stamp
            row.embedding_state = EMBEDDING_STATE_EMBEDDED
            written += 1
        db.flush()
        if commit:
            db.commit()
        return written

    def release_claim(
        self,
        db: Session,
        *,
        chunks: Sequence[SessionSearchDocument],
        max_attempts: int,
        commit: bool = False,
    ) -> int:
        """Return unembedded chunks to the queue, or retire the hopeless ones.

        A chunk the provider has already refused ``max_attempts`` times goes
        to ``failed`` instead of back to ``pending``: the alternative is one
        poison chunk at the head of the oldest-first queue starving every
        chunk behind it.
        """
        released = 0
        for row in chunks:
            if row.embedding_state != EMBEDDING_STATE_IN_PROGRESS:
                continue
            if int(row.embedding_attempts or 0) >= max_attempts:
                row.embedding_state = EMBEDDING_STATE_FAILED
            else:
                row.embedding_state = EMBEDDING_STATE_PENDING
            released += 1
        db.flush()
        if commit:
            db.commit()
        return released

    def count_embedded_for_account(self, db: Session, *, account_id: Any) -> int:
        """How many chunks of one account carry a vector."""
        return int(
            db.query(func.count(SessionSearchDocument.id))
            .filter(
                SessionSearchDocument.account_id == account_id,
                SessionSearchDocument.embedding.isnot(None),
            )
            .scalar()
            or 0
        )

    def artifact_excerpts(
        self,
        db: Session,
        *,
        account_id: Any,
        artifact_ids: Sequence[Any],
        query: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Tuple[str, Optional[float]]]:
        """Best matching chunk of each artifact as a highlighted excerpt.

        Used by the account artifact search (#1086). Only chunks in
        :data:`TEXT_RETURNABLE_REDACTION_STATES` are read, so a withheld
        chunk never produces an excerpt; chunk text was already redacted
        when it was indexed.

        Args:
            db: Database session.
            account_id: Account the caller is allowed to read.
            artifact_ids: Artifacts of the current page.
            query: Raw search text, parsed with ``websearch_to_tsquery``.
            headers: ``artifact_id -> header`` as the indexer wrote it at the
                top of the first chunk (kind, name, tool and label lines).
                A chunk that starts with exactly that text has it removed, so
                the excerpt shows the artifact's own text. The match is on
                the whole header string, never on line prefixes, so body
                lines that look like metadata are kept.

        Returns:
            ``artifact_id -> (headline, cue_start)``. The headline marks hits
            with :data:`EXCERPT_START` and :data:`EXCERPT_STOP`. Artifacts
            without a matching returnable chunk, or whose only text is the
            metadata header, are absent.
        """
        normalized = normalize_query(query)
        ids = [str(value) for value in artifact_ids]
        if not normalized or not ids:
            return {}
        tsquery = func.websearch_to_tsquery(SEARCH_CONFIG, normalized)
        ranked = (
            select(
                SessionSearchDocument.source_id,
                SessionSearchDocument.content,
                SessionSearchDocument.meta_data,
                func.row_number()
                .over(
                    partition_by=SessionSearchDocument.source_id,
                    order_by=(
                        func.ts_rank_cd(
                            SessionSearchDocument.search_vector, tsquery
                        ).desc(),
                        SessionSearchDocument.chunk_index.asc(),
                    ),
                )
                .label("position"),
            )
            .where(
                SessionSearchDocument.account_id == account_id,
                *search_document_conditions(db, account_id),
                SessionSearchDocument.source_kind == SOURCE_KIND_ARTIFACT,
                SessionSearchDocument.source_id.in_(ids),
                SessionSearchDocument.redaction_state.in_(
                    TEXT_RETURNABLE_REDACTION_STATES
                ),
                SessionSearchDocument.search_vector.op("@@")(tsquery),
            )
            .subquery()
        )
        best = db.execute(
            select(ranked.c.source_id, ranked.c.content, ranked.c.meta_data).where(
                ranked.c.position == 1
            )
        ).all()
        if not best:
            return {}
        bodies: List[str] = []
        for source_id, content, _meta in best:
            text_value = content or ""
            header = (headers or {}).get(str(source_id))
            if header and text_value.startswith(header):
                text_value = text_value[len(header) :].lstrip("\n")
            bodies.append(text_value)
        texts = (
            func.unnest(cast(bodies, ARRAY(Text)))
            .table_valued("value", with_ordinality="position")
            .render_derived(name="excerpt_body")
        )
        headlines = db.execute(
            select(
                texts.c.position,
                func.ts_headline(
                    SEARCH_CONFIG, texts.c.value, tsquery, EXCERPT_HEADLINE_OPTIONS
                ),
            )
        ).all()
        by_position = {int(position): headline for position, headline in headlines}
        rows = [
            (source_id, by_position.get(index + 1), meta)
            for index, (source_id, _content, meta) in enumerate(best)
        ]
        out: Dict[str, Tuple[str, Optional[float]]] = {}
        for source_id, headline, meta in rows:
            if not (headline or "").strip():
                continue
            cue = (meta or {}).get("cue_start")
            out[str(source_id)] = (
                headline or "",
                float(cue) if isinstance(cue, (int, float)) else None,
            )
        return out
