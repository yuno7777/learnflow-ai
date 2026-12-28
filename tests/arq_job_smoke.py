"""Exercise a production job handler with CI-only Postgres and Redis services."""

import asyncio
import signal
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from arq import Worker
from arq.constants import default_queue_name, job_key_prefix
from arq.jobs import Job as RedisJob
from arq.jobs import JobStatus
from arq.worker import FailedJobs
from sqlalchemy import event, select

from learnflow.config import settings
from learnflow.db import dispose_engine, session_scope
from learnflow.models import (
    Document,
    DocumentChunk,
    DocumentStatus,
    Job,
    KnowledgeBase,
    Organization,
    PipelineRun,
    PipelineStage,
)
from learnflow.rag import pipeline
from learnflow.services import jobs
from learnflow.worker import standalone
from learnflow.worker.main import (
    WorkerSettings,
    reconcile_arq_deliveries,
    recover_arq_dispatch,
)
from learnflow.worker.tasks import ingest_document, transform_content


async def close_worker(worker: Worker) -> None:
    if hasattr(signal, "SIGUSR1"):
        await worker.close()
        return
    # ARQ uses SIGUSR1 as an internal shutdown marker with signal handlers disabled.
    # Windows has no SIGUSR1. Substitute a valid marker only inside ARQ's close call.
    with patch("arq.worker.signal", SimpleNamespace(SIGUSR1=signal.SIGTERM)):
        await worker.close()


async def prepare_job(*, simulate_outage: bool = False, lose_delivery: bool = False):
    tenant = uuid4()
    content = "Employees must obtain manager approval before booking travel."
    async with session_scope() as session:
        session.add(Organization(id=tenant, name="CI job smoke", slug=f"ci-{tenant}"))
        await session.flush()
        kb = KnowledgeBase(
            organization_id=tenant,
            name="Travel policy",
            embedding_model="mock-embed",
            chunk_size_tokens=128,
            chunk_overlap_tokens=0,
        )
        session.add(kb)
        await session.flush()
        document = Document(
            organization_id=tenant,
            knowledge_base_id=kb.id,
            filename="travel.txt",
            content_type="text/plain",
            size_bytes=len(content),
            checksum=sha256(content.encode()).hexdigest(),
            storage_path="",
        )
        session.add(document)
        await session.flush()
        session.add(
            DocumentChunk(
                organization_id=tenant,
                knowledge_base_id=kb.id,
                document_id=document.id,
                vector_id=f"{document.id}:0",
                position=0,
                content=content,
                token_count=len(content.split()),
            )
        )
        task = {
            "idempotency_key": f"ci-transform:{tenant}",
            "document_ids": [str(document.id)],
            "output_type": "summary",
        }
        if simulate_outage:
            with patch.object(jobs, "get_arq", side_effect=ConnectionError("producer offline")):
                job = await jobs.enqueue(session, tenant, "transform_content", **task)
        else:
            job = await jobs.enqueue(session, tenant, "transform_content", **task)
        assert job.status == "queued"
        job_id = job.id
        redis_id = f"job:{job_id}"
        dispatch_deferred = simulate_outage or settings.arq_defer_dispatch
        assert job.arq_job_id == (None if dispatch_deferred else redis_id)

    if dispatch_deferred:
        await recover_arq_dispatch({"redis": await jobs.get_arq()})

    if lose_delivery:
        redis = await jobs.get_arq()
        queue = settings.arq_queue_name
        redis_job = RedisJob(redis_id, redis, _queue_name=queue)
        assert await redis_job.status() == JobStatus.queued
        assert await RedisJob(redis_id, redis, _queue_name=default_queue_name).status() == (
            JobStatus.not_found
        )
        async with redis.pipeline(transaction=True) as transaction:
            transaction.delete(job_key_prefix + redis_id)
            transaction.zrem(queue, redis_id)
            assert await transaction.execute() == [1, 1]
        assert await redis_job.status() == JobStatus.not_found
        async with session_scope() as session:
            queued = await session.get(Job, job_id)
            assert queued is not None and queued.arq_reconcile_after is not None
            queued.arq_reconcile_after = datetime.now(UTC) - timedelta(seconds=1)
        await reconcile_arq_deliveries({"redis": redis})
        assert await redis_job.status() == JobStatus.queued
        async with session_scope() as session:
            assert await jobs.recover_lost_arq_deliveries(session, redis) == 0

    return tenant, job_id, redis_id


