"""Run the staging controller against a private, disposable single-node kind cluster."""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from . import staging

NODE = "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed"
NAMESPACE = "learnflow-staging"
REPO = "docker.io/library/busybox@sha256:"
OLD = REPO + "73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662"
NEW = REPO + "5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028"
MISSING = REPO + "0" * 64


def command(*args, body=None, timeout=120):
    subprocess.run(
        args,
        check=True,
        timeout=timeout,
        text=True,
        input=json.dumps(body) if body is not None else None,
    )


def kube(*args, body=None):
    command("kubectl", "--context", NAMESPACE, "-n", NAMESPACE, *args, body=body)


def pod(name, image, *args):
    return {
        "terminationGracePeriodSeconds": 1,
        "containers": [
            {
                "name": name,
                "image": image,
                "imagePullPolicy": "Never",
                "command": list(args),
            }
        ],
    }


def migration(image):
    kube(
        "create",
        "-f",
        "-",
        body={
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": "learnflow-migrate"},
            "spec": {
                "template": {
                    "spec": {
                        **pod("migrate", image, "true"),
                        "restartPolicy": "Never",
                    }
                }
            },
        },
    )
    kube("wait", "--for=condition=complete", "job/learnflow-migrate", "--timeout=60s")


def snapshot(image):
    revisions = {}
    for name in staging.SERVICES:
        current = staging.inspect(staging.kubectl, name)
        staging.verify(staging.kubectl, name, current.uid, image)
        revisions[name] = current
    return revisions


def exercise():
    kube("create", "namespace", NAMESPACE)
    for name in staging.SERVICES:
        labels = {"app": name}
        kube(
            "create",
            "-f",
            "-",
            body={
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": name},
                "spec": {
                    "selector": {"matchLabels": labels},
                    "progressDeadlineSeconds": 25,
                    "template": {
                        "metadata": {"labels": labels},
                        "spec": pod(name, OLD, "sleep", "900"),
                    },
                },
            },
        )
    migration(NEW)
    snapshot(OLD)
    wanted = dict.fromkeys(staging.SERVICES, NEW)
    staging.release(staging.kubectl, wanted)
    promoted = snapshot(NEW)
    staging.release(staging.kubectl, wanted)
    assert snapshot(NEW) == promoted, "Repeated promotion changed rollout generations"

    try:
        staging.release(staging.kubectl, dict.fromkeys(staging.SERVICES, OLD))
    except RuntimeError as exc:
        if "completed migration Job" not in str(exc):
            raise
    else:
        raise AssertionError("Mismatched migration digest passed preflight")
    assert snapshot(NEW) == promoted

    kube("delete", "job/learnflow-migrate", "--wait=true")
    migration(OLD)
    broken = dict.fromkeys(staging.SERVICES, OLD)
    broken["worker"] = MISSING
    try:
        staging.release(staging.kubectl, broken)
    except subprocess.CalledProcessError as exc:
        if "deployment/worker" not in exc.cmd or "rollout" not in exc.cmd:
            raise
        if b"exceeded its progress deadline" not in exc.stderr:
            raise
    else:
        raise AssertionError("An unavailable worker image unexpectedly rolled out")
    restored = snapshot(NEW)
    for name in ("api", "worker"):
        assert restored[name].uid == promoted[name].uid
        assert restored[name].generation == promoted[name].generation + 2
    assert restored["web"] == promoted["web"]
    print("Verified promotion, idempotent repeat and recovery after worker failure.")


def main():
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    name = "lf-drill-" + uuid4().hex[:12]
    with tempfile.TemporaryDirectory() as folder:
        config = str(Path(folder) / "config")
        os.environ["KUBECONFIG"] = config
        os.environ["KIND_EXPERIMENTAL_PROVIDER"] = "docker"
        try:
            command(
                "kind",
                "create",
                "cluster",
                "--name",
                name,
                "--kubeconfig",
                config,
                "--image",
                NODE,
                "--wait",
                "120s",
                timeout=480,
            )
            command(
                "kubectl",
                "--kubeconfig",
                config,
                "config",
                "rename-context",
                "kind-" + name,
                NAMESPACE,
            )
            for image in (OLD, NEW):
                command(
                    "docker", "exec", name + "-control-plane", "crictl", "pull", image
                )
            exercise()
        finally:
            command("kind", "delete", "cluster", "--name", name, "--kubeconfig", config)


if __name__ == "__main__":
    main()
