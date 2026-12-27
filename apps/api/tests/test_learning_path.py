from datetime import UTC, datetime, timedelta
from uuid import UUID

from learnflow.models import Assessment, Evaluation, EvaluationStatus, Submission

from .conftest import auth
from .test_learner_portal import _learner_with_login


async def test_path_only_shows_own_latest_final_feedback(client, org_a, org_b, session):
    ada, tokens = await _learner_with_login(client, org_a, "Ada")
    _, other = await _learner_with_login(client, org_a, "Sam")
    tenant = UUID(org_a["organization_id"])
    quiz = Assessment(organization_id=tenant, title="Safety", is_published=True)
    session.add_all(
        [
            quiz,
            Assessment(organization_id=tenant, title="Draft"),
            Assessment(
                organization_id=UUID(org_b["organization_id"]), title="Foreign", is_published=True
            ),
        ]
    )
    await session.flush()
    for day in [1, 0]:
        submission = Submission(
            organization_id=tenant,
            assessment_id=quiz.id,
            learner_id=UUID(ada["id"]),
            submitted_at=datetime.now(UTC) - timedelta(days=day),
        )
        session.add(submission)
        await session.flush()
        grade = Evaluation(
            organization_id=tenant,
            submission_id=submission.id,
            status=EvaluationStatus.ai_completed,
            score=1 if day else 0,
            max_score=1,
            requires_human_review=not day,
            missing_concepts=["Fire exits"],
            reviewer_notes="Private",
        )
        session.add(grade)
    await session.commit()

    async def listing(login, path=True):
        response = await client.get(
            "/api/v1/assessments", headers=auth(login), params={"learning_path": path}
        )
        assert response.status_code == 200, response.text
        assert "Private" not in response.text
        return response.json()["items"]

    assert "latest_attempt" not in (await listing(tokens, False))[0]
    assert (await listing(other))[0]["latest_attempt"] is None
    items = await listing(tokens)
    assert [item["title"] for item in items] == ["Safety"]
    assert items[0]["latest_attempt"] == {"status": "pending", "percent": None, "topic": None}
    grade.requires_human_review = False
    grade.status = EvaluationStatus.approved
    await session.commit()
    assert (await listing(tokens))[0]["latest_attempt"] == {
        "status": "retry",
        "percent": 0,
        "topic": "Fire exits",
    }
    grade.score = 1
    await session.commit()
    assert (await listing(tokens))[0]["latest_attempt"]["status"] == "passed"
