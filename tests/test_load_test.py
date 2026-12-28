"""Exercise the load runner against a disposable loopback HTTP fixture."""

import json
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from scripts.load_test import percentile

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "load_test.py"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, code, data):
        payload = json.dumps(data).encode()
        self.send_response(code)
        if code == 302:
            self.send_header("Location", "/unexpected")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append(self.path)
        if self.path == "/api/v1/auth/login":
            self.respond(
                200,
                {"access_token": "private-access", "refresh_token": "private-refresh"},
            )
        elif body == {"refresh_token": "private-refresh"}:
            self.respond(204, None)
        else:
            self.respond(400, {})

    def do_GET(self):
        with self.server.lock:
            self.server.active += 1
            self.server.peak = max(self.server.peak, self.server.active)
            self.server.paths.append(self.path)
        time.sleep(0.02)
        with self.server.lock:
            self.server.active -= 1
        if (
            self.path.startswith("/api/")
            and self.headers.get("Authorization") != "Bearer private-access"
        ):
            self.respond(401, {})
        elif self.path == "/health":
            self.respond(*self.server.health)
        elif self.path == "/api/v1/analytics/overview" and self.server.fail_once:
            self.server.fail_once = False
            self.respond(503, {})
        elif self.path == "/api/v1/analytics/overview":
            self.respond(200, {"total_learners": 10})
        else:
            self.respond(200, {"items": [], "total": 0})


class LoadTest(unittest.TestCase):
    def setUp(self):
        server = self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.lock = threading.Lock()
        server.active = server.peak = 0
        server.paths, server.posts = [], []
        server.health = (200, {"status": "ok"})
        server.fail_once = False
        thread = threading.Thread(
            target=server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def cli(self, *args):
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--port",
                str(self.server.server_port),
                "--requests",
                "12",
                "--concurrency",
                "3",
                *args,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_nearest_rank(self):
        self.assertEqual(percentile(list(range(1, 101)), 95), 95)
        self.assertEqual(percentile([5], 99), 5)
        self.assertIsNone(percentile([], 50))

    def test_bounded_authenticated_mix_and_logout(self):
        result = self.cli("--profile", "dashboard")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["overall"]["requests"], 12)
        self.assertEqual(len(report["routes"]), 3)
        self.assertTrue(all(row["requests"] == 4 for row in report["routes"].values()))
        self.assertTrue(1 < self.server.peak <= 3)
        self.assertEqual(
            self.server.posts, ["/api/v1/auth/login", "/api/v1/auth/logout"]
        )
        self.assertNotIn("private-", result.stdout + result.stderr)

    def test_failures_are_counted_and_redirects_never_followed(self):
        for status, category in [(302, "302"), (429, "429"), (200, "invalid_payload")]:
            self.server.health = (status, {"error": "private-body"})
            result = self.cli()
            self.assertEqual(result.returncode, 1)
            overall = json.loads(result.stdout)["overall"]
            self.assertEqual(overall["outcomes"], {category: 12})
            self.assertIsNone(overall["p95_ms"])
            self.assertNotIn("private-body", result.stdout + result.stderr)
        self.assertNotIn("/unexpected", self.server.paths)

    def test_latency_gate_and_input_limits(self):
        result = self.cli("--max-p95-ms", "1")
        self.assertEqual(result.returncode, 1)
        self.assertGreater(json.loads(result.stdout)["overall"]["p95_ms"], 1)
        for option, value in [
            ("--port", "0"),
            ("--concurrency", "33"),
            ("--requests", "0"),
            ("--timeout", "nan"),
            ("--max-error-rate", "1.1"),
            ("--host", "example.org"),
        ]:
            self.assertEqual(self.cli(option, value).returncode, 2, option)

    def test_single_slow_or_failing_route_cannot_hide_in_aggregate(self):
        self.server.fail_once = True
        result = self.cli(
            "--profile", "dashboard", "--concurrency", "1", "--max-error-rate", "0.1"
        )
        report = json.loads(result.stdout)
        self.assertTrue(report["overall"]["passed"])
        self.assertFalse(report["routes"]["/api/v1/analytics/overview"]["passed"])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.server.posts[-1], "/api/v1/auth/logout")
