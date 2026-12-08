"""Exercise a production job handler with CI-only Postgres and Redis services."""

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import patch
from uuid import uuid4

from arq import Worker
from arq.jobs import Job as RedisJob
from arq.jobs import JobStatus
from sqlalchemy import event, select

from learnflow.config import settings
from learnflow.db import dispose_engine, session_scope
from learnflow.models import Document, DocumentChunk, Job, KnowledgeBase, Organization
from learnflow.services import jobs
from learnflow.worker import standalone
from learnflow.worker.main import WorkerSettings, recover_arq_dispatch
from learnflow.worker.tasks import transform_content


async def verify_job(*, simulate_outage: bool = False) -> None:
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

    worker = Worker(
        functions=[transform_content],
        redis_settings=WorkerSettings.redis_settings,
        burst=True,
        handle_signals=False,
    )
    try:
        assert await asyncio.wait_for(worker.run_check(), timeout=30) == 1
    finally:
        await worker.close()

    async with session_scope() as session:
        completed = await session.get(Job, job_id)
        assert completed is not None
        assert completed.organization_id == tenant
        assert completed.arq_job_id == redis_id
        assert completed.status == "succeeded"
        assert completed.attempts == 1
        assert completed.result["output_type"] == "summary"
        assert completed.result["body"]


async def main() -> None:
    try:
        await verify_job()
        await verify_job(simulate_outage=True)
        await verify_claim_expiry()
        with patch.object(settings, "arq_defer_dispatch", True):
            await verify_job()
            await verify_concurrent_enqueue()
    finally:
        await jobs.close_arq()
        await dispose_engine()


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
