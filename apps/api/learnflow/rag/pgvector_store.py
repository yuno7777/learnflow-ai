"""PostgreSQL implementation of the vector store protocol."""

from typing import Any
from uuid import UUID

import asyncpg

from learnflow.rag.pgvector_reader import count_chunks, query_chunks
from learnflow.rag.pgvector_writer import delete_chunks, delete_chunks_where, upsert_chunks
from learnflow.rag.vectorstore import Match, VectorRecord


class PgVectorStore:
    """Use a PostgreSQL DSN to access tenant-scoped vector chunks."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    async def upsert(self, organization_id: UUID, records: list[VectorRecord]) -> None:
        connection = await asyncpg.connect(self.dsn)
        try:
            await upsert_chunks(connection, organization_id, records)
        finally:
            await connection.close()

    async def query(
        self,
        organization_id: UUID,
        embedding: list[float],
        *,
        top_k: int,
        where: dict[str, Any] | None = None,
    ) -> list[Match]:
        connection = await asyncpg.connect(self.dsn)
        try:
            return await query_chunks(
                connection, organization_id, embedding, top_k=top_k, where=where
            )
        finally:
            await connection.close()

    async def delete(
        self,
        organization_id: UUID,
        *,
        ids: list[str] | None = None,
        where: dict[str, Any] | None = None,
    ) -> None:
        if not ids and not where:
            raise ValueError("Refusing to delete the entire collection without a filter")
        connection = await asyncpg.connect(self.dsn)
        try:
            if where:
                await delete_chunks_where(connection, organization_id, where, ids=ids)
            else:
                await delete_chunks(connection, organization_id, ids or [])
        finally:
            await connection.close()

    async def count(self, organization_id: UUID) -> int:
        connection = await asyncpg.connect(self.dsn)
        try:
            return await count_chunks(connection, organization_id)
        finally:
            await connection.close()
