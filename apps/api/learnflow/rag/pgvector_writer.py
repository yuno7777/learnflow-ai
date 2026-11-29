"""Write tenant-scoped chunks to the durable pgvector store."""

import json
from typing import Any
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


async def delete_chunks(connection: asyncpg.Connection, tenant: UUID, ids: list[str]) -> None:
    """Delete the specified chunk IDs belonging to one tenant."""
    if not ids:
        return
    await connection.execute(
        "DELETE FROM learnflow_vector.chunks WHERE tenant = $1 AND id = ANY($2::text[])",
        tenant,
        ids,
    )


async def delete_chunks_where(
    connection: asyncpg.Connection,
    tenant: UUID,
    where: dict[str, Any],
    *,
    ids: list[str] | None = None,
) -> None:
    """Delete chunks matching every metadata condition for one tenant."""
    if not where:
        raise ValueError("Refusing to delete without a metadata filter")
    allowed = {
        key: list(value) if isinstance(value, (list, tuple, set)) else [value]
        for key, value in where.items()
    }
    await connection.execute(
        """
        DELETE FROM learnflow_vector.chunks
        WHERE tenant = $1 AND ($3::text[] IS NULL OR id = ANY($3::text[])) AND NOT EXISTS (
            SELECT 1 FROM jsonb_each($2::jsonb) AS filter(key, choices)
            WHERE NOT EXISTS (
                SELECT 1 FROM jsonb_array_elements(filter.choices) AS choice(value)
                WHERE metadata -> filter.key = choice.value
            )
        )
        """,
        tenant,
        json.dumps(allowed, allow_nan=False),
        ids,
    )
