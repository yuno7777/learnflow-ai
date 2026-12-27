# Known limitations and future work

An honest account of what this system is not. Everything claimed in the README is
implemented and tested; everything below is not.

## Scale and operations

- **Single-node datastores.** Postgres, Redis and Chroma each run as one instance with a
  volume. No replication, no failover, no backup automation. Production means managed
  Postgres, Redis with persistence and failover, and a hosted vector store.
- **Original file storage.** Filesystem deployments need a shared volume for the API and
  workers. [S3-compatible storage and migration](environment.md) are available. Operators
  still need to manage retention, scanning, quotas and cleanup of retained copies.
- **Rate limiting is a fixed window** in Redis, not a sliding window or token bucket, so a
  burst can straddle the boundary. Marked in the code with a `ponytail:` comment.
- **No distributed tracing.** Structured logs carry a request id, and every LLM call and audit
  entry records it, but there is no OpenTelemetry export.
- **Worker concurrency is fixed** at five jobs per process with no autoscaling and no priority
  queues; a large ingestion can delay a small evaluation.

## AI

- **Cost is estimated, not billed.** Seeded demo history is flagged and filterable, but the
  estimate itself still comes from a static price table. Prices come from a static table in `ai/pricing.py`; models
  not in it fall back to a conservative guess. Reconcile against provider invoices.
- **No semantic caching.** Identical questions re-embed and re-answer.
- **Retrieval ranking** uses dense similarity, lexical evidence and reciprocal rank fusion.
  The weights are heuristic and need evaluation on each deployment's documents.
- **Limited retrieval evaluation.** The [offline benchmark](testing.md) checks citation
  ranking and refusals on a small policy corpus with mock embeddings. Answer faithfulness
  and retrieval quality on real tenant data still need separate evaluation.
- **Tool calling needs a provider that supports it.** The mock provider does not emit tool
  calls, so the learner assistant grounds via a forced first knowledge-base search and then
  answers; with OpenAI it uses the full tool loop.
- **Streaming** is available in the learner tutor. The staff assistant returns whole replies.
  OpenAI-compatible providers must support streaming with usage reporting.
- **Prompt versions are code, not data.** The `prompt_templates` table exists for per-org
  overrides but the UI to edit them is not built.

## Security

- No MFA, no SSO (SAML/OIDC), no password reset flow — there is no mail server in the base
  setup, so new members get an explicitly-set initial password.
- **API key scopes are broad.** `read` covers GET/HEAD/OPTIONS and `write` covers other
  methods. Read-only POST endpoints require `write`. Resource-level scopes remain future work.
- No virus scanning on uploads.
- No field-level encryption at rest; delegated to disk or database encryption.
- No per-tenant encryption keys, no data residency controls.

## Product

- **The workflow builder is templates, not a canvas.** Seven templates map onto the exported
  n8n workflows. Deliberate — replicating the n8n editor was explicitly out of scope.
- **Learning paths** rank up to three next actions using enrolled courses and the first 100
  eligible assessments. They do not enforce prerequisites.
- **Completion certificates** can be printed or saved as PDF. They reflect current lesson
  completion. A saved copy cannot be revoked and is not a signed credential.
- **No discussion, native mobile app, SCORM/xAPI, or LTI integration.**
- **Content transformation returns job results via the jobs API**, without a dedicated UI to
  browse generated flashcards and FAQs.
- **Analytics filters** scope learning progress by course and learner workspace. The
  activity chart covers the entire organization. The selectors list up to 100 entries each.
- **English-oriented.** Language detection is a stopword vote; there is no UI localisation.

## Testing

- 59 backend and 10 frontend tests cover authentication, tenant isolation, learner
  self-scoping, ingestion, RAG, generation, validation, evaluation, workflows, webhooks,
  seeding and analytics.
- **Playwright tests are opt-in** (`E2E_RUN=1`) because they need a running, seeded stack.
- **No load testing.** Behaviour under concurrent ingestion of large PDFs is unmeasured.
- **The vector store is exercised in-memory in tests**, not against real Chroma. The adapter
  boundary is thin, but it is a real gap.

## What I would build next, in order

1. **A RAG evaluation harness** — a golden question set with retrieval precision and answer
   faithfulness tracked per prompt version. Right now prompt changes ship on judgement alone.
2. **Object storage for uploads**, which removes the RWX requirement and unblocks horizontal
   scaling of the worker.
3. **Enforced API key scopes**, so an integration key can be read-only.
4. **A reranker** in the retrieval path, measured against the harness from (1).
5. **Real model output everywhere.** The platform still defaults to the deterministic mock
   provider, so generated courses and answers read as word salad until `LLM_PROVIDER` is
   pointed at OpenAI, Azure or a local Ollama. Nothing else has to change.
