# Handoff: Week 2 done with mocks; Week 3 3A–3B done (AWS smoke test pending)

> For whoever picks this up next, person or Claude. Week 2 is done with mock
> providers. Only the items in §3 that need AWS remain. Delete this file once
> they are done, or fold them into the Week 3 plan.
> The original phase design is in
> `/Users/willsu/.claude/plans/based-on-this-plan-wiggly-simon.md`. That file
> now holds the 2C plan.

## 1. Direction and constraints (carried over from Week 1)

- The reference system is the OpenTelemetry Demo, scoped to the checkout flow.
  Week 2's goal is document ingestion plus basic RAG, with answers that carry
  traceable citations.
- **AWS is not enabled yet.** All of Week 2 runs on mock providers. The Bedrock
  adapter is written and tested with stubs only. The smoke test against real
  AWS comes after the account is enabled.
- Mock embeddings only show that the pipeline runs end to end. They are **not**
  evidence of retrieval quality.
- Commit, push, deploy, call paid APIs, or add a LICENSE only when the user
  explicitly asks. Ask before every commit.
- One commit per phase. After each push, confirm CI is green.

## 2. Done

- **2A and 2B:** pushed as `2ab5ec8`. CI run 45206813408 passed every job.
  - The corpus has 12 Markdown documents and 11 dev cases.
  - Parsing and chunking live in `app/rag/parsing.py` and
    `app/rag/chunking.py`. The chunker version is `md-heading-v1`.
  - **Correction:** the earlier "105 chunks" was an outdated figure. Under the
    current rules, the 12 documents produce **104 chunks**.
- **2C, ingestion pipeline and schema:** pushed as `ef73991`. CI run
  45419915660 passed every job.
  - The user confirmed two decisions on 2026-11-24:
    - The vector dimension is **1024**.
    - PDF is **rejected explicitly** and not parsed.
  - Reasons, alternatives, limitations, and future extensions for these
    decisions are recorded in
    **`docs/adr/003-chunk-storage-and-embeddings.md`**.

### What 2C contains

- **Migration `0002_chunks.py`:**
  - `ingestion_runs`: audit records with status, counts, and error.
  - `chunk_sets`: one row per (document version × chunker version × embedding
    model), with an `is_active` column. A partial unique index allows only one
    active set per document.
  - `document_chunks`: holds `embedding vector(1024)` (dimension fixed in the
    migration), `heading_path text[]`, the line range, and a denormalized
    `document_version_id`.
- **`app/db/models.py`:** three new ORM classes and `EMBEDDING_DIM = 1024`.
- **`app/providers/embeddings.py`:**
  - `EmbeddingProvider` protocol, with an async `embed`.
  - `MockEmbeddingProvider` (`mock-hash-v1`): vectors from SHAKE-256,
    L2-normalized, with no semantic meaning.
  - `validate_embeddings` and `get_embedding_provider`.
- **`app/ingest.py`:** run with `python -m app.ingest` or `make ingest`.
  - Only `.md` is accepted. Any other format returns
    `unsupported format '.pdf': only Markdown (.md) is ingested`.
  - Each file is matched to its seeded version by content hash. On a mismatch
    nothing is written, so no chunk is ever built from content that differs
    from the recorded version.
  - Chunk set IDs are UUIDv5 values:
    - An already active set is skipped.
    - An existing but inactive set is re-activated without re-embedding.
    - A new set is written and switched to active in a single transaction.
  - Each document uses its own transaction, so one failure doesn't affect the
    others. If any document fails, the run is marked `failed` and the CLI
    exits 1.
  - Error messages are truncated. Database errors record only the exception
    type, never parameters.
- **Dependencies:** added `pgvector==0.4.2`, which brings in numpy. The mypy
  config sets `ignore_missing_imports` for `pgvector.*`.
  - **Note:** do not call `register_vector` on asyncpg. It conflicts with the
    text binding of SQLAlchemy's `VECTOR` type; trying it produced write
    errors.
- **Makefile:** new `ingest` target.
- **Docs:** added ADR 003. Updated the README, the ER diagram in
  architecture.md, and the cross-reference in ADR 001.

### Verification (local)

