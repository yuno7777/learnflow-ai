"""Verify nested course resources belong to the requested course."""

import uuid

from httpx import AsyncClient

from learnflow.models import Course, Lesson, Module

from .conftest import auth


async def test_lesson_update_rejects_another_course(
    client: AsyncClient, org_a: dict, session
) -> None:
    tenant = uuid.UUID(org_a["organization_id"])
    first = Course(organization_id=tenant, title="First", slug="first")
    second = Course(organization_id=tenant, title="Second", slug="second")
    session.add_all([first, second])
    await session.flush()
    module = Module(organization_id=tenant, course_id=second.id, title="Module", position=0)
    session.add(module)
    await session.flush()
    lesson = Lesson(organization_id=tenant, module_id=module.id, title="Original", position=0)
    session.add(lesson)
    await session.commit()

    response = await client.patch(
        f"/api/v1/courses/{first.id}/lessons/{lesson.id}",
        headers=auth(org_a),
        json={"title": "Wrong course"},
    )
    assert response.status_code == 404
    response = await client.patch(
        f"/api/v1/courses/{second.id}/lessons/{lesson.id}",
        headers=auth(org_a),
        json={"title": "Correct course"},
    )
    assert response.status_code == 200
    assert response.json()["title"] == "Correct course"
