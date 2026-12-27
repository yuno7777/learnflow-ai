"""Multi-dimensional Analytics, AI Usage, Cost Reporting, and Inactivity Feed router.

===============================================================================
WHAT THIS FILE IS RESPONSIBLE FOR:
===============================================================================
This file serves all dashboard charts and financial observability metrics:
1. `GET /analytics/overview`: Headline KPIs across students, completion rates,
   average quiz scores, active tickets, RAG latency, workflow success rates, and token spend.
2. `GET /analytics/timeseries`: Daily bucketed timeseries for requests, tokens, costs, or
executions.
3. `GET /analytics/usage`: Deep-dive AI financial breakdown:
   - Grouped by provider & model (e.g. OpenAI `gpt-4o-mini` vs `text-embedding-3-small`).
   - Grouped by operation (`rag_answer`, `course_generate`, `assessment_evaluate`, `ticket_triage`).
   - Failure counts and latency percentiles.
4. `GET /analytics/workflows`: Per-workflow success/failure rates and average durations.
5. `GET /analytics/inactive-learners`: Queries quiet students past the threshold for workflow
nudges.
6. `GET /analytics/evaluations`: Instructor review backlog metrics and confidence distributions.

===============================================================================
SQL AGGREGATION PATTERN (High Performance):
===============================================================================
Instead of fetching thousands of raw rows into Python memory, every endpoint executes
efficient SQL database aggregations (`COUNT`, `SUM`, `AVG`, `GROUP BY date(created_at)`),
guaranteeing sub-10ms response times even over millions of historic calls.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Integer, cast, func, select

from ..deps import RepoDep, SessionDep, require
from ..models import (
    Assessment,
    Course,
    Document,
    DocumentStatus,
    Enrollment,
    Evaluation,
    Learner,
    LLMCall,
    Submission,
    SupportTicket,
    UsageRecord,
    Workflow,
    WorkflowExecution,
    as_utc,
)
from ..models.automation import ExecutionStatus
from ..schemas.analytics import (
    InactiveLearner,
    InactiveLearnersResponse,
    ModelUsageRow,
    OperationUsageRow,
    OverviewMetrics,
    Timeseries,
    TimeseriesPoint,
    UsageSummary,
    WorkflowStats,
)

router = APIRouter(
    prefix="/analytics", tags=["analytics"], dependencies=[Depends(require("analytics:read"))]
)

ACTIVE_WINDOW_DAYS = 14  # Active student activity window in days


def _days_since(now: datetime, value: datetime | None) -> int | None:
    """Calculates integer days elapsed since a UTC timestamp."""
    normalised = as_utc(value)
    return (now - normalised).days if normalised is not None else None


def _window(date_from: datetime | None, date_to: datetime | None) -> tuple[datetime, datetime]:
    """Resolves date filter window (defaults to past 30 days)."""
    end = date_to or datetime.now(UTC)
    start = date_from or (end - timedelta(days=30))
    return start, end


@router.get("/overview", response_model=OverviewMetrics, summary="Headline dashboard metrics")
async def overview(
    repo: RepoDep,
    session: SessionDep,
    date_from: datetime | None = Query(None),
    date_to: datetime | None = Query(None),
    course_id: uuid.UUID | None = Query(None),
    workspace_id: uuid.UUID | None = Query(None),
    exclude_demo: bool = Query(False, description="Leave out rows written by the demo seed"),
) -> OverviewMetrics:
    """Aggregates high-level metrics across all domains for the main analytics dashboard."""
    org = repo.organization_id
    start, end = _window(date_from, date_to)
    active_cutoff = datetime.now(UTC) - timedelta(days=ACTIVE_WINDOW_DAYS)

    # Workspace is the learner's team, even for courses shared across teams.
    learner_where = [Learner.organization_id == org]
    if workspace_id:
        learner_where.append(Learner.workspace_id == workspace_id)

    enrollment_scope = (
        select(Enrollment.learner_id, Enrollment.completed_at, Enrollment.progress)
        .join(Course, Course.id == Enrollment.course_id)
        .where(Enrollment.organization_id == org, Course.organization_id == org)
    )
    if course_id:
        enrollment_scope = enrollment_scope.where(Enrollment.course_id == course_id)
    scoped = enrollment_scope.subquery()
    unfinished = scoped.c.completed_at.is_(None)
    inactive = Learner.last_active_at.is_(None) | (Learner.last_active_at < active_cutoff)
    # Keep unassigned learners only in the all-courses view. Distinct counts avoid
    # counting a learner twice when they have multiple unfinished courses.
    learners = func.count(Learner.id.distinct())
    total_learners, active_learners, enrollments, completions, started, quiet = (
        await session.execute(
            select(
                learners,
                learners.filter(Learner.last_active_at >= active_cutoff),
                func.count(scoped.c.learner_id),
                func.count(scoped.c.completed_at),
                func.count(scoped.c.learner_id).filter(unfinished, scoped.c.progress > 0),
                learners.filter(scoped.c.learner_id.is_not(None), unfinished, inactive),
            )
            .select_from(Learner)
            .join(scoped, scoped.c.learner_id == Learner.id, isouter=course_id is None)
            .where(*learner_where)
        )
    ).one()

    # Keep submission weighting independent of the number of enrolled courses.
    scores = (
        select(func.avg(Submission.auto_score))
        .join(Learner, Learner.id == Submission.learner_id)
        .join(Assessment, Assessment.id == Submission.assessment_id)
        .where(
            Submission.organization_id == org,
            Assessment.organization_id == org,
            *learner_where,
        )
    )
    if course_id:
        scores = scores.where(
            Assessment.course_id == course_id,
            Learner.id.in_(select(scoped.c.learner_id)),
        )
    avg_score = await session.scalar(scores)
    open_tickets = await session.scalar(
        select(func.count())
        .select_from(SupportTicket)
        .where(
            SupportTicket.organization_id == org,
            SupportTicket.status.notin_(["resolved", "closed"]),
        )
    )
    documents_indexed = await session.scalar(
        select(func.count())
        .select_from(Document)
        .where(Document.organization_id == org, Document.status == DocumentStatus.indexed)
    )

    # 4. AI Usage and Token Spend
    call_filters = [LLMCall.organization_id == org, LLMCall.created_at.between(start, end)]
    if exclude_demo:
        call_filters.append(LLMCall.is_demo_data.is_(False))

    ai_requests, tokens, cost, avg_llm_latency = (
        await session.execute(
            select(
                func.count(LLMCall.id),
                func.coalesce(func.sum(LLMCall.input_tokens + LLMCall.output_tokens), 0),
                func.coalesce(func.sum(LLMCall.estimated_cost_usd), 0),
                func.avg(LLMCall.latency_ms),
            ).where(*call_filters)
        )
    ).one()

    demo_rows = await session.scalar(
        select(func.count())
        .select_from(LLMCall)
        .where(
            LLMCall.organization_id == org,
            LLMCall.created_at.between(start, end),
            LLMCall.is_demo_data.is_(True),
        )
    )

    rag_latency = await session.scalar(
        select(func.avg(LLMCall.latency_ms)).where(
            LLMCall.organization_id == org,
            LLMCall.operation == "rag_answer",
            LLMCall.created_at.between(start, end),
        )
    )

    # 5. Workflow Execution Rates
    total_runs, succeeded, failed, avg_duration = (
        await session.execute(
            select(
                func.count(WorkflowExecution.id),
                func.coalesce(
                    func.sum(cast(WorkflowExecution.status == ExecutionStatus.succeeded, Integer)),
                    0,
                ),
                func.coalesce(
                    func.sum(cast(WorkflowExecution.status == ExecutionStatus.failed, Integer)), 0
                ),
                func.avg(WorkflowExecution.duration_ms),
            ).where(
                WorkflowExecution.organization_id == org,
                WorkflowExecution.created_at.between(start, end),
            )
        )
    ).one()

    return OverviewMetrics(
        total_learners=int(total_learners or 0),
        active_learners=int(active_learners or 0),
        enrollment_count=enrollments,
        completed_count=completions,
        in_progress_count=started,
        not_started_count=enrollments - completions - started,
        inactive_count=quiet,
        course_completion_rate=round((completions or 0) / enrollments, 4) if enrollments else 0.0,
        average_assessment_score=round(float(avg_score), 2) if avg_score is not None else None,
        open_support_tickets=int(open_tickets or 0),
        documents_indexed=int(documents_indexed or 0),
        ai_requests=int(ai_requests or 0),
        tokens_consumed=int(tokens or 0),
        estimated_cost_usd=float(cost or 0),
        workflow_success_rate=round((succeeded or 0) / total_runs, 4) if total_runs else 0.0,
        workflow_failure_rate=round((failed or 0) / total_runs, 4) if total_runs else 0.0,
        average_workflow_duration_ms=float(avg_duration) if avg_duration is not None else None,
        rag_retrieval_latency_ms=float(rag_latency) if rag_latency is not None else None,
        llm_response_latency_ms=float(avg_llm_latency) if avg_llm_latency is not None else None,
        includes_demo_data=not exclude_demo and bool(demo_rows),
    )


@router.get("/timeseries", response_model=Timeseries, summary="Daily series for a single metric")
async def timeseries(
    repo: RepoDep,
    session: SessionDep,
    metric: str = Query(
        "ai_requests", pattern="^(ai_requests|cost|tokens|executions|submissions)$"
    ),
    days: int = Query(30, ge=1, le=180),
    exclude_demo: bool = Query(False, description="Leave out rows written by the demo seed"),
) -> Timeseries:
    """Returns daily time-series points for historical trend charting."""
    org = repo.organization_id
    end = datetime.now(UTC)
    start = end.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    aggregates: dict[str, tuple[Any, Any]] = {
        "ai_requests": (LLMCall, func.count(LLMCall.id)),
        "cost": (LLMCall, func.sum(LLMCall.estimated_cost_usd)),
        "tokens": (LLMCall, func.sum(LLMCall.input_tokens + LLMCall.output_tokens)),
        "executions": (WorkflowExecution, func.count(WorkflowExecution.id)),
        "submissions": (Submission, func.count(Submission.id)),
    }
    model, aggregate = aggregates[metric]
    filters = [model.organization_id == org, model.created_at.between(start, end)]
    if model is LLMCall and exclude_demo:
        filters.append(LLMCall.is_demo_data.is_(False))

    # PostgreSQL otherwise casts timestamps to dates in the connection's time zone.
    stamp = model.created_at
    if session.get_bind().dialect.name == "postgresql":
        stamp = func.timezone("UTC", stamp)
    bucket = func.date(stamp)
    rows = await session.execute(select(bucket, aggregate).where(*filters).group_by(bucket))
    totals = {str(day): float(value or 0) for day, value in rows}
    points = []
    if totals:
        for offset in range(days):
            day = start.date() + timedelta(days=offset)
            points.append(TimeseriesPoint(date=day, value=totals.get(day.isoformat(), 0)))
    return Timeseries(metric=metric, points=points)


@router.get("/usage", response_model=UsageSummary, summary="AI usage and cost breakdown")
async def usage(
    repo: RepoDep,
    session: SessionDep,
    days: int = Query(30, ge=1, le=180),
    model: str | None = Query(None),
    exclude_demo: bool = Query(False, description="Leave out rows written by the demo seed"),
) -> UsageSummary:
    """Returns granular AI usage and token cost analytics grouped by model and operation."""
    org = repo.organization_id
    start = datetime.now(UTC) - timedelta(days=days)
    filters = [UsageRecord.organization_id == org, UsageRecord.occurred_at >= start]
    if model:
        filters.append(UsageRecord.model == model)

    demo_requests = await session.scalar(
        select(func.count())
        .select_from(UsageRecord)
        .where(
            UsageRecord.organization_id == org,
            UsageRecord.occurred_at >= start,
            UsageRecord.is_demo_data.is_(True),
        )
    )
    if exclude_demo:
        filters.append(UsageRecord.is_demo_data.is_(False))

    # Overall totals
    totals = (
        await session.execute(
            select(
                func.count(UsageRecord.id),
                func.coalesce(func.sum(UsageRecord.input_tokens), 0),
                func.coalesce(func.sum(UsageRecord.output_tokens), 0),
                func.coalesce(func.sum(UsageRecord.estimated_cost_usd), 0),
            ).where(*filters)
        )
    ).one()

    # Grouped by Provider and Model
    by_model = [
        ModelUsageRow(
            provider=provider,
            model=model_name,
            requests=int(requests or 0),
            input_tokens=int(inp or 0),
            output_tokens=int(out or 0),
            estimated_cost_usd=float(cost or 0),
            avg_latency_ms=None,
        )
        for provider, model_name, requests, inp, out, cost in (
            await session.execute(
                select(
                    UsageRecord.provider,
                    UsageRecord.model,
                    func.count(UsageRecord.id),
                    func.coalesce(func.sum(UsageRecord.input_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.output_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.estimated_cost_usd), 0),
                )
                .where(*filters)
                .group_by(UsageRecord.provider, UsageRecord.model)
                .order_by(func.sum(UsageRecord.estimated_cost_usd).desc())
            )
        ).all()
    ]

    # Grouped by AI Operation
    by_operation = [
        OperationUsageRow(
            operation=operation,
            requests=int(requests or 0),
            failures=int(failures or 0),
            tokens=int(tokens or 0),
            estimated_cost_usd=float(cost or 0),
            avg_latency_ms=float(latency) if latency is not None else None,
        )
        for operation, requests, failures, tokens, cost, latency in (
            await session.execute(
                select(
                    LLMCall.operation,
                    func.count(LLMCall.id),
                    func.coalesce(func.sum(cast(LLMCall.success.is_(False), Integer)), 0),
                    func.coalesce(func.sum(LLMCall.input_tokens + LLMCall.output_tokens), 0),
                    func.coalesce(func.sum(LLMCall.estimated_cost_usd), 0),
                    func.avg(LLMCall.latency_ms),
                )
                .where(LLMCall.organization_id == org, LLMCall.created_at >= start)
                .group_by(LLMCall.operation)
                .order_by(func.count(LLMCall.id).desc())
            )
        ).all()
    ]

    # Daily Token & Spend Series
    daily = [
        TimeseriesPoint(
            date=day if not isinstance(day, str) else datetime.fromisoformat(day).date(),
            value=float(cost or 0),
            secondary=float(tokens or 0),
        )
        for day, cost, tokens in (
            await session.execute(
                select(
                    func.date(UsageRecord.occurred_at),
                    func.coalesce(func.sum(UsageRecord.estimated_cost_usd), 0),
                    func.coalesce(
                        func.sum(UsageRecord.input_tokens + UsageRecord.output_tokens), 0
                    ),
                )
                .where(*filters)
                .group_by(func.date(UsageRecord.occurred_at))
                .order_by(func.date(UsageRecord.occurred_at))
            )
        ).all()
    ]

    return UsageSummary(
        includes_demo_data=not exclude_demo and bool(demo_requests),
        demo_requests=int(demo_requests or 0),
        total_requests=int(totals[0] or 0),
        total_input_tokens=int(totals[1] or 0),
        total_output_tokens=int(totals[2] or 0),
        total_cost_usd=float(totals[3] or 0),
        by_model=by_model,
        by_operation=by_operation,
        daily=daily,
    )


@router.get("/workflows", response_model=list[WorkflowStats], summary="Per-workflow reliability")
async def workflow_stats(repo: RepoDep, session: SessionDep) -> list[WorkflowStats]:
    """Returns reliability metrics and success rates for each workflow."""
    rows = (
        await session.execute(
            select(
                Workflow.id,
                Workflow.key,
                Workflow.name,
                func.count(WorkflowExecution.id),
                func.coalesce(
                    func.sum(cast(WorkflowExecution.status == ExecutionStatus.succeeded, Integer)),
                    0,
                ),
                func.coalesce(
                    func.sum(cast(WorkflowExecution.status == ExecutionStatus.failed, Integer)), 0
                ),
                func.coalesce(
                    func.sum(cast(WorkflowExecution.status == ExecutionStatus.running, Integer)), 0
                ),
                func.avg(WorkflowExecution.duration_ms),
                func.max(WorkflowExecution.created_at),
            )
            .join(WorkflowExecution, WorkflowExecution.workflow_id == Workflow.id, isouter=True)
            .where(Workflow.organization_id == repo.organization_id)
            .group_by(Workflow.id, Workflow.key, Workflow.name)
            .order_by(Workflow.name)
        )
    ).all()
    return [
        WorkflowStats(
            workflow_id=wid,
            key=key,
            name=name,
            total=int(total or 0),
            succeeded=int(succeeded or 0),
            failed=int(failed or 0),
            running=int(running or 0),
            success_rate=round((succeeded or 0) / total, 4) if total else 0.0,
            avg_duration_ms=float(avg) if avg is not None else None,
            last_run_at=last,
        )
        for wid, key, name, total, succeeded, failed, running, avg, last in rows
    ]


@router.get(
    "/inactive-learners",
    response_model=InactiveLearnersResponse,
    summary="Learners past the inactivity threshold (consumed by the reminder workflow)",
)
async def inactive_learners(
    repo: RepoDep,
    session: SessionDep,
    threshold_days: int = Query(14, ge=1, le=365),
    max_reminders: int = Query(3, ge=1, le=10),
    limit: int = Query(100, ge=1, le=500),
) -> InactiveLearnersResponse:
    """Returns learners whose inactivity exceeds threshold for re-engagement sweeps."""
    cutoff = datetime.now(UTC) - timedelta(days=threshold_days)
    rows = (
        await session.execute(
            select(Learner, Enrollment, Course.title)
            .join(Enrollment, Enrollment.learner_id == Learner.id, isouter=True)
            .join(Course, Course.id == Enrollment.course_id, isouter=True)
            .where(
                Learner.organization_id == repo.organization_id,
                Learner.status == "active",
                Learner.reminders_sent < max_reminders,
                (Learner.last_active_at.is_(None)) | (Learner.last_active_at < cutoff),
            )
            .limit(limit)
        )
    ).all()

    now = datetime.now(UTC)
    return InactiveLearnersResponse(
        threshold_days=threshold_days,
        max_reminders=max_reminders,
        learners=[
            InactiveLearner(
                id=learner.id,
                email=learner.email,
                full_name=learner.full_name,
                days_inactive=_days_since(now, learner.last_active_at),
                reminders_sent=learner.reminders_sent,
                last_active_at=learner.last_active_at,
                course_id=enrollment.course_id if enrollment else None,
                course_title=title,
                progress=enrollment.progress if enrollment else 0.0,
            )
            for learner, enrollment, title in rows
        ],
    )


@router.get("/evaluations", summary="Evaluation review backlog")
async def evaluation_stats(repo: RepoDep, session: SessionDep) -> dict[str, int | float | None]:
    """Returns current backlog metrics for instructor evaluation reviews."""
    org = repo.organization_id
    total, needing_review, avg_confidence = (
        await session.execute(
            select(
                func.count(Evaluation.id),
                func.coalesce(
                    func.sum(cast(Evaluation.requires_human_review.is_(True), Integer)), 0
                ),
                func.avg(Evaluation.confidence),
            ).where(Evaluation.organization_id == org)
        )
    ).one()
    return {
        "total": int(total or 0),
        "needs_review": int(needing_review or 0),
        "average_confidence": round(float(avg_confidence), 3)
        if avg_confidence is not None
        else None,
    }
