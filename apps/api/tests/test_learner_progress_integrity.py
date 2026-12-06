"""Learner progress only counts lessons belonging to the enrolled course."""

import uuid

from httpx import AsyncClient

from learnflow.models import Course, Enrollment, Learner, Lesson, Module

from .conftest import auth


async def test_progress_rejects_unrelated_lessons_and_reconciles_stale_ids(
    client: AsyncClient, org_a: dict, org_b: dict, session
) -> None:
    tenant = uuid.UUID(org_a["organization_id"])
    other_tenant = uuid.UUID(org_b["organization_id"])
    course = Course(organization_id=tenant, title="Course", slug="course")
    other = Course(organization_id=tenant, title="Other", slug="other")
    foreign = Course(organization_id=other_tenant, title="Foreign", slug="foreign")
    learner = Learner(organization_id=tenant, email="progress@example.com", full_name="Learner")
    session.add_all([course, other, foreign, learner])
    await session.flush()
    module = Module(organization_id=tenant, course_id=course.id, title="Module", position=0)
    other_module = Module(organization_id=tenant, course_id=other.id, title="Other", position=0)
    foreign_module = Module(
        organization_id=other_tenant, course_id=foreign.id, title="Foreign", position=0
    )
    session.add_all([module, other_module, foreign_module])
    await session.flush()
    first = Lesson(organization_id=tenant, module_id=module.id, title="First", position=0)
    second = Lesson(organization_id=tenant, module_id=module.id, title="Second", position=1)
    wrong = Lesson(organization_id=tenant, module_id=other_module.id, title="Wrong", position=0)
    cross_tenant = Lesson(
        organization_id=other_tenant, module_id=foreign_module.id, title="Foreign", position=0
    )
    session.add_all([first, second, wrong, cross_tenant])
    await session.flush()
    enrollment = Enrollment(
        organization_id=tenant,
        learner_id=learner.id,
        course_id=course.id,
        completed_lesson_ids=[str(wrong.id), str(uuid.uuid4())],
    )
    session.add(enrollment)
    await session.commit()

    url = f"/api/v1/learners/{learner.id}/progress?course_id={course.id}"
    for invalid in (wrong.id, cross_tenant.id, uuid.uuid4()):
        response = await client.post(url, headers=auth(org_a), json={"lesson_id": str(invalid)})
        assert response.status_code == 404

    response = await client.post(url, headers=auth(org_a), json={"lesson_id": str(first.id)})
    assert response.status_code == 200
    assert response.json()["progress"] == 0.5
    assert response.json()["status"] == "active"
    assert response.json()["completed_lesson_ids"] == [str(first.id)]

    response = await client.post(url, headers=auth(org_a), json={"lesson_id": str(second.id)})
    assert response.status_code == 200
    assert response.json()["progress"] == 1.0
    assert response.json()["status"] == "completed"
    assert response.json()["completed_at"] is not None

    response = await client.post(
        url, headers=auth(org_a), json={"lesson_id": str(second.id), "completed": False}
    )
    assert response.status_code == 200
    assert response.json()["progress"] == 0.5
    assert response.json()["status"] == "active"
    assert response.json()["completed_at"] is None
