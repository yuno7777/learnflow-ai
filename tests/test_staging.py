"""Exercise the staging controller without a cluster or credentials."""

import json
import unittest
from unittest.mock import patch

from ops import staging


def images(letter):
    return {
        name: f"registry.example.com/team/{name}@sha256:{letter * 64}"
        for name in ("api", "worker", "web")
    }


class Cluster:
    def __init__(self):
        self.live = images("a")
        self.changes = []
        self.failure = None
        self.migration = images("b")["api"]
        self.concurrent = False

    def __call__(self, *args):
        name = (
            args[1].split("/")[-1] if args[0] != "rollout" else args[2].split("/")[-1]
        )
        if args[0] == "get":
            job = name == "learnflow-migrate"
            return {
                "metadata": {"uid": name, "generation": 1},
                "spec": {
                    "replicas": 1,
                    "template": {
                        "spec": {
                            "containers": [
                                {"name": "sidecar", "image": "sidecar:1"},
                                {
                                    "name": "migrate" if job else name,
                                    "image": self.migration if job else self.live[name],
                                },
                            ]
                        }
                    },
                },
                "status": {"conditions": [{"type": "Complete", "status": "True"}]},
            }
        if args[0] == "patch":
            patch = json.loads(args[args.index("-p") + 1])
            assert patch[-1]["path"] == "/spec/template/spec/containers/1/image"
            assert patch[-2]["op"] == "test" and patch[-2]["value"] == self.live[name]
            self.live[name] = patch[-1]["value"]
            self.changes.append(name)
        elif args[0] == "rollout":
            if self.failure == name and self.live[name] == images("b")[name]:
                if self.concurrent:
                    self.live[name] = images("c")[name]
                raise RuntimeError("rollout failed")
        else:
            raise AssertionError(args)


class StagingTests(unittest.TestCase):
    def test_fixed_context_and_namespace(self):
        with patch("ops.staging.subprocess.run") as command:
            staging.kubectl("rollout", "status", "deployment/api", "--timeout=180s")
            args = command.call_args.args[0]
            self.assertIn("--namespace=learnflow-staging", args)
            self.assertIn("--context=learnflow-staging", args)
            self.assertTrue(command.call_args.kwargs["check"])

    def test_patch_timeout_after_server_applied_change(self):
        cluster = Cluster()

        def run(*args):
            result = cluster(*args)
            if args[0] == "patch" and cluster.changes == ["api"]:
                raise TimeoutError("no response")
            return result

        with self.assertRaises(TimeoutError):
            staging.release(run, images("b"))
        self.assertEqual(cluster.live, images("a"))

    def test_incomplete_migration_prevents_release(self):
        cluster = Cluster()

        def run(*args):
            result = cluster(*args)
            if args[0] == "get":
                result["status"] = {}
            return result

        with self.assertRaises(RuntimeError):
            staging.release(run, images("b"))
        self.assertFalse(cluster.changes)

    def test_release_and_repeat(self):
        cluster = Cluster()
        staging.release(cluster, images("b"))
        staging.release(cluster, images("b"))
        self.assertEqual(cluster.live, images("b"))
        self.assertEqual(cluster.changes, ["api", "worker", "web"])

    def test_refuse_migration_mismatch_before_writes(self):
        cluster = Cluster()
        cluster.migration = images("a")["api"]
        with self.assertRaises(RuntimeError):
            staging.release(cluster, images("b"))
        self.assertEqual(cluster.changes, [])

    def test_failed_worker_restores_both_in_reverse(self):
        cluster = Cluster()
        cluster.failure = "worker"
        with self.assertRaisesRegex(RuntimeError, "rollout failed"):
            staging.release(cluster, images("b"))
        self.assertEqual(cluster.live, images("a"))
        self.assertEqual(cluster.changes, ["api", "worker", "worker", "api"])

    def test_concurrent_change_survives_recovery(self):
        cluster = Cluster()
        cluster.failure = "worker"
        cluster.concurrent = True
        with self.assertRaisesRegex(RuntimeError, "worker"):
            staging.release(cluster, images("b"))
        self.assertEqual(cluster.live["worker"], images("c")["worker"])
        self.assertEqual(cluster.live["api"], images("a")["api"])

    def exercise_deadline_recovery(self, *, stuck=False):
        cluster = Cluster()
        cluster.failure = "worker"
        checks = []

        def run(*args):
            if args[0] == "wait":
                self.assertEqual(args[1], "deployment/worker")
                self.assertIn("--for=condition=Progressing=True", args)
                self.assertIn("--timeout=20s", args)
                self.assertEqual(cluster.live["worker"], images("a")["worker"])
                checks.append("progress")
                if stuck:
                    raise TimeoutError("deployment never resumed progress")
                return
            if args[0] == "rollout" and cluster.changes == ["api", "worker", "worker"]:
                if not checks:
                    raise RuntimeError("previous rollout deadline still reported")
                checks.append("rollout")
            result = cluster(*args)
            if args[:2] == ("get", "deployment/worker") and cluster.changes == [
                "api",
                "worker",
            ]:
                result["status"]["conditions"] = [
                    {
                        "type": "Progressing",
                        "status": "False",
                        "reason": "ProgressDeadlineExceeded",
                    }
                ]
            return result

        expected = "Recovery requires inspection: worker" if stuck else "rollout failed"
        with self.assertRaisesRegex(RuntimeError, expected):
            staging.release(run, images("b"))
        self.assertEqual(checks, ["progress"] if stuck else ["progress", "rollout"])
        self.assertEqual(cluster.live, images("a"))
        self.assertEqual(cluster.changes, ["api", "worker", "worker", "api"])

    def test_recovery_waits_for_failed_condition_to_clear_before_verifying(self):
        self.exercise_deadline_recovery()

    def test_stuck_recovery_reports_worker_and_still_restores_api(self):
        self.exercise_deadline_recovery(stuck=True)

    def test_unsafe_inputs_never_start_rollout(self):
        for bad in ("web:latest", "other.example.com/web@sha256:" + "a" * 64):
            cluster = Cluster()
            cluster.live["web"] = bad
            with self.assertRaises(ValueError):
                staging.release(cluster, images("b"))
            self.assertEqual(cluster.changes, [])
        with self.assertRaises(ValueError):
            staging.targets("registry.example.com/team", ["latest"] * 3)
