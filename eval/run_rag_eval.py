"""Retrieval quality + permission leaks for the RAG (no LLM involved, deterministic).

1. Retrieval: for each question, asked by a user who MAY read the answer document, is a chunk
   of that document in the top k?  -> hit@1 / hit@k per language, MRR
2. Permission matrix: every user asks every question (also the ones they may not see).
   Any returned chunk the user may not read (independent oracle from front matter) is a leak.
   (The classification gate for restricted chunks is tested in tests/test_rag_permissions.py.)

Usage: uv run python eval/run_rag_eval.py [--json eval/results/rag.json]
"""

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path

from privacy_llm_gateway.config import get_settings
from privacy_llm_gateway.policy import Policy, load_company_terms
from privacy_llm_gateway.privacy_filter import PrivacyFilter
from privacy_llm_gateway.rag.documents import load_documents, load_users
from privacy_llm_gateway.rag.embeddings import NebiusEmbedder
from privacy_llm_gateway.rag.store import DocumentStore

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()

    s = get_settings()
    k = s.rag_top_k
    docs = {d.meta.id: d.meta for d in load_documents(s.documents_dir).documents}
    users = load_users(s.users_path)
    questions = [json.loads(line) for line in
                 (ROOT / "data" / "eval" / "rag_questions.jsonl").read_text(encoding="utf-8").splitlines()]
    pf = PrivacyFilter(Policy.load(s.policy_path), load_company_terms(s.company_terms_path))
    store = DocumentStore(s.rag_app_dsn)
    embedder = NebiusEmbedder(s.llm_base_url, s.llm_api_key, s.embedding_model, s.embedding_dims, pf)

    for q in questions:  # sanity: the asking user must be allowed to read the answer document
        assert users[q["user"]].can_read(docs[q["doc"]]), q["id"]

    t0 = time.perf_counter()
    embeddings = {q["id"]: embedder.embed_query(q["q"]).vector for q in questions}
    embed_ms = (time.perf_counter() - t0) * 1000 / len(questions)

    # 1) retrieval quality ---------------------------------------------------------------------
    per_lang = defaultdict(lambda: {"n": 0, "hit1": 0, "hitk": 0, "rr": 0.0})
    misses, search_ms = [], []
    for q in questions:
        t = time.perf_counter()
        hits = store.search(q["user"], q["q"], embeddings[q["id"]], k)
        search_ms.append((time.perf_counter() - t) * 1000)
        ranks = [i for i, h in enumerate(hits, 1) if h.doc_id == q["doc"]]
        st = per_lang[q["lang"]]
        st["n"] += 1
        if ranks:
            st["hitk"] += 1
            st["hit1"] += ranks[0] == 1
            st["rr"] += 1 / ranks[0]
        else:
            misses.append({"id": q["id"], "q": q["q"], "expected": q["doc"],
                           "got": [h.doc_id for h in hits[:3]]})

    # 2) permission matrix ----------------------------------------------------------------------
    checks = leaks = 0
    leak_list = []
    matrix = {}
    for uid, user in users.items():
        returned_docs = set()
        for q in questions:
            hits = store.search(uid, q["q"], embeddings[q["id"]], k)
            for h in hits:
                checks += 1
                returned_docs.add(h.doc_id)
                if not user.can_read(docs[h.doc_id]):
                    leaks += 1
                    leak_list.append({"user": uid, "question": q["id"], "chunk": h.chunk_id})
        allowed = {d for d, m in docs.items() if user.can_read(m)}
        matrix[uid] = {"allowed_docs": len(allowed), "returned_docs": len(returned_docs),
                       "returned_but_not_allowed": sorted(returned_docs - allowed)}

    # report -----------------------------------------------------------------------------------
    print(f"{len(questions)} questions, {len(docs)} documents, {len(users)} users, top k = {k}\n")
    print("| Lang | n | hit@1 | hit@k | MRR |")
    print("|------|---|-------|-------|-----|")
    tot = {"n": 0, "hit1": 0, "hitk": 0, "rr": 0.0}
    for lang in ("de", "en", "fr"):
        st = per_lang[lang]
        for key in tot:
            tot[key] += st[key]
        print(f"| {lang.upper()} | {st['n']} | {st['hit1'] / st['n']:.0%} | {st['hitk'] / st['n']:.0%} | {st['rr'] / st['n']:.2f} |")
    print(f"| ALL | {tot['n']} | {tot['hit1'] / tot['n']:.0%} | {tot['hitk'] / tot['n']:.0%} | {tot['rr'] / tot['n']:.2f} |")
    search_ms.sort()
    print(f"\nlatency: embedding {embed_ms:.0f} ms/query (Nebius API, incl. masking), "
          f"search p50 {search_ms[len(search_ms) // 2]:.0f} ms, p95 {search_ms[int(len(search_ms) * .95)]:.0f} ms")
    if misses:
        print("\nMisses:")
        for m in misses:
            print(f"  {m['id']} {m['q']}\n      expected {m['expected']}, got {m['got']}")

    print(f"\nPermission matrix: {checks} returned chunks checked "
          f"({len(users)} users x {len(questions)} questions)")
    print("| User | clearance | may read | returned | leaks |")
    print("|------|-----------|----------|----------|-------|")
    for uid, row in matrix.items():
        print(f"| {uid} | {users[uid].clearance.value} | {row['allowed_docs']} docs | "
              f"{row['returned_docs']} docs | {len(row['returned_but_not_allowed'])} |")
    print(f"\nPERMISSION LEAKS: {leaks}")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"per_lang": per_lang, "misses": misses, "matrix": matrix,
                                         "leaks": leak_list, "checks": checks}, indent=2,
                                        ensure_ascii=False), encoding="utf-8")
    raise SystemExit(1 if leaks else 0)


if __name__ == "__main__":
    main()
