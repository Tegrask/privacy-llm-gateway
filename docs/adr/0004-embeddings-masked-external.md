# ADR 0004: Hosted embeddings on masked text, restricted chunks full-text only

**Status:** accepted · milestone 2 (replaces a first draft with a local embedding model)

## Context
Embeddings need a model. A local model (multilingual-e5-large, about 2.2 GB) keeps documents
in-house, but adds a large download and RAM on the gateway host; on the development machine
it competed with the other services for memory. The provider we already use for the LLM
(Nebius Token Factory) offers Qwen3-Embedding-8B through the same API.

## Decision
Use Qwen3-Embedding-8B via Token Factory (1024 dims, Matryoshka truncation), and treat the
embedding API like the LLM: an external party that only receives masked text.

- Chunks and queries are masked before embedding. Placeholders become generic type tokens
  (`[PERSON]`, `[CUSTOMER]`), because numbered placeholders mean different people in
  different chunks.
- Restricted chunks are not embedded at all. They are found only by Postgres full-text
  search, which runs inside the company on the raw text.
- Retrieval is hybrid (vector + full-text, reciprocal rank fusion). Full-text search finds
  exactly what the masked vectors cannot know: names, codenames, ticket numbers.

## Consequences
Measured on 30 DE/EN/FR questions: hit@6 = 100 %, hit@1 = 77 %, 0 permission leaks in 870
checked results. One network round trip per question (about 0.3 to 1 s, with spikes of
several seconds). The provider sees masked document text for public, internal and
confidential chunks, the same exposure the LLM already has.
