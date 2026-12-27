"""Dashboard filters must describe the same learner population across all education metrics."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from httpx import AsyncClient

from learnflow.models import Assessment, Course, Enrollment, Learner, LLMCall, Submission, Workspace

from .conftest import auth


async def test_overview_filters_learning_by_course_and_learner_workspace(
    client: AsyncClient, org_a: dict, org_b: dict, session
):
    tenant = UUID(org_a["organization_id"])
    foreign = UUID(org_b["organization_id"])
    now = datetime.now(UTC)
    team = Workspace(organization_id=tenant, name="Support", slug="support")
    course = Course(organization_id=tenant, title="Safety", slug="safety")
    other = Course(organization_id=tenant, title="Writing", slug="writing")
    external = Course(organization_id=foreign, title="Safety", slug="safety")
    session.add_all([team, course, other, external])
    await session.flush()

    def learner(name, *, workspace=None, active=None, organization=tenant):
        return Learner(
            organization_id=organization,
            email=f"{name}@example.com",
            full_name=name,
            workspace_id=workspace,
            last_active_at=active,
        )

    active = learner("active", workspace=team.id, active=now)
    quiet = learner("quiet", workspace=team.id, active=now - timedelta(days=15))
    never = learner("never")
    unassigned = learner("unassigned", workspace=team.id, active=now)
    outsider = learner("outsider", organization=foreign)
    quiz = Assessment(organization_id=tenant, course_id=course.id, title="Safety check")
    second = Assessment(organization_id=tenant, course_id=other.id, title="Writing check")
    session.add_all([active, quiet, never, unassigned, outsider, quiz, second])
    await session.flush()

    for person, subject, progress in (
        (active, course, 0.5),
        (quiet, course, 1),
        (quiet, other, 0.3),
        (never, course, 0),
        (never, other, 0),
        (outsider, external, 0),
    ):
        session.add(
            Enrollment(
                organization_id=person.organization_id,
                learner_id=person.id,
                course_id=subject.id,
                progress=progress,
                completed_at=now if progress == 1 else None,
            )
        )
    for person, exam, score in (
        (active, quiz, 80),
        (quiet, quiz, 100),
        (never, quiz, 30),
        (quiet, second, 45),
        (active, quiz, None),
    ):
        session.add(
            Submission(
                organization_id=tenant,
                learner_id=person.id,
                assessment_id=exam.id,
                submitted_at=now,
                auto_score=score,
            )
        )
    await session.commit()

    async def overview(**params):
        response = await client.get(
            "/api/v1/analytics/overview", headers=auth(org_a), params=params
        )
        assert response.status_code == 200, response.text
        return response.json()

    scoped = await overview(course_id=course.id, workspace_id=team.id)
    assert scoped["total_learners"] == 2
    assert scoped["active_learners"] == 1
    assert scoped["course_completion_rate"] == 0.5
    assert scoped["average_assessment_score"] == 90
    assert scoped["inactive_count"] == 0  # Quiet finished this course.

    by_course = await overview(course_id=course.id)
    assert by_course["total_learners"] == 3
    assert by_course["inactive_count"] == 1
    assert by_course["average_assessment_score"] == 70

    by_team = await overview(workspace_id=team.id)
    assert by_team["total_learners"] == 3  # Includes the unassigned learner.
    assert by_team["active_learners"] == 2
    assert by_team["enrollment_count"] == 3
    assert by_team["average_assessment_score"] == 75

    all_data = await overview()
    assert all_data["total_learners"] == 4
    assert all_data["enrollment_count"] == 5
    assert all_data["completed_count"] == 1
    assert all_data["in_progress_count"] == 2
    assert all_data["not_started_count"] == 2
    assert all_data["inactive_count"] == 2  # Never active counts once across two courses.

    empty = await overview(course_id=external.id)
    assert empty["total_learners"] == empty["enrollment_count"] == empty["inactive_count"] == 0
    assert empty["average_assessment_score"] is None


async def test_timeseries_fills_missing_utc_dates_only_when_activity_exists(
    client: AsyncClient, org_a: dict, org_b: dict, session
):
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=3)
    for stamp in (start - timedelta(seconds=1), start, today - timedelta(seconds=1), today):
        session.add(
            LLMCall(
                organization_id=UUID(org_a["organization_id"]),
                provider="mock",
                model="mock",
                operation="test",
                created_at=stamp,
            )
        )
    await session.commit()

    async def points(org, days):
        response = await client.get(
            "/api/v1/analytics/timeseries", headers=auth(org), params={"days": days}
        )
        assert response.status_code == 200, response.text
        return [(p["date"], p["value"]) for p in response.json()["points"]]

    assert await points(org_a, 4) == [
        ((start.date() + timedelta(days=offset)).isoformat(), count)
        for offset, count in enumerate([1, 0, 1, 1])
    ]
    assert await points(org_a, 1) == [(today.date().isoformat(), 1)]
    assert await points(org_b, 4) == []
