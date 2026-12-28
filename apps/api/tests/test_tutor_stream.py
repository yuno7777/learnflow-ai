import json

from learnflow.ai.gateway import AIGateway

from .conftest import auth
from .test_learner_portal import _learner_with_login


async def test_private_tutor_memory_and_stream(client, org_a, monkeypatch):
    _, owner = await _learner_with_login(client, org_a, "Ana")
    _, peer = await _learner_with_login(client, org_a, "Sam")
    api = "/api/v1"
    ask = api + "/assistant/ask"
    question = "What is remote work?"
    first = await client.post(ask, headers=auth(owner), json={"question": question})
    assert first.status_code == 200, first.text
    cid = first.json()["conversation_id"]
    follow = {"question": "Explain that again", "conversation_id": cid}
    for path in [f"/assistant/messages/{cid}", f"/conversations/{cid}"]:
        assert (await client.get(api + path, headers=auth(peer))).status_code == 404
    assert (await client.get(api + "/conversations", headers=auth(peer))).json()["total"] == 0
    listing = await client.get(api + "/conversations?kind=learner_assistant", headers=auth(owner))
    assert [row["id"] for row in listing.json()["items"]] == [cid]
    peer_thread = await client.post(ask, headers=auth(peer), json={"question": question})
    peer_id = peer_thread.json()["conversation_id"]
    mid = first.json()["message_id"]
    for thread in [cid, peer_id]:
        response = await client.post(
            f"{api}/conversations/{thread}/messages/{mid}/feedback",
            headers=auth(peer),
            json={"rating": -1},
        )
        assert response.status_code == 404
    for path in [ask, ask + "/stream"]:
        assert (await client.post(path, headers=auth(peer), json=follow)).status_code == 404

    original = AIGateway.complete
    seen = []

    async def capture(self, operation, messages, **kwargs):
        seen.extend(m.content for m in messages)
        return await original(self, operation, messages, **kwargs)

    monkeypatch.setattr(AIGateway, "complete", capture)
    result = await client.post(ask + "/stream", headers=auth(owner), json=follow)
    assert result.status_code == 200
    events = [json.loads(line) for line in result.text.splitlines()]
    assert events[-1]["type"] == "done"
    parts = [event["text"] for event in events if event["type"] == "delta"]
    assert parts and "".join(parts) == events[-1]["reply"]["answer"]
    assert question in seen and first.json()["answer"] in seen
    history = await client.get(api + f"/assistant/messages/{cid}", headers=auth(owner))
    assert [m["role"] for m in history.json()] == ["user", "assistant"] * 2

    async def broken(*args, **kwargs):
        await kwargs["on_delta"]("partial")
        raise RuntimeError("sensitive internal failure")

    monkeypatch.setattr(AIGateway, "complete", broken)
    failed = await client.post(ask + "/stream", headers=auth(owner), json=follow)
    assert json.loads(failed.text.splitlines()[-1])["type"] == "error"
    assert "sensitive" not in failed.text
    assert (
        await client.get(api + f"/assistant/messages/{cid}", headers=auth(owner))
    ).json() == history.json()


async def test_demo_tutor_uses_only_retrieved_text():
    from learnflow.ai.base import ChatMessage
    from learnflow.ai.mock_provider import MockLLM

    prefix = "Knowledge base results (use these; cite the source names):\n"
    passage = {"source": "policy.md", "text": "Approval uses RW-2291."}
    for passages in [[passage], []]:
        result = await MockLLM().complete(
            [ChatMessage("user", prefix + json.dumps({"passages": passages}))]
        )
        if passages:
            assert "RW-2291" in result.text and "policy.md" in result.text
        else:
            assert "enough information" in result.text
