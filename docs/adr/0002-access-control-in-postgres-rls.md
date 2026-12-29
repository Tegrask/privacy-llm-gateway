# ADR 0002: Enforce document permissions with Postgres row-level security

**Status:** accepted · milestone 2

## Context
A RAG assistant must never quote a document the user may not open. The common failure is a
retrieval query that forgets a filter, or a new endpoint that skips it.

## Decision
Chunks carry their document's classification and groups. The gateway connects as a role with
`SELECT` only and `NOBYPASSRLS`; per transaction it sets only `app.user_id`. A policy on the
table looks the user up in `app_users` and compares clearance and groups. No user set → no rows.

## Alternatives
- **Filter in Python after retrieval:** one bug away from a leak, and top-k gets diluted.
- **Metadata filter in a vector database:** works, but is still application code that must
  remember to add the filter on every query path.
- **One index per permission group:** explodes with overlapping groups.

## Consequences
Tests run `SELECT doc_id FROM chunks` without any WHERE and compare with an independent oracle;
the app role cannot change users, insert rows or switch RLS off. Ingestion needs the owner role.
In production `app.user_id` must come from a verified SSO token, not from the request body.
