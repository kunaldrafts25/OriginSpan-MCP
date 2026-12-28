"""Scoped retrieval: bounded SQL pages, streaming local cosine, native pgvector.

Legacy HNSW tables are physically scoped by project/application/snapshot.
Explicit scoped-exact mode uses static tables and a materialized scope before
ranking; it does not use a global approximate index.
"""
from __future__ import annotations
import hashlib
import heapq
import json
import math
from sqlalchemy import select, text
from .catalog import chunks
from .queue_backend import LEGACY_QUEUE, SCOPED_QUEUE

RRF_K = 60
CHANNEL_ORDER = ("exact_alias", "full_text", "neural", "reviewed_vocabulary")
CHANNEL_WEIGHTS = {
    "exact_alias": 1.5,
    "full_text": 1.0,
    "neural": 1.0,
    "reviewed_vocabulary": 1.5,
}


class _DescStr:
    """Reverse-ordered string key so a min-heap keeps lexicographically smaller IDs on score ties."""

    __slots__ = ("value",)

    def __init__(self, value: str):
        self.value = value

    def __lt__(self, other: _DescStr) -> bool:
        return self.value > other.value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _DescStr) and self.value == other.value


def fuse_candidates(
    channels: dict[str, list[str]],
    *,
    mode: str = "hybrid",
    files_by_id: dict[str, str] | None = None,
    channel_states: dict[str, str] | None = None,
    k: int = RRF_K,
) -> dict:
    """Fuse ranked candidate lists with Reciprocal Rank Fusion and optional file diversification.

    Returns deterministic scores, per-channel provenance, pre/post-diversification ranks,
    and a public retrieval summary that never includes raw file paths or internal payloads.
    """
    states = dict(channel_states or {})
    ordered_channels = list(CHANNEL_ORDER) + sorted(
        ch for ch in (set(channels) | set(states)) if ch not in CHANNEL_ORDER
    )

    scores: dict[str, float] = {}
    provenance: dict[str, list[dict]] = {}
    channel_summary: dict[str, dict] = {}

    for channel in ordered_channels:
        weight = float(CHANNEL_WEIGHTS.get(channel, 1.0))
        raw_ids = channels.get(channel)
        deduped = list(dict.fromkeys(raw_ids)) if raw_ids else []
        if deduped:
            status = "active"
            for rank, cid in enumerate(deduped, 1):
                contribution = weight / (k + rank)
                scores[cid] = scores.get(cid, 0.0) + contribution
                provenance.setdefault(cid, []).append(
                    {
                        "channel": channel,
                        "rank": rank,
                        "weight": weight,
                        "contribution": contribution,
                    }
                )
        else:
            status = states.get(channel, "empty" if channel in channels else "not_requested")
        channel_summary[channel] = {
            "status": status,
            "weight": weight,
            "candidate_count": len(deduped),
        }

    pre_ordered = sorted(scores, key=lambda cid: (-scores[cid], cid))
    pre_ranks = {cid: idx for idx, cid in enumerate(pre_ordered, 1)}

    applied = False
    strategy = "none"
    group_count = 0
    if mode == "hybrid" and files_by_id is not None:
        groups: dict[str, list[str]] = {}
        for cid in pre_ordered:
            if cid in files_by_id:
                groups.setdefault(files_by_id[cid], []).append(cid)
        ordered = [
            value
            for level in range(max((len(v) for v in groups.values()), default=0))
            for values in groups.values()
            for value in values[level : level + 1]
        ]
        applied = True
        strategy = "round_robin_file"
        group_count = len(groups)
    else:
        ordered = list(pre_ordered)

    ranks = {
        cid: {
            "rank": idx,
            "pre_diversification_rank": pre_ranks[cid],
        }
        for idx, cid in enumerate(ordered, 1)
    }
    reordered_count = sum(
        1 for cid, info in ranks.items() if info["rank"] != info["pre_diversification_rank"]
    )

    summary = {
        "mode": mode,
        "fusion": {
            "method": "reciprocal_rank_fusion",
            "k": k,
            "tie_breaker": "candidate_id_asc",
        },
        "channels": channel_summary,
        "diversification": {
            "applied": applied,
            "strategy": strategy,
            "group_count": group_count,
            "reordered_count": reordered_count,
        },
    }

    return {
        "ordered": ordered,
        "scores": scores,
        "provenance": provenance,
        "ranks": ranks,
        "summary": summary,
    }


