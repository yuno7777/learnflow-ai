# Local API load test

Run from the repository root with Python 3.10 or later. The runner uses only the
standard library and connects directly to HTTP on `127.0.0.1`. Choose a port where
you have started a disposable LearnFlow instance. It ignores HTTP proxy settings
and treats redirects as failures. No remote URLs or arbitrary routes are accepted.

## Reproduce a run

1. Start the API with a fresh demo seed using [the setup guide](setup.md).
   Use mock AI and synthetic data. The default port is 8000.
2. Run the fixture tests and a liveness baseline.

   ```powershell
   python -m unittest discover -s tests -p test_load_test.py -v
   python scripts/load_test.py --profile health --requests 20 --concurrency 2
   ```

3. Measure authenticated reads. The dashboard profile signs in once as
   `admin@learnflow.dev`, then logs out in a cleanup step. Use the default seed
   password or set `LEARNFLOW_DEMO_PASSWORD` in the process environment. Sign-in
   and logout write session records and are outside the timed interval.

   ```powershell
   python scripts/load_test.py --port 8000 --profile dashboard --requests 60 --concurrency 4 --timeout 5 --max-p95-ms 1000 --max-error-rate 0.01 | Out-File -Encoding utf8 dashboard-run.json
   $result = $LASTEXITCODE
   Get-Content dashboard-run.json -Raw | ConvertFrom-Json
   if ($result -ne 0) { throw "Load test failed with exit code $result" }
   ```

4. Record the commit, OS, server worker count, CPU, database engine, seed size
   and Redis availability alongside the report. Compare repeated runs at 1, 4
   and 8 workers with identical data. Keep the same request count divisible
   by three. Allow the fixed rate-limit window to reset between dashboard runs.
   A 429 counts as a failure. The default API limit is 120 requests per minute
   per IP, including authentication when rate limiting is active.

## Interpret the report

The health profile requests `/health`. The dashboard mix cycles through analytics
overview, ten courses and ten learners in equal proportions. Each worker sends
one request at a time over a fresh connection. There is no warm-up, automatic
retry or artificial think time. Concurrency is capped at 32 and the total at
10,000 requests. Socket timeouts apply to individual blocking operations.

Latency includes connection setup, response transfer and JSON decoding.
Nearest-rank p50, p95 and p99 use successful responses only. The report also
counts HTTP status codes, timeouts, transport failures and malformed responses
including bodies over 2 MiB. Throughput includes failed requests.

| Exit | Meaning |
| --- | --- |
| 0 | Overall and every route passed both thresholds |
| 1 | A p95 or error-rate limit was exceeded, or a route had no successes |
| 2 | Invalid arguments, failed sign-in or failed session cleanup |

The defaults are local regression checks. Agree on production budgets separately.
With 20 samples per route, p99 is the maximum. These short runs exercise read
traffic and exclude document ingestion, generation, failover and network latency
outside the local host.

## Concurrent PDF ingestion

From `apps/api`, point `DATABASE_URL` at a migrated, disposable PostgreSQL database
named `learnflow_test` on localhost. Run
`python -m pytest -q -s tests/postgres_ingestion.py`. This creates persistent test
records in that database. Discard the database after the run.

The test uploads three generated text PDFs, runs ingestion concurrently and reads
knowledge base totals during processing. It synchronizes the final indexing stage
to reproduce competing commits and verifies document and chunk totals. Set
`LEARNFLOW_LOAD_PAGES=150` for a larger run (default 8, maximum 300 per PDF).
Elapsed time includes upload and ingestion. The reported slowest read includes
event loop delays. The test uses in-process HTTP, worker functions, mock embeddings
and in-memory vectors. It excludes OCR, a remote queue and external model latency.
