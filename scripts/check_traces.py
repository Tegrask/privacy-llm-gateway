"""Audit: fetch the latest observations from Langfuse and search them for raw demo values.

Proves on the real backend (not just in unit tests) that no original value was stored.
Usage: uv run python scripts/check_traces.py [--since-minutes 30]   (after the demo scripts)
"""

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
os.environ.setdefault("LANGFUSE_BASE_URL", os.environ.get("LANGFUSE_HOST", "http://localhost:3000"))

from langfuse import get_client

RAW_VALUES = [
    # scripts/demo.py (milestone 1)
    "Anna Weber", "anna.weber@lumora.local", "DE89 3704 0044 0532 0130 00", "James Carter",
    "Brightwater Logistics", "Nightjar", "07700 900123", "Camille Dubois",
    "12 rue de la République", "4111 1111 1111 1111",
    # personal data and confidential terms inside the RAG documents (scripts/demo_rag.py)
    "Katrin Vogel", "katrin.vogel@helvion.example", "4410 2231", "Helvion", "Mia Keller",
    "Tom Harris", "Daniel Schmitt",
    # restricted canaries: must never leave, not even masked
    "71 500 €", "BEM-2026-031", "64 million",
]

parser = argparse.ArgumentParser()
parser.add_argument("--since-minutes", type=int, default=24 * 60)
args = parser.parse_args()
since = datetime.now(UTC) - timedelta(minutes=args.since_minutes)

api = get_client().api
resp = api.observations.get_many(limit=100, fields="core,basic,io,metadata",
                                 from_start_time=since)
observations = [o.dict() if hasattr(o, "dict") else o for o in resp.data]
dump = json.dumps(observations, ensure_ascii=False, default=str)

print(f"{len(observations)} observations since {since:%H:%M} UTC fetched")
for o in observations[:6]:
    io = json.dumps(o.get("input"), ensure_ascii=False, default=str)
    print(f"  {o.get('name', '?'):16} input={io[:100]}")
print(f"placeholders found: {dump.count('<PERSON_')} x PERSON, {dump.count('<IBAN_CODE_')} x IBAN")
leaks = [v for v in RAW_VALUES if v in dump]
print("LEAKS:", leaks if leaks else "none")
sys.exit(1 if leaks else 0)
