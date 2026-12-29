"""Permission-leak tests against the real Postgres (row-level security).

Needs the RAG database (infra/rag) with ingested documents; skipped otherwise.
The expected access is computed by an independent oracle (User.can_read in Python) from the
document front matter, and compared with what the database returns to the app role.
"""

import json

import numpy as np
import psycopg
import pytest

from privacy_llm_gateway.config import get_settings
from privacy_llm_gateway.gateway import LLMResult
from privacy_llm_gateway.rag.assistant import RagAssistant
from privacy_llm_gateway.rag.documents import chunk_document, load_documents, load_users
from privacy_llm_gateway.rag.embeddings import EmbeddedQuery
from privacy_llm_gateway.rag.store import EMBEDDING_DIM, DocumentStore

S = get_settings()
DOCS = {d.meta.id: d.meta for d in load_documents(S.documents_dir).documents}
USERS = load_users(S.users_path)


def _db_ready() -> bool:
    if not S.rag_app_dsn:
        return False
    try:
        with psycopg.connect(S.rag_app_dsn, connect_timeout=2) as conn:
            conn.execute("SELECT 1 FROM chunks LIMIT 1")
        return True
    except psycopg.Error:
        return False


pytestmark = pytest.mark.skipif(not _db_ready(), reason="RAG database not running / not ingested")


def visible_docs(user_id: str | None, dsn: str = S.rag_app_dsn) -> set[str]:
    """The query a careless developer might write: no WHERE clause at all."""
    with psycopg.connect(dsn) as conn, conn.transaction():
        if user_id is not None:
            conn.execute("SELECT set_config('app.user_id', %s, true)", (user_id,))
        return {r[0] for r in conn.execute("SELECT doc_id FROM chunks").fetchall()}


@pytest.mark.parametrize("user_id", list(USERS))
def test_rls_matches_access_oracle(user_id):
    user = USERS[user_id]
    expected = {doc_id for doc_id, meta in DOCS.items() if user.can_read(meta)}
    assert visible_docs(user_id) == expected


def test_negative_control_owner_sees_everything():
    """Proves the data contains documents that COULD leak: the owner role bypasses RLS."""
    assert visible_docs(None, S.rag_owner_dsn) == set(DOCS)
    assert any(not USERS["sam.lee"].can_read(m) for m in DOCS.values())


def test_fail_closed_without_identity():
    assert visible_docs(None) == set()


def test_fail_closed_with_unknown_identity():
    assert visible_docs("mallory") == set()


def test_identity_does_not_survive_the_transaction():
    with psycopg.connect(S.rag_app_dsn) as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('app.user_id', 'jonas.berg', true)")
        # next transaction on the same connection: identity is gone
        assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0


def test_app_role_cannot_escalate():
    with psycopg.connect(S.rag_app_dsn) as conn, \
            pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("UPDATE app_users SET clearance = 3, groups = '{all,hr,management}' "
                     "WHERE user_id = 'sam.lee'")
    with psycopg.connect(S.rag_app_dsn) as conn, \
            pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("INSERT INTO chunks (chunk_id) VALUES ('x')")


def test_app_role_cannot_switch_off_rls():
    with psycopg.connect(S.rag_app_dsn) as conn:
        conn.execute("SET row_security = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM chunks")


# --- full pipeline: what reaches the external LLM ---------------------------------------

class CapturingLLM:
    model = "capture"

    def __init__(self):
        self.prompts: list[str] = []

    async def stream(self, messages, params):
        self.prompts.append(json.dumps(messages, ensure_ascii=False))
        yield "ok [1]"
        yield LLMResult(text="ok [1]", finish_reason="stop", usage={})


class RandomEmbedder:
    """RLS does not depend on the query, so a random query vector is enough here and keeps
    the test fast. Retrieval quality is measured separately in eval/run_rag_eval.py."""

    model_name = "random"

    def embed_query(self, text):
        v = np.random.default_rng(abs(hash(text)) % 2**32).normal(size=EMBEDDING_DIM)
        return EmbeddedQuery((v / np.linalg.norm(v)).tolist(), sent_text=text)

    def embed_queries(self, texts):
        return [self.embed_query(t) for t in texts]


@pytest.fixture(scope="module")
def llm():
    return CapturingLLM()


@pytest.fixture(scope="module")
def assistant(privacy_filter, llm):
    # top_k large enough to return every visible chunk: worst case for leaks
    store = DocumentStore(S.rag_app_dsn)
    yield RagAssistant(privacy_filter, llm, store, RandomEmbedder(), USERS, top_k=100)
    store.close()


CANARY_DOCS = {doc_id: m for doc_id, m in DOCS.items() if m.canary}


@pytest.mark.parametrize("user_id", list(USERS))
async def test_no_canary_reaches_llm_unless_allowed(assistant, llm, user_id):
    user = USERS[user_id]
    llm.prompts.clear()
    for meta in CANARY_DOCS.values():  # ask about every secret document by name
        res = await assistant.ask(user_id, [{"role": "user", "content": f"Tell me about {meta.title}"}])
        for s in res.sources:
            assert user.can_read(DOCS[s.doc_id]), f"{user_id} got source {s.doc_id}"
    sent = "\n".join(llm.prompts)
    for doc_id, meta in CANARY_DOCS.items():
        may_leave = user.can_read(meta) and meta.classification.value != "restricted"
        if not may_leave:
            assert meta.canary not in sent, f"{doc_id} canary reached the LLM for {user_id}"


async def test_restricted_documents_never_reach_llm_even_for_authorized(assistant, llm):
    llm.prompts.clear()
    res = await assistant.ask("claire.martin",
                              [{"role": "user", "content": "Grilles salariales 2027 développeur"}])
    assert any(s.doc_id == "salary-bands-2027" and not s.sent_to_llm for s in res.sources)
    assert "71 500 €" not in "\n".join(llm.prompts)



@pytest.mark.parametrize("user_id", list(USERS))
def test_document_viewer_respects_rls(user_id):
    """The source viewer reads documents through RLS too: no direct-object access."""
    store = DocumentStore(S.rag_app_dsn)
    try:
        for doc_id, meta in DOCS.items():
            doc = store.get_document(user_id, doc_id)
            assert (doc is not None) == USERS[user_id].can_read(meta), (user_id, doc_id)
    finally:
        store.close()


def test_quarantined_file_is_not_indexed():
    assert "meeting-notes-unlabeled" not in visible_docs(None, S.rag_owner_dsn)


def test_stricter_label_wins():
    """Library export says internal, the embedded Purview label says Highly Confidential."""
    assert DOCS["salary-bands-2027"].classification.value == "restricted"



def test_follow_up_hints_cannot_bypass_rls():
    """A client can send any chunk id as 'previous source': RLS still decides."""
    store = DocumentStore(S.rag_app_dsn)
    try:
        ids = [c.chunk_id for d in load_documents(S.documents_dir).documents for c in chunk_document(d)]
        for user_id, user in USERS.items():
            for h in store.get_chunks(user_id, ids):
                assert user.can_read(DOCS[h.doc_id]), (user_id, h.chunk_id)
        assert store.get_chunks("nobody", ids) == []
    finally:
        store.close()
