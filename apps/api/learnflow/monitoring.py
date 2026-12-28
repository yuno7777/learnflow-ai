"""Opt-in Prometheus text exposition. Only fixed status labels leave the process."""

from hmac import compare_digest
from threading import Lock

from fastapi import Request, Response
from sqlalchemy import func, select

from .config import settings
from .models import Job

_lock = Lock()
_counts = {code: 0 for code in range(1, 6)}
_elapsed = 0.0
_states = ("queued", "running", "retrying", "failed")


def observe_request(status: int, elapsed: float) -> None:
    global _elapsed
    with _lock:
        _counts[status // 100 if 100 <= status < 600 else 5] += 1
        _elapsed += elapsed


async def metrics(request: Request) -> Response:
    token = settings.metrics_token.strip()
    if len(token) < 32:
        return Response(status_code=404)
    supplied = request.headers.get("authorization", "")
    if not compare_digest(supplied.encode(), f"Bearer {token}".encode()):
        return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})

    rows = await request.state.db_session.execute(
        select(Job.status, func.count())
        .where(Job.is_deleted.is_(False), Job.status.in_(_states))
        .group_by(Job.status)
    )
    jobs = dict(rows.all())
    with _lock:
        counts = _counts.copy()
        duration = _elapsed
    lines = [
        "# HELP learnflow_http_requests_total Completed requests excluding probes and scrapes.",
        "# TYPE learnflow_http_requests_total counter",
        *(f'learnflow_http_requests_total{{status="{code}xx"}} {n}' for code, n in counts.items()),
        "# HELP learnflow_http_request_duration_seconds Request time including streaming.",
        "# TYPE learnflow_http_request_duration_seconds summary",
        f"learnflow_http_request_duration_seconds_count {sum(counts.values())}",
        f"learnflow_http_request_duration_seconds_sum {duration:.9f}",
        "# HELP learnflow_jobs Current job ledger rows by state across all organizations.",
        "# TYPE learnflow_jobs gauge",
        *(f'learnflow_jobs{{status="{state}"}} {jobs.get(state, 0)}' for state in _states),
    ]
    return Response(
        "\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4",
        headers={"Cache-Control": "no-store"},
    )
