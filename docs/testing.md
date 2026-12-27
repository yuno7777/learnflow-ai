# Testing

## Running

```bash
# Backend — no Postgres, Redis, Chroma or API key needed
cd apps/api
.venv/bin/pytest -q
.venv/bin/pytest tests/test_ingestion_and_rag.py -v
.venv/bin/ruff check learnflow tests && .venv/bin/mypy learnflow

# Frontend
cd apps/web
npm test && npm run typecheck && npm run lint

# End to end — needs a running, seeded stack
docker compose up -d && docker compose exec api python -m learnflow.seed
cd apps/web && E2E_RUN=1 npx playwright test
```

Use a fresh demo seed for the learner resume and dashboard filters. Set
`E2E_DISPOSABLE=1` only on an isolated test database to exercise certificate printing.
This test completes the remaining lessons, prints a PDF, reopens those lessons and
checks that the certificate is unavailable. Activity timestamps may change.

## Retrieval quality

From `apps/api`, run `python -m pytest -q -s tests/test_retrieval_quality.py` in the
API virtual environment. The regular backend suite also runs this check.

The test uploads six overlapping policies to one knowledge base, indexes them through
the ingestion worker and asks eight questions through `/api/v1/rag/query`. It fixes
the retrieval depth at three and the similarity threshold at 0.25 for repeatability.

* **Hit@1 and hit@3** measure the fraction of six answerable questions whose first
  citation or first three citations include the expected document and evidence text.
* **MRR@3** averages reciprocal evidence ranks, scoring missing evidence as zero.
* **Clean refusal** measures the fraction of two unrelated questions refused with
  empty citations and zero generated tokens in a populated knowledge base.

All four scores must reach 1.0 on this small deterministic corpus. Extend `POLICIES`,
`QUESTIONS` and `UNANSWERABLE` in the test when adding regression cases. The mock
provider makes this an offline check of retrieval and refusal behavior. Evaluating
answer faithfulness with live models requires a separate labeled benchmark.

## How the backend suite avoids infrastructure

| Real dependency | In tests |
|---|---|
| PostgreSQL | SQLite via aiosqlite, schema created from the same models |
| ChromaDB | `InMemoryVectorStore` with identical semantics |
| OpenAI | `MockLLM` / `MockEmbeddings` — deterministic, schema-valid, no network |
| Redis | A null client, exercising the documented degrade-open paths |
| ARQ worker | Enqueues are captured; tests invoke the task function directly |
| n8n | Not configured, so the built-in runner executes; one test patches the client to prove the hand-off |

The mock provider matters more than it sounds. It is not a stub returning fixed strings: given
a JSON schema it resolves `$ref`, honours `pattern`, `minLength` and `minItems`, and
synthesises a **valid** instance — so the structured-output path, including the repair branch,
is genuinely exercised. A coherence pass makes generated quiz items internally consistent, so
the validator has real items to accept and reject rather than only ever rejecting.

Mock embeddings are a hashed bag-of-words projection, so overlapping text really does score
higher in cosine similarity. That is what makes `test_rag_answer_is_cited_and_grounded`
meaningful: it asserts the correct chunk — the one containing `RW-2291` — is retrieved.

## What is covered

**Authentication and tenancy** (`test_auth_and_tenancy.py`, 11 tests)
Registration creates an org_admin. Wrong password and unknown account return an identical
error. Refresh tokens are single use. A learner role is refused learner management. A
cross-tenant read returns 404 and a cross-tenant list returns zero. The repository refuses a
non-tenant model and stamps the tenant on writes. API keys authenticate, never re-expose the
raw value, and stop working when revoked.

**Ingestion and RAG** (`test_ingestion_and_rag.py`, 11 tests)
Chunking respects the token budget and produces real overlap. Cleaning joins hyphen-broken
words. Uploads are rejected on mismatched magic bytes, unsupported extensions and size. The
full ten-stage pipeline runs in order with every stage succeeding. Duplicate uploads 409. A
failing stage is **recorded, not swallowed** — the document ends `failed` with the error
persisted even though the task raises. Answers carry citations naming the right document and
containing the right text. Nothing relevant means refusal with zero output tokens. A second
organization querying the same question gets nothing. Deleting a document removes its vectors.
Conversation history persists across turns.

