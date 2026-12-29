# privacy-llm-gateway

A compliance-first enterprise assistant: employees use an external LLM **without sending
personal data or company secrets to the provider**, and get answers **only from documents
they are allowed to read**. Built for the fictional *Lumora Group*, tested in German, English
and French.

## How it works

```mermaid
%%{init: {"theme": "base", "themeVariables": {"background": "#ffffff", "primaryColor": "#ffffff", "primaryTextColor": "#111111", "primaryBorderColor": "#333333", "lineColor": "#888888", "clusterBkg": "#f6f6fa", "clusterBorder": "#555555", "titleColor": "#111111", "edgeLabelBackground": "#ffffff", "fontSize": "15px"}}}%%
flowchart LR
    subgraph Input
        D["Documents<br/>MD · PDF · DOCX · TXT"]
        L["Labels<br/>Purview · library export"]
    end
    subgraph Ingestion
        C["Classify + chunk<br/>strictest label wins"]
        M1["Mask PII<br/>Presidio + spaCy"]
        E["Embedding<br/>Qwen3-Embedding-8B"]
    end
    subgraph Storage
        P[("Postgres + pgvector<br/>row-level security")]
    end
    subgraph Query
        Q["User question<br/>+ identity"]
        S["Hybrid search<br/>vector + full-text, as this user"]
        G["Classification gate<br/>restricted stays inside"]
        M2["Mask question + sources"]
        LLM["LLM<br/>DeepSeek-V4.1-Flash"]
    end
    subgraph Output
        A["Answer + citations<br/>placeholders restored"]
    end
    D --> C
    L --> C
    C --> M1 --> E --> P
    Q --> S
    P <--> S
    S --> G --> M2 --> LLM --> A

    classDef in fill:#e1f5fe,stroke:#333,color:#111
    classDef store fill:#f3e5f5,stroke:#333,color:#111
    classDef model fill:#fff3e0,stroke:#333,color:#111
    classDef out fill:#e8f5e9,stroke:#333,color:#111
    class D,L,Q in
    class P store
    class E,LLM model
    class A out
```

Three independent layers, each enforced where it cannot be skipped:

| Layer | Question | Enforced in |
|---|---|---|
| Row-level security | May **this user** read the document? | Postgres policy; the app role cannot bypass it |
| Classification gate | May this text **leave the company**? | `policy.yaml`: up to `confidential` only |
| Privacy filter | Which **values** must be hidden? | Presidio + spaCy (DE/EN/FR) + company term lists |

```text
User:  Schreib Anna Weber (anna.weber@lumora.local), die Erstattung geht auf DE89 3704 0044 0532 0130 00.
LLM:   Schreib <PERSON_1> (<EMAIL_ADDRESS_1>), die Erstattung geht auf <IBAN_CODE_1>.
User ← "Hallo Anna Weber, ... geht diese Woche auf DE89 3704 0044 0532 0130 00 ein."
```

Personal data is pseudonymized and restored in the answer, secrets are redacted, credit card
numbers block the request (HTTP 422). The originals live only in a per-request vault; traces in
the self-hosted Langfuse contain masked text only. Rules live in
[`config/policy.yaml`](config/policy.yaml), not in code.

## Architecture

