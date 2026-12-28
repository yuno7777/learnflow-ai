from datetime import UTC, datetime
from uuid import UUID

from learnflow.models import (
    Assessment,
    Difficulty,
    Evaluation,
    EvaluationStatus,
    Question,
    QuestionType,
    Submission,
)

from .conftest import auth
from .test_learner_portal import _learner_with_login


async def test_private_ungraded_revision(client, org_a, org_b, session):
    user, login = await _learner_with_login(client, org_a, "Ada")
    _, peer = await _learner_with_login(client, org_a, "Sam")
    org = UUID(org_a["organization_id"])
    quiz = Assessment(organization_id=org, title="Safety", is_published=True)
    session.add(quiz)
    await session.flush()
    questions = [
        Question(
            organization_id=org,
            assessment_id=quiz.id,
            position=i,
            type=QuestionType.true_false,
            difficulty=Difficulty.beginner,
            prompt=name,
            options=["true", "false"],
            correct_answer="true",
            explanation="Hidden solution",
        )
        for i, name in enumerate(["Exits", "Assembly"])
    ]
    session.add_all(questions)
    await session.flush()
    attempt = Submission(
        organization_id=org,
        learner_id=UUID(user["id"]),
        assessment_id=quiz.id,
        submitted_at=datetime.now(UTC),
        auto_score=50,
        answers=[
            {"question_id": str(q.id), "answer": value}
            for q, value in zip(questions, ["false", "true"], strict=True)
        ],
    )
    session.add(attempt)
    await session.flush()
    grade = Evaluation(
        organization_id=org,
        submission_id=attempt.id,
        status=EvaluationStatus.needs_review,
        requires_human_review=True,
        score=1,
        max_score=2,
        reviewer_notes="Private note",
        rationale="Draft feedback",
        per_question=[{"rationale": "Hidden solution"}],
    )
    session.add(grade)
    await session.commit()
    base = f"/api/v1/submissions/{attempt.id}"
    path = base + "/practice"
    headers = auth(login)
    assert (await client.get(path, headers=headers)).status_code == 404
    for endpoint in ["/api/v1/evaluations", "/api/v1/evaluations/queue"]:
        assert (await client.get(endpoint, headers=headers)).status_code == 403
    result = (await client.get(base, headers=headers)).json()
    assert result["auto_score"] is None and result["evaluation"] is None
    assert (await client.get("/api/v1/submissions", headers=headers)).json()["items"][0][
        "auto_score"
    ] is None
    grade.status = EvaluationStatus.approved
    grade.requires_human_review = False
    await session.commit()
    for identity in [peer, org_b]:
        assert (await client.get(path, headers=auth(identity))).status_code == 404
    before = (await client.get(base, headers=headers)).json()
    assert before["evaluation"]["reviewer_notes"] is None
    assert before["evaluation"]["per_question"] == []
    response = await client.get(path, headers=headers)
    assert response.status_code == 200
    assert "correct_answer" not in response.text and "Hidden solution" not in response.text
    assert [q["prompt"] for q in response.json()["questions"]] == ["Exits"]
    assert response.json()["review_misses"]

    async def check(index, answer, identity=login):
        return await client.post(
            path,
            headers=auth(identity),
            json={"question_id": str(questions[index].id), "answer": answer},
        )

    assert (await check(0, "true", peer)).status_code == 404
    assert (await check(1, "true")).status_code == 404
    assert (await check(0, "outside")).status_code == 422
    assert (await check(0, "false")).json() == {"correct": False}
    assert (await check(0, "true")).json() == {"correct": True}
    assert before == (await client.get(base, headers=headers)).json()
    quiz.is_published = False
    await session.commit()
    assert (await check(0, "true")).status_code == 404
