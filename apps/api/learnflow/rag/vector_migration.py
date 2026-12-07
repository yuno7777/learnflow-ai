"""Copy a quiescent Chroma collection into a connection-local pgvector staging table."""

import asyncio
import json
from uuid import UUID

import asyncpg

from learnflow.rag.vectorstore import collection_name


async def copy_collection(
    collection, connection: asyncpg.Connection, tenant: UUID, *, batch_size=256
):
    """Copy a snapshot in bounded pages. The caller owns the staging table and connection."""
    if collection.name != collection_name(tenant):
        raise ValueError("Source collection does not match the destination tenant")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    total = await asyncio.to_thread(collection.count)
    copied = 0
    async with connection.transaction():
        while copied < total:
            page = await asyncio.to_thread(
                collection.get,
                limit=batch_size,
                offset=copied,
                include=["documents", "metadatas", "embeddings"],
            )
            if not page["ids"]:
                raise RuntimeError("Source collection changed during migration")
            rows = [
                (
                    tenant,
                    record_id,
                    body,
                    json.dumps(metadata),
                    json.dumps(list(map(float, vector))),
                )
                for record_id, body, metadata, vector in zip(
                    page["ids"],
                    page["documents"],
                    page["metadatas"],
                    page["embeddings"],
                    strict=True,
                )
            ]
            await connection.executemany(
                """
                INSERT INTO pg_temp.chunks (tenant, id, body, metadata, embedding)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (tenant, id) DO UPDATE SET
                    body = excluded.body, metadata = excluded.metadata,
                    embedding = excluded.embedding
                """,
                rows,
            )
            copied += len(rows)
        if copied != total or await asyncio.to_thread(collection.count) != total:
            raise RuntimeError("Source collection changed during migration")
    return copied


async def promote_staged_chunks(connection: asyncpg.Connection, tenant: UUID):
    """Upsert one tenant's staged chunks in a single atomic statement."""
    await connection.execute(
        """
        INSERT INTO learnflow_vector.chunks (tenant, id, body, metadata, embedding)
        SELECT tenant, id, body, metadata, embedding
        FROM pg_temp.chunks WHERE tenant = $1 ORDER BY id
        ON CONFLICT (tenant, id) DO UPDATE SET
            body = excluded.body, metadata = excluded.metadata, embedding = excluded.embedding
        """,
        tenant,
    )


async def _stage_collection(collection, connection, tenant, batch_size):
    await connection.execute("""
        CREATE TEMP TABLE chunks (
            tenant uuid, id text, body text, metadata jsonb, embedding vector,
            PRIMARY KEY (tenant, id)
        ) ON COMMIT DROP
    """)
    copied = await copy_collection(collection, connection, tenant, batch_size=batch_size)
    if await connection.fetchval("SELECT count(*) FROM pg_temp.chunks") != copied:
        raise RuntimeError("Source returned duplicate chunk IDs during staging")
    return copied


async def _staged_chunks_differ(connection: asyncpg.Connection, tenant: UUID) -> bool:
    return bool(
        await connection.fetchval(
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_temp.chunks AS staged
                FULL OUTER JOIN (
                    SELECT tenant, id, body, metadata, embedding
                    FROM learnflow_vector.chunks WHERE tenant = $1
                ) AS target USING (tenant, id)
                WHERE staged.id IS NULL OR target.id IS NULL
                   OR staged.body IS DISTINCT FROM target.body
                   OR staged.metadata IS DISTINCT FROM target.metadata
                   OR staged.embedding IS DISTINCT FROM target.embedding
            )
            """,
            tenant,
        )
    )


async def verify_collection(
    collection, connection: asyncpg.Connection, tenant: UUID, *, batch_size: int = 256
) -> int:
    """Compare a quiescent source collection to one tenant without changing stored chunks."""
    async with connection.transaction():
        copied = await _stage_collection(collection, connection, tenant, batch_size)
        if await _staged_chunks_differ(connection, tenant):
            raise RuntimeError("Destination vectors do not match the source collection")
        return copied


async def migrate_collection(
    collection, connection: asyncpg.Connection, tenant: UUID, *, batch_size: int = 256
) -> int:
    """Stage and promote a quiescent collection into an empty tenant destination."""
    async with connection.transaction():
        await connection.execute("LOCK TABLE learnflow_vector.chunks IN SHARE ROW EXCLUSIVE MODE")
        existing = await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM learnflow_vector.chunks WHERE tenant = $1)", tenant
        )
        if existing:
            raise ValueError("Destination tenant already contains vector chunks")
        copied = await _stage_collection(collection, connection, tenant, batch_size)
        await promote_staged_chunks(connection, tenant)
        if await _staged_chunks_differ(connection, tenant):
            raise RuntimeError("Promoted vectors do not match staged data")
        return copied
