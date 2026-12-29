"""Create the schema (with row-level security) and index all documents.

Runs as the owner role. Chunk texts are masked before they go to the embedding API;
restricted chunks are not embedded at all (full-text search only).
Usage: uv run python scripts/ingest.py
"""

import time

from privacy_llm_gateway.config import get_settings
from privacy_llm_gateway.policy import Policy, load_company_terms
from privacy_llm_gateway.privacy_filter import PrivacyFilter
from privacy_llm_gateway.rag.documents import chunk_document, load_documents, load_users
from privacy_llm_gateway.rag.embeddings import NebiusEmbedder
from privacy_llm_gateway.rag.store import ingest, init_schema


def main() -> None:
    s = get_settings()
    report = load_documents(s.documents_dir)
    docs = report.documents
    users = load_users(s.users_path)
    for name, reason in report.quarantined:
        print(f"QUARANTINED {name}: {reason} (not indexed)")
    formats = {}
    for d in docs:
        formats[d.meta.format] = formats.get(d.meta.format, 0) + 1
    print("formats:", formats)
    chunks = [c for d in docs for c in chunk_document(d)]
    print(f"{len(docs)} documents, {len(chunks)} chunks, {len(users)} users")

    policy = Policy.load(s.policy_path)
    pf = PrivacyFilter(policy, load_company_terms(s.company_terms_path))
    embedder = NebiusEmbedder(s.llm_base_url, s.llm_api_key, s.embedding_model,
                              s.embedding_dims, pf)
    max_external = policy.documents.external_llm_max_classification
    to_embed = [c for c in chunks if c.doc.classification.level <= max_external.level]

    t0 = time.perf_counter()
    vectors = embedder.embed_passages([c.passage() for c in to_embed])
    by_id = dict(zip((c.chunk_id for c in to_embed), vectors, strict=True))
    embeddings = [by_id.get(c.chunk_id) for c in chunks]
    print(f"embedded {len(to_embed)} masked chunks with {s.embedding_model} in "
          f"{time.perf_counter() - t0:.1f}s; {len(chunks) - len(to_embed)} restricted chunks "
          "not embedded (full-text only)")

    init_schema(s.rag_owner_dsn, s.rag_app_password)
    ingest(s.rag_owner_dsn, users, chunks, embeddings)
    by_class = {}
    for d in docs:
        by_class[d.meta.classification.value] = by_class.get(d.meta.classification.value, 0) + 1
    print("indexed:", by_class)


if __name__ == "__main__":
    main()
