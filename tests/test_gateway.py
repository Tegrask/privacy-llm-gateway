"""End-to-end through the HTTP API with a fake LLM and an in-memory trace exporter.

The two core promises are tested here:
  1. no original value reaches the LLM provider
  2. no original value reaches the tracing backend (Langfuse)
"""

import json

import pytest
from fastapi.testclient import TestClient
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from privacy_llm_gateway.app import app
from privacy_llm_gateway.gateway import Gateway, LLMResult, scrub_for_tracing

RAW = {
    "person": "Anna Weber",
    "email": "anna.weber@lumora.local",
    "iban": "DE89 3704 0044 0532 0130 00",
    "customer": "Helvion AG",
    "secret": "sk-abcdefghijklmnopqrstuvwxyz123456",
}
PROMPT = (f"Ich bin {RAW['person']} ({RAW['email']}). Bitte schreib {RAW['customer']}, "
          f"dass die Erstattung auf {RAW['iban']} geht. Unser Key ist {RAW['secret']}.")


class FakeLLM:
    """Records what it receives and answers with the placeholders it saw."""

    model = "fake-model"

    def __init__(self):
        self.received: list[list[dict]] = []

    async def complete(self, messages, params):
        self.received.append(messages)
        user = messages[-1]["content"]
        placeholders = [p for p in ("<PERSON_1>", "<CUSTOMER_1>", "<IBAN_CODE_1>") if p in user]
        # Like real models, sometimes drop the angle brackets.
        return LLMResult(text="Entwurf: Liebe " + placeholders[1].strip("<>") + ", "
                         + " / ".join(placeholders) + ". Gruß",
                         finish_reason="stop", usage={"input": 10, "output": 5})


class FailingLLM(FakeLLM):
    async def complete(self, messages, params):
        raise TimeoutError("provider down")


@pytest.fixture
def exporter():
    return InMemorySpanExporter()


def make_client(privacy_filter, llm, exporter=None):
    langfuse = None
    if exporter is not None:
        langfuse = Langfuse(public_key="pk-lf-test", secret_key="sk-lf-test",
                            host="http://localhost:1", tracing_enabled=True,
                            span_exporter=exporter, tracer_provider=TracerProvider(),
                            mask=scrub_for_tracing)
    app.state.gateway = Gateway(privacy_filter, llm, langfuse)
    return TestClient(app), langfuse


def chat(client, content):
    return client.post("/v1/chat/completions",
                       json={"model": "any", "messages": [{"role": "user", "content": content}]})


def test_llm_never_sees_raw_values(privacy_filter):
    llm = FakeLLM()
    client, _ = make_client(privacy_filter, llm)
    with client:
        r = chat(client, PROMPT)
    assert r.status_code == 200
    sent = json.dumps(llm.received, ensure_ascii=False)
    for value in RAW.values():
        assert value not in sent, value
    assert "[REDACTED:SECRET]" in sent


def test_answer_is_restored_for_the_client(privacy_filter):
    client, _ = make_client(privacy_filter, FakeLLM())
    with client:
        body = chat(client, PROMPT).json()
    answer = body["choices"][0]["message"]["content"]
    assert f"Liebe {RAW['customer']}" in answer  # restored although brackets were dropped
    assert RAW["person"] in answer and RAW["iban"] in answer
    assert body["privacy"]["masked"]["SECRET"] == 1


def test_trace_contains_no_raw_values(privacy_filter, exporter):
    client, langfuse = make_client(privacy_filter, FakeLLM(), exporter)
    with client:
        assert chat(client, PROMPT).status_code == 200
    langfuse.flush()
    spans = exporter.get_finished_spans()
    names = {s.name for s in spans}
    assert {"gateway.chat", "privacy.mask", "llm.completion"} <= names
    dump = json.dumps([dict(s.attributes) for s in spans], ensure_ascii=False, default=str)
    for value in RAW.values():
        assert value not in dump, value
    assert "<PERSON_1>" in dump  # the masked text is there, so the trace is still useful


def test_blocked_request_never_reaches_llm(privacy_filter):
    llm = FakeLLM()
    client, _ = make_client(privacy_filter, llm)
    with client:
        r = chat(client, "Zahl bitte mit meiner Karte 4111 1111 1111 1111.")
    assert r.status_code == 422
    assert r.json()["error"]["entity_types"] == ["CREDIT_CARD"]
    assert llm.received == []


def test_upstream_error_does_not_echo_input(privacy_filter):
    client, _ = make_client(privacy_filter, FailingLLM())
    with client:
        r = chat(client, PROMPT)
    assert r.status_code == 502
    assert RAW["person"] not in r.text


def test_streaming_is_rejected(privacy_filter):
    client, _ = make_client(privacy_filter, FakeLLM())
    with client:
        r = client.post("/v1/chat/completions",
                        json={"messages": [{"role": "user", "content": "hi"}], "stream": True})
    assert r.status_code == 400