| Check | Result |
| --- | --- |
| Backend tests (real pgvector test DB) | 57 passed (new: `test_embeddings.py`, `test_ingest.py`) |
| ruff format, ruff check, mypy strict, `uv lock --check` | All pass |
| Compose: `make up`, `make seed`, then `make ingest` twice | First run: 12 documents ingested, 104 chunks. Second run: all 12 skipped. `format_type` = `vector(1024)`, 12 active sets |
| Migration 0002 downgrade, then upgrade | Works |

### 2D Retrieval and source API

Pushed as `5a31e3f`. CI run 45535981832 passed every job.

- `GET /api/sources/{chunk_id}` (`app/api/sources.py`):
  - Returns chunk text, heading_path, line range, chunker and embedding
    versions, the document, and the version provenance.
  - 404 `{"detail": "source not found"}` for unknown or inactive chunks; 422
    for a non-UUID; 503 `{"detail": "database unavailable"}` with no
    connection details.
- Settings: `RETRIEVAL_TOP_K` (5) and `RETRIEVAL_MAX_DISTANCE` (0.8).
- The `seeded` and `ingested` fixtures live in `tests/conftest.py`.

### Hybrid retrieval (ADR 004)

Pushed as `19aeb90`. CI run 45537073739 passed every job.

Under mock vectors, natural-language questions retrieved nothing, so the user
chose (2026-11-25) to add PostgreSQL full-text search now, as ADR 001 had
planned.

- **Migration `0003_chunk_fulltext.py`:** adds `document_chunks.search_vector`,
  `GENERATED ALWAYS AS (to_tsvector('english'::regconfig, text)) STORED`, with
  a GIN index. Ingestion is unchanged, and existing rows are backfilled.
- **`app/rag/retrieval.py`:**
  - `vector_search(...)`: the 2D vector channel. `score` is the cosine
    distance.
  - `lexical_search(engine, query, *, top_k, services=None)`:
    - Uses `plainto_tsquery`, so user input can't inject operators.
    - Rewrites `&` to `|`, so a chunk matches if it has any term.
    - Ranks with `ts_rank(..., 1)`; ties break by chunk ID.
  - `fuse(channels, *, top_k)`: RRF with k = 60. Keeps `vector_distance` and
    `lexical_score` on each result.
  - `retrieve(engine, provider, query, *, top_k, max_distance, candidates,
    services=None)`: both channels, `candidates` each, fused to `top_k`.
- **Setting:** `RETRIEVAL_CANDIDATES`, default 20, range 1–200.
- **Tests:**
  - `tests/unit/test_fusion.py`.
  - In `tests/integration/test_retrieval.py`:
    - The generated column is filled for every chunk.
    - Stemmed any-term match.
    - Operators and stop words in input are harmless.
    - Service and active-set filters.
    - A chunk found by both channels ranks first.
    - Lexical fallback when vectors find nothing.
    - Hybrid finds nothing when no term matches.
    - The `candidates` vs `top_k` check.
- **Local verification:** 87 backend tests pass; ruff and mypy strict pass.
  Migration 0003 downgrades and upgrades cleanly. In Compose it applied on top
  of existing data.
- **Ad-hoc dev check, not a quality claim:** a relevant document was in the
  hybrid top 5 for 7 of the 9 answerable dev cases. Both misses expect
  `architecture.md`, whose large diagram chunk ranks low.
- **Important for 2E:** both `insufficient_evidence` dev cases still return
  candidates, since in-domain words match. Retrieval being non-empty is
  **not** enough to answer. 2E must abstain when the cited chunks don't
  support a claim, and mock behavior must not fake support.

### 2E Generation, citations, and abstention (ADR 005)

Pushed as `149277d`.

- **`app/providers/llm.py`:**
  - `Evidence(label, title, heading_path, text)`.
  - `LLMProvider.draft_answer(question, evidence) -> str`, returning a JSON
    draft.
  - `MockLLMProvider` (`mock-extractive-v1`):
    - Quotes up to 3 prose sentences or list items verbatim, skipping code,
      headings, and tables.
    - A sentence needs at least 2 of the question's content terms and at
      least half of them.
    - Abstains otherwise.
  - `terms()` and `sentences()` helpers.
