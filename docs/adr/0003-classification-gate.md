# ADR 0003: Restricted documents never go to the external LLM

**Status:** accepted · milestone 2

## Context
Permission ("may this user read it?") and exposure ("may this text leave the company?") are
different questions. An HR partner may read salary bands, but salary bands should not be sent
to a third-party model, masked or not: amounts and structure are the secret, not names.

## Decision
`policy.yaml: documents.external_llm_max_classification = confidential`. Retrieved chunks above
that level are withheld from the prompt but still shown as sources, so the user knows where
to look. If only restricted chunks match, the LLM is not called at all.

## Consequences
Restricted questions get no generated answer until a local model exists (later milestone).
The inspector shows withheld chunks explicitly, so the behaviour is not a silent failure.
