"""Explicit live evaluation. Excluded from automatic pytest collection by filename."""

import os
import re

import pytest

from learnflow.ai.registry import reset_providers
from learnflow.config import settings

from .conftest import auth
from .test_ingestion_and_rag import _create_kb, _ingest, _upload
from .test_retrieval_quality import POLICIES, QUESTIONS, UNANSWERABLE


def supported_fact(text: str, citations: list[dict], source: str, evidence: str) -> bool:
    """Strict check for single-fact probes, not a general entailment judge."""
    refs = re.findall(r"\[(\d+)\]", text)
    if not refs or evidence.casefold() not in text.casefold():
        return False
    for ref in refs:
        if len(ref) > 2 or not 1 <= int(ref) <= len(citations):
            return False
        cited = citations[int(ref) - 1]
        if cited["document_id"] != source or evidence.casefold() not in cited["snippet"].casefold():
            return False
    return True


async def test_live_grounding(client, org_a, monkeypatch):
    if os.getenv("LEARNFLOW_LIVE_EVAL") != "1":
        pytest.skip("Explicit live model opt-in required")
    provider = os.getenv("LEARNFLOW_EVAL_PROVIDER", "ollama")
    model = os.getenv("LEARNFLOW_EVAL_MODEL", "").strip()
    assert provider in {"ollama", "openai", "azure_openai", "huggingface"}, "Select a live provider"
    assert model, "Set LEARNFLOW_EVAL_MODEL to the model identifier"
    # Only generation uses a real provider. Always index synthetic documents in test fixtures.
    monkeypatch.setattr(settings, "retrieval_min_score", 0.25)
    monkeypatch.setattr(settings, "llm_fallback_provider", None)
    kb_id = await _create_kb(client, org_a)
    sources = {}
    for key, policy in POLICIES.items():
        document = await _upload(client, org_a, kb_id, policy)
        assert (await _ingest(document, org_a))["status"] == "indexed"
        sources[key] = document["id"]

    async def ask(question):
        response = await client.post(
            "/api/v1/rag/query",
            headers=auth(org_a),
            json={"question": question, "knowledge_base_id": kb_id, "top_k": 3},
        )
        assert response.status_code == 200, response.text
        return response.json()

    monkeypatch.setattr(settings, "llm_provider", provider)
    monkeypatch.setattr(settings, "llm_model", model)
    reset_providers()
    supported = []
    refused = []
    output_tokens = 0
    try:
        for question, source, fact in QUESTIONS:
            result = await ask(question + " Include the exact value or code as written.")
            assert result["provider"] == provider
            output_tokens += result["output_tokens"]
            supported.append(
                not result["refused"]
                and supported_fact(result["answer"], result["citations"], sources[source], fact)
            )
            if not supported[-1]:
                print(f"Unsupported response for {question!r}: {result['answer']!r}")
        for question in UNANSWERABLE:
            result = await ask(question)
            refused.append(
                result["refused"] and not result["citations"] and not result["output_tokens"]
            )
    finally:
        reset_providers()
    print(
        f"Grounding evaluation {provider}/{model}: "
        f"supported facts {sum(supported)}/{len(supported)}, "
        f"clean refusals {sum(refused)}/{len(refused)}, generated tokens {output_tokens}"
    )
    assert all(supported) and all(refused), (supported, refused)