- **`app/rag/citations.py`:** `ground(raw, labels)`.
  - Malformed or invalid draft → abstain (`INVALID_DRAFT`).
  - A drafted abstention is honored.
  - Unknown labels are removed. Claims with no valid citation are dropped,
    with a limitation reporting the count.
  - Nothing left → abstain (`NO_GROUNDED_CLAIMS`).
- **`app/rag/answer.py`:** `answer_question(...)`.
  - Retrieves with hybrid search and labels the passages S1…Sn.
  - If retrieval is empty, abstains **without calling the LLM**.
  - Otherwise grounds the draft and resolves citations.
- **`POST /api/ask` (`app/api/ask.py`):**
  - Request: `{question (1–1000 chars), services?}`; extra fields are
    rejected.
  - Response: `abstained`, `summary`, `claims[{text,
    citations[{chunk_id, label, source_key, title, heading_path, start_line,
    end_line}]}]`, `limitations`, `retrieved[...]`, `llm_model`,
    `embedding_model`.
  - Errors: 422 schema; 400 blank question or unknown service; 503 index not
    ready or database unavailable; 502 provider failure. No details leak, and
    the question is never logged.
- **Retrieval errors:** `InvalidQuery` (client) and `IndexMismatch` (index)
  now subclass `RetrievalError`.
- **Providers:** created in `create_app` and stored as
  `app.state.embedding_provider` and `app.state.llm_provider`. Tests swap
  them there.
- **Tests:**
  - `tests/unit/test_answer_drafting.py`: terms, sentences, the mock quoting
    verbatim, abstention, and grounding rules.
  - `tests/integration/test_ask.py`:
    - Every claim appears in its cited source, and its citation resolves via
      `/api/sources`.
    - Insufficient-evidence questions abstain.
    - Empty retrieval never calls the LLM.
    - Fabricated citations are removed.
    - A malformed draft abstains.
    - 502, 503, 400, and 422 responses.
    - Service filter.
  - A database-down 503 test in `test_health_unavailable.py`.
- **Local verification:** 109 backend tests pass; ruff and mypy strict pass.
  In Compose, `/api/ask` answers the quote question with a quoted, cited
  sentence, and abstains on "What caused the checkout failures…".
- **Ad-hoc dev run, not a quality claim:**
  - Both `insufficient_evidence` cases abstained.
  - 5 of the 9 answerable cases got quoted answers.
  - The other 4 abstained (deploy ×2, kafka, frontend), because no single
    sentence covered enough of the question.
  - The architecture cases cite the shipping, quote, and checkout docs, not
    `architecture.md`.

### 2F Ask and citation UI

Pushed as `4380a15`. CI run 46429533670 passed every job.

- `vite.config.ts` proxies `/api` as well as `/health`.
- `src/services/api.ts`: typed `ask()` and `fetchSource()`. Each returns a
  `Result` and maps HTTP 400/422/502/503/404 to short, safe messages. Only a
  short string `detail` from the API is ever shown.
- `src/components/AskPanel.tsx`: question form; claims listed with citation
  label buttons; the summary is labelled "orientation only"; limitations are
  always shown; abstention gets its own badge.
- `src/components/SourcePassage.tsx`: fetches `GET /api/sources/{chunk_id}`
  and shows the heading path, line range, revision, license, attribution, and
  the passage. The passage is **plain text** (React-escaped, `pre-wrap`).
  Markdown is not rendered, so no sanitizer dependency is needed. Links are
  rendered only for `http(s)` URLs (`safeHttpUrl`). The panel is keyed by
  `chunk_id`, so opening another citation remounts it.
- Tests: `src/components/AskPanel.test.tsx` covers answer, abstention, every
  error mapping, unreachable API, blank input, opening a passage (script
  text stays text, `javascript:` link dropped), closing it, and a 404 source.
- **Local verification:** 21 frontend tests pass; lint, typecheck, and build
  pass. Through the Vite proxy against Compose, the quote question returned a
  cited claim whose `/api/sources` lookup resolved (Quote Service, lines
  8–17), and the checkout-failures question abstained.

### 2G Bedrock adapters (code only, pending AWS)

Pushed as `ef7fac6`. CI run 46434292838 passed every job.

