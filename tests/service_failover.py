"""Disposable promotion drill. Run from apps/api with the API environment and Docker."""

import asyncio
import os
import secrets
import subprocess
import sys
import time
from contextlib import ExitStack
from uuid import uuid4

PG = "postgres@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"
REDIS = "redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=180).strip()


def wait_for(probe, description):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if probe():
                return
        except subprocess.CalledProcessError:
            pass
        time.sleep(0.5)
    raise TimeoutError(description)


def address(cid, port):
    endpoint = docker("port", cid, str(port))
    host, _, number = endpoint.partition(":")
    if host != "127.0.0.1" or not number.isdigit():
        raise RuntimeError("Expected a disposable loopback port")
    return endpoint


def sql(cid, query):
    return docker("exec", cid, "psql", "-U", "postgres", "-d", "drill", "-Atqc", query)


def redis(cid, *args):
    return docker("exec", cid, "redis-cli", "--raw", *args)


async def exercise(pg, standby, primary, replica, password):
    # Import only after overriding connection settings, including the worker class defaults.
    from arq.connections import RedisSettings
    from arq.jobs import Job as RedisJob
    from arq.jobs import JobStatus
    from arq_job_smoke import prepare_job, verify_completion

    from learnflow.config import settings
    from learnflow.db import dispose_engine, session_scope
    from learnflow.models import Job
    from learnflow.services import jobs
    from learnflow.worker.main import WorkerSettings, reconcile_arq_deliveries

    try:
        # Preserve an earlier Redis snapshot but miss the next committed delivery.
        assert redis(primary, "SET", "drill:marker", "replicated") == "OK"
        wait_for(lambda: redis(replica, "GET", "drill:marker") == "replicated", "Redis sync")
        assert redis(replica, "SAVE") == "OK"
        docker("stop", replica)
        tenant, job_id, delivery = await prepare_job()
        pool = await jobs.get_arq()
        queue = settings.arq_queue_name
        assert await RedisJob(delivery, pool, _queue_name=queue).status() == JobStatus.queued
        lsn = sql(pg, "SELECT pg_current_wal_flush_lsn()")
        wait_for(
            lambda: sql(standby, f"SELECT pg_last_wal_replay_lsn() >= '{lsn}'::pg_lsn") == "t",
            "PostgreSQL replay",
        )
        await jobs.close_arq()
        await dispose_engine()
        started = time.monotonic()
        docker("kill", pg, primary)
        for cid in (pg, primary):
            assert docker("inspect", "--format", "{{.State.Running}}", cid) == "false"
        assert sql(standby, "SELECT pg_promote(true, 30)") == "t"
        assert sql(standby, "SELECT pg_is_in_recovery()") == "f"
        docker("start", replica)
        wait_for(lambda: redis(replica, "PING") == "PONG", "Redis restart")
        assert redis(replica, "REPLICAOF", "NO", "ONE") == "OK"
        assert redis(replica, "GET", "drill:marker") == "replicated"
        settings.database_url = (
            f"postgresql+asyncpg://postgres:{password}@{address(standby, 5432)}/drill"
        )
        settings.redis_url = f"redis://{address(replica, 6379)}/0"
        WorkerSettings.redis_settings = RedisSettings.from_dsn(settings.redis_url)
        pool = await jobs.get_arq()
        missing = RedisJob(delivery, pool, _queue_name=queue)
        assert await missing.status() == JobStatus.not_found
        async with session_scope() as session:
            row = await session.get(Job, job_id)
            assert row and row.status == "queued" and row.attempts == 0
            assert row.organization_id == tenant and row.arq_job_id == delivery
        print(
            f"Replicas promoted and missing delivery confirmed in {time.monotonic() - started:.1f}s"
        )
        # Allow the production eligibility interval to elapse without modifying the ledger.
        async with asyncio.timeout(100):
            while True:
                await reconcile_arq_deliveries({"redis": pool})
                if await missing.status() != JobStatus.not_found:
                    break
                await asyncio.sleep(15)
        assert await missing.status() == JobStatus.queued
        async with session_scope() as session:
            assert await jobs.recover_lost_arq_deliveries(session, pool) == 0
        await verify_completion(tenant, job_id, delivery)
        print(f"Recovered job completed in one attempt after {time.monotonic() - started:.1f}s")
    finally:
        await jobs.close_arq()
        await dispose_engine()


def main():
    if not __debug__:
        raise RuntimeError("This drill requires Python assertions")
    if sys.platform == "win32":
        # ARQ uses Unicode symbols even when output is piped to a legacy console.
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(errors="backslashreplace")
    with ExitStack() as cleanup:
        network = "lf-drill-" + uuid4().hex
        network_id = docker("network", "create", network)
        cleanup.callback(docker, "network", "rm", network_id)

        def launch(alias, port, *args):
            cid = docker(
                "run",
                "-d",
                "--network",
                network,
                "--network-alias",
                alias,
                "-p",
                f"127.0.0.1::{port}",
                *args,
            )
            cleanup.callback(docker, "rm", "-fv", cid)
            return cid

        password = secrets.token_hex(24)
        os.environ.update(POSTGRES_PASSWORD=password, PGPASSWORD=password)
        pg = launch("database", 5432, "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=drill", PG)
        primary = launch("queue", 6379, REDIS, "redis-server", "--repl-diskless-sync-delay", "0")
        replica = launch("mirror", 6379, REDIS, "redis-server", "--replicaof", "queue", "6379")
        wait_for(
            lambda: docker("exec", pg, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"),
            "PostgreSQL startup",
        )
        os.environ.update(
            DATABASE_URL=f"postgresql+asyncpg://postgres:{password}@{address(pg, 5432)}/drill",
            REDIS_URL=f"redis://{address(primary, 6379)}/0",
            JOB_QUEUE="arq",
            ARQ_DEFER_DISPATCH="true",
            ARQ_DURABLE_CLAIMS="true",
            ARQ_QUEUE_NAME="arq:queue:drill",
            LLM_PROVIDER="mock",
            EMBEDDING_PROVIDER="mock",
        )
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, timeout=90)
        docker(
            "exec",
            pg,
            "sh",
            "-ec",
            'echo "host replication postgres samenet scram-sha-256" >> "$PGDATA/pg_hba.conf"',
        )
        assert sql(pg, "SELECT pg_reload_conf()") == "t"
        standby = launch(
            "standby",
            5432,
            "--user",
            "postgres",
            "-e",
            "PGPASSWORD",
            "--tmpfs",
            "/standby:uid=70,gid=70,mode=0700",
            PG,
            "sh",
            "-ec",
            "pg_basebackup -h database -U postgres -D /standby -R -X stream -c fast\n"
            "exec postgres -D /standby -c listen_addresses='*'",
        )
        wait_for(lambda: sql(standby, "SELECT pg_is_in_recovery()") == "t", "Standby startup")
        asyncio.run(exercise(pg, standby, primary, replica, password))


if __name__ == "__main__":
    main()
