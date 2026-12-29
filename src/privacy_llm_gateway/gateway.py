r"""The gateway pipeline: mask -> LLM -> restore, traced in Langfuse with masked data only.

    client --raw--> [mask] --masked--> LLM provider --masked--> [restore] --raw--> client
                       \________ Langfuse trace: masked text + entity counts ________/

The original values exist only in the per-request Vault (memory). They are never sent to the
LLM provider and never written to the trace.
"""

from __future__ import annotations

import contextvars
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Protocol

from .policy import Policy
from .privacy_filter import MaskResult, PrivacyFilter, RequestBlocked
from .vault import PLACEHOLDER_RE, Vault

PLACEHOLDER_INSTRUCTION = (
    "Some values in this conversation were replaced by placeholders such as <PERSON_1> or "
    "<EMAIL_ADDRESS_1> for data protection. Treat each placeholder as the real value, keep it "
    "exactly as written (including the angle brackets) whenever you refer to it, and never try "
    "to guess the original. [REDACTED:...] marks removed secrets."
)

# The vault of the request currently being processed. Read by the Langfuse mask callback.
_current_vault: contextvars.ContextVar[Vault | None] = contextvars.ContextVar(
    "current_vault", default=None)


def scrub_for_tracing(*, data: Any, **_: Any) -> Any:
    """Langfuse `mask` callback: second line of defence, scrub originals from all trace data."""
    vault = _current_vault.get()
    if vault is None or not len(vault):
        return data
    if isinstance(data, str):
        return vault.scrub(data)
    if isinstance(data, dict):
        return {k: scrub_for_tracing(data=v) for k, v in data.items()}
    if isinstance(data, list | tuple):
        return [scrub_for_tracing(data=v) for v in data]
    return data


@dataclass
class LLMResult:
    text: str
    finish_reason: str | None
    usage: dict[str, int]


class LLMClient(Protocol):
    model: str

    async def complete(self, messages: list[dict], params: dict[str, Any]) -> LLMResult: ...


class OpenAICompatibleClient:
    """Any OpenAI-compatible provider (here: Nebius Token Factory)."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout_s: float = 60.0):
        from openai import AsyncOpenAI

        self.model = model
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=timeout_s)

    async def complete(self, messages: list[dict], params: dict[str, Any]) -> LLMResult:
        resp = await self._client.chat.completions.create(
            model=self.model, messages=messages, **params)
        choice = resp.choices[0]
        usage = {}
        if resp.usage:
            usage = {"input": resp.usage.prompt_tokens, "output": resp.usage.completion_tokens}
        return LLMResult(text=choice.message.content or "", finish_reason=choice.finish_reason,
                         usage=usage)

    async def stream(self, messages: list[dict], params: dict[str, Any]):
        """Yield text deltas; the last item is an LLMResult with finish reason and usage."""
        resp = await self._client.chat.completions.create(
            model=self.model, messages=messages, stream=True,
            stream_options={"include_usage": True}, **params)
        text, finish, usage = [], None, {}
        async for chunk in resp:
            if chunk.usage:
                usage = {"input": chunk.usage.prompt_tokens, "output": chunk.usage.completion_tokens}
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            finish = choice.finish_reason or finish
            if choice.delta and choice.delta.content:
                text.append(choice.delta.content)
                yield choice.delta.content
        yield LLMResult(text="".join(text), finish_reason=finish, usage=usage)


@dataclass
class GatewayResponse:
    text: str  # restored, for the client only
    masked_text: str  # what the LLM actually wrote
    finish_reason: str | None
    usage: dict[str, int]
    entity_counts: dict[str, int]
    mask_ms: float
    llm_ms: float


def _summary(results: list[MaskResult]) -> dict[str, Any]:
    counts = Counter(f.entity_type for r in results for f in r.findings)
    actions = Counter(f.action.value for r in results for f in r.findings)
    return {"entity_counts": dict(counts), "action_counts": dict(actions),
            "languages": sorted({r.language for r in results})}


class Gateway:
    def __init__(self, privacy_filter: PrivacyFilter, llm: LLMClient, langfuse=None):
        self.filter = privacy_filter
        self.llm = llm
        self.langfuse = langfuse

    @property
    def policy(self) -> Policy:
        return self.filter.policy

    async def chat(self, messages: list[dict], params: dict[str, Any] | None = None,
                   user_id: str | None = None) -> GatewayResponse:
        vault = Vault()
        token = _current_vault.set(vault)
        try:
            if self.langfuse is None:
                return await self._chat(messages, params or {}, vault, trace=None)
            from langfuse import propagate_attributes

            with self.langfuse.start_as_current_observation(
                    name="gateway.chat", as_type="span") as root, \
                    propagate_attributes(user_id=user_id, tags=["privacy-gateway"],
                                         trace_name="chat"):
                return await self._chat(messages, params or {}, vault, trace=root)
        finally:
            _current_vault.reset(token)

    async def _chat(self, messages, params, vault: Vault, trace) -> GatewayResponse:
        # 1) mask
        t0 = time.perf_counter()
        guard = (trace.start_observation(name="privacy.mask", as_type="guardrail")
                 if trace else None)
        try:
            masked_messages, results = self.filter.mask_messages(messages, vault)
        except RequestBlocked as exc:
            if guard:
                guard.update(level="WARNING", status_message=str(exc),
                             output={"blocked": exc.entity_types})
                guard.end()
                trace.update(level="WARNING", status_message="blocked by privacy policy",
                             output={"blocked": exc.entity_types})
            raise
        mask_ms = (time.perf_counter() - t0) * 1000
        summary = _summary(results)
        if guard:
            # Only the masked messages and counts. Positions/scores could help debugging,
            # but counts are enough and leak nothing about the structure of the input.
            guard.update(input={"messages": len(messages)},
                         output={"messages": masked_messages},
                         metadata={**summary, "mask_ms": round(mask_ms, 1)})
            guard.end()

        llm_messages = [{"role": "system", "content": PLACEHOLDER_INSTRUCTION}, *masked_messages] \
            if len(vault) else masked_messages

        # 2) LLM call with masked data only
        t1 = time.perf_counter()
        gen = (trace.start_observation(name="llm.completion", as_type="generation",
                                       model=self.llm.model, input=llm_messages,
                                       model_parameters={k: v for k, v in params.items()
                                                         if isinstance(v, str | int | float | bool)})
               if trace else None)
        try:
            result = await self.llm.complete(llm_messages, params)
        except Exception as exc:
            if gen:
                gen.update(level="ERROR", status_message=type(exc).__name__)
                gen.end()
            raise
        llm_ms = (time.perf_counter() - t1) * 1000
        if gen:
            gen.update(output=result.text, usage_details=result.usage or None,
                       metadata={"finish_reason": result.finish_reason,
                                 "empty_answer": not result.text.strip()})
            gen.end()

        # 3) restore for the client. The restored text is NOT traced.
        restored = vault.restore(result.text)
        if trace:
            trace.update(input={"messages": masked_messages}, output=result.text,
                         metadata={**summary, "mask_ms": round(mask_ms, 1),
                                   "llm_ms": round(llm_ms, 1),
                                   "placeholders_in_answer": len(PLACEHOLDER_RE.findall(result.text))})
        return GatewayResponse(text=restored, masked_text=result.text,
                               finish_reason=result.finish_reason, usage=result.usage,
                               entity_counts=summary["entity_counts"],
                               mask_ms=mask_ms, llm_ms=llm_ms)
