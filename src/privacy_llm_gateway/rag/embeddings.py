"""Embeddings via Nebius Token Factory (Qwen3-Embedding-8B, OpenAI-compatible API).

The embedding provider is an external party, just like the LLM. So the same rules apply:
  * text is masked BEFORE it is embedded: personal data and confidential terms become generic
    type tokens ("[PERSON]"), secrets are redacted
  * restricted chunks are not embedded at all (see ingest); they are found only by the
    local Postgres full-text search, which also covers exact names and codenames that the
    masked vectors cannot know

Qwen3-Embedding supports Matryoshka truncation; 1024 dims keep the pgvector HNSW index
small (pgvector indexes vectors up to 2000 dims).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass

from openai import OpenAI

from ..privacy_filter import PrivacyFilter
from ..vault import PLACEHOLDER_RE, Vault

# Qwen3-Embedding is instruction-aware on the query side only.
QUERY_INSTRUCTION = ("Instruct: Given a question from an employee, retrieve the company "
                     "document passages that answer it\nQuery: ")


@dataclass
class EmbeddedQuery:
    vector: list[float]
    sent_text: str  # exactly what was sent to the provider (masked), shown in the inspector
    cached: bool = False


class NebiusEmbedder:
    def __init__(self, base_url: str, api_key: str, model: str, dims: int,
                 privacy_filter: PrivacyFilter):
        self.model_name = model
        self.dims = dims
        self.filter = privacy_filter
        self._client = OpenAI(base_url=base_url, api_key=api_key, timeout=60)
        # Repeated questions ("How many vacation days ...") are common in an assistant; the
        # cache key is the MASKED text, so it holds no personal data.
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="embed")
        # Measured on the hosted endpoint: p50 ~140 ms, but single calls up to 7 s. A second,
        # identical request after `hedge_after_s` cuts that tail (hedged request); whichever
        # answers first wins. Costs at most one extra embedding of a short query.
        self.hedge_after_s = 0.5

    def mask(self, text: str) -> str:
        """Mask for embedding: generic type tokens instead of numbered placeholders, because
        "<PERSON_1>" in one chunk and "<PERSON_1>" in another are different people."""
        masked = self.filter.mask(text, Vault()).text
        return PLACEHOLDER_RE.sub(lambda m: f"[{m.group(1)}]", masked)

    def _embed(self, texts: list[str]) -> list[list[float]]:
        resp = self._client.embeddings.create(model=self.model_name, input=texts,
                                              dimensions=self.dims)
        return [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]

    def embed_query(self, text: str) -> EmbeddedQuery:
        return self.embed_queries([text])[0]

    def embed_queries(self, texts: list[str]) -> list[EmbeddedQuery]:
        """Embed several query variants in ONE request (cache first, hedged against slow calls)."""
        sent = [self.mask(t) for t in texts]
        with self._lock:
            cached = {s: self._cache[s] for s in sent if s in self._cache}
            for s in cached:
                self._cache.move_to_end(s)
        missing = [s for s in dict.fromkeys(sent) if s not in cached]
        fresh: dict[str, list[float]] = {}
        if missing:
            vectors = self._hedged([QUERY_INSTRUCTION + s for s in missing])
            fresh = dict(zip(missing, vectors, strict=True))
            with self._lock:
                self._cache.update(fresh)
                while len(self._cache) > 512:
                    self._cache.popitem(last=False)
        return [EmbeddedQuery(cached.get(s) or fresh[s], s, cached=s in cached) for s in sent]

    def _hedged(self, inputs: list[str]) -> list[list[float]]:
        futures = [self._pool.submit(self._embed, inputs)]
        done, _ = wait(futures, timeout=self.hedge_after_s)
        if not done:
            futures.append(self._pool.submit(self._embed, inputs))
        while futures:
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for f in done:
                futures.remove(f)
                if f.exception() is None:
                    return f.result()
            if not futures:
                raise next(iter(done)).exception()
        raise RuntimeError("unreachable")

    def warm_up(self) -> None:
        """The first calls after idle took 4-8 s (measured); pay that at startup, not on
        the first user question."""
        self._embed(["warm-up"])

    def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        masked = [self.mask(t) for t in texts]
        out: list[list[float]] = []
        for i in range(0, len(masked), batch_size):
            out.extend(self._embed(masked[i:i + batch_size]))
        return out
