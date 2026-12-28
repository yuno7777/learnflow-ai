# Document upload controls

Both controls are optional. Set the environment variables on each API instance and restart them together. Existing documents count toward the quota immediately. Turning on scanning only affects new uploads.

## Organization storage

`UPLOAD_QUOTA_BYTES` defaults to `0` (unlimited). For example, `1073741824` allows each organization 1 GiB across all its knowledge bases. The API accepts an upload that exactly fills the quota. Overages return HTTP 409 with code `upload_quota_exceeded`. Lowering the limit preserves existing files.

The API sums original file sizes, including pending and failed documents. Deleting a document or its knowledge base frees space after commit. Reindexing does not charge again. The quota excludes database overhead, extracted content, embeddings, object versions, and any orphaned files. Monitor physical storage separately. Database transactions cannot roll back file deletions.

PostgreSQL serializes admissions on the organization row under READ COMMITTED. SQLite serializes writers across the database. The lock lasts until the request transaction ends, including storage writes. Keep the same quota on every API replica.

## ClamAV

For an isolated protocol test, run `python -m pytest -q tests/clamav_live.py` in
`apps/api` with Docker available. A temporary loopback-only daemon loads one
harmless test signature and checks multi-frame uploads. The test verifies that
only the clean file reaches storage and the job queue. It does not validate
production signatures or network reachability from a deployed API.

Run a trusted, separately managed clamd service with current signatures. Configure `CLAMAV_HOST` (default `127.0.0.1`) and `CLAMAV_PORT` (default `3310`). In Compose, use a hostname reachable from the API container. Restrict access to a trusted private network because the API sends complete file contents over plain TCP using [ClamAV INSTREAM](https://docs.clamav.net/manual/Usage/ClamdProtocol.html). Do not expose clamd publicly.

Set the daemon's `StreamMaxLength` at least as high as the API's `MAX_UPLOAD_BYTES`. Review daemon file, recursion, and expanded scan limits and enable alerts on exceeded limits. Set `CLAMAV_ENABLED=true` after checking connectivity. The default is `false`. The connection, transfer and response share a single `CLAMAV_TIMEOUT_SECONDS` budget (default 15, maximum 120).

Only a clean verdict allows the upload to proceed. A detection returns HTTP 422. An unreachable scanner, timeout, error or malformed verdict returns HTTP 503 with code `scan_unavailable`. Neither case stores a document nor dispatches an ingestion job. Restore scanner health before retrying. A clean verdict cannot guarantee that a file is safe.