async def verify_job(*, simulate_outage: bool = False, lose_delivery: bool = False) -> None:
    pending = await prepare_job(simulate_outage=simulate_outage, lose_delivery=lose_delivery)
    await verify_completion(*pending)


async def verify_completion(tenant, job_id, redis_id) -> None:
    worker = Worker(
        functions=[transform_content],
        redis_settings=WorkerSettings.redis_settings,
        queue_name=settings.arq_queue_name,
        burst=True,
        handle_signals=False,
    )
    try:
        assert await asyncio.wait_for(worker.run_check(), timeout=30) == 1
    finally:
        await close_worker(worker)

    async with session_scope() as session:
        completed = await session.get(Job, job_id)
        assert completed is not None
        assert completed.organization_id == tenant
        assert completed.arq_job_id == redis_id
        assert completed.status == "succeeded"
        assert completed.attempts == 1
        assert completed.arq_lease_expires_at is None
        assert completed.arq_reconcile_after is None
        assert completed.result["output_type"] == "summary"
        assert completed.result["body"]


async def main() -> None:
    try:
        await verify_job()
        await verify_job(simulate_outage=True)
        await verify_ingestion_rollback()
        await verify_claim_expiry()
        await verify_arq_lease_expiry()
        with patch.object(settings, "arq_durable_claims", True):
            await verify_job()
        with patch.object(settings, "arq_defer_dispatch", True):
            await verify_job()
            with (
                patch.object(settings, "arq_durable_claims", True),
                patch.object(settings, "arq_queue_name", "arq:queue:ci-isolated"),
            ):
                await verify_job(lose_delivery=True)
            await verify_concurrent_enqueue()
    finally:
        await jobs.close_arq()
        await dispose_engine()


async def verify_ingestion_rollback() -> None:
    tenant = uuid4()
    content = b"# Handbook\n\nEmployees must obtain manager approval before booking travel."
    indexing = pipeline._stage_indexing

    async def duplicate_position(session, document, kb, gateway, state):
        state["chunks"].append(state["chunks"][0])
        state["vectors"].append(state["vectors"][0])
        return await indexing(session, document, kb, gateway, state)

    with TemporaryDirectory() as directory:
        path = Path(directory) / "handbook.md"
        path.write_bytes(content)
        async with session_scope() as session:
            session.add(Organization(id=tenant, name="CI rollback", slug=f"ci-{tenant}"))
            await session.flush()
            kb = KnowledgeBase(
                organization_id=tenant,
                name="Handbook",
                embedding_model="mock-embed",
                chunk_size_tokens=128,
                chunk_overlap_tokens=0,
            )
            session.add(kb)
            await session.flush()
            document = Document(
                organization_id=tenant,
                knowledge_base_id=kb.id,
                filename=path.name,
                content_type="text/markdown",
                size_bytes=len(content),
                checksum=sha256(content).hexdigest(),
                storage_path=str(path),
            )
            session.add(document)
            await session.flush()
            previous = DocumentChunk(
                organization_id=tenant,
                knowledge_base_id=kb.id,
                document_id=document.id,
                vector_id=f"{document.id}:0",
                position=0,
                content="Previous chunk",
                token_count=2,
            )
            session.add(previous)
            job = await jobs.enqueue(
                session,
                tenant,
                "ingest_document",
                idempotency_key=f"ci-reindex:{tenant}",
                document_id=str(document.id),
            )

        worker = Worker(
            functions=[ingest_document],
            redis_settings=WorkerSettings.redis_settings,
            burst=True,
            handle_signals=False,
        )
        try:
            with patch.object(pipeline, "_stage_indexing", duplicate_position):
                await asyncio.wait_for(worker.run_check(), timeout=30)
        except FailedJobs as exc:
            assert exc.count == 1
        else:
            raise AssertionError("Expected the indexing constraint to fail")
        finally:
            await close_worker(worker)

    async with session_scope() as session:
        prior_chunk = await session.get(DocumentChunk, previous.id)
        assert prior_chunk is not None and prior_chunk.content == "Previous chunk"
        stored_document = await session.get(Document, document.id)
        assert stored_document is not None and stored_document.status == DocumentStatus.failed
        audit = await session.scalar(
            select(PipelineRun).where(
                PipelineRun.document_id == document.id,
                PipelineRun.stage == PipelineStage.indexing,
            )
        )
        assert audit is not None and audit.status == "failed" and audit.finished_at is not None
        assert "duplicate key" in audit.error
        stored_job = await session.get(Job, job.id)
        assert stored_job is not None and stored_job.status == "failed"
        assert stored_job.error == "RuntimeError: indexing: unexpected error"


