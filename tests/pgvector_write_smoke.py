"""Exercise the fresh upload and removal paths with the active pgvector store."""

import asyncio
from secrets import token_hex
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from httpx import ASGITransport, AsyncClient

from learnflow.config import settings
from learnflow.db import dispose_engine
from learnflow.main import app
from learnflow.rag.vectorstore import VectorRecord, close_vector_store, get_vector_store
from learnflow.worker.tasks import ingest_document

HANDBOOK = (
    b"# Remote Work Policy\n\n"
    b"All remote work requests must be approved by a direct manager at least five business "
    b"days in advance. The approval code for every remote work request is RW-2291."
)


async def exercise(client: AsyncClient) -> None:
    async def request(method, path, expected_status, **kwargs):
        response = await client.request(method, f"/api/v1/{path}", **kwargs)
        assert response.status_code == expected_status, response.text
        return response.json() if response.content else None

    async def upload_for_tenant():
        account = await request(
            "POST",
            "auth/register",
            201,
            json={
                "email": f"{uuid4()}@example.com",
                "password": "local-ci-password-123",
                "full_name": "Vector smoke operator",
                "organization_name": "Vector smoke",
            },
        )
        headers = {"Authorization": f"Bearer {account['access_token']}"}
        kb = await request(
            "POST", "knowledge-bases", 201, headers=headers, json={"name": "Policies"}
        )
        document = await request(
            "POST",
            "documents",
            202,
            headers=headers,
            params={"knowledge_base_id": kb["id"]},
            files={"file": ("handbook.md", HANDBOOK, "text/markdown")},
        )
        tenant = account["organization_id"]
        await ingest_document({}, document["job_id"], tenant, document_id=document["id"])
        return tenant, headers, kb["id"], document["id"]

    async def cited_answer(headers, kb, document):
        answer = await request(
            "POST",
            "rag/query",
            200,
            headers=headers,
            json={
                "question": "What is the approval code for a remote work request?",
                "knowledge_base_id": kb,
            },
        )
        assert not answer["refused"] and answer["citations"]
        assert {citation["document_id"] for citation in answer["citations"]} == {document}

    first, headers, kb, document = await upload_for_tenant()
    second, other_headers, other_kb, other_document = await upload_for_tenant()
    store = get_vector_store()
    first_count = await store.count(UUID(first))
    other_count = await store.count(UUID(second))
    assert first_count > 0 and other_count > 0
    await cited_answer(headers, kb, document)
    await cited_answer(other_headers, other_kb, other_document)

    retry = await request("POST", f"documents/{document}/reindex", 202, headers=headers)
    await ingest_document({}, retry["job_id"], first, document_id=document)
    assert await store.count(UUID(first)) == first_count
    await cited_answer(headers, kb, document)

    await request("DELETE", f"documents/{document}", 204, headers=headers)
    assert await store.count(UUID(first)) == 0
    assert await store.count(UUID(second)) == other_count
    await cited_answer(other_headers, other_kb, other_document)
    await request("DELETE", f"documents/{other_document}", 204, headers=other_headers)
    assert await store.count(UUID(second)) == 0


async def main() -> None:
    with TemporaryDirectory() as upload_dir:
        settings.upload_dir = upload_dir
        settings.jwt_secret = token_hex(32)
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://ci"
            ) as client:
                await exercise(client)
            await verify_vector_replacement()
        finally:
            await close_vector_store()
            await dispose_engine()


async def verify_vector_replacement() -> None:
    tenant, document = uuid4(), uuid4()
    where = {"document_id": str(document)}
    original = VectorRecord(f"{document}:0", [1.0, 0.0], "Original", where)
    invalid = VectorRecord(f"{document}:2", [float("nan"), 0.0], "Invalid", where)
    replacement = VectorRecord(f"{document}:1", [1.0, 0.0], "Replacement", where)
    store = get_vector_store()
    try:
        await store.replace_document(tenant, document, [original])
        try:
            await store.replace_document(tenant, document, [replacement, invalid])
        except ValueError:
            pass
        else:
            raise AssertionError("Expected invalid embeddings to fail replacement")
        matches = await store.query(tenant, [1.0, 0.0], top_k=2, where=where)
        assert [(match.id, match.text) for match in matches] == [(original.id, original.text)]
        await store.replace_document(tenant, document, [replacement])
        matches = await store.query(tenant, [1.0, 0.0], top_k=2, where=where)
        assert [(match.id, match.text) for match in matches] == [(replacement.id, replacement.text)]
    finally:
        await store.delete(tenant, where=where)


if __name__ == "__main__":
    asyncio.run(main())