```mermaid
%%{init: {"theme": "base", "themeVariables": {"background": "#ffffff", "primaryColor": "#ffffff", "primaryTextColor": "#111111", "primaryBorderColor": "#333333", "lineColor": "#888888", "clusterBkg": "#f6f6fa", "clusterBorder": "#555555", "titleColor": "#111111", "edgeLabelBackground": "#ffffff", "fontSize": "15px"}}}%%
flowchart TB
    subgraph Frontend["Web UI (plain JS)"]
        UI["Chat + streaming"]
        SV["Source viewer"]
        IN["Inspector"]
    end
    subgraph API["Backend API (FastAPI)"]
        R1["/api/assistant/stream (SSE)"]
        R2["/api/documents (RLS)"]
        R3["/v1/chat/completions"]
    end
    subgraph Services
        RA["RagAssistant"]
        PF["PrivacyFilter + Vault"]
        DS["DocumentStore"]
        EM["Embedder<br/>cache · hedging"]
    end
    subgraph Data["Data storage (inside)"]
        PG[("Postgres + pgvector")]
        FS["Document files"]
        LF["Langfuse (self-hosted)"]
    end
    subgraph External["External API: masked data only"]
        NB["Nebius Token Factory<br/>LLM + embeddings"]
    end
    UI --> R1
    SV --> R2
    R1 --> RA
    R3 --> PF
    R2 --> DS
    RA --> PF
    RA --> DS
    RA --> EM
    DS --> PG
    R2 --> FS
    RA --> LF
    EM --> NB
    RA --> NB

    classDef ui fill:#e1f5fe,stroke:#333,color:#111
    classDef api fill:#f3e5f5,stroke:#333,color:#111
    classDef svc fill:#e8f5e9,stroke:#333,color:#111
    classDef data fill:#fce4ec,stroke:#333,color:#111
    classDef ext fill:#fff3e0,stroke:#333,color:#111
    class UI,SV,IN ui
    class R1,R2,R3 api
    class RA,PF,DS,EM svc
    class PG,FS,LF data
    class NB ext
```

## Results

| | |
|---|---|
| PII masking, 198 cases DE/EN/FR | recall **97 %**, precision **99 %** (all 8 misses are person names, spaCy NER) |
| Retrieval, 30 questions incl. cross-lingual | hit@6 **100 %**, hit@1 77 %, MRR 0.86 |
| Permission matrix, 5 users × 30 questions | **0 leaks** in 870 returned passages |
| Restricted content in what the LLM receives | never, not even for authorized users |
| Langfuse audit after live runs | 0 raw values |
| Speed (live) | first token 0.3–0.7 s, full answer ~1 s |

The audit of real traces found two leaks during development (document titles in the retrieval
span, "Lumora" masked as a person); both are fixed and covered by regression tests.

## Documents

15 documents (MD, PDF, DOCX) from `public` to `restricted`, 5 users from contractor to CFO.
Classification comes from where companies keep it: front matter (MD), the embedded Microsoft
Purview label (DOCX), a library permissions export (`manifest.yaml`, PDF/TXT). If two sources
disagree, the stricter one wins; unlabeled files are quarantined, never indexed with a default.

## Web UI

`http://localhost:8000`: streamed answers with inline citations. Clicking a source opens the
document beside the chat with the supporting passages highlighted (PDFs at the right page).
The inspector shows what happened for *that* question: hits, withheld passages, the exact
masked prompt, timings, and a link to the Langfuse trace. Identity switch for the demo; in
production the user comes from the SSO token.

## Run it

Requirements: Python 3.13, [uv](https://docs.astral.sh/uv/), Docker.

```bash
uv sync
uv run python scripts/setup_langfuse.py      # secrets + .env; then set LLM_API_KEY in .env
docker compose -f infra/langfuse/docker-compose.yml -f infra/langfuse/docker-compose.override.yml up -d
uv run python scripts/setup_rag_db.py
docker compose -f infra/rag/docker-compose.yml --env-file infra/rag/.env up -d
uv run python scripts/ingest.py              # schema with RLS + masked embeddings
uv run uvicorn privacy_llm_gateway.app:app --port 8000

uv run pytest                                # 70 tests
uv run python eval/run_pii_eval.py           # after eval/build_dataset.py
uv run python eval/run_rag_eval.py
uv run python scripts/check_traces.py        # audit Langfuse for raw values
```

## Design decisions

See [`docs/adr/`](docs/adr): pseudonymize before the LLM (0001), access control in Postgres
RLS (0002), classification gate (0003), masked hosted embeddings (0004), document formats and
labels (0005).

## Limitations

- Person names depend on spaCy NER; health terms use an incomplete lexicon.
- Restricted documents get no generated answer (a local model is the next step).
- Small corpus: the numbers show the pipeline works, not that it scales. No OCR for scans.
- Pseudonymization is not anonymization: the provider still sees the context of a request.
