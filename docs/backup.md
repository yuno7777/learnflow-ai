# Recover PostgreSQL and local uploads

Use this procedure for the default Compose deployment with PostgreSQL 16 and
filesystem uploads under `/data/uploads`. Keep object-store backups, vector
storage, configuration, secrets, database roles and grants on separate recovery
plans. An S3 document path fails verification. A database requiring extensions
absent from `postgres:16-alpine` also fails the rehearsal.

## Rehearse queued job recovery after replica promotion

From `apps/api`, with the API development environment active and Docker running
Linux containers, run `python ../../tests/service_failover.py`. The drill uses
four disposable containers, a unique Docker network and random loopback ports.
It sets its own connection URLs, uses mock AI and runs migrations on a fresh
database. It removes the containers, their anonymous volumes and the network on
normal exit or assertion failure. Allow several minutes for the initial image pulls.

The drill checks that a Redis replica has received a marker, saves a snapshot,
then stops that replica before a new transformation is queued. It waits for the
PostgreSQL standby to replay the committed job and dispatch record before killing
both primaries. It promotes the standby, restarts and promotes the stale Redis
replica, and reconnects the worker to the new endpoints.

The promoted queue must retain the marker and lack the new delivery. With
`ARQ_DEFER_DISPATCH=true` and `ARQ_DURABLE_CLAIMS=true`, the drill invokes the
worker reconciliation function every 15 seconds. The normal one-minute eligibility
delay applies. The original job must finish on its first attempt in the original
organization, with a nonempty result and no outstanding lease. Timings start when
the drill stops the primaries.

This is a controlled promotion with explicit endpoint changes and a caught-up
database. It does not measure automatic leader election, DNS propagation,
database replication loss or recovery of external effects from running jobs.
Keep interrupted attempts under review before replay. Validate these boundaries
and your recovery objectives separately in the deployment environment.

## Prepare a backup host

Run from the repository root with Python 3.11+, Docker, the PostgreSQL 16
Alpine image and access to the running Compose services. Docker access is
privileged. Use a dedicated account and a private encrypted destination outside
the checkout. Allow disk space for the dump, raw originals and a restored
database. The tool writes plaintext, including unreferenced files in the archive.
Treat the entire bundle and backup logs as sensitive.

Drain workers and block upload changes and deletions during capture. Leave the
API container running for `docker exec`. PostgreSQL and the filesystem have
separate snapshot times. The tool checks every referenced original against the
dump but does not lock application writes.

On Linux, provision `/srv/learnflow-backups` with mode 0700. Run this command
with the Compose defaults, supplying `--user` and `--database` if customized.
The database container must allow local noninteractive dump access.

```sh
umask 077
python3 ops/backup/snapshot.py create /srv/learnflow-backups \
  --postgres "$(docker compose ps -q postgres)" --api "$(docker compose ps -q api)"
```

Each successful run publishes a new UTC-stamped `snapshot-*` directory
containing `postgres.dump`, `uploads.tar` and `manifest.json`. It first restores
the dump into a temporary network-isolated PostgreSQL container, checks for a
single Alembic revision and validates each document's tenant, ID, byte length
and SHA-256. A failed run exits nonzero without publishing the pending bundle.

## Schedule and monitor

Example Linux crontab for a daily 02:15 host-local maintenance window with
writes already paused by the deployment. Adjust paths and configure cron mail
or a job monitor to alert on failures and lock contention.

```cron
15 2 * * * cd /opt/learnflow-ai && umask 077 && flock -n /srv/learnflow-backups/.lock python3 ops/backup/snapshot.py create /srv/learnflow-backups --postgres "$(docker compose ps -q postgres)" --api "$(docker compose ps -q api)"
```

Replicate only published bundles to immutable encrypted off-host storage.
Enforce retention there and monitor both free space and the age of the newest
verified off-host copy. No backups are pruned automatically. Rehearse recovery
from an off-host copy regularly and record elapsed time and snapshot age.

## Rehearse and recover

Use only a trusted bundle whose provenance you verified separately. The
manifest detects accidental damage. Someone able to replace both data and
manifest can change the restore contents, and database dumps can execute SQL.

Set `BUNDLE` to the absolute path of the selected off-host copy. Omit
`--restore-uploads` for a validation-only drill. The upload destination must be
absent under an existing private directory.

```sh
umask 077
python3 ops/backup/snapshot.py verify "${BUNDLE:?select a trusted bundle}" \
  --restore-uploads /srv/recovery/uploads
```

Verification discards the temporary database and publishes only referenced,
verified originals. It rejects unsafe paths and links. For actual recovery,
first provision a **new isolated** PostgreSQL 16 container with an empty
`learnflow` database owned by `learnflow`. After successful verification, set
`RECOVERY_PG` to that new container ID. Use a Linux shell for binary input.

```sh
docker exec -i "${RECOVERY_PG:?select the fresh recovery container}" \
  pg_restore -U learnflow -d learnflow --single-transaction --exit-on-error \
  --no-owner --no-privileges < "${BUNDLE:?select a trusted bundle}/postgres.dump"
```

Reapply deployment grants. Give the API and worker runtime user access to the
recovered files and mount them at `/data/uploads` in both services. Start the
matching release in isolation, restore or rebuild vector indexes, and test
tenant isolation, document retrieval and a learner session before switching
traffic. Preserve the previous deployment for rollback.

## Exercise with synthetic data

Run `python -m unittest discover -s tests -p test_backup_check.py -v`.
Set `LEARNFLOW_BACKUP_DRILL=1` to include a disposable Docker round trip
and a deliberately truncated upload. This uses a minimal synthetic schema and
does not connect to the application services.
