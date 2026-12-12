"""Compare ranked vector retrieval and latency on a deterministic migration fixture."""

import asyncio
import json
import os
from math import ceil
from time import perf_counter
from uuid import UUID, uuid4

import asyncpg
import chromadb

from learnflow.config import settings
from learnflow.rag.pgvector_store import PgVectorStore
from learnflow.rag.vector_migration import migrate_collection
from learnflow.rag.vectorstore import (
    ChromaVectorStore,
    VectorRecord,
    VectorStore,
    collection_name,
)

TOPICS = ("security", "travel", "benefits", "onboarding")
CHUNKS_PER_TOPIC = 128
REPEATS = 10
TOP_K = 10


def corpus() -> tuple[list[VectorRecord], dict[str, list[float]]]:
    records, probes = [], {}
    for dimension, topic in enumerate(TOPICS):
        anchor = [float(dimension == axis) for axis in range(len(TOPICS))]
        probes[topic] = anchor
        for index in range(CHUNKS_PER_TOPIC):
            embedding = anchor.copy()
            # Keep the expected top K well separated from the rest of the corpus. Chroma's
            # approximate HNSW search can otherwise omit a near-tied neighbour nondeterministically,
            # which measures index recall noise instead of migration parity.
            offset = 0.01 * (index + 1) if index < TOP_K else 2 + index / CHUNKS_PER_TOPIC
            embedding[(dimension + 1) % len(TOPICS)] = offset
            records.append(
                VectorRecord(
                    f"{topic}:{index}",
                    embedding,
                    f"{topic.title()} manual section {index + 1}",
                    {"topic": topic, "page": index + 1},
                )
            )
    return records, probes


async def measure(store: VectorStore, tenant: UUID, probes: dict[str, list[float]]) -> dict:
    timings = []
    for topic, embedding in probes.items():
        where = {"topic": topic}
        expected = await store.query(tenant, embedding, top_k=TOP_K, where=where)
        assert len(expected) == TOP_K
        for _ in range(REPEATS):
            started = perf_counter()
            matches = await store.query(tenant, embedding, top_k=TOP_K, where=where)
            timings.append((perf_counter() - started) * 1000)
            assert [m.id for m in matches] == [m.id for m in expected]
    timings.sort()
    return {
        "queries": len(timings),
        "p50_ms": round(timings[ceil(len(timings) * 0.50) - 1], 3),
        "p95_ms": round(timings[ceil(len(timings) * 0.95) - 1], 3),
    }


async def verify() -> None:
    tenant, foreign = uuid4(), uuid4()
    records, probes = corpus()
    dsn = os.environ["PGVECTOR_DSN"]
    source, target = ChromaVectorStore(), PgVectorStore(dsn)
    client = chromadb.HttpClient(host=settings.chroma_host, port=settings.chroma_port)
    try:
        await source.upsert(tenant, records)
        collection = client.get_collection(collection_name(tenant))
        connection = await asyncpg.connect(dsn)
        try:
            copied = await migrate_collection(collection, connection, tenant, batch_size=64)
        finally:
            await connection.close()
        assert copied == await target.count(tenant) == len(records)
        assert await target.count(foreign) == 0

        for topic, probe in probes.items():
            where = {"topic": topic}
            before = await source.query(tenant, probe, top_k=TOP_K, where=where)
            after = await target.query(tenant, probe, top_k=TOP_K, where=where)
            assert [m.id for m in before] == [f"{topic}:{i}" for i in range(TOP_K)]
            assert [(m.id, m.text, m.metadata) for m in before] == [
                (m.id, m.text, m.metadata) for m in after
            ]
        print(
            json.dumps(
                {
                    "fixture": "synthetic",
                    "chunks": copied,
                    "top_k": TOP_K,
                    "matching_ranked_probes": len(probes),
                    "chroma": await measure(source, tenant, probes),
                    "pgvector": await measure(target, tenant, probes),
                },
                indent=2,
            )
        )
    finally:
        await target.close()


if __name__ == "__main__":
    asyncio.run(verify())
