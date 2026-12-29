"""Postgres document store: schema with row-level security, ingestion, hybrid search.

Access control lives in the database, not in the application:

  * the gateway connects as `rag_app` (SELECT only, NOBYPASSRLS)
  * per transaction it sets `app.user_id`; nothing else (not the clearance, not the groups)
  * the RLS policy looks the user up in `app_users` and compares clearance and groups

So a bug in the Python query code (a forgotten WHERE clause, a prompt-injected filter, a new
endpoint) cannot return documents the user may not read. If `app.user_id` is not set, the
policy matches nothing: fail closed.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np
import psycopg
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg_pool import ConnectionPool

from ..policy import Classification
from .documents import Chunk, User

EMBEDDING_DIM = 1024
RRF_K = 60  # standard constant for reciprocal rank fusion
CANDIDATES = 20  # per retriever, before fusion

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;
DROP TABLE IF EXISTS chunks;  -- full refresh on every ingest (small document set)

CREATE TABLE IF NOT EXISTS app_users (
    user_id    text PRIMARY KEY,
    clearance  smallint NOT NULL,
    groups     text[]   NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    chunk_id        text PRIMARY KEY,
    doc_id          text     NOT NULL,
    title           text     NOT NULL,
    lang            text     NOT NULL,
    classification  smallint NOT NULL,   -- 0 public .. 3 restricted
    groups          text[]   NOT NULL,
    ord             int      NOT NULL,
    heading         text     NOT NULL,
    page            int,                 -- PDF page, for citations
    source_file     text     NOT NULL,
    format          text     NOT NULL,   -- md | docx | pdf | txt
    label_source    text     NOT NULL,   -- where the classification came from
    content         text     NOT NULL,
    -- NULL for restricted chunks: they are never sent to the embedding provider
    embedding       vector({EMBEDDING_DIM}),
    -- 'simple' = no language-specific stemming: works the same for DE, EN and FR
    tsv tsvector GENERATED ALWAYS AS
        (to_tsvector('simple', title || ' ' || heading || ' ' || content)) STORED
);
CREATE INDEX IF NOT EXISTS chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_tsv_idx ON chunks USING gin (tsv);

ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS chunk_read_access ON chunks;
CREATE POLICY chunk_read_access ON chunks FOR SELECT TO rag_app USING (
    EXISTS (
        SELECT 1 FROM app_users u
        WHERE u.user_id = current_setting('app.user_id', true)
          AND u.clearance >= chunks.classification
          AND u.groups && chunks.groups
    )
);

GRANT SELECT ON chunks, app_users TO rag_app;
"""


@dataclass(frozen=True)
class SearchHit:
    chunk_id: str
    doc_id: str
    title: str
    lang: str
    classification: Classification
    heading: str
    content: str
    page: int | None
    source_file: str
    format: str
    score: float  # RRF score
    vector_rank: int | None
    keyword_rank: int | None
    cosine: float


def _classification(level: int) -> Classification:
    return list(Classification)[level]


# --- setup / ingestion (owner role) -------------------------------------------------------

def init_schema(owner_dsn: str, app_password: str) -> None:
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'rag_app'").fetchone()
        verb = sql.SQL("ALTER") if exists else sql.SQL("CREATE")
        conn.execute(sql.SQL("{} ROLE rag_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}")
                     .format(verb, sql.Literal(app_password)))
        conn.execute(SCHEMA)


def ingest(owner_dsn: str, users: dict[str, User], chunks: list[Chunk], embeddings) -> None:
    """Full refresh: the document set is small, so replace everything in one transaction."""
    with psycopg.connect(owner_dsn) as conn:
        register_vector(conn)
        with conn.transaction():
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM app_users")
            for u in users.values():
                conn.execute("INSERT INTO app_users VALUES (%s, %s, %s)",
                             (u.user_id, u.clearance.level, u.groups))
            for c, emb in zip(chunks, embeddings, strict=True):
                conn.execute(
                    "INSERT INTO chunks (chunk_id, doc_id, title, lang, classification, groups, "
                    "ord, heading, page, source_file, format, label_source, content, embedding) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (c.chunk_id, c.doc.id, c.doc.title, c.doc.lang, c.doc.classification.level,
                     c.doc.groups, c.ord, c.heading, c.page, c.doc.source_file, c.doc.format,
                     c.doc.label_source, c.content,
                     None if emb is None else np.asarray(emb, dtype=np.float32)))


# --- retrieval (app role, RLS applies) ----------------------------------------------------

def keyword_query(text: str) -> str | None:
    """OR-query over distinctive tokens. Full-text search catches what embeddings miss:
    codenames, ticket numbers, exact amounts ("INC-4471", "Nightjar")."""
    # Letters and digits only: no tsquery operators or quotes can reach the query syntax.
    tokens = re.findall(r"[^\W_]+", text.lower())
    keep = {t for t in tokens if len(t) >= 5 or any(ch.isdigit() for ch in t)}
    return " | ".join(f"'{t}'" for t in sorted(keep)) or None


