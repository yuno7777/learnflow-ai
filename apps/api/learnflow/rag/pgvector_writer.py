"""Write tenant-scoped chunks to the durable pgvector store."""

import json
from uuid import UUID

import asyncpg

from learnflow.rag.vectorstore import VectorRecord


async def upsert_chunks(
    connection: asyncpg.Connection, tenant: UUID, records: list[VectorRecord]
) -> None:
    """Insert or replace a batch of chunks for one tenant."""
    if not records:
        return
    rows = [
        (
            tenant,
            record.id,
            record.text,
            json.dumps(record.metadata, allow_nan=False),
            json.dumps(record.embedding, allow_nan=False),
        )
        for record in records
    ]
    await connection.executemany(
        """
        INSERT INTO learnflow_vector.chunks (tenant, id, body, metadata, embedding)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (tenant, id) DO UPDATE SET
            body = excluded.body, metadata = excluded.metadata, embedding = excluded.embedding
        """,
        rows,
    )
