"""Measure a fixed set of read requests against a local LearnFlow demo."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
from time import perf_counter

HEALTH = ("/health",)
DASHBOARD = (
    "/api/v1/analytics/overview",
    "/api/v1/courses?limit=10",
    "/api/v1/learners?limit=10",
)
MAX_BODY = 2 * 1024 * 1024


def percentile(ordered, p):
    """Nearest-rank percentile for sorted observations."""
    return ordered[math.ceil(p * len(ordered) / 100) - 1] if ordered else None


def exchange(args, path, *, token=None, body=None):
    # Direct HTTPConnection avoids proxies, redirect handling and remote host input.
    connection = HTTPConnection("127.0.0.1", args.port, timeout=args.timeout)
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        if body is not None:
            headers["Content-Type"] = "application/json"
            connection.request("POST", path, json.dumps(body), headers)
        else:
            connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        content = response.read(MAX_BODY + 1)
        if response.status != 200:
            return str(response.status), {}
        if len(content) > MAX_BODY or response.length:
            return "invalid_payload", {}
        payload = json.loads(content)
        return (
            ("200", payload) if isinstance(payload, dict) else ("invalid_payload", {})
        )
    except TimeoutError:
        return "timeout", {}
    except (OSError, HTTPException):
        return "transport_error", {}
    except (ValueError, RecursionError):
        return "invalid_payload", {}
    finally:
        connection.close()


def sample(args, path, token):
    start = perf_counter()
    status, data = exchange(args, path, token=token)
    elapsed = (perf_counter() - start) * 1000
    if status == "200":
        if path == "/health":
            valid = data.get("status") == "ok"
        elif path == "/api/v1/analytics/overview":
            valid = type(data.get("total_learners")) is int
        else:
            valid = (
                isinstance(data.get("items"), list) and type(data.get("total")) is int
            )
        if not valid:
            status = "invalid_payload"
    return path, status, elapsed


def summarize(samples, args):
    outcomes = Counter(status for _, status, _ in samples)
    latencies = sorted(ms for _, status, ms in samples if status == "200")
    error_rate = (len(samples) - len(latencies)) / len(samples)
    p95 = percentile(latencies, 95)
    return {
        "requests": len(samples),
        "outcomes": outcomes,
        "error_rate": error_rate,
        "p50_ms": percentile(latencies, 50),
        "p95_ms": p95,
        "p99_ms": percentile(latencies, 99),
        "passed": p95 is not None
        and p95 <= args.max_p95_ms
        and error_rate <= args.max_error_rate,
    }


def run(args):
    paths = DASHBOARD if args.profile == "dashboard" else HEALTH
    token = refresh = None
    if paths == DASHBOARD:
        status, pair = exchange(
            args,
            "/api/v1/auth/login",
            body={
                "email": "admin@learnflow.dev",
                "password": os.getenv("LEARNFLOW_DEMO_PASSWORD", "LearnFlow!2026"),
            },
        )
        token, refresh = pair.get("access_token"), pair.get("refresh_token")
        if not all(isinstance(value, str) and value for value in (token, refresh)):
            raise RuntimeError(
                f"Demo login failed ({status}). Check the seed and demo password."
            )

    def worker(index):
        return [
            sample(args, paths[i % len(paths)], token)
            for i in range(index, args.requests, args.concurrency)
        ]

    try:
        start = perf_counter()
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            samples = [
                row
                for batch in pool.map(worker, range(args.concurrency))
                for row in batch
            ]
        seconds = perf_counter() - start
    finally:
        if refresh:
            status, _ = exchange(
                args, "/api/v1/auth/logout", body={"refresh_token": refresh}
            )
            if status != "204":
                raise RuntimeError(f"Demo session cleanup failed ({status}).")

    overall = summarize(samples, args)
    routes = {
        path: summarize([row for row in samples if row[0] == path], args)
        for path in paths
    }
    return {
        "config": vars(args),
        "elapsed_seconds": seconds,
        "requests_per_second": len(samples) / seconds,
        "overall": overall,
        "routes": routes,
        "passed": overall["passed"] and all(row["passed"] for row in routes.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--profile", choices=["health", "dashboard"], default="health")
    parser.add_argument("--requests", type=int, default=60)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument(
        "--timeout", type=float, default=5, help="Socket timeout in seconds"
    )
    parser.add_argument("--max-p95-ms", type=float, default=1000)
    parser.add_argument("--max-error-rate", type=float, default=0.01)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be 1 to 65535")
    minimum = len(DASHBOARD) if args.profile == "dashboard" else 1
    if not minimum <= args.requests <= 10000:
        parser.error(f"requests must be {minimum} to 10000")
    if not 1 <= args.concurrency <= min(32, args.requests):
        parser.error("concurrency must be 1 to 32 and cannot exceed requests")
    if not 0 < args.timeout <= 60 or not 0 < args.max_p95_ms <= 60000:
        parser.error(
            "timeout and p95 thresholds must be positive and at most 60 seconds"
        )
    if not 0 <= args.max_error_rate <= 1:
        parser.error("max-error-rate must be a fraction from 0 to 1")
    try:
        report = run(args)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
