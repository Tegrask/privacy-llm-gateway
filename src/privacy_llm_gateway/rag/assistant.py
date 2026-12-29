"""The enterprise assistant: permission-aware retrieval + privacy gateway, streamed.

    question ─▶ retrieve (masked query embedding + full-text inside Postgres, RLS as this user)
             ─▶ classification gate (restricted chunks never leave the company)
             ─▶ mask question + sources (one vault, consistent placeholders)
             ─▶ external LLM, streamed ─▶ restore placeholders on the fly ─▶ answer + citations

The pipeline emits events while it runs:
    progress  a step started            (the UI shows "Searching documents ..." live)
    step      a step finished           (with timings and details for the inspector)
    sources   the sources of the answer (before the first token, like modern assistants)
    token     a piece of the restored answer
    done      the complete response

The inspector graph in the UI is drawn from the `step` events of THIS question.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC
from typing import Any

from ..gateway import PLACEHOLDER_INSTRUCTION, LLMClient, LLMResult, _current_vault
from ..language import detect_language
from ..privacy_filter import PrivacyFilter, RequestBlocked
from ..vault import PLACEHOLDER_RE, StreamRestorer, Vault
from .documents import User
from .embeddings import NebiusEmbedder
from .store import DocumentStore, SearchHit

RAG_INSTRUCTION = """You are the internal assistant of Lumora Group.
Answer ONLY with information from the numbered sources below. Cite every fact with its source
number in square brackets, e.g. [2]. If the sources do not contain the answer, say so plainly and
do not guess. If the answer is missing, say in one sentence that it is not in the documents the
user has access to; do not list or summarize the unrelated sources. Answer in the language of the
user's last message, briefly and precisely."""

NO_SOURCES = {
    "de": "Dazu habe ich in den Dokumenten, auf die du Zugriff hast, nichts gefunden.",
    "en": "I could not find anything about this in the documents you have access to.",
    "fr": "Je n'ai rien trouvé à ce sujet dans les documents auxquels vous avez accès.",
}
WITHHELD_NOTE = {
    "de": "🔒 Passend, aber nicht an das externe Modell gegeben (restricted): {titles}. "
          "Bitte direkt im Dokument nachsehen.",
    "en": "🔒 Relevant but not sent to the external model (restricted): {titles}. "
          "Please check the document directly.",
    "fr": "🔒 Pertinent mais non envoyé au modèle externe (restricted) : {titles}. "
          "Veuillez consulter le document directement.",
}
PROGRESS = {
    "retrieval": "Searching the documents you can access",
    "masking": "Masking personal data",
    "llm": "Writing the answer",
}


@dataclass
class Step:
    id: str
    label: str
    status: str  # ok | warning | blocked | skipped
    ms: float
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class Source:
    n: int | None  # citation number, None if withheld from the LLM
    chunk_id: str
    doc_id: str
    title: str
    heading: str
    classification: str
    lang: str
    page: int | None
    format: str
    source_file: str
    score: float
    cosine: float
    vector_rank: int | None
    keyword_rank: int | None
    sent_to_llm: bool
    cited: bool = False
    content: str = ""  # the passage itself, for previews and highlighting


@dataclass
class AssistantResponse:
    answer: str
    language: str
    sources: list[Source]
    steps: list[Step]
    trace_id: str | None
    blocked: list[str] | None = None
    ttft_ms: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class _Timer:
    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.ms = round((time.perf_counter() - self.t0) * 1000, 1)


def _ref(chunk_id: str) -> str:
    """Opaque reference for traces: chunk ids contain document slugs such as
    'account-helvion', which would put customer names into Langfuse."""
    return "chunk-" + hashlib.sha256(chunk_id.encode()).hexdigest()[:10]


def retrieval_queries(messages: list[dict]) -> list[str]:
    """What to search for. Follow-ups ("doch, haben wir", "did you check the forecast?") mean
    nothing alone, so with history we also search the recent user turns together. Both variants
    are fused, which keeps a topic change in the last question working too."""
    users = [m["content"] for m in messages if m.get("role") == "user"]
    queries = [users[-1]]
    if len(users) > 1:
        queries.append(" ".join(users[-3:]))
    return queries


