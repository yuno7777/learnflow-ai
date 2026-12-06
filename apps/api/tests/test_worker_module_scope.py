"""Worker-side course and module ownership validation."""

import uuid
from types import SimpleNamespace

import pytest

from learnflow.models import Course
from learnflow.worker import tasks


@pytest.mark.parametrize("module_tenant_matches, course_matches", [(False, True), (True, False)])
async def test_regeneration_rejects_mismatched_module(
    monkeypatch, module_tenant_matches, course_matches
):
    tenant = uuid.uuid4()
    course_id, module_id = uuid.uuid4(), uuid.uuid4()
    course = SimpleNamespace(id=course_id, organization_id=tenant)
    module = SimpleNamespace(
        id=module_id,
        organization_id=tenant if module_tenant_matches else uuid.uuid4(),
        course_id=course_id if course_matches else uuid.uuid4(),
    )

    class Session:
        async def get(self, model, key):
            return course if model is Course else module

    async def run_body(job_id, organization_id, kind, body, *, ctx):
        return await body(Session(), None, None)

    monkeypatch.setattr(tasks, "_run", run_body)
    with pytest.raises(ValueError, match="Course or module not found"):
        await tasks.regenerate_module(
            {}, str(uuid.uuid4()), str(tenant), course_id=str(course_id), module_id=str(module_id)
        )
