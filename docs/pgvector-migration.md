# Chroma to pgvector migration

This procedure migrates one tenant into an empty pgvector destination. It requires the
`vector` extension and PostgreSQL privileges to create the schema and lock the chunks table.
The migration holds a table-level write lock while copying, so schedule a maintenance window
appropriate for the collection size.

1. Back up both the Chroma volume and the PostgreSQL destination. Test restoring those backups
   into isolated services before migration.
2. Pause all ingestion, deletion, reindexing, and other writes to the tenant's Chroma collection.
   Keep writes paused until migration and validation finish. A count check cannot detect all
   mutations that keep the number of records unchanged.
3. Provision the destination schema once, using `ops/pgvector/001_chunks.sql` against the
   intended PostgreSQL database. Configure `PGVECTOR_DSN` for that database.
4. Run the command for the existing tenant UUID:

   ```sh
   python -m learnflow.rag.migrate_vectors --tenant TENANT_UUID \
     --chroma-host CHROMA_HOST --chroma-port 8001
   ```

   Supply the DSN through the environment. The command refuses a tenant whose destination
   already contains chunks and rolls back the transfer if staging and destination differ.
5. Keep writes paused on both stores. Run the same command with `--verify-only` before cutover
   and after restoring a backup. It stages the current source in a temporary table and compares
   every chunk ID, text, metadata value, and embedding for the selected tenant. It fails on
   missing, extra, or changed chunks without modifying stored vectors. The source must remain
   quiescent while it is read in pages. Separately verify retrieval ranking, tenant isolation,
   and application health.
6. For a verified destination, set `VECTOR_STORE_BACKEND=pgvector` and `PGVECTOR_DSN` for
   every API and worker process, then restart them consistently. Exercise upload, retrieval,
   reindex, and deletion in a controlled environment before resuming traffic.

With Docker Compose, set both variables in the stack's `.env` and recreate the API and
worker with `docker compose up -d --force-recreate api worker`. The bundled PostgreSQL image
does not include pgvector. Point `PGVECTOR_DSN` to the provisioned database reachable from
both containers.

## Rollback

Before allowing pgvector writes, return all processes to `VECTOR_STORE_BACKEND=chroma` and
restart them using the unchanged Chroma volume. Once pgvector has accepted writes, pausing
traffic and reconciling those changes or restoring an appropriate backup is required before
returning to Chroma. The current migration command does not copy changes back to Chroma.

If a transfer fails, inspect the destination tenant before retrying. The command refuses
non-empty destinations; restore or reconcile the destination using the verified backup and
the deployment's change-management procedure before another attempt.

## Reconcile a failed reindex

Application SQL and the vector store commit separately. If a worker fails around either
commit, pause writes for the affected document and confirm that current API and worker
processes use the same vector backend. The authenticated `/api/v1/integrations` response
reports the configured engine and its tenant-scoped vector count.

Review the failed job and document ingestion history. Compare every document chunk from
`/api/v1/documents/{id}/chunks` with pgvector records filtered by the same tenant and the
document's `metadata.document_id`. Construct the vector ID as `document_id:position`.
Compare each chunk's content, page and section. The vector metadata stores missing pages
as `0` and missing sections as an empty string.
Keep a backup of both stores before repair. If the original upload is intact, request a
full reindex for that document and verify the new job, chunk agreement, and cited answers
before resuming writes. If the upload is missing or the reindex fails, keep the affected
document paused and rehearse restoring a matched backup of both stores in isolation.
