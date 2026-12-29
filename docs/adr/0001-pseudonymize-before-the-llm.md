# ADR 0001: Pseudonymize in a gateway before any external LLM call

**Status:** accepted · milestone 1

## Context
Employees paste customer e-mails, HR cases and contracts into chat assistants. The LLM provider
is an external processor (GDPR Art. 28); every value we send is a disclosure we must justify.

## Decision
All traffic goes through a gateway that detects sensitive values (Presidio: patterns with
checksums, spaCy NER, company deny lists) and replaces them with consistent placeholders
(`<PERSON_1>`) before the request leaves. The answer is restored inside the gateway.
Secrets are redacted and never restored; payment cards block the request.

## Alternatives
- **Delete instead of pseudonymize:** the model loses who-is-who and answers get worse.
- **Ask the LLM to anonymize:** sends the raw data to exactly the party we protect it from.
- **Only rely on a DPA with the provider:** legally possible, but no data minimisation (Art. 5(1)(c)).

## Consequences
Masking errors are measurable (eval: recall 97 %, all misses are person names). The provider
still sees the context of a request; this is pseudonymization, not anonymization.
