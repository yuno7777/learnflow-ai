"""Offline ranking and refusal regression suite against the production query endpoint."""

from statistics import mean

import pytest
from httpx import AsyncClient

from learnflow.config import settings

from .conftest import auth
from .test_ingestion_and_rag import _create_kb, _ingest, _upload

# Deliberately overlap terms across policies to make the first citation matter.
POLICIES = {
    "remote": b"Remote work requests require manager approval. The remote work code is RW-2291.",
    "travel": b"Travel requests require finance approval. The travel booking code is TR-4205.",
    "damage": b"Report damaged equipment to IT. Open a damaged equipment ticket with EQ-DAMAGE.",
    "return": b"Return equipment within ten business days after leaving. Request a return label.",
    "office": b"Home office expenses require receipts. The annual home office limit is 400 USD.",
    "meals": b"Travel meal expenses require receipts. The daily meal limit is 60 USD.",
}

# Each answer needs both the right document and a passage containing the evidence.
QUESTIONS = [
    ("What is the remote work approval code?", "remote", "RW-2291"),
    ("Which code is used for travel booking?", "travel", "TR-4205"),
    ("How do I report damaged equipment?", "damage", "EQ-DAMAGE"),
    ("How many business days do I have to return equipment?", "return", "ten business days"),
    ("What is the annual home office limit?", "office", "400 USD"),
    ("What is the daily meal limit?", "meals", "60 USD"),
]
UNANSWERABLE = [
    "What is the tensile strength of titanium?",
    "When is the next lunar eclipse?",
]


def ranking_metrics(ranks: list[int | None]) -> dict[str, float]:
    return {
        "hit@1": mean(rank == 1 for rank in ranks),
        "hit@3": mean(rank is not None and rank <= 3 for rank in ranks),
        "mrr@3": mean(1 / rank if rank and rank <= 3 else 0 for rank in ranks),
    }


def test_ranking_metrics_include_misses_and_discount_late_matches():
    assert ranking_metrics([1, 2, None, 3, 4]) == pytest.approx(
        {"hit@1": 0.2, "hit@3": 0.6, "mrr@3": (1 + 1 / 2 + 1 / 3) / 5}
    )


async def test_golden_retrieval(client: AsyncClient, org_a: dict, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "retrieval_top_k", 3)
    monkeypatch.setattr(settings, "retrieval_min_score", 0.25)
    kb_id = await _create_kb(client, org_a)
    sources = {}
    for key, text in POLICIES.items():
        document = await _upload(client, org_a, kb_id, text)
        assert (await _ingest(document, org_a))["status"] == "indexed"
        sources[key] = document["id"]

    async def ask(question: str) -> dict:
        response = await client.post(
            "/api/v1/rag/query",
            headers=auth(org_a),
            json={"question": question, "knowledge_base_id": kb_id},
        )
        assert response.status_code == 200, response.text
        return response.json()

    ranks = {}
    for question, source, evidence in QUESTIONS:
        answer = await ask(question)
        ranks[question] = next(
            (
                rank
                for rank, citation in enumerate(answer["citations"], start=1)
                if citation["document_id"] == sources[source] and evidence in citation["snippet"]
            ),
            None,
        )
        assert not answer["refused"], question

    misses = []
    for question in UNANSWERABLE:
        answer = await ask(question)
        if not answer["refused"] or answer["citations"] or answer["output_tokens"]:
            misses.append(question)

    metrics = ranking_metrics(list(ranks.values()))
    metrics["clean_refusal"] = 1 - len(misses) / len(UNANSWERABLE)
    print(f"Retrieval quality: {metrics}")
    assert all(value == 1 for value in metrics.values()), (metrics, ranks, misses)
