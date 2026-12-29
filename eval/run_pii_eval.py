"""Measure how well the privacy filter masks sensitive data (DE / EN / FR).

Metrics
  recall     share of expected values that are FULLY covered by masked spans
             (a name with only the last name masked counts as a leak)
  leaks      expected values that stay (partly) visible: the number that matters for privacy
  precision  share of masked spans that overlap an expected value
             (low precision = over-masking, which hurts answer quality)
  type_ok    covered values whose masked span also has the correct entity type

No LLM involved: this is deterministic and runs in CI.

Usage: uv run python eval/run_pii_eval.py [--json eval/results/pii.json]
"""

import argparse
import json
from collections import defaultdict
from pathlib import Path

from privacy_llm_gateway.policy import Action, Policy, load_company_terms
from privacy_llm_gateway.privacy_filter import PrivacyFilter

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "data" / "eval" / "pii_cases.jsonl"


def covered(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    """True if [start, end) is fully covered by the union of spans."""
    pos = start
    for s, e in sorted(spans):
        if s <= pos < e:
            pos = e
        if pos >= end:
            return True
    return pos >= end


def evaluate(pf: PrivacyFilter, cases: list[dict]) -> dict:
    stats = defaultdict(lambda: {"expected": 0, "covered": 0, "type_ok": 0})
    lang_stats = defaultdict(lambda: {"expected": 0, "covered": 0, "findings": 0, "tp_findings": 0})
    leaks, false_positives = [], []
    language_errors = []

    for case in cases:
        lang, text = case["lang"], case["text"]
        detected_lang, results = pf.detect(text)  # same path as production: auto language
        if detected_lang != lang:
            language_errors.append({"id": case["id"], "expected": lang, "detected": detected_lang})
        spans = pf._merge_overlaps(results)
        span_ranges = [(s, e) for s, e, _ in spans]

        expected_ranges = []
        for ent in case["entities"]:
            start = text.index(ent["value"])
            end = start + len(ent["value"])
            expected_ranges.append((start, end))
            key = (ent["type"], lang)
            stats[key]["expected"] += 1
            lang_stats[lang]["expected"] += 1
            if covered(start, end, span_ranges):
                stats[key]["covered"] += 1
                lang_stats[lang]["covered"] += 1
                if any(s <= start and end <= e and r.entity_type == ent["type"] for s, e, r in spans):
                    stats[key]["type_ok"] += 1
            else:
                leaks.append({"id": case["id"], "type": ent["type"], "value": ent["value"]})

        for s, e, r in spans:
            lang_stats[lang]["findings"] += 1
            if any(s < ee and ss < e for ss, ee in expected_ranges):
                lang_stats[lang]["tp_findings"] += 1
            else:
                false_positives.append({"id": case["id"], "type": r.entity_type,
                                        "text": text[s:e], "score": round(r.score, 2)})

    return {"by_entity": stats, "by_lang": lang_stats, "leaks": leaks,
            "false_positives": false_positives, "language_errors": language_errors}


def pct(a: int, b: int) -> str:
    return f"{a / b:.0%}" if b else "–"


def print_report(res: dict, langs: list[str]) -> None:
    by_entity = res["by_entity"]
    entities = sorted({e for e, _ in by_entity})
    print("\nRecall by entity type (values fully masked / expected)\n")
    print(f"| {'Entity':18} | " + " | ".join(f"{l.upper():>9}" for l in langs) + " |")
    print(f"|{'-' * 20}|" + "|".join("-" * 11 for _ in langs) + "|")
    for ent in entities:
        cells = []
        for l in langs:
            s = by_entity.get((ent, l))
            cells.append(f"{s['covered']}/{s['expected']}".rjust(9) if s else "–".rjust(9))
        print(f"| {ent:18} | " + " | ".join(cells) + " |")

    print("\nBy language\n")
    print("| Lang | Recall | Precision | Leaks | False positives |")
    print("|------|--------|-----------|-------|-----------------|")
    for l in langs:
        s = res["by_lang"][l]
        n_leaks = sum(1 for x in res["leaks"] if x["id"].startswith(l))
        n_fp = sum(1 for x in res["false_positives"] if x["id"].startswith(l))
        print(f"| {l.upper():4} | {pct(s['covered'], s['expected']):>6} | "
              f"{pct(s['tp_findings'], s['findings']):>9} | {n_leaks:5} | {n_fp:15} |")
    tot = {k: sum(res["by_lang"][l][k] for l in langs) for k in ("expected", "covered", "findings", "tp_findings")}
    print(f"| ALL  | {pct(tot['covered'], tot['expected']):>6} | {pct(tot['tp_findings'], tot['findings']):>9} | "
          f"{len(res['leaks']):5} | {len(res['false_positives']):15} |")

    if res["leaks"]:
        print("\nLeaks (value not fully masked):")
        for x in res["leaks"]:
            print(f"  {x['id']:12} {x['type']:18} {x['value']}")
    if res["false_positives"]:
        print("\nFalse positives (masked although not sensitive):")
        for x in res["false_positives"]:
            print(f"  {x['id']:12} {x['type']:18} {x['text']!r} ({x['score']})")
    if res["language_errors"]:
        print("\nLanguage detection errors:")
        for x in res["language_errors"]:
            print(f"  {x['id']:12} expected {x['expected']}, detected {x['detected']}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path, help="also write the full result as JSON")
    args = parser.parse_args()

    policy = Policy.load(ROOT / "config" / "policy.yaml")
    pf = PrivacyFilter(policy, load_company_terms(ROOT / "config" / "company_terms.yaml"))
    cases = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line]
    # Only entity types the policy acts on are expected to be masked.
    for c in cases:
        c["entities"] = [e for e in c["entities"]
                         if (r := policy.rule(e["type"])) and r.action is not Action.ALLOW]

    res = evaluate(pf, cases)
    print(f"{len(cases)} cases, {sum(len(c['entities']) for c in cases)} expected values")
    print_report(res, policy.languages)

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        serializable = {**res, "by_entity": {f"{e}|{l}": v for (e, l), v in res["by_entity"].items()}}
        args.json.write_text(json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
