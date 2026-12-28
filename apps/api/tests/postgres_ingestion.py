"""Concurrent native-text PDF ingestion on a migrated local test database."""

import asyncio
import os
import time

from learnflow.rag import pipeline

from .conftest import auth
from .postgres_quota import engine as engine
from .test_ingestion_and_rag import _create_kb, _ingest


def training_pdf(number: int, pages: int) -> bytes:
    """Build a valid PDF with distinct text on every page and no external assets."""
    kids = " ".join(f"{4 + i * 2} 0 R" for i in range(pages))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {pages} /Kids [{kids}] >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i in range(pages):
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            "/Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {5 + i * 2} 0 R >>"
        )
        stream = (
            "BT /F1 11 Tf 40 750 Td 15 TL\n"
            + "".join(
                f"(Policy {number} chapter {i} item {j}. Submit the request for review.) Tj T*\n"
                for j in range(12)
            )
            + "ET\n"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
    data = bytearray(b"%PDF-1.4\n")
    offsets = ["0000000000 65535 f \n"]
    for index, obj in enumerate(objects, 1):
        offsets.append(f"{len(data):010d} 00000 n \n")
        data.extend(f"{index} 0 obj\n{obj}\nendobj\n".encode())
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n{''.join(offsets)}".encode())
    data.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    )
    return bytes(data)


async def test_parallel_ingestion(client, org_a, monkeypatch):
    pages = int(os.environ.get("LEARNFLOW_LOAD_PAGES", "8"))
    assert 1 <= pages <= 300
    kb = await _create_kb(client, org_a)
    headers = auth(org_a)
    count = 3
    barrier = asyncio.Barrier(count)
    complete = pipeline._stage_completed

    async def synchronized(*args):
        await asyncio.wait_for(barrier.wait(), timeout=60)
        return await complete(*args)

    monkeypatch.setattr(pipeline, "_stage_completed", synchronized)

    async def upload(number):
        response = await client.post(
            f"/api/v1/documents?knowledge_base_id={kb}",
            headers=headers,
            files={"file": (f"{number}.pdf", training_pdf(number, pages), "application/pdf")},
        )
        assert response.status_code == 202, response.text
        return response.json()

    started = time.perf_counter()
    docs = await asyncio.gather(*(upload(n) for n in range(count)))
    latencies = []
    indexing = asyncio.gather(*(_ingest(doc, org_a) for doc in docs))
    try:
        while not indexing.done():
            before = time.perf_counter()
            response = await client.get(f"/api/v1/knowledge-bases/{kb}", headers=headers)
            latencies.append(time.perf_counter() - before)
            assert response.status_code == 200
            snapshot = response.json()
            assert 0 <= snapshot["document_count"] <= count
            assert snapshot["chunk_count"] >= pages * snapshot["document_count"]
            await asyncio.wait([indexing], timeout=0.1)
    finally:
        results = await indexing
    assert all(result["status"] == "indexed" for result in results)
    elapsed = time.perf_counter() - started
    chunks = 0
    for doc in docs:
        detail = (await client.get(f"/api/v1/documents/{doc['id']}", headers=headers)).json()
        assert detail["page_count"] == pages
        assert detail["chunk_count"] >= pages
        chunks += detail["chunk_count"]
    stats = (await client.get(f"/api/v1/knowledge-bases/{kb}", headers=headers)).json()
    print(f"{count} concurrent PDFs, {pages} pages each, {chunks} chunks, {elapsed:.2f}s")
    print(f"{len(latencies)} concurrent reads, slowest {max(latencies) * 1000:.1f} ms")
    assert stats["document_count"] == count
    assert stats["chunk_count"] == chunks
