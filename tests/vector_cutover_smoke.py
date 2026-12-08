"""Compare application citations during a read-only cutover, rollback, and restore."""

import argparse
import asyncio
from hashlib import sha256
from unittest.mock import AsyncMock
from uuid import UUID

import asyncpg
import chromadb
from learnflow.config import settings
from learnflow.db import dispose_engine, session_scope
from learnflow.models import Document, DocumentChunk, KnowledgeBase, Organization
from learnflow.rag.retrieval import retrieve
from learnflow.rag.vector_migration import migrate_collection
from learnflow.rag.vectorstore import (
    VectorRecord,
    close_vector_store,
    collection_name,
    get_vector_store,
)

FIRST_TENANT = UUID(int=510)
SECOND_TENANT = UUID(int=511)
HANDBOOK = UUID(int=520)
ARCHIVE = UUID(int=521)
OTHER_HANDBOOK = UUID(int=522)
TRAVEL = UUID(int=530)
EXPENSE = UUID(int=531)
OLD_POLICY = UUID(int=532)
OTHER_POLICY = UUID(int=533)

DOCUMENTS = [
    (FIRST_TENANT, HANDBOOK, TRAVEL, "travel.txt", "Travel requires manager approval.", [1, 0]),
    (FIRST_TENANT, HANDBOOK, EXPENSE, "expense.txt", "File expenses within 30 days.", [0.8, 0.6]),
    (FIRST_TENANT, ARCHIVE, OLD_POLICY, "archive.txt", "Travel policy archive.", [1, 0]),
    (
        SECOND_TENANT,
        OTHER_HANDBOOK,
        OTHER_POLICY,
        "other.txt",
        "Travel requires no approval.",
        [1, 0],
    ),
]


async def seed_source() -> None:
    async with session_scope() as session:
        for tenant in (FIRST_TENANT, SECOND_TENANT):
            session.add(Organization(id=tenant, name="Cutover fixture", slug=f"cutover-{tenant}"))
        await session.flush()
        for tenant, kb in (
            (FIRST_TENANT, HANDBOOK),
            (FIRST_TENANT, ARCHIVE),
            (SECOND_TENANT, OTHER_HANDBOOK),
        ):
            session.add(
                KnowledgeBase(
                    id=kb,
                    organization_id=tenant,
                    name="Training policies",
                    embedding_model="mock-embed",
                    chunk_size_tokens=128,
                    chunk_overlap_tokens=0,
                )
            )
        await session.flush()
        for tenant, kb, document, filename, body, embedding in DOCUMENTS:
            raw = body.encode()
            session.add(
                Document(
                    id=document,
                    organization_id=tenant,
                    knowledge_base_id=kb,
                    filename=filename,
                    content_type="text/plain",
                    size_bytes=len(raw),
                    checksum=sha256(raw).hexdigest(),
                    storage_path="",
                )
            )
            await session.flush()
            vector_id = f"{document}:0"
            session.add(
                DocumentChunk(
                    organization_id=tenant,
                    knowledge_base_id=kb,
                    document_id=document,
                    vector_id=vector_id,
                    position=0,
                    content=body,
                    token_count=len(body.split()),
                    page_number=4,
                    section="Policy",
                )
            )
            await get_vector_store().upsert(
                tenant,
                [
                    VectorRecord(
                        vector_id,
                        embedding,
                        body,
                        {
                            "knowledge_base_id": str(kb),
                            "document_id": str(document),
                            "page": 4,
                        },
                    )
                ],
            )


async def retrieve_probe() -> tuple:
    gateway = AsyncMock()
    gateway.embed.return_value = ([[1.0, 0.0]], None)
    cases = [
        (FIRST_TENANT, HANDBOOK, None, [TRAVEL, EXPENSE]),
        (FIRST_TENANT, HANDBOOK, [EXPENSE], [EXPENSE]),
        (FIRST_TENANT, HANDBOOK, [OTHER_POLICY], []),
        (SECOND_TENANT, OTHER_HANDBOOK, None, [OTHER_POLICY]),
    ]
    observed = []
    async with session_scope() as session:
        for tenant, kb, document_ids, expected in cases:
            result = await retrieve(
                session,
                gateway,
                "travel approval",
                organization_id=tenant,
                knowledge_base_id=kb,
                document_ids=document_ids,
                top_k=2,
                min_score=0.25,
            )
            assert [citation.document_id for citation in result.citations] == [
                str(document) for document in expected
            ]
            for citation in result.citations:
                _, _, _, filename, body, _ = next(
                    row for row in DOCUMENTS if str(row[2]) == citation.document_id
                )
                evidence = (
                    citation.document_name,
                    citation.snippet,
                    citation.page,
                    citation.section,
                )
                assert evidence == (filename, body, 4, "Policy")
                assert citation.score == (0.8 if citation.document_id == str(EXPENSE) else 1.0)
            observed.append((result.citations, result.confidence, result.chunk_ids))
    return tuple(observed)


async def main(*, verify_restored: bool) -> None:
    try:
        if verify_restored:
            settings.vector_store_backend = "pgvector"
            await retrieve_probe()
            return

        settings.vector_store_backend = "chroma"
        await seed_source()
        before = await retrieve_probe()

        client = chromadb.HttpClient(host=settings.chroma_host, port=settings.chroma_port)
        connection = await asyncpg.connect(settings.pgvector_dsn)
        try:
            for tenant, count in ((FIRST_TENANT, 3), (SECOND_TENANT, 1)):
                collection = client.get_collection(collection_name(tenant))
                assert await migrate_collection(collection, connection, tenant) == count
        finally:
            await connection.close()

        await close_vector_store()
        settings.vector_store_backend = "pgvector"
        assert await retrieve_probe() == before
        await close_vector_store()
        settings.vector_store_backend = "chroma"
        assert await retrieve_probe() == before
    finally:
        await close_vector_store()
        await dispose_engine()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-restored", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(verify_restored=args.verify_restored))