- **Decision (user, 2026-11-30):** generation uses the Anthropic SDK's Bedrock
  client (`AsyncAnthropicBedrockMantle`, Messages API), not boto3 Converse.
  The default model is **Claude Haiku 5.5** (`anthropic.claude-haiku-5-5`).
  Embeddings use boto3 `invoke_model` with Titan V2.
- **Dependencies:** `anthropic` 2.4.0 and `boto3` 1.43.123. mypy ignores
  missing imports for `boto3.*` and `botocore.*`.
- **`app/providers/bedrock.py`:**
  - `BedrockEmbeddingProvider`: one text per call, `dimensions=1024`,
    `normalize=true`, run through `asyncio.to_thread`. Empty inputs and inputs
    over 50,000 characters are rejected before any call.
  - `BedrockLLMProvider`:
    - Sends the ADR 005 system prompt with passages in `<passage>` tags; a
      literal `</passage` inside a passage is escaped.
    - JSON schema output format, `effort: low`, `max_tokens` 8,000, no
      sampling parameters.
    - A malformed or truncated draft is retried once, then grounding
      abstains. A refusal becomes an abstention without a retry.
  - `create_bedrock_providers(region=...)` builds both from the default AWS
    credential chain. **It is not wired in:** `PROVIDER_MODE=aws` is still
    refused.
  - Errors carry only the AWS error code or HTTP status.
- **Tests:** `tests/unit/test_bedrock.py` (21 tests).
  - Embeddings: botocore Stubber validates the request against the
    bedrock-runtime service model.
  - Drafting: the real SDK client over an `httpx2.MockTransport`.
- **Docs:**
  - New `docs/rag.md`: models, dimension, cosine distance, reindex
    procedure, and a checklist for enabling AWS mode.
  - ADR 003, ADR 005, architecture.md, and the README updated.
- **Local verification:** 130 backend tests pass (`REQUIRE_DB_TESTS=1`).
  ruff and `mypy app tests` pass; `uv lock --check` passes.
  - **Pre-existing, not from 2G:** `mypy .` reports one error in
    `migrations/versions/0002_chunks.py:28`. CI and the Makefile only check
    `app tests`.

### 2H Wrap-up

- **End-to-end test:** `tests/integration/test_dev_flow.py` runs all 11 dev
  cases through `/api/ask` on the 12-document index and checks:
  - Every abstention carries a limitation, and both insufficient-evidence
    cases abstain.
  - Every claim is cited.
  - Every citation resolves through `/api/sources` to the same source key,
    heading path, and line range, with a document version hash.
  - The quoted claim text appears in the cited passage.
  - At least one case answers with citations.
- **PDF limitation reaches the operator:** `app.ingest.report_lines` is what
  the CLI prints. The PDF test now asserts the printed line
  `failed      fixture-runbook-pdf: unsupported format '.pdf': ...`. The
  same message is stored in `ingestion_runs.error`. There is no upload
  endpoint or UI yet.
- **Checkboxes:** Week 2 in PLAN §7 is ticked, with scope changes noted (PDF
  rejected, no upload endpoint). The smoke-test item stays open as **pending
  AWS**. The README status is updated.
- **Ad-hoc dev run against Compose, not a quality claim:** same as 2E.
  - Both insufficient-evidence cases abstained.
  - 5 of 9 answerable cases answered; cart, payment, and quote cite their
    relevant document. The two architecture cases cite other service docs.
  - deploy ×2, kafka, and frontend abstained.
  - Every citation resolved.

### 3A Evaluation runner (mock-safe)

- `app/evaluation/run.py` (`make eval`) runs one split through `vector`,
  `lexical` and `hybrid` retrieval and, by default, through drafting and
  grounding. Metric functions are in `app/evaluation/metrics.py`. It writes
  `manifest.json`, `cases.jsonl`, `summary.json` and `review.jsonl` to
  `results/eval/<time>-<commit>/` (git-ignored). See `docs/evaluation.md`.
- `app/rag/answer.py`: `answer_from_retrieved` was extracted from
  `answer_question`, so the runner answers from each mode's passages through
  the same grounding as `/api/ask`. `/api/ask` is unchanged.
- Relevance is document-level (cases label source keys). Recall@k and MRR@k
  are over answerable cases only.