class Retrieval:
    def __init__(self, catalog, pgvector=False, *, scoped=None):
        self.catalog = catalog
        self.pgvector = pgvector and catalog.engine.dialect.name == "postgresql"
        self.scoped = scoped
        if scoped is not None and not self.pgvector:
            raise ValueError("Scoped native retrieval requires PostgreSQL and enabled pgvector")

    @property
    def backend(self):
        if self.scoped is not None:
            return SCOPED_QUEUE
        return "pgvector-hnsw" if self.pgvector else "streaming-local-exact"

    @property
    def queue_backend(self):
        return SCOPED_QUEUE if self.scoped is not None else LEGACY_QUEUE

    @staticmethod
    def table(project, app, job):
        return "d3_vec_" + hashlib.sha256((project + "\0" + app + "\0" + job).encode()).hexdigest()[:32]

    def initialize_native(self, project, app, job, dimensions):
        if self.scoped is not None:
            raise ValueError("Scoped native mode must use fenced static vector operations")
        if not self.pgvector:
            return
        table = self.table(project, app, job)
        if not 1 <= dimensions <= 2000:
            raise ValueError("Embedding dimensions are outside the supported native-index range")
        with self.catalog.engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"),dict(scope=table))
            if not conn.execute(text("SELECT 1 FROM pg_extension WHERE extname='vector'")).scalar():
                raise ValueError("pgvector is not installed; provision CREATE EXTENSION vector as the database owner")
            conn.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{table}" (id varchar(100) PRIMARY KEY, embedding vector({int(dimensions)}) NOT NULL)')

    def put_native(self, conn, project, app, job, id_, vector):
        if self.scoped is not None:
            raise ValueError("Scoped native mode must use fenced static vector operations")
        if self.pgvector:
            table = self.table(project, app, job)
            conn.execute(text(f'INSERT INTO "{table}" (id,embedding) VALUES (:id,CAST(:v AS vector)) ON CONFLICT(id) DO UPDATE SET embedding=EXCLUDED.embedding'),
                         dict(id=id_, v=json.dumps(vector)))

    def build_native(self, project, app, job):
        if self.scoped is not None:
            raise ValueError("Scoped native mode must use fenced static vector operations")
        if self.pgvector:
            table = self.table(project, app, job)
            with self.catalog.engine.begin() as conn:
                if conn.execute(text("SELECT to_regclass(:table)"),dict(table=table)).scalar():
                    conn.exec_driver_sql(f'CREATE INDEX IF NOT EXISTS "{table}_hnsw" ON "{table}" USING hnsw (embedding vector_cosine_ops)')

    def vectors(self, project, app, job, query, limit=150, *, profile=None):
        if self.scoped is not None:
            return self.scoped.vectors(project, app, job, profile, query, limit)
        if not query or any(not math.isfinite(float(v)) for v in query):
            raise ValueError("Embedding query contains invalid values")
        if self.pgvector:
            table = self.table(project, app, job)
            with self.catalog.engine.connect() as conn:
                if not conn.execute(text("SELECT to_regclass(:table)"),dict(table=table)).scalar():
                    return []
                conn.execute(text("SET LOCAL statement_timeout='10s'"))
                return list(conn.execute(text(f'SELECT id FROM "{table}" ORDER BY embedding <=> CAST(:q AS vector), id ASC LIMIT :n'),
                                         dict(q=json.dumps(query), n=limit)).scalars())
        # Local compatibility fallback has bounded memory, not bounded runtime.
        # Production shared deployment uses native indexes, never this O(N) path.
        norm = math.sqrt(sum(float(v)**2 for v in query)) or 1
        best = []
        with self.catalog.engine.connect() as conn:
            stream = conn.execution_options(stream_results=True, yield_per=256).execute(select(chunks.c.id, chunks.c.vector).where(
                self.catalog.scope(chunks, project, app, job), chunks.c.vector.is_not(None)))
            for id_, raw in stream:
                vector = json.loads(raw)
                if len(vector) != len(query):
                    raise ValueError("Index/model vector dimensions disagree; rebuild this analysis")
                score = sum(float(a)*float(b) for a,b in zip(query,vector))/(norm*(math.sqrt(sum(float(v)**2 for v in vector)) or 1))
                item = (score, _DescStr(id_))
                if len(best) < limit:
                    heapq.heappush(best, item)
                elif item > best[0]:
                    heapq.heapreplace(best, item)
        return [key.value for _, key in sorted(best, reverse=True)]
