# Evaluation (draft)

> **Status: the runner exists; there are no quality results yet.** Every run so
> far used the mock providers. Mock vectors carry no meaning and the mock model
> only quotes, so those numbers describe the plumbing, not retrieval or answer
> quality. The first baseline needs the real providers (see
> [rag.md](rag.md), "Before enabling `PROVIDER_MODE=aws`").

## Running it

```shell
make up && make seed && make ingest   # the dev database must be indexed
make eval                             # dev split, all modes, with answers
make eval EVAL_ARGS="--modes hybrid --top-k 3 --no-answers"
```

`make eval` runs on the host against the development database
(`127.0.0.1:5433`, override with `EVAL_DATABASE_URL`), so it can read the git
commit. It refuses to run if nothing is indexed, rather than reporting zeros.
The code is [`app/evaluation/run.py`](../apps/backend/app/evaluation/run.py).

| Flag | Default | Meaning |
| --- | --- | --- |
| `--split` | `dev` | Which case file to run (`datasets/evaluation/<split>.jsonl`). |
| `--modes` | `vector,lexical,hybrid` | Retrieval modes to compare. |
| `--top-k`, `--candidates`, `--max-distance` | from settings | Retrieval settings, the same for every mode. |
| `--no-answers` | off | Retrieval metrics only; skips drafting. |
| `--out` | `results/eval/` | Output root (git-ignored). |

## Modes

- `vector`: exact cosine search only, within `max_distance`.
- `lexical`: PostgreSQL full-text search only.
- `hybrid`: both channels with `candidates` each, fused by RRF (ADR 004). This
  is what `/api/ask` uses.

With answers on, each mode's passages go through the same drafting and
grounding as `/api/ask` (`answer_from_retrieved`), so modes differ only in
retrieval.

## Metrics

Relevance is **document-level**. Cases label `relevant_source_keys`, not
chunks, so a retrieved chunk counts as relevant when its document is listed.
Retrieval metrics are computed only for cases with relevant sources (the
answerable cases); insufficient-evidence cases have none.

| Metric | Definition |
| --- | --- |
| Recall@k | Fraction of a case's relevant documents with at least one chunk in the top k. Several chunks of one document count once. |
| MRR@k | Mean of 1 / rank of the first chunk from a relevant document in the top k, or 0 if none. |
| Abstention accuracy | Fraction of cases where `abstained` equals `should_abstain`. The summary also counts both kinds of error separately. |
| Citations to relevant | Fraction of citations whose document is a relevant source. A citation can point to the right document and still not support its claim; that is what the review file is for. |
| Timing | Per-case retrieval and answer time; the summary reports p50 and p95 (nearest rank). |

## Output

Each run writes `results/eval/<UTC time>-<commit>/`:

| File | Content |
| --- | --- |
| `manifest.json` | The run record: git commit and dirty flag, split, sha256 of the case file and of the corpus manifest, the active index (embedding model, chunker version, document count), embedding model and dimension, LLM model, drafting prompt sha256 (null for the mock), retrieval settings (including the caller's `access_scopes`), start and end time, and `providers` (`mock` or `real`) with a note. |
| `cases.jsonl` | One row per (case, mode): ranked chunks with scores, Recall@k, reciprocal rank, timings, and the answer outcome. |
| `summary.json` | Per-mode means, error counts and timing percentiles. |
| `review.jsonl` | One row per (claim, citation): question, claim, cited passage, whether its document is relevant, and an empty `supported` field. |

A result is only comparable with another if the manifests match on everything
except the setting being compared. A dirty working tree (`git_dirty: true`)
means the commit alone does not identify the code.

## Citation support review

Grounding (ADR 005) checks that each citation exists, not that the passage
supports the claim. A reviewer fills in `supported` in `review.jsonl` with
`true`, `false`, or `"partial"`, plus `reviewer_notes`. The reviewed file is
kept with the run it came from.

## Still to do (Week 3)

- **Real providers:** run the baseline with Titan and Claude after the smoke
  test passes, then re-tune `RETRIEVAL_MAX_DISTANCE`.
- **Held-out split:** design and freeze `datasets/evaluation/test.jsonl`
  before any tuning ([datasets/evaluation/README.md](../datasets/evaluation/README.md)).
- **No-RAG baseline:** the same model answering without passages needs its
  own prompt and a real model.
- **Unauthorized-access cases** in the evaluation set, scored as a hard gate.
  Access-scope filtering itself is built and tested (ADR 006).
- **Choose** chunking and top-k from development data only, and record both
  improvements and regressions.
