# Known limitations and future work

## Scale and operations

- **Single-node datastores.** Postgres, Redis and Chroma each run as one instance with a
  volume. [Backup verification](backup.md) covers PostgreSQL and local originals.
  Operators must schedule backups and provide replication and failover. Consider managed
  Postgres, Redis with persistence and failover, and a hosted vector store.
- **Original file storage.** Filesystem deployments need a shared volume for the API and
  workers. [S3-compatible storage and migration](environment.md) are available. Operators
  must configure [scanning and quotas](upload-controls.md), retention and cleanup of retained copies.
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

- [Authenticator MFA](security.md) is optional. Organization-wide enforcement and
  automated lost-device recovery are unavailable.
- [OIDC and SCIM](directory.md) support one organization and learner accounts only.
  SAML requires an OIDC broker. Group sync and self-service password resets are unavailable.
- [Specific integration permissions](api.md#integration-permissions) cover selected routes.
  Job and document grants cover all corresponding records in the organization.
- ClamAV scanning is opt-in and requires a separate private daemon. Existing files are not rescanned.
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

- Backend and frontend tests cover authentication, tenant isolation, learner
  self-scoping, ingestion, RAG, generation, validation, evaluation, workflows, webhooks,
  seeding and analytics.
- **Playwright tests are opt-in** (`E2E_RUN=1`) because they need a running, seeded stack.
- [Local load tests](load-testing.md) cover health, authenticated reads and concurrent
  PDF ingestion. Production throughput with real embeddings and a remote queue remains unmeasured.
- **The vector store is exercised in-memory in tests**, not against real Chroma. The adapter
  boundary is thin, but it is a real gap.

## Next priorities

1. Evaluate [retrieval and live answers](rag.md) on representative documents across
   prompt versions. The synthetic checks cover short, single-fact answers.
2. Measure interactive queries during ingestion with production-sized embeddings and a remote queue.
3. Support integration permissions limited to individual knowledge bases.
