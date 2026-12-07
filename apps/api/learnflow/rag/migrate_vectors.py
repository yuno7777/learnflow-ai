"""Migrate or verify one quiescent Chroma collection against pgvector."""

import argparse
import asyncio
import os
from uuid import UUID

import asyncpg
import chromadb

from learnflow.rag.vector_migration import migrate_collection, verify_collection
from learnflow.rag.vectorstore import collection_name


async def migrate(
    tenant: UUID, host: str, port: int, dsn: str, batch_size: int, *, verify_only: bool = False
) -> int:
    client = await asyncio.to_thread(chromadb.HttpClient, host=host, port=port)
    collection = await asyncio.to_thread(client.get_collection, collection_name(tenant))
    connection = await asyncpg.connect(dsn)
    try:
        operation = verify_collection if verify_only else migrate_collection
        return await operation(collection, connection, tenant, batch_size=batch_size)
    finally:
        await connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Migrate or verify a tenant after pausing writes to its vector collections."
    )
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--chroma-host", default="localhost")
    parser.add_argument("--chroma-port", type=int, default=8001)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Compare the source and destination without writes",
    )
    args = parser.parse_args()
    dsn = os.environ.get("PGVECTOR_DSN")
    if not dsn:
        parser.error("PGVECTOR_DSN must be set")
    try:
        count = asyncio.run(
            migrate(
                args.tenant,
                args.chroma_host,
                args.chroma_port,
                dsn,
                args.batch_size,
                verify_only=args.verify_only,
            )
        )
    except (ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    action = "Verified" if args.verify_only else "Migrated"
    print(f"{action} {count} chunks for tenant {args.tenant}")


if __name__ == "__main__":
    main()
