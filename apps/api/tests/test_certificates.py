"""Certificates reflect the learner's current, tenant-scoped lesson completion."""

from uuid import UUID

from learnflow.models import Course, CourseStatus, Enrollment, Lesson, Module

from .conftest import auth
from .test_learner_portal import _learner_with_login


async def test_certificate_requires_current_completion_and_ownership(client, org_a, org_b, session):
    owner, login = await _learner_with_login(client, org_a, "Ana")
    _, other = await _learner_with_login(client, org_a, "Sam")
    tenant = UUID(org_a["organization_id"])
    course = Course(
        organization_id=tenant, title="Safety", slug="safety", status=CourseStatus.published
    )
    session.add(course)
    await session.flush()
    module = Module(organization_id=tenant, course_id=course.id, title="Basics", position=0)
    enrollment = Enrollment(
        organization_id=tenant, learner_id=UUID(owner["id"]), course_id=course.id
    )
    session.add_all([module, enrollment])
    await session.flush()
    lesson = Lesson(organization_id=tenant, module_id=module.id, title="Exits", position=0)
    session.add(lesson)
    await session.commit()

    base = f"/api/v1/learners/{owner['id']}"
    url = f"{base}/certificates/{course.id}"
    assert (await client.get(url, headers=auth(login))).status_code == 404

    async def mark(done):
        result = await client.post(
            f"{base}/progress?course_id={course.id}",
            headers=auth(login),
            json={"lesson_id": str(lesson.id), "completed": done},
        )
        assert result.status_code == 200
        return result.json()

    completed = await mark(True)
    response = await client.get(url, headers=auth(login))
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    record = response.json()
    assert record["certificate_id"] == str(enrollment.id)
    assert record["learner_name"] == "Ana"
    assert record["course_title"] == "Safety"
    assert record["lesson_count"] == 1
    assert record["organization_name"] and record["completed_at"] and completed["completed_at"]
    assert (await client.get(url, headers=auth(org_a))).json() == record
    assert (await client.get(url)).status_code == 401
    for unauthorized in [other, org_b]:
        assert (await client.get(url, headers=auth(unauthorized))).status_code == 404

    await mark(False)
    assert (await client.get(url, headers=auth(login))).status_code == 404
    await mark(True)
    session.add(Lesson(organization_id=tenant, module_id=module.id, title="Alarms", position=1))
    await session.commit()
    assert (await client.get(url, headers=auth(login))).status_code == 404
