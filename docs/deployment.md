# Deployment

## Docker Compose

Development is the default:

```bash
cp .env.example .env
docker compose up --build
```

For a production-shaped run on a single host:

```bash
# 1. Real secrets
JWT_SECRET=$(openssl rand -hex 32)
WEBHOOK_SIGNING_SECRET=$(openssl rand -hex 32)
N8N_ENCRYPTION_KEY=$(openssl rand -hex 32)

# 2. Production settings in .env
ENVIRONMENT=production
DEBUG=false
LLM_PROVIDER=openai
OPENAI_API_KEY=sk-...
LLM_FALLBACK_PROVIDER=ollama        # keeps working through an OpenAI outage
EMBEDDING_PROVIDER=openai
SMTP_HOST=smtp.example.com          # unset means the mock adapter, which sends nothing
PUBLIC_API_BASE_URL=https://learnflow.example.com
NEXT_PUBLIC_API_URL=https://learnflow.example.com
CORS_ORIGINS=["https://learnflow.example.com"]
RATE_LIMIT_PER_MINUTE=300

# 3. Do not expose datastore ports publicly — put a TLS-terminating reverse proxy
#    in front of web (3000) and api (8000) and leave 5432/6379/8001 on the internal network.
docker compose up -d --build
docker compose exec api alembic upgrade head
```

`ENVIRONMENT != development` switches logging to JSON for ingestion by a log pipeline.

### Operational notes

- The `migrate` service runs to completion before `api` starts; `worker` and `web` wait for
  `api` to pass its health check.
- Volumes hold Postgres data, Redis AOF, Chroma, n8n credentials and uploads. Back all five
  up together — Chroma and Postgres must be consistent with each other or citations break.
- `docker compose down` keeps volumes; `down -v` destroys them.
- Scale the worker with `docker compose up -d --scale worker=3`. ARQ jobs are claimed once,
  and every job carries an idempotency key.

## Kubernetes

23 manifests under `infrastructure/kubernetes/`, applied with kustomize. Full detail in the
[manifests README](../infrastructure/kubernetes/README.md).

```bash
kubectl apply -f infrastructure/kubernetes/00-namespace.yaml

kubectl -n learnflow create secret generic learnflow-secrets \
  --from-literal=JWT_SECRET="$(openssl rand -hex 32)" \
  --from-literal=WEBHOOK_SIGNING_SECRET="$(openssl rand -hex 32)" \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
  --from-literal=N8N_ENCRYPTION_KEY="$(openssl rand -hex 32)" \
  --from-literal=OPENAI_API_KEY="sk-..."

kubectl apply -k infrastructure/kubernetes
kubectl -n learnflow get pods -w
```

Points worth noticing in the manifests:

- Migrations run as a **Job**, and the API Deployment has an init container that waits for it
  — pods never serve traffic against an un-migrated schema.
- Readiness hits `/health/ready`, which checks Postgres and Redis and returns **503** when
  either is down, so a pod with a broken dependency leaves the Service.
- The ingress disables proxy buffering and raises the read timeout, without which SSE updates
  arrive only when the buffer flushes.
- The example Secret manifest exists to document the shape and is deliberately excluded from
  the kustomization.

Building and pushing images:

```bash
docker build -t registry.example.com/learnflow/api:v0.1.0    --target base   apps/api
docker build -t registry.example.com/learnflow/worker:v0.1.0 --target worker apps/api
docker build -t registry.example.com/learnflow/web:v0.1.0 \
  --build-arg NEXT_PUBLIC_API_URL=https://learnflow.example.com apps/web
docker push registry.example.com/learnflow/{api,worker,web}:v0.1.0
```

Then update the image references (`kustomize edit set image`, or a values file if you convert
this to a Helm chart).

## Local Kubernetes rollback rehearsal

From the repository root, run `python -m ops.rollout_drill` with Docker running
Linux containers, kind 0.33.0 and kubectl 1.36 on PATH. CI runs the same command
in the manifests job. The drill creates a single-node Kubernetes 1.36.4 cluster
with a unique name and a temporary kubeconfig. It uses pinned BusyBox images
for the three Deployments and a short-lived migration Job.

The staging controller promotes all three images, repeats the release without
changing any Deployment generation and rejects a mismatched migration image.
The next release deliberately requests a missing worker image with pulls
disabled. After the worker exceeds its progress deadline, the drill checks that
the API and worker recovered their previous images and the web Deployment was
untouched. It deletes the cluster on normal exit or test failure.

If the process is forcibly stopped, check `kind get clusters` for the exact
`lf-drill-` name printed at startup. Remove only that disposable cluster with
`kind delete cluster --name <printed-name>` using a temporary kubeconfig.
This rehearsal exercises Kubernetes rollout behavior. Application readiness,
schema compatibility and backup restoration still need separate verification.

## Staging promotion

The CI workflow updates an **existing** staging installation only on a manual
run from `main` with `deploy_staging` selected. Pushes and pull requests never
promote images. Configure the following before the first run.

