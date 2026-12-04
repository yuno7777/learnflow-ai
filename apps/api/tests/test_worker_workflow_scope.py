"""Worker validation for workflow execution ownership."""

import uuid
from types import SimpleNamespace

import pytest

from learnflow.models import WorkflowExecution
from learnflow.worker import tasks


@pytest.mark.parametrize("workflow_missing", [True, False])
async def test_workflow_worker_rejects_missing_or_foreign_workflow(monkeypatch, workflow_missing):
    tenant = uuid.uuid4()
    execution = SimpleNamespace(organization_id=tenant, workflow_id=uuid.uuid4())
    workflow = None if workflow_missing else SimpleNamespace(organization_id=uuid.uuid4())

    class Session:
        async def get(self, model, key):
            return execution if model is WorkflowExecution else workflow

    async def run_body(job_id, organization_id, kind, body):
        return await body(Session(), None, None)

    monkeypatch.setattr(tasks, "_run", run_body)
    with pytest.raises(ValueError, match="Workflow not found"):
        await tasks.run_workflow(
            {}, str(uuid.uuid4()), str(tenant), execution_id=str(uuid.uuid4())
        )
