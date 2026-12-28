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


AMBIGUOUS = [
    (
        "What is the escalation contact for OPS-842?",
        b"Escalation contact for OPS-841 is the regional desk.",
        b"For OPS-842 the escalation contact is the duty manager on the overnight rota.",
        "duty manager",
    ),
    (
        "Who handles a lost access card?",
        b"Access to the lost property office requires a card. Reception handles claims.",
        b"Report a lost access card immediately to the security desk at the main entrance.",
        "security desk",
    ),
    (
        "Which department owns ERR_203 recovery?",
        b"The platform department owns ERR_204 recovery.",
        b"The identity department owns ERR_203 recovery and coordinates incident follow-up.",
        "identity department",
    ),
]


async def test_reranking_before_top_k(client, org_a, monkeypatch):
    monkeypatch.setattr(settings, "retrieval_top_k", 3)
    monkeypatch.setattr(settings, "retrieval_min_score", 0.25)
    kb_id = await _create_kb(client, org_a)
    hits = []
    for question, decoy, target, evidence in AMBIGUOUS:
        ids = []
        for content in (decoy, target):
            document = await _upload(client, org_a, kb_id, content)
            assert (await _ingest(document, org_a))["status"] == "indexed"
            ids.append(document["id"])
        response = await client.post(
            "/api/v1/rag/query",
            headers=auth(org_a),
            json={
                "question": question,
                "knowledge_base_id": kb_id,
                "document_ids": ids,
                "top_k": 1,
            },
        )
        assert response.status_code == 200, response.text
        citations = response.json()["citations"]
        assert len(citations) == 1
        hits.append(citations[0]["document_id"] == ids[1] and evidence in citations[0]["snippet"])
    print(f"Ambiguous query hit@1: {sum(hits)}/{len(hits)}")
    assert all(hits), hits


def test_reranker_preserves_dense_scores_and_surfaces_late_evidence():
    from learnflow.rag.retrieval import Citation, _rerank

    weak = Citation("1", "a", "a.md", "Restart guide for ERRX203.", 0.82)
    strong = Citation("2", "b", "b.md", "Intro. " * 150 + "Restart guide for ERR_203.", 0.72)
    result = _rerank("Restart guide for ERR_203.", [weak, strong])
    assert [item.score for item in result] == [0.72, 0.82]
    assert "ERR_203" in result[0].snippet
    assert len(result[0].snippet) <= 600


def test_no_lexical_signal_keeps_fused_order():
    from learnflow.rag.retrieval import Citation, _rerank

    items = [Citation("1", "a", "a", "Baggage", 0.4), Citation("2", "b", "b", "Luggage", 0.5)]
    assert _rerank("Bags", items) == items


@pytest.mark.parametrize(
    ("text", "supported"),
    [
        ("RW-2291 [2]", True),
        ("RW-2291", False),
        ("RW-2291 [1]", False),
        ("TR-4205 [2]", False),
        ("RW-2291 [0]", False),
        ("RW-2291 [2] [9]", False),
        ("RW-2291 [1] [2]", False),
    ],
)
def test_grounded_answer_checks_evidence_and_inline_references(text, supported):
    from .evaluate_grounding import supported_fact

    citations = [
        {"document_id": "travel", "snippet": "Use TR-4205."},
        {"document_id": "remote", "snippet": "Use RW-2291."},
    ]
    assert supported_fact(text, citations, "remote", "RW-2291") is supported


async def test_evaluation_harness_with_offline_adapter(client, org_a, monkeypatch):
    """Exercise the opt-in harness through the API without connecting to a live model."""
    from learnflow.ai.base import Completion

    from .evaluate_grounding import test_live_grounding as evaluate

    calls = []

    class ExtractiveModel:
        async def complete(self, messages, **kwargs):
            prompt = messages[-1].content
            fact = next(fact for question, _, fact in QUESTIONS if question in prompt)
            assert fact in prompt.split("QUESTION:")[0]
            calls.append(fact)
            return Completion(f"{fact} [1]", "test-only", "ollama", output_tokens=5)

    monkeypatch.setattr("learnflow.ai.gateway.get_llm", lambda _: ExtractiveModel())
    monkeypatch.setenv("LEARNFLOW_LIVE_EVAL", "1")
    monkeypatch.setenv("LEARNFLOW_EVAL_MODEL", "test-only")
    monkeypatch.setenv("LEARNFLOW_EVAL_PROVIDER", "ollama")
    await evaluate(client, org_a, monkeypatch)
    assert len(calls) == len(QUESTIONS)