async def verify_claim_expiry() -> None:
    tenant = uuid4()
    started = datetime.now(UTC) - timedelta(seconds=standalone.CLAIM_TIMEOUT_SECONDS + 60)
    async with session_scope() as session:
        session.add(Organization(id=tenant, name="CI claim expiry", slug=f"ci-{tenant}"))
        await session.flush()
        job = Job(
            organization_id=tenant,
            kind="transform_content",
            idempotency_key=f"ci-claim:{tenant}",
            status="running",
            started_at=started,
        )
        session.add(job)

    async with session_scope() as session:
        locked = await session.scalar(select(Job).where(Job.id == job.id).with_for_update())
        assert locked is not None
        assert await asyncio.wait_for(standalone._expire_abandoned_claims(), timeout=5) == 0
        assert locked.status == "running"
    assert await standalone._expire_abandoned_claims() == 1
    async with session_scope() as session:
        failed = await session.get(Job, job.id)
        assert failed is not None and failed.status == "failed"
        assert failed.error == standalone.EXPIRED_CLAIM_ERROR


async def verify_arq_lease_expiry() -> None:
    tenant = uuid4()
    async with session_scope() as session:
        session.add(Organization(id=tenant, name="CI ARQ lease", slug=f"ci-{tenant}"))
        await session.flush()
        job = Job(
            organization_id=tenant,
            kind="transform_content",
            idempotency_key=f"ci-lease:{tenant}",
            status="running",
            attempts=1,
            arq_lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        session.add(job)
    async with session_scope() as session:
        lock = await session.scalar(select(Job).where(Job.id == job.id).with_for_update())
        assert lock is not None
        async with session_scope() as sweeper:
            assert await asyncio.wait_for(jobs.expire_arq_claims(sweeper), timeout=5) == 0
    async with session_scope() as session:
        assert await jobs.expire_arq_claims(session) == 1
    async with session_scope() as session:
        failed = await session.get(Job, job.id)
        assert failed is not None and failed.status == "failed"
        assert failed.attempts == 1 and failed.error == jobs.EXPIRED_ARQ_LEASE


async def verify_concurrent_enqueue() -> None:
    tenant = uuid4()
    key = f"ci-concurrent:{tenant}"
    task = {"idempotency_key": key, "document_ids": [], "output_type": "summary"}
    competing_insert = asyncio.Event()

    async def enqueue_competitor():
        async with session_scope() as session:
            connection = await session.connection()

            @event.listens_for(connection.sync_connection, "before_cursor_execute")
            def on_execute(conn, cursor, statement, parameters, context, executemany):
                if statement.startswith("INSERT INTO jobs"):
                    competing_insert.set()

            job = await jobs.enqueue(session, tenant, "transform_content", **task)
            return job.id

    async with session_scope() as session:
        session.add(Organization(id=tenant, name="CI job race", slug=f"ci-{tenant}"))

    async with asyncio.TaskGroup() as group:
        async with session_scope() as session:
            first = await jobs.enqueue(session, tenant, "transform_content", **task)
            competitor = group.create_task(enqueue_competitor())
            await asyncio.wait_for(competing_insert.wait(), timeout=10)
        assert await asyncio.wait_for(competitor, timeout=10) == first.id

    redis = await jobs.get_arq()
    async with session_scope() as session:
        assert await jobs.recover_undispatched(session, redis) == 1
    assert await RedisJob(f"job:{first.id}", redis).status() == JobStatus.queued


if __name__ == "__main__":
    asyncio.run(main())
