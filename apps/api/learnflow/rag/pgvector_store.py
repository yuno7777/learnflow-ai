"""PostgreSQL implementation of the vector store protocol."""

import asyncio
from typing import Any
from uuid import UUID

import asyncpg

from learnflow.rag.pgvector_reader import count_chunks, query_chunks
from learnflow.rag.pgvector_writer import delete_chunks, delete_chunks_where, upsert_chunks
from learnflow.rag.vectorstore import Match, VectorRecord


class PgVectorStore:
    """Use a bounded PostgreSQL pool for tenant-scoped vector chunks."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._pool: asyncpg.Pool | None = None
        self._pool_lock = asyncio.Lock()

    async def _get_pool(self) -> asyncpg.Pool:
        async with self._pool_lock:
            if self._pool is None:
                self._pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=10)
            return self._pool

    async def close(self) -> None:
        """Close initialized connections during process shutdown."""
        async with self._pool_lock:
            if self._pool is not None:
                await self._pool.close()
                self._pool = None

    async def upsert(self, organization_id: UUID, records: list[VectorRecord]) -> None:
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            await upsert_chunks(connection, organization_id, records)

    async def query(
        self,
        organization_id: UUID,
        embedding: list[float],
        *,
        top_k: int,
        where: dict[str, Any] | None = None,
    ) -> list[Match]:
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            return await query_chunks(
                connection, organization_id, embedding, top_k=top_k, where=where
            )

    async def delete(
        self,
        organization_id: UUID,
        *,
        ids: list[str] | None = None,
        where: dict[str, Any] | None = None,
    ) -> None:
        if not ids and not where:
            raise ValueError("Refusing to delete the entire collection without a filter")
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            if where:
                await delete_chunks_where(connection, organization_id, where, ids=ids)
            else:
                await delete_chunks(connection, organization_id, ids or [])

    async def count(self, organization_id: UUID) -> int:
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            return await count_chunks(connection, organization_id)