- The run refuses an empty index. The manifest records commit, dirty flag,
  case-file and corpus-manifest hashes, the active index, models, the drafting
  prompt hash (null for the mock), retrieval settings, and `providers: mock`
  with "not a quality result".
- Tests: `tests/unit/test_eval_metrics.py` and
  `tests/integration/test_eval_run.py` (structure only, no score thresholds).
- **Mock run, not a quality claim** (dev, k=5): vector recall 0.000 (mock
  vectors match nothing within the distance cap), lexical and hybrid 0.722.
- Not in 3A: access-scope filters (3B), the no-RAG baseline and `test.jsonl`
  (3C, with real providers). PLAN Week 3 has a progress note; nothing ticked.

### 3B Access scopes and exact identifiers

- **Access scopes (ADR 006):**
  - Migration `0004` adds `documents.access_scope`, defaulting to `public`,
    with a format check constraint. The manifest may set it per document, and
    seeding validates and upserts it.
  - `app/core/access.py` defines `Principal`, `current_principal`
    (a FastAPI dependency) and `local_principal`. The app builds one local
    principal from `ACCESS_SCOPES` (default `public`); requests cannot name
    scopes.
  - `scopes` is now a required argument of `vector_search`, `lexical_search`,
    `retrieve` and `answer_question`. Both channels filter in the ranking
    query. `/api/sources` filters too, and a restricted id gives the same 404
    as an unknown one.
  - The eval runner records `retrieval.access_scopes` in its manifest.
- **Exact identifiers (ADR 004 addendum):** the lexical channel sorts first
  the chunks whose raw text contains every underscore identifier in the query
  as a whole word, ignoring case. Before this, the stemmed parser let prose
  about "synthetic requests" rank above the chunk containing
  `IS_SYNTHETIC_REQUEST`.
- **Tests:**
  - `tests/integration/test_access_scopes.py` adds a restricted fixture
    document. It covers every channel, fusion, ask, sources, filter-before-rank,
    and empty scopes, plus DB, manifest and settings validation.
  - `test_exact_identifier_ranks_first` and
    `test_identifier_priority_keeps_other_matches` are in
    `test_retrieval.py`; `tests/unit/test_identifiers.py` is new.
  - Stale versions and irrelevant questions were already covered
    (`test_only_active_sets_are_searched`,
    `test_source_api_404s_for_unknown_and_inactive_chunks`,
    `test_distance_cap_returns_nothing_for_unrelated_text`,
    `test_hybrid_returns_nothing_without_any_match`).
- **PLAN §7 Week 3:** ticked the authorization-filter item, the error-code /
  stale / irrelevant / inaccessible test item, and the cross-scope criterion.
  The metrics, comparison and configuration items wait for real providers.

## 3. Remaining (pending AWS)

- Enable an AWS account and region, and request Bedrock access for Titan
  Text Embeddings V2 and Claude Haiku 5.5.
- The smoke-test script is written and tested offline
  (`apps/backend/app/smoke_bedrock.py`, `tests/unit/test_smoke_bedrock.py`)
  but **has not been run against AWS**. Run
  `AWS_PROFILE=<profile> AWS_REGION=<region> make smoke-aws` (billed: one
  Titan and two Claude requests). The item stays unchecked until it prints
  `smoke test passed`.
- Then the other steps in the checklist at the end of
  `docs/rag.md`: wire `PROVIDER_MODE=aws`, re-ingest with Titan, and re-tune
  `RETRIEVAL_MAX_DISTANCE`.
- Then tick the remaining PLAN §7 Week 2 item.

## 4. Open decisions

- **AWS account and region:** not enabled yet. Enable before Week 3 at the
  latest, and request Bedrock model access.
- The vector dimension (1024) and PDF handling (reject only) are **decided**;
  see ADR 003.

## 5. Environment tips

- Node 24 is in `/usr/local/bin`, but Homebrew's Node 25 comes first on PATH.
  Run `export PATH=/usr/local/bin:$PATH` before frontend commands.
- pnpm isn't installed globally. Use `make PNPM="npx --yes pnpm@12.17.0" ...`.
- Run `unset VIRTUAL_ENV` before uv commands to avoid Anaconda interference.
- Docker Desktop may not be running. Start it with `open -a Docker`.
- Start the test database with `make test-db`, and stop it with
  `make test-db-down`.