1. Create a protected GitHub environment named `staging`, restrict deployments
   to `main` and require review. Set its `STAGING_REGISTRY` variable to a repository
   prefix such as `registry.example.com/learnflow`. Supply a trusted, standalone
   kubeconfig as the raw multiline environment secret `STAGING_KUBECONFIG`.
   Use a dedicated staging cluster with a context and namespace both named
   `learnflow-staging`. Limit the identity to reading the migration Job and
   getting, watching, listing and patching the three staging Deployments.
2. Adapt the example manifests in an overlay. The default namespace and mutable
   image tags do not pass staging preflight. Start with healthy `api`, `worker`
   and `web` Deployments whose matching containers already reference immutable
   images under the registry prefix, such as `.../api@sha256:...`. Keep recovery
   images available. Configure image pull credentials and the API init
   container's permission to wait on the migration Job.
3. Build and publish the three release images using the reviewed commit. For the
   browser build, set the staging API origin without a trailing `/api` because
   the client adds `/api/v1`. Verify provenance and copy each digest from the
   registry. The workflow consumes prebuilt images and does not attest their source.
4. Verify a [backup](backup.md). Apply only backward-compatible migrations.
   Recreate the staging `learnflow-migrate` Job with the selected API digest,
   run `alembic upgrade head` and retain the completed Job. Check the Job even
   for releases without schema changes. The controller checks completion and
   exact image identity before modifying any Deployment.
5. In Actions, run CI on `main`, select staging promotion and enter each full
   `sha256:` digest. Review the recovery images in the log. CI gates deployment
   on the build, integration, security and manifest jobs. The controller checks
   each current rollout before updating API, worker and web in order. It waits
   up to three minutes per rollout and verifies the resulting image.

On failure, the controller attempts to restore changed images in reverse order
and checks each recovery rollout. When a deployment exceeded its progress
deadline, Kubernetes can briefly retain the failed condition after restoring
the image. The controller allows up to 20 seconds for progress to resume
before the normal rollout check. If the condition persists, it flags that
service for inspection and continues restoring the others.
It skips conflicting third-party images and
reports unresolved services. A failed run stays failed after recovery. If the
runner is interrupted, inspect the actual Deployment images and rollout status
before retrying. Restore recorded digests individually if necessary. Database
changes are never reversed automatically. Worker availability is a Kubernetes
signal only. Verify an end-to-end job and check the public staging login after
promotion. No production cluster is targeted by this workflow.

## Scaling

| Component | Scaling | Constraint |
|---|---|---|
| `web` | Horizontal, stateless | None |
| `api` | Horizontal, stateless | Needs RWX for the uploads volume |
| `worker` | Horizontal | Same RWX constraint; jobs are idempotent |
| `postgres` | Vertical, then read replicas | Single writer |
| `redis` | Vertical | Single instance in these manifests |
| `chromadb` | Vertical | Single node; move to a hosted vector store to scale out |
| `n8n` | Vertical | Queue mode with workers is possible but not configured here |

Set `UPLOAD_BACKEND=s3` with a private bucket to remove the shared upload volume
requirement. API and workers resolve the explicit `s3://bucket/key` stored on each
document, while existing filesystem paths remain readable during migration. Move and
verify every object before switching the writers. Restrict runtime credentials to the
configured prefix and keep bucket public access disabled.

## Monitoring

- `/health` — liveness.
- `/health/ready` — readiness, 503 when Postgres or Redis is unreachable.
- `GET /api/v1/integrations` — live status of every dependency, rendered on the Integrations
  page.
- Structured JSON logs with a request id on every line; the same id appears on `llm_calls` and
  `audit_logs`.
- `GET /api/v1/analytics/usage` — token spend and failure counts per operation, which is the
  first place a provider problem shows up.

### Prometheus

Set a dedicated random `METRICS_TOKEN` of at least 32 characters on the API only.
Short or missing values disable `GET /metrics` (404). Keep the endpoint on a
private network and use TLS between hosts. Do not reuse an API key or JWT secret.
Mount the same raw token in Prometheus and configure a scrape job like this for
a private Compose network:

```yaml
scrape_configs:
  - job_name: learnflow
    scrape_interval: 30s
    authorization:
      type: Bearer
      credentials_file: /run/secrets/learnflow_metrics
    static_configs:
      - targets: ["api:8000"]
```

Scrape each single-process API replica separately. Request counters reset on restart
and exclude probes and scrapes. Use `rate(learnflow_http_requests_total[5m])`
for status classes and divide the duration sum rate by its count rate to get
mean request time, including streamed responses. Job gauges count shared database
rows across organizations. Use `max` across replicas to avoid double counting.
Failed jobs remain in the ledger until cleared. No tenant IDs, paths or error
messages are exported.

Load [the example alert rules](../ops/monitoring/learnflow.yml) via Prometheus
`rule_files` and connect an Alertmanager receiver. Tune backlog and error thresholds
to the installation. A missing scrape target requires a separate discovery alert.