def fuse(result_lists: list[list[SearchHit]], k: int, rrf_k: int = 60,
         weights: list[float] | None = None) -> list[SearchHit]:
    """Weighted reciprocal rank fusion over several result lists."""
    score: dict[str, float] = {}
    first: dict[str, SearchHit] = {}
    weights = weights or [1.0] * len(result_lists)
    for hits, w in zip(result_lists, weights, strict=True):
        for rank, h in enumerate(hits, start=1):
            score[h.chunk_id] = score.get(h.chunk_id, 0.0) + w / (rrf_k + rank)
            first.setdefault(h.chunk_id, h)
    if len(result_lists) == 1:
        return result_lists[0][:k]
    ordered = sorted(score, key=score.get, reverse=True)[:k]
    return [replace(first[c], score=score[c]) for c in ordered]


def _context_block(n: int, hit: SearchHit) -> str:
    where = f", page {hit.page}" if hit.page else ""
    return f"[{n}] {hit.title} – {hit.heading}{where}\n{hit.content}"


Emit = Callable[[dict], Awaitable[None]]


class RagAssistant:
    def __init__(self, privacy_filter: PrivacyFilter, llm: LLMClient, store: DocumentStore,
                 embedder: NebiusEmbedder, users: dict[str, User], top_k: int = 6, langfuse=None,
                 embedding_timeout_s: float = 2.5, max_tokens: int = 700):
        self.filter = privacy_filter
        self.llm = llm
        self.store = store
        self.embedder = embedder
        self.users = users
        self.top_k = top_k
        self.langfuse = langfuse
        self.embedding_timeout_s = embedding_timeout_s
        self.max_tokens = max_tokens
        self.max_external = privacy_filter.policy.documents.external_llm_max_classification

    # --- public API -----------------------------------------------------------------------

    async def stream(self, user_id: str, messages: list[dict],
                     context_chunks: list[str] | None = None) -> AsyncIterator[dict]:
        """Run the pipeline in its own task and yield its events.

        A separate task (instead of yielding from inside the pipeline) keeps all context
        managers (tracing spans, the vault context) inside one coroutine, and lets us cancel
        the work when the client disconnects or presses stop."""
        user = self.users.get(user_id)
        if user is None:  # unknown identity: fail closed
            raise PermissionError(f"unknown user {user_id!r}")
        queue: asyncio.Queue[dict] = asyncio.Queue()
        task = asyncio.create_task(self._run(user, messages, queue.put, context_chunks or []))
        try:
            while True:
                event = await queue.get()
                yield event
                if event["type"] in ("done", "error"):
                    break
        finally:
            if not task.done():
                task.cancel()

    async def ask(self, user_id: str, messages: list[dict],
                  context_chunks: list[str] | None = None) -> AssistantResponse:
        async for event in self.stream(user_id, messages, context_chunks):
            if event["type"] == "error":
                raise RuntimeError(event["message"])
            if event["type"] == "done":
                return event["response"]
        raise RuntimeError("pipeline ended without a response")

    # --- pipeline -------------------------------------------------------------------------

    async def _run(self, user: User, messages: list[dict], emit: Emit,
                   context_chunks: list[str]) -> None:
        vault = Vault()
        token = _current_vault.set(vault)
        try:
            if self.langfuse is None:
                response = await self._pipeline(user, messages, vault, None, emit, context_chunks)
            else:
                from langfuse import propagate_attributes

                with self.langfuse.start_as_current_observation(name="assistant.ask",
                                                                as_type="chain") as root, \
                        propagate_attributes(user_id=user.user_id, trace_name="rag-chat",
                                             tags=["rag", f"clearance:{user.clearance.value}"]):
                    response = await self._pipeline(user, messages, vault, root, emit,
                                                    context_chunks)
            await emit({"type": "done", "response": response})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never echo the exception text: it can contain the prompt
            await emit({"type": "error", "message": f"{type(exc).__name__} in the pipeline"})
        finally:
            _current_vault.reset(token)

    async def _step(self, emit: Emit, steps: list[Step], step: Step) -> None:
        steps.append(step)
        await emit({"type": "step", "step": step})

    async def _pipeline(self, user: User, messages: list[dict], vault: Vault, root,
                        emit: Emit, context_chunks: list[str]) -> AssistantResponse:
        steps: list[Step] = []
        trace_id = getattr(root, "trace_id", None)
        question = messages[-1]["content"]

        # 1) input -----------------------------------------------------------------------------
        lang = detect_language(question, tuple(self.filter.policy.languages))
        await self._step(emit, steps, Step(
            "input", "Question", "ok", 0, f"{user.name} · language {lang}",
            {"user": {"id": user.user_id, "name": user.name, "title": user.title,
                      "clearance": user.clearance.value, "groups": user.groups},
             "question": question, "language": lang, "history_messages": len(messages) - 1}))

        # 2) retrieval under RLS ----------------------------------------------------------------
        # The query embedding goes to an external API, so it is computed from MASKED text, with
        # a timeout: if the provider is slow, search continues with full-text only.
        await emit({"type": "progress", "id": "retrieval", "label": PROGRESS["retrieval"]})
        queries = retrieval_queries(messages)
        with _Timer() as t_embed:
            try:
                embs = await asyncio.wait_for(
                    asyncio.to_thread(self.embedder.embed_queries, queries),
                    timeout=self.embedding_timeout_s)
            except TimeoutError:
                embs = None
        emb = embs[0] if embs else None
        with _Timer() as t_search:
            # Passages cited in the previous answer stay candidates for a follow-up ("and the
            # revenue?"), with half weight. They are re-read through RLS like everything else.
            follow = context_chunks[:self.top_k] if len(queries) > 1 else []
            *lists, previous, scope = await asyncio.gather(
                *[asyncio.to_thread(self.store.search, user.user_id, q,
                                    embs[i].vector if embs else None, self.top_k * 2)
                  for i, q in enumerate(queries)],
                asyncio.to_thread(self.store.get_chunks, user.user_id, follow),
                asyncio.to_thread(self.store.visible_scope, user.user_id))
            hits = fuse([*lists, previous], self.top_k, weights=[1.0] * len(lists) + [0.5])
        degraded = embs is None
        if root and emb:
            e = root.start_observation(name="embedding.query", as_type="embedding",
                                       model=self.embedder.model_name, input=emb.sent_text,
                                       metadata={"cached": emb.cached})
            e.end()
        await self._step(emit, steps, Step(
            "retrieval", "Permission-aware retrieval", "warning" if degraded or not hits else "ok",
            round(t_embed.ms + t_search.ms, 1),
            (f"{len(hits)} passages · {scope['documents']} documents visible"
             + (" · embedding timed out, full-text only" if degraded else "")
             + (" · cached query" if emb and emb.cached else "")),
            {"queries": queries, "previous_sources": len(previous),
             "embedding": {"model": self.embedder.model_name, "where": "external (masked)",
                           "sent_text": "\n".join(e.sent_text for e in embs) if embs else None,
                           "cached": bool(emb and emb.cached), "timed_out": degraded,
                           "ms": t_embed.ms},
             "search": {"method": "hybrid: vector (cosine) + full-text, reciprocal rank fusion",
                        "ms": t_search.ms},
             "access_rule": "Postgres row-level security: clearance >= classification "
                            "AND a shared group",
             "visible": scope,
             "hits": [{"chunk_id": h.chunk_id, "title": h.title, "heading": h.heading,
                       "classification": h.classification.value, "page": h.page,
                       "format": h.format, "score": round(h.score, 4), "cosine": round(h.cosine, 3),
                       "vector_rank": h.vector_rank, "keyword_rank": h.keyword_rank} for h in hits]}))
        if root:
            # Only opaque refs, classification and scores: titles and chunk ids can contain
            # customer names or codenames (found by scripts/check_traces.py).
            span = root.start_observation(
                name="retrieval", as_type="retriever",
                input={"user_clearance": user.clearance.value, "groups": user.groups},
                output=[{"ref": _ref(h.chunk_id), "classification": h.classification.value,
                         "score": round(h.score, 4), "vector_rank": h.vector_rank,
                         "keyword_rank": h.keyword_rank} for h in hits],
                metadata={"visible": scope, "embed_ms": t_embed.ms, "degraded": degraded})
            span.end()

        # 3) classification gate ------------------------------------------------------------------
        sendable = [h for h in hits if h.classification.level <= self.max_external.level]
        withheld = [h for h in hits if h.classification.level > self.max_external.level]
        sources = ([self._source(h, n=i, sent=True) for i, h in enumerate(sendable, start=1)]
                   + [self._source(h, n=None, sent=False) for h in withheld])
        await self._step(emit, steps, Step(
            "gate", "Classification gate", "warning" if withheld else "ok", 0,
            f"{len(sendable)} may leave the company · {len(withheld)} withheld",
            {"rule": f"only <= {self.max_external.value} is sent to the external LLM",
             "sent": [h.chunk_id for h in sendable],
             "withheld": [{"chunk_id": h.chunk_id, "classification": h.classification.value}
                          for h in withheld]}))
        await emit({"type": "sources", "sources": sources})
        if root and withheld:
            g = root.start_observation(name="classification.gate", as_type="guardrail",
                                       output={"withheld": [_ref(h.chunk_id) for h in withheld]},
                                       level="WARNING")
            g.end()

        if not sendable:
            answer = NO_SOURCES.get(lang, NO_SOURCES["en"])
            if withheld:
                answer += "\n\n" + WITHHELD_NOTE.get(lang, WITHHELD_NOTE["en"]).format(
                    titles=", ".join(sorted({h.title for h in withheld})))
            await emit({"type": "token", "text": answer})
            await self._step(emit, steps, Step("llm", "External LLM", "skipped", 0,
                                               "not called: no sources may leave the company"))
            await self._step(emit, steps, Step("answer", "Answer", "ok", 0,
                                               "fixed reply, no LLM involved"))
            if root:
                root.update(output=answer, metadata={"llm_called": False})
            return AssistantResponse(answer, lang, sources, steps, trace_id)

        # 4) mask question + sources with ONE vault ------------------------------------------------
        await emit({"type": "progress", "id": "masking", "label": PROGRESS["masking"]})
        context = "\n\n".join(_context_block(s.n, h) for s, h in zip(sources, sendable))
        prompt = [{"role": "system", "content": RAG_INSTRUCTION + "\n\n" + PLACEHOLDER_INSTRUCTION},
                  {"role": "system", "content": "Sources:\n\n" + context},
                  *messages]
        with _Timer() as t:
            try:
                # prompt[0] is our own instruction; everything else may contain personal data.
                # spaCy is CPU-bound: run it in a thread so other requests keep flowing.
                masked_prompt, results = await asyncio.to_thread(
                    self.filter.mask_messages, prompt[1:], vault)
            except RequestBlocked as exc:
                await self._step(emit, steps, Step(
                    "masking", "Privacy filter", "blocked", 0,
                    f"blocked: {', '.join(exc.entity_types)}", {"blocked": exc.entity_types}))
                if root:
                    root.update(level="WARNING", output={"blocked": exc.entity_types})
                return AssistantResponse("", lang, [], steps, trace_id, blocked=exc.entity_types)
        llm_messages = [prompt[0], *masked_prompt]
        findings = [f for r in results for f in r.findings]
        counts = Counter(f.entity_type for f in findings)
        await self._step(emit, steps, Step(
            "masking", "Privacy filter", "ok", t.ms,
            f"{sum(counts.values())} values masked in question + sources",
            {"entity_counts": dict(counts),
             "actions": dict(Counter(f.action.value for f in findings)),
             "masked_question": masked_prompt[-1]["content"],
             "llm_messages": llm_messages}))
        if root:
            m = root.start_observation(name="privacy.mask", as_type="guardrail",
                                       output={"entity_counts": dict(counts)},
                                       metadata={"mask_ms": t.ms})
            m.end()

        # 5) external LLM, streamed, masked data only ------------------------------------------------
        await emit({"type": "progress", "id": "llm", "label": PROGRESS["llm"]})
        gen = (root.start_observation(name="llm.completion", as_type="generation",
                                      model=self.llm.model, input=llm_messages,
                                      model_parameters={"temperature": 0.1,
                                                        "max_tokens": self.max_tokens})
               if root else None)
        restorer = StreamRestorer(vault)
        result: LLMResult | None = None
        ttft_ms = None
        t0 = time.perf_counter()
        try:
            async for item in self.llm.stream(llm_messages, {"temperature": 0.1,
                                                             "max_tokens": self.max_tokens}):
                if isinstance(item, LLMResult):
                    result = item
                    continue
                if ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - t0) * 1000, 1)
                    if gen:
                        from datetime import datetime
                        gen.update(completion_start_time=datetime.now(UTC))
                text = restorer.feed(item)
                if text:
                    await emit({"type": "token", "text": text})
        except Exception as exc:
            if gen:
                gen.update(level="ERROR", status_message=type(exc).__name__)
                gen.end()
            raise
        tail = restorer.flush()
        if tail:
            await emit({"type": "token", "text": tail})
        llm_ms = round((time.perf_counter() - t0) * 1000, 1)
        result = result or LLMResult(text="", finish_reason=None, usage={})
        if gen:
            gen.update(output=result.text, usage_details=result.usage or None,
                       metadata={"finish_reason": result.finish_reason, "ttft_ms": ttft_ms})
            gen.end()
        await self._step(emit, steps, Step(
            "llm", "External LLM", "ok", llm_ms,
            f"{self.llm.model.split('/')[-1]} · first token {ttft_ms or 0:.0f} ms · "
            f"{result.usage.get('input', '?')} → {result.usage.get('output', '?')} tokens",
            {"model": self.llm.model, "usage": result.usage, "finish_reason": result.finish_reason,
             "ttft_ms": ttft_ms, "masked_answer": result.text}))

        # 6) restore + citations -------------------------------------------------------------------
        answer = vault.restore(result.text)
        if withheld:  # tell the user where the rest is, instead of failing silently
            note = "\n\n" + WITHHELD_NOTE.get(lang, WITHHELD_NOTE["en"]).format(
                titles=", ".join(sorted({h.title for h in withheld})))
            answer += note
            await emit({"type": "token", "text": note})
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", result.text)}
        for s in sources:
            s.cited = s.n in cited
        restored = len(PLACEHOLDER_RE.findall(result.text))
        await self._step(emit, steps, Step(
            "answer", "Restore + cite", "ok", 0,
            f"{restored} placeholders restored · {len(cited)} sources cited",
            {"placeholders_restored": restored, "cited": sorted(cited)}))
        if root:
            root.update(input={"question": masked_prompt[-1]["content"]}, output=result.text,
                        metadata={"entity_counts": dict(counts), "sources": len(sendable),
                                  "withheld": len(withheld), "ttft_ms": ttft_ms})
        return AssistantResponse(answer, lang, sources, steps, trace_id, ttft_ms=ttft_ms)

    def _source(self, h: SearchHit, n: int | None, sent: bool) -> Source:
        return Source(n=n, chunk_id=h.chunk_id, doc_id=h.doc_id, title=h.title,
                      heading=h.heading, classification=h.classification.value, lang=h.lang,
                      page=h.page, format=h.format, source_file=h.source_file,
                      score=round(h.score, 4), cosine=round(h.cosine, 3),
                      vector_rank=h.vector_rank, keyword_rank=h.keyword_rank, sent_to_llm=sent,
                      content=h.content)
