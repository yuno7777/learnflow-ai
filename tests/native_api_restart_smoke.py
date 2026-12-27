"""Exercise a migrated database and learner API across a native server restart."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from learnflow.seed import DEMO_LEARNER_EMAIL, DEMO_PASSWORD

API_DIRECTORY = Path(__file__).resolve().parents[1] / "apps" / "api"
STARTUP_ADDRESS = re.compile(r"Uvicorn running on (http://127\.0\.0\.1:\d+)")


@contextmanager
def api_server(env: dict[str, str], log_path: Path):
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "learnflow.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--no-use-colors",
    ]
    with log_path.open("w", encoding="utf-8") as log:
        server = subprocess.Popen(
            command, cwd=API_DIRECTORY, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and server.poll() is None:
                log_text = log_path.read_text(encoding="utf-8")
                if match := STARTUP_ADDRESS.search(log_text):
                    with httpx.Client(base_url=match.group(1), timeout=10, trust_env=False) as http:
                        ready = http.get("/health/ready").raise_for_status().json()
                        assert ready["checks"]["database"] == "ok"
                        yield http
                        return
                time.sleep(0.1)
            raise RuntimeError(f"Native API did not start.\n{log_path.read_text(encoding='utf-8')}")
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)


@contextmanager
def smoke_directory():
    directory = TemporaryDirectory(prefix="learnflow-native-")
    try:
        yield Path(directory.name).resolve()
    finally:
        # On Windows the venv launcher can exit just before Uvicorn releases Chroma's files.
        deadline = time.monotonic() + 2
        while True:
            try:
                directory.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 32 or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)


def main() -> None:
    with smoke_directory() as root:
        env = {
            **os.environ,
            "PYTHONUTF8": "1",
            "ENVIRONMENT": "development",
            "DATABASE_URL": f"sqlite+aiosqlite:///{(root / 'native.db').as_posix()}",
            "API_V1_PREFIX": "/api/v1",
            "JWT_SECRET": "native-smoke-only-secret-for-hs256",
            "REDIS_URL": "",
            "JOB_QUEUE": "database",
            "VECTOR_STORE_BACKEND": "chroma",
            "CHROMA_PERSIST_DIR": str(root / "chroma"),
            "ARQ_DEFER_DISPATCH": "false",
            "ARQ_DURABLE_CLAIMS": "false",
            "UPLOAD_BACKEND": "filesystem",
            "UPLOAD_DIR": str(root / "uploads"),
            "LLM_PROVIDER": "mock",
            "EMBEDDING_PROVIDER": "mock",
            "ANONYMIZED_TELEMETRY": "False",
        }
        for command in (
            ("alembic", "upgrade", "head"),
            ("alembic", "current", "--check-heads"),
            ("learnflow.seed",),
        ):
            subprocess.run(
                [sys.executable, "-m", *command],
                cwd=API_DIRECTORY,
                env=env,
                check=True,
                timeout=90,
            )

        with api_server(env, root / "first-server.log") as http:
            login = (
                http.post(
                    "/api/v1/auth/login",
                    json={"email": DEMO_LEARNER_EMAIL, "password": DEMO_PASSWORD},
                )
                .raise_for_status()
                .json()
            )
            assert login["role"] == "learner"
            http.headers["Authorization"] = f"Bearer {login['access_token']}"
            learner = http.get("/api/v1/auth/me").raise_for_status().json()
            courses = http.get("/api/v1/courses").raise_for_status().json()
            assert courses["total"] == 1
            course_id = courses["items"][0]["id"]
            profile = http.get(f"/api/v1/learners/{learner['learner_id']}").raise_for_status().json()
            assert 0 < profile["enrollments"][0]["progress"] < 1, "Demo needs a resumable course"
            course = http.get(f"/api/v1/courses/{course_id}").raise_for_status().json()
            lesson_id = course["modules"][0]["lessons"][0]["id"]
            progress_url = f"/api/v1/learners/{learner['learner_id']}/progress"
            cleared = (
                http.post(
                    progress_url,
                    params={"course_id": course_id},
                    json={"lesson_id": lesson_id, "completed": False},
                )
                .raise_for_status()
                .json()
            )
            assert lesson_id not in cleared["completed_lesson_ids"]
            progress = (
                http.post(
                    progress_url,
                    params={"course_id": course_id},
                    json={"lesson_id": lesson_id},
                )
                .raise_for_status()
                .json()
            )
            assert lesson_id in progress["completed_lesson_ids"]

        with api_server(env, root / "second-server.log") as http:
            refreshed = (
                http.post("/api/v1/auth/refresh", json={"refresh_token": login["refresh_token"]})
                .raise_for_status()
                .json()
            )
            http.headers["Authorization"] = f"Bearer {refreshed['access_token']}"
            detail = http.get(f"/api/v1/learners/{learner['learner_id']}").raise_for_status().json()
            enrollment = next(e for e in detail["enrollments"] if e["course_id"] == course_id)
            assert enrollment["completed_lesson_ids"] == progress["completed_lesson_ids"]
            response = (
                http.post(
                    "/api/v1/rag/query",
                    json={
                        "question": "How many remote work days are allowed per week?",
                        "knowledge_base_id": course["knowledge_base_id"],
                    },
                )
                .raise_for_status()
                .json()
            )
            assert not response["refused"] and response["citations"]


if __name__ == "__main__":
    main()
