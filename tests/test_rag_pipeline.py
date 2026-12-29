"""RAG pipeline without a database: fake store, fake embedder, capturing LLM."""

import json

import pytest

from privacy_llm_gateway.gateway import LLMResult
from privacy_llm_gateway.policy import Classification
from privacy_llm_gateway.rag.assistant import RagAssistant
from privacy_llm_gateway.rag.documents import User
from privacy_llm_gateway.rag.embeddings import EmbeddedQuery
from privacy_llm_gateway.rag.store import SearchHit

USER = User(user_id="mia.keller", name="Mia Keller", title="Sales", lang="de",
            clearance=Classification.RESTRICTED, groups=["all", "sales"])


def hit(chunk_id, classification, content, heading="Section"):
    return SearchHit(chunk_id=chunk_id, doc_id=chunk_id.split("#")[0], title="Doc " + chunk_id,
                     lang="de", classification=Classification(classification), heading=heading,
                     content=content, page=None, source_file="x.md", format="md", score=0.03,
                     vector_rank=1, keyword_rank=None, cosine=0.82)


class FakeStore:
    def __init__(self, hits):
        self.hits = hits

    def search(self, user_id, text, emb, k):
        return self.hits[:k]

    def visible_scope(self, user_id):
        return {"documents": 3, "chunks": 9}

    def get_chunks(self, user_id, ids):
        return [h for h in self.hits if h.chunk_id in ids]


class FakeEmbedder:
    model_name = "fake"

    def embed_query(self, text):
        return EmbeddedQuery([0.0], sent_text=text)

    def embed_queries(self, texts):
        return [self.embed_query(t) for t in texts]


class LLM:
    model = "fake/llm"

    def __init__(self, answer="Ansprechpartnerin ist <PERSON_1> [1]."):
        self.answer, self.received = answer, []

    async def stream(self, messages, params):
        self.received.append(messages)
        # deliver in small pieces, splitting placeholders like a real tokenizer would
        for i in range(0, len(self.answer), 3):
            yield self.answer[i:i + 3]
        yield LLMResult(text=self.answer, finish_reason="stop", usage={"input": 100, "output": 9})


def make(privacy_filter, hits, llm=None):
    llm = llm or LLM()
    return RagAssistant(privacy_filter, llm, FakeStore(hits), FakeEmbedder(),
                        {USER.user_id: USER}, top_k=6), llm


async def test_document_pii_is_masked_and_restored(privacy_filter):
    hits = [hit("account-helvion#1", "confidential",
                "Ansprechpartnerin ist Katrin Vogel, katrin.vogel@helvion.example.")]
    assistant, llm = make(privacy_filter, hits)
    res = await assistant.ask("mia.keller", [{"role": "user", "content": "Wer ist unsere Ansprechpartnerin?"}])
    sent = json.dumps(llm.received, ensure_ascii=False)
    assert "Katrin Vogel" not in sent and "katrin.vogel@helvion.example" not in sent
    assert "Katrin Vogel" in res.answer  # restored for the (authorized) user
    assert res.sources[0].cited
    assert [s.id for s in res.steps] == ["input", "retrieval", "gate", "masking", "llm", "answer"]


async def test_restricted_chunks_are_withheld(privacy_filter):
    hits = [hit("salary#0", "restricted", "Développeur confirmé : 58 000 € à 71 500 €."),
            hit("vacation#0", "internal", "30 Urlaubstage pro Jahr.")]
    assistant, llm = make(privacy_filter, hits)
    res = await assistant.ask("mia.keller", [{"role": "user", "content": "Gehalt?"}])
    assert "71 500" not in json.dumps(llm.received, ensure_ascii=False)
    withheld = [s for s in res.sources if not s.sent_to_llm]
    assert [s.chunk_id for s in withheld] == ["salary#0"] and withheld[0].n is None
    assert next(s for s in res.steps if s.id == "gate").status == "warning"


async def test_only_restricted_hits_means_no_llm_call(privacy_filter):
    assistant, llm = make(privacy_filter, [hit("salary#0", "restricted", "71 500 €")])
    res = await assistant.ask("mia.keller", [{"role": "user", "content": "Grilles salariales ?"}])
    assert llm.received == []
    assert next(s for s in res.steps if s.id == "llm").status == "skipped"


async def test_no_hits_answers_without_llm(privacy_filter):
    assistant, llm = make(privacy_filter, [])
    res = await assistant.ask("mia.keller", [{"role": "user", "content": "Wie ist das Wetter?"}])
    assert llm.received == [] and "nichts gefunden" in res.answer


async def test_unknown_user_fails_closed(privacy_filter):
    assistant, _ = make(privacy_filter, [])
    with pytest.raises(PermissionError):
        await assistant.ask("mallory", [{"role": "user", "content": "hi"}])


async def test_credit_card_in_question_blocks(privacy_filter):
    assistant, llm = make(privacy_filter, [hit("travel#0", "internal", "Hotel max 150 €.")])
    res = await assistant.ask("mia.keller", [{"role": "user", "content": "Buche mit 4111 1111 1111 1111"}])
    assert res.blocked == ["CREDIT_CARD"] and llm.received == []