**Generation and evaluation** (`test_generation_and_evaluation.py`, 11 tests)
Quiz validation rejects answers not in the options, ambiguous options, duplicates, missing
rubrics, low confidence and unsupported source references. Generated courses land in `review`
with modules, lessons and the prompt version recorded. Publishing an empty course is a 409.
Lessons can be edited then published. The answer key is hidden from the learner view.
Objective questions are graded by rules at confidence 1.0. A low-confidence evaluation becomes
`needs_review`, appears in the queue, and can only be finalised by a human review call.

**Workflows and webhooks** (`test_workflows_and_webhooks.py`, 11 tests)
Signature round-trip; tampering, a wrong secret, a malformed header and a stale timestamp all
raise. Adding a learner fires the onboarding workflow, which runs six steps end to end, sends
the email through the mock adapter, writes the checklist and attributes its token cost. A
workflow failure is recorded with its error and can be retried. Triggering twice with the same
idempotency key produces one execution. With a webhook path configured, the run hands off to
n8n and stays open. A signed callback closes it out and attaches n8n's steps — and replaying
that exact body returns 401. An unsigned callback is refused. An inbound external event
dispatches a workflow. Ticket triage classifies and escalates. Workflow analytics reflect the
runs.

**Seed and analytics** (`test_seed_and_analytics.py`, 5 tests)
The seed loads a complete organization and is idempotent. Analytics report real numbers,
including seeded failures. An empty organization reports zeros and nulls, **not fabricated
data**. Audit entries record privileged actions with a request id and no secrets.

**Frontend** (10 tests)
Formatters distinguish a missing metric from a genuine zero. Status badges map to the right
tone. Progress bars expose accessible values and clamp out-of-range input. Error states
surface the real message instead of swallowing it.

## CI

Six jobs (`.github/workflows/ci.yml`):

1. **backend** — ruff lint, ruff format check, mypy, pytest
2. **frontend** — eslint, tsc, vitest, next build
3. **integration** — real Postgres and Redis services; migrations up, seed, then `downgrade base` to prove they reverse
4. **security** — pip-audit, bandit, npm audit, and a grep that fails the build on a committed credential-shaped literal
5. **docker** — validates `docker compose config`, builds all three images, boots the API image and hits `/health` and `/openapi.json`
6. **manifests** — regenerates the k8s manifests and n8n workflows and fails if they drift from their generators; `kubectl kustomize` dry-run

Deployment is a separate gated job that runs only on `main` and only when deploy secrets
exist; otherwise it logs a notice and exits cleanly.

The portable bootstrap workflow checks configuration on Linux, macOS, and Windows. Its native
API jobs install the constrained package, migrate and seed a fresh SQLite database, and start
the API on loopback. The restart smoke verifies learner login, course access, lesson progress,
refresh-token rotation, and cited retrieval after restarting against the same data. The jobs
also run authentication, ingestion, and learner portal tests with mock providers. The matrix
covers Windows, macOS Intel and Apple Silicon, and Linux AMD64 and ARM64.

The release-gates workflow builds the Python wheel and source distribution, creates a
versioned repository archive, and validates the generated SPDX JSON SBOM. It uploads the
bundle as a short-lived CI artifact. From the extracted artifact root, run
`sha256sum --check --strict release/SHA256SUMS` to verify every bundle file.
The normal Docker job builds and smoke-tests AMD64;
the release gate builds API, worker, and web images on a native Linux ARM64 runner. It starts
the ARM64 API image and checks health and OpenAPI responses.
Tagging `v*` reruns the same gates without publishing an image or deploying a service.

## Adding a test

Backend fixtures live in `tests/conftest.py`: `client` (authenticated HTTP client),
`org_a` / `org_b` (two tenants — use both whenever isolation is in play), `vector_store`,
`queued_jobs` (captures enqueues) and `session`.

```python
async def test_something(client: AsyncClient, org_a: dict) -> None:
    response = await client.post("/api/v1/learners", headers=auth(org_a), json={...})
    assert response.status_code == 201
```

To exercise background work, capture the job and call the task directly:

```python
jobs = (await client.get("/api/v1/jobs?kind=ingest_document", headers=auth(org_a))).json()
await ingest_document({}, jobs["items"][0]["id"], org_a["organization_id"], document_id=doc_id)
```