HYBRID_SQL = f"""
WITH vec AS (
    -- q is NULL when the embedding API timed out: then this CTE is empty (keyword only)
    SELECT chunk_id, row_number() OVER (ORDER BY embedding <=> %(q)s::vector) AS r
    FROM chunks WHERE embedding IS NOT NULL AND %(q)s::vector IS NOT NULL
    ORDER BY embedding <=> %(q)s::vector LIMIT {CANDIDATES}
), kw AS (
    SELECT chunk_id, row_number() OVER (ORDER BY ts_rank_cd(tsv, query) DESC) AS r
    FROM chunks, to_tsquery('simple', %(kw)s) AS query
    WHERE %(kw)s <> '' AND tsv @@ query
    ORDER BY ts_rank_cd(tsv, query) DESC LIMIT {CANDIDATES}
)
SELECT c.chunk_id, c.doc_id, c.title, c.lang, c.classification, c.heading, c.content,
       c.page, c.source_file, c.format,
       COALESCE(1.0 / ({RRF_K} + vec.r), 0) + COALESCE(1.0 / ({RRF_K} + kw.r), 0) AS score,
       vec.r, kw.r, COALESCE(1 - (c.embedding <=> %(q)s::vector), 0) AS cosine
FROM chunks c
LEFT JOIN vec USING (chunk_id)
LEFT JOIN kw  USING (chunk_id)
WHERE vec.r IS NOT NULL OR kw.r IS NOT NULL
ORDER BY score DESC
LIMIT %(k)s
"""


class DocumentStore:
    def __init__(self, app_dsn: str):
        self.dsn = app_dsn
        self._pool: ConnectionPool | None = None

    @contextmanager
    def _as_user(self, user_id: str):
        """A pooled connection inside a transaction that runs as `user_id`.

        set_config(..., is_local=true): the identity ends with the transaction, so a pooled
        connection can never carry one user's identity into the next user's request."""
        if self._pool is None:  # lazy: importing the app must not need a database
            self._pool = ConnectionPool(self.dsn, min_size=1, max_size=8,
                                        configure=register_vector, open=True)
        with self._pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.user_id', %s, true)", (user_id,))
            yield conn

    def search(self, user_id: str, query_text: str, query_embedding, k: int) -> list[SearchHit]:
        q = None if query_embedding is None else np.asarray(query_embedding, dtype=np.float32)
        with self._as_user(user_id) as conn:
            rows = conn.execute(HYBRID_SQL, {"q": q, "kw": keyword_query(query_text) or "",
                                             "k": k}).fetchall()
        return [SearchHit(chunk_id=r[0], doc_id=r[1], title=r[2], lang=r[3],
                          classification=_classification(r[4]), heading=r[5], content=r[6],
                          page=r[7], source_file=r[8], format=r[9], score=float(r[10]),
                          vector_rank=r[11], keyword_rank=r[12], cosine=float(r[13]))
                for r in rows]

    def get_chunks(self, user_id: str, chunk_ids: list[str]) -> list[SearchHit]:
        """Chunks by id, through RLS: ids from the client are hints, not permissions."""
        if not chunk_ids:
            return []
        with self._as_user(user_id) as conn:
            rows = conn.execute(
                "SELECT chunk_id, doc_id, title, lang, classification, heading, content, page, "
                "source_file, format FROM chunks WHERE chunk_id = ANY(%s)",
                (list(chunk_ids),)).fetchall()
        by_id = {r[0]: r for r in rows}
        return [SearchHit(chunk_id=r[0], doc_id=r[1], title=r[2], lang=r[3],
                          classification=_classification(r[4]), heading=r[5], content=r[6],
                          page=r[7], source_file=r[8], format=r[9], score=0.0,
                          vector_rank=None, keyword_rank=None, cosine=0.0)
                for c in chunk_ids if (r := by_id.get(c))]

    def visible_scope(self, user_id: str) -> dict[str, int]:
        """How much of the index this user can see (counts only, for the inspector)."""
        with self._as_user(user_id) as conn:
            docs, chunks = conn.execute(
                "SELECT count(DISTINCT doc_id), count(*) FROM chunks").fetchone()
        return {"documents": docs, "chunks": chunks}

    def get_document(self, user_id: str, doc_id: str) -> dict | None:
        """Full document for the source viewer, through RLS. None if it does not exist OR the
        user may not read it: the caller cannot tell the difference (no existence oracle)."""
        with self._as_user(user_id) as conn:
            rows = conn.execute(
                "SELECT chunk_id, title, lang, classification, groups, heading, page, "
                "source_file, format, label_source, content FROM chunks WHERE doc_id = %s "
                "ORDER BY ord", (doc_id,)).fetchall()
        if not rows:
            return None
        r0 = rows[0]
        return {"doc_id": doc_id, "title": r0[1], "lang": r0[2],
                "classification": _classification(r0[3]).value, "groups": r0[4],
                "source_file": r0[7], "format": r0[8], "label_source": r0[9],
                "chunks": [{"chunk_id": r[0], "heading": r[5], "page": r[6], "content": r[10]}
                           for r in rows]}

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