async def test_own_company_name_is_not_masked(privacy_filter):
    hits = [hit("overview#0", "public", "Lumora Group builds Lumora Bill for energy companies.")]
    assistant, llm = make(privacy_filter, hits)
    await assistant.ask("mia.keller", [{"role": "user", "content": "What does Lumora build?"}])
    sources = llm.received[0][1]["content"]
    assert "Lumora Group builds Lumora Bill" in sources


async def test_trace_contains_no_titles_ids_or_document_pii(privacy_filter):
    """Regression: titles and chunk ids ('account-helvion#1') ended up in Langfuse."""
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from privacy_llm_gateway.gateway import scrub_for_tracing

    exporter = InMemorySpanExporter()
    langfuse = Langfuse(public_key="pk-lf-test", secret_key="sk-lf-test", host="http://localhost:1",
                        span_exporter=exporter, tracer_provider=TracerProvider(),
                        mask=scrub_for_tracing)
    hits = [SearchHit(chunk_id="account-helvion#1", doc_id="account-helvion",
                      title="Kundenakte Helvion AG", lang="de",
                      classification=Classification.CONFIDENTIAL, heading="Ansprechpartner",
                      content="Ansprechpartnerin ist Katrin Vogel.", page=None,
                      source_file="08-account-helvion.md", format="md", score=0.03, vector_rank=1,
                      keyword_rank=1, cosine=0.8)]
    assistant, _ = make(privacy_filter, hits)
    assistant.langfuse = langfuse
    await assistant.ask("mia.keller", [{"role": "user", "content": "Wer ist Ansprechpartnerin bei Helvion AG?"}])
    langfuse.flush()
    dump = json.dumps([dict(s.attributes) for s in exporter.get_finished_spans()],
                      ensure_ascii=False, default=str)
    for raw in ("Helvion", "helvion", "Katrin Vogel"):
        assert raw not in dump, raw


async def test_stream_events_and_split_placeholders(privacy_filter):
    """Tokens are restored on the fly even when a placeholder arrives in pieces."""
    hits = [hit("account-helvion#1", "confidential", "Ansprechpartnerin ist Katrin Vogel.")]
    assistant, _ = make(privacy_filter, hits, LLM("Kontakt: <PERSON_1> und PERSON_1 [1]."))
    events = [e async for e in assistant.stream("mia.keller", [{"role": "user", "content": "Kontakt?"}])]
    types = [e["type"] for e in events]
    assert types.index("sources") < types.index("token") < types.index("done")
    streamed = "".join(e["text"] for e in events if e["type"] == "token")
    assert streamed == "Kontakt: Katrin Vogel und Katrin Vogel [1]."
    assert "<" not in streamed and "PERSON" not in streamed


async def test_embedding_timeout_falls_back_to_full_text(privacy_filter):
    import time as _time

    class SlowEmbedder(FakeEmbedder):
        def embed_query(self, text):
            _time.sleep(0.5)
            return super().embed_query(text)

    hits = [hit("vacation#0", "internal", "30 Urlaubstage pro Jahr.")]
    assistant, _ = make(privacy_filter, hits)
    assistant.embedder, assistant.embedding_timeout_s = SlowEmbedder(), 0.1
    res = await assistant.ask("mia.keller", [{"role": "user", "content": "Urlaub?"}])
    step = next(s for s in res.steps if s.id == "retrieval")
    assert step.status == "warning" and step.detail["embedding"]["timed_out"]
    assert res.answer  # still answered, from full-text results


def test_follow_up_questions_search_with_context():
    """'doch, haben wir' alone finds nothing useful: the earlier question is searched along."""
    from privacy_llm_gateway.rag.assistant import retrieval_queries

    msgs = [{"role": "user", "content": "Wie hoch sind die Personalkosten dieses Jahr?"},
            {"role": "assistant", "content": "Dazu habe ich nichts gefunden."},
            {"role": "user", "content": "doch, haben wir"}]
    assert retrieval_queries(msgs) == ["doch, haben wir",
                                       "Wie hoch sind die Personalkosten dieses Jahr? doch, haben wir"]
    assert retrieval_queries(msgs[:1]) == ["Wie hoch sind die Personalkosten dieses Jahr?"]


def test_fusion_prefers_chunks_found_by_both_queries():
    from privacy_llm_gateway.rag.assistant import fuse

    a, b, c = (hit(f"d#{i}", "internal", "x") for i in range(3))
    fused = fuse([[a, b], [c, b]], k=3)
    assert fused[0].chunk_id == b.chunk_id and len(fused) == 3


def test_hedged_embedding_beats_a_slow_first_call(privacy_filter):
    """First call hangs (like the measured 7 s outliers): the hedge answers instead."""
    import threading
    import time as _time

    from privacy_llm_gateway.rag.embeddings import NebiusEmbedder

    emb = NebiusEmbedder("http://unused", "x", "m", 4, privacy_filter)
    emb.hedge_after_s = 0.05
    calls, lock = [], threading.Lock()

    def fake_embed(inputs):
        with lock:
            calls.append(1)
            first = len(calls) == 1
        _time.sleep(2 if first else 0.01)
        return [[1.0, 0, 0, 0] for _ in inputs]

    emb._embed = fake_embed
    t0 = _time.perf_counter()
    out = emb.embed_queries(["Urlaub?"])
    assert _time.perf_counter() - t0 < 1 and len(calls) == 2 and out[0].vector[0] == 1.0
    assert emb.embed_queries(["Urlaub?"])[0].cached  # second time from the cache
