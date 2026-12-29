"""FastAPI app: an OpenAI-compatible /v1/chat/completions endpoint in front of any LLM.

Run:  uv run uvicorn privacy_llm_gateway.app:app --port 8000
Use:  any OpenAI SDK with base_url="http://localhost:8000/v1"
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .config import get_settings
from .gateway import Gateway, OpenAICompatibleClient, scrub_for_tracing
from .policy import Policy, load_company_terms
from .privacy_filter import PrivacyFilter, RequestBlocked
from .rag.assistant import RagAssistant
from .rag.documents import load_users
from .rag.embeddings import NebiusEmbedder
from .rag.store import DocumentStore
from .vault import Vault

STATIC_DIR = Path(__file__).parent / "web"

log = logging.getLogger("privacy_llm_gateway")

# Parameters forwarded to the provider. Everything else is dropped on purpose (e.g. `tools`,
# `stream`): M1 only supports plain, non-streaming chat.
FORWARDED_PARAMS = {"temperature", "top_p", "max_tokens", "stop", "seed", "presence_penalty",
                    "frequency_penalty"}


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str | None = None  # ignored: the gateway decides which model is used
    messages: list[ChatMessage]
    stream: bool = False
    user: str | None = None


def build_gateway() -> Gateway:
    s = get_settings()
    policy = Policy.load(s.policy_path)
    privacy_filter = PrivacyFilter(policy, load_company_terms(s.company_terms_path))
    llm = OpenAICompatibleClient(s.llm_base_url, s.llm_api_key, s.llm_model, s.llm_timeout_s)
    langfuse = None
    if s.langfuse_enabled and s.langfuse_public_key and s.langfuse_secret_key:
        from langfuse import Langfuse

        # flush_interval=1: traces are exported in the background within a second, so the
        # "Trace" link in the UI works without flushing inside the request.
        langfuse = Langfuse(public_key=s.langfuse_public_key, secret_key=s.langfuse_secret_key,
                            host=s.langfuse_host, mask=scrub_for_tracing, flush_interval=1)
    return Gateway(privacy_filter, llm, langfuse)


def build_assistant(gateway: Gateway) -> RagAssistant | None:
    s = get_settings()
    if not s.rag_app_dsn:
        return None
    embedder = NebiusEmbedder(s.llm_base_url, s.llm_api_key, s.embedding_model,
                              s.embedding_dims, gateway.filter)
    return RagAssistant(gateway.filter, gateway.llm, DocumentStore(s.rag_app_dsn), embedder,
                        load_users(s.users_path), s.rag_top_k, gateway.langfuse,
                        embedding_timeout_s=s.embedding_timeout_s)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not hasattr(app.state, "gateway"):  # tests inject their own gateway
        app.state.gateway = build_gateway()
    if not hasattr(app.state, "assistant"):
        app.state.assistant = build_assistant(app.state.gateway)
    # Warm up before the first request: spaCy models, the embedding endpoint (first calls
    # after idle took 4-8 s) and the database pool.
    app.state.gateway.filter.mask("warm-up", Vault(), language="en")
    assistant: RagAssistant | None = app.state.assistant
    if assistant is not None and isinstance(assistant.embedder, NebiusEmbedder):
        async def warm():
            for fn in (assistant.embedder.warm_up,
                       lambda: assistant.store.visible_scope("warm-up")):
                try:
                    await asyncio.to_thread(fn)
                except Exception as exc:  # noqa: BLE001 - warm-up is best effort
                    log.warning("warm-up failed: %s", type(exc).__name__)

        async def keep_warm():
            # The hosted embedding endpoint answered the first call after idle in up to 7 s.
            # A tiny request every 45 s keeps it warm (a few tokens per minute).
            while True:
                await asyncio.sleep(45)
                try:
                    await asyncio.to_thread(assistant.embedder.warm_up)
                except Exception as exc:  # noqa: BLE001 - keep-warm must never crash the app
                    log.debug("keep-warm failed: %s", type(exc).__name__)
        app.state.background = [asyncio.create_task(warm()), asyncio.create_task(keep_warm())]
    yield
    if app.state.gateway.langfuse:
        app.state.gateway.langfuse.flush()
    for task in getattr(app.state, "background", []):
        task.cancel()
    if assistant is not None:
        assistant.store.close()


app = FastAPI(title="privacy-llm-gateway", version="0.1.0", lifespan=lifespan)


def _error(status: int, type_: str, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"error": {"type": type_, "message": message, **extra}})


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.post("/v1/chat/completions")
async def chat_completions(body: ChatRequest, request: Request):
    if body.stream:
        return _error(400, "unsupported", "streaming is not supported yet")
    gateway: Gateway = request.app.state.gateway
    params = {k: v for k, v in (body.model_extra or {}).items() if k in FORWARDED_PARAMS}
    try:
        res = await gateway.chat([m.model_dump() for m in body.messages], params,
                                 user_id=body.user)
    except RequestBlocked as exc:
        # 422: the request is well-formed but violates the data protection policy.
        return _error(422, "privacy_policy_violation",
                      "The request contains data that must not be sent to an external LLM.",
                      entity_types=exc.entity_types)
    except Exception as exc:  # noqa: BLE001 - provider down, timeout, ... -> 502
        # Log only the exception type: provider errors can echo the request body.
        log.error("LLM call failed: %s", type(exc).__name__)
        return _error(502, "upstream_error", "The LLM provider did not answer.")

    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": gateway.llm.model,
        "choices": [{"index": 0, "finish_reason": res.finish_reason,
                     "message": {"role": "assistant", "content": res.text}}],
        "usage": {"prompt_tokens": res.usage.get("input", 0),
                  "completion_tokens": res.usage.get("output", 0),
                  "total_tokens": sum(res.usage.values())},
        # Extra field, ignored by OpenAI clients: what was masked (counts only, no values).
        "privacy": {"masked": res.entity_counts, "mask_ms": round(res.mask_ms, 1)},
    }


# --- Assistant API for the web UI (milestone 2) -------------------------------------------

class AssistantRequest(BaseModel):
    # Demo only: the UI picks an identity. In production the user id comes from the verified
    # SSO token (OIDC), never from the request body.
    user_id: str
    messages: list[ChatMessage]
    # chunk ids cited in the previous answer: a retrieval hint for follow-ups, re-checked by RLS
    context_chunks: list[str] = Field(default_factory=list, max_length=12)


@app.get("/api/users")
async def list_users(request: Request):
    assistant: RagAssistant | None = request.app.state.assistant
    if assistant is None:
        return _error(503, "rag_disabled", "RAG is not configured (RAG_APP_DSN).")
    return [{"id": u.user_id, "name": u.name, "title": u.title, "lang": u.lang,
             "clearance": u.clearance.value, "groups": u.groups}
            for u in assistant.users.values()]


@app.get("/api/config")
async def ui_config():
    s = get_settings()
    return {"langfuse_url": s.langfuse_host,
            "langfuse_trace_url": f"{s.langfuse_host}/project/{s.langfuse_project_id}/traces/",
            "model": s.llm_model,
            "external_llm_max_classification":
                app.state.gateway.policy.documents.external_llm_max_classification.value}


@app.post("/api/assistant")
async def assistant_chat(body: AssistantRequest, request: Request):
    assistant: RagAssistant | None = request.app.state.assistant
    if assistant is None:
        return _error(503, "rag_disabled", "RAG is not configured (RAG_APP_DSN).")
    t0 = time.perf_counter()
    try:
        res = await assistant.ask(body.user_id, [m.model_dump() for m in body.messages],
                                  body.context_chunks)
    except PermissionError:
        return _error(403, "forbidden", "Unknown user.")
    except Exception as exc:  # noqa: BLE001 - any upstream failure -> 502, input not echoed
        log.error("assistant failed: %s", type(exc).__name__)
        return _error(502, "upstream_error", "The assistant could not answer.")
    out = res.to_dict()
    out["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


def _sse(event: dict) -> str:
    payload = {k: (asdict(v) if is_dataclass(v) else
                   [asdict(x) if is_dataclass(x) else x for x in v] if isinstance(v, list) else v)
               for k, v in event.items()}
    return f"event: {event['type']}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@app.post("/api/assistant/stream")
async def assistant_stream(body: AssistantRequest, request: Request):
    """Server-sent events: progress, step, sources, token, done (see rag/assistant.py)."""
    assistant: RagAssistant | None = request.app.state.assistant
    if assistant is None:
        return _error(503, "rag_disabled", "RAG is not configured (RAG_APP_DSN).")
    if body.user_id not in assistant.users:
        return _error(403, "forbidden", "Unknown user.")
    messages = [m.model_dump() for m in body.messages]

    async def events():
        t0 = time.perf_counter()
        async for event in assistant.stream(body.user_id, messages, body.context_chunks):
            if await request.is_disconnected():  # user pressed stop / closed the tab
                break
            if event["type"] == "done":
                event = {"type": "done", "response": event["response"],
                         "total_ms": round((time.perf_counter() - t0) * 1000, 1)}
            yield _sse(event)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/documents/{doc_id}")
async def get_document(doc_id: str, user_id: str, request: Request):
    """Full document for the source viewer, read through RLS as this user. Not found and
    not allowed give the same 404, so the API does not reveal which documents exist."""
    assistant: RagAssistant | None = request.app.state.assistant
    if assistant is None or user_id not in assistant.users:
        return _error(404, "not_found", "Document not found.")
    doc = await asyncio.to_thread(assistant.store.get_document, user_id, doc_id)
    if doc is None:
        return _error(404, "not_found", "Document not found.")
    return doc


@app.get("/api/documents/{doc_id}/file")
async def get_document_file(doc_id: str, user_id: str, request: Request):
    """The original file (PDF opens in the browser viewer). Same RLS check as above."""
    assistant: RagAssistant | None = request.app.state.assistant
    if assistant is None or user_id not in assistant.users:
        return _error(404, "not_found", "Document not found.")
    doc = await asyncio.to_thread(assistant.store.get_document, user_id, doc_id)
    if doc is None:
        return _error(404, "not_found", "Document not found.")
    base = get_settings().documents_dir.resolve()
    path = (base / doc["source_file"]).resolve()
    if base not in path.parents or not path.is_file():  # never serve outside the folder
        return _error(404, "not_found", "Document not found.")
    media = {"pdf": "application/pdf", "md": "text/markdown; charset=utf-8",
             "txt": "text/plain; charset=utf-8",
             "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    disposition = "inline" if doc["format"] in ("pdf", "md", "txt") else "attachment"
    return FileResponse(path, media_type=media.get(doc["format"]),
                        content_disposition_type=disposition, filename=path.name)


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
