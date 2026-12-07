# ADR 006: Document access scopes, enforced inside retrieval

- **Status:** Accepted (Week 3, phase 3B)
- **Date:** 2026-12-07

## Context

The plan requires that every citation resolve to an *authorized* source, that
access filters apply inside each retrieval query before ranking and fusion
(§3), and that cross-scope retrieval tests return no unauthorized content
(Week 3 acceptance criteria). Sign-in (Cognito) arrives in Week 5, so 3B needs
an access model that works before any identity exists and that Week 5 can plug
into without changing retrieval.

The corpus today is the public OpenTelemetry Demo documentation. Restricted
documents will come from future uploads (runbooks, incident notes).

## Decision

1. **One scope per document.** `documents.access_scope` (migration 0004) is a
   lowercase token such as `public` or `restricted-ops`, checked by a database
   constraint (`^[a-z0-9][a-z0-9:-]{0,63}$`). Existing rows and manifest
   entries without the field default to `public`. The corpus manifest may set
   `access_scope` per document; seeding validates and upserts it.
2. **A caller holds a set of scopes.** `app.core.access.Principal` has a
   subject and a frozen set of scopes. A caller may read a chunk only if it
   holds the scope of the chunk's document.
3. **Enforced in SQL, in the ranking query.**
   - Both retrieval channels filter `access_scope IN (caller scopes)` in the
     same query that ranks, so restricted chunks are never candidates. Fusion
     only sees what both channels were allowed to return.
   - `scopes` is a required argument of `vector_search`, `lexical_search`,
     `retrieve`, and `answer_question`. A call site cannot forget it, and an
     empty set returns nothing.
   - `GET /api/sources/{id}` applies the same filter. A restricted chunk gives
     the same 404 body as an unknown id, so guessed ids reveal nothing.
4. **No scopes from requests.** Until sign-in exists, the API acts as one
   fixed local identity (`local-dev`) whose scopes come from `ACCESS_SCOPES`
   (comma-separated, default `public`). Request bodies cannot name scopes.
   Endpoints obtain the caller through the `current_principal` dependency;
   Week 5 replaces what it returns with a principal built from a validated
   token.
5. **The evaluation runner** uses the configured scopes and records them in
   its manifest (`retrieval.access_scopes`), so runs with different access are
   never compared by accident.

## Consequences

- Authorization is one indexed predicate per query. At the current size
  (about 100 chunks) it costs nothing measurable.
- What is *not* hidden:
  - Service names: an unknown service is still a 400.
  - The index's embedding model names, in the 503 for a model mismatch.
  Both are configuration, not document content.
- One scope per document is deliberately simple. If a document must be
  visible to several groups, either give the principal both scopes or move to
  a document–scope join table. Neither is needed yet.
- `test_access_scopes.py` adds a restricted fixture document that would rank
  first in every channel without the filter. It checks:
  - every channel, fusion, `/api/ask`, and `/api/sources`;
  - that the filter applies before ranking;
  - the database constraint, manifest validation, and settings validation.

## Future extensions

- Week 5: derive the principal from a Cognito access token. Map groups or
  scopes from the token to document scopes; keep `ACCESS_SCOPES` for tests and
  local development only.
- Add unauthorized-access cases to the evaluation set (the plan asks for 4 per
  split), scored as a hard gate.
- Scope ingestion runs and document metadata endpoints the same way once they
  are exposed through the API.
