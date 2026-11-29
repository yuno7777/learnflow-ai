"""Write tenant-scoped chunks to the durable pgvector store."""

from uuid import UUID

import asyncpg


async def delete_chunks(
    connection: asyncpg.Connection, tenant: UUID, ids: list[str]
) -> None:
    """Delete the specified chunk IDs belonging to one tenant."""
    if not ids:
        return
    await connection.execute(
        "DELETE FROM learnflow_vector.chunks WHERE tenant = $1 AND id = ANY($2::text[])",
        tenant,
        ids,
    )
