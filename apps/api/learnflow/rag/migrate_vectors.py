"""Migrate one quiescent Chroma collection into an empty pgvector tenant."""

import argparse
import asyncio
import os
from uuid import UUID

import asyncpg
import chromadb

from learnflow.rag.vector_migration import migrate_collection
from learnflow.rag.vectorstore import collection_name


async def migrate(tenant: UUID, host: str, port: int, dsn: str, batch_size: int) -> int:
    client = await asyncio.to_thread(chromadb.HttpClient, host=host, port=port)
    collection = await asyncio.to_thread(client.get_collection, collection_name(tenant))
    connection = await asyncpg.connect(dsn)
    try:
        return await migrate_collection(collection, connection, tenant, batch_size=batch_size)
    finally:
        await connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Migrate a tenant after pausing all writes to its Chroma collection."
    )
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--chroma-host", default="localhost")
    parser.add_argument("--chroma-port", type=int, default=8001)
    parser.add_argument("--batch-size", type=int, default=256)
    args = parser.parse_args()
    dsn = os.environ.get("PGVECTOR_DSN")
    if not dsn:
        parser.error("PGVECTOR_DSN must be set")
    copied = asyncio.run(
        migrate(args.tenant, args.chroma_host, args.chroma_port, dsn, args.batch_size)
    )
    print(f"Migrated {copied} chunks for tenant {args.tenant}")


if __name__ == "__main__":
    main()
