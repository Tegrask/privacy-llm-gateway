"""Ask the same questions as different users through the assistant API (what the UI does).

Usage: uv run python scripts/demo_rag.py   (gateway must run on localhost:8000)
"""

import httpx

CASES = [
    ("mia.keller", "What is the total contract value with Helvion AG and who is our contact there?"),
    ("tom.harris", "What is the total contract value with Helvion AG and who is our contact there?"),
    ("tom.harris", "When is the general availability of Project Nightjar?"),
    ("claire.martin", "Quelle est la fourchette de salaire d'un développeur confirmé ?"),
    ("sam.lee", "Wie viele Urlaubstage habe ich bei einer Vier-Tage-Woche?"),
    ("mia.keller", "Puis-je travailler depuis Lisbonne pendant deux semaines ?"),
]

with httpx.Client(base_url="http://127.0.0.1:8000", timeout=120) as http:
    for user, q in CASES:
        r = http.post("/api/assistant", json={"user_id": user, "messages": [{"role": "user", "content": q}]})
        res = r.json()
        print("=" * 90, f"\n[{user}] {q}")
        if r.status_code != 200:
            print("ERROR", r.status_code, res)
            continue
        print("ANSWER:", res["answer"].replace("\n", " ")[:400])
        print("SOURCES:", [(s["n"], s["doc_id"], s["classification"], "sent" if s["sent_to_llm"] else "WITHHELD")
                           for s in res["sources"]][:6])
        steps = {s["id"]: s for s in res["steps"]}
        print("EMBEDDED (sent to Nebius):", steps["retrieval"]["detail"]["embedding"]["sent_text"])
        if "masking" in steps and steps["masking"]["status"] == "ok":
            print("LLM SAW QUESTION:", steps["masking"]["detail"]["masked_question"])
            print("MASKED:", steps["masking"]["detail"]["entity_counts"])
        print("STEPS:", " -> ".join(f"{s['id']}({s['status']},{s['ms']:.0f}ms)" for s in res["steps"]),
              f"| total {res['total_ms']:.0f} ms | trace {res['trace_id']}")
