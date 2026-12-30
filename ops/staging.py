"""Manual image promotion for an existing LearnFlow staging installation."""

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass

SERVICES = ("api", "worker", "web")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def targets(registry, digests):
    if not re.fullmatch(
        r"[a-z0-9][a-z0-9.-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9_.-]*)+", registry
    ):
        raise ValueError("Configure a staging registry and project path")
    if len(digests) != len(SERVICES) or not all(DIGEST.fullmatch(d) for d in digests):
        raise ValueError("Supply all three sha256 image digests")
    return {
        name: f"{registry}/{name}@{digest}" for name, digest in zip(SERVICES, digests)
    }


def kubectl(*args):
    command = [
        "kubectl",
        "--context=learnflow-staging",
        "--namespace=learnflow-staging",
        "--request-timeout=200s" if args[0] == "rollout" else "--request-timeout=25s",
        *args,
    ]
    result = subprocess.run(command, check=True, capture_output=True, timeout=215)
    if args[0] == "get":
        return json.loads(result.stdout)


def container(resource, name):
    containers = resource["spec"]["template"]["spec"]["containers"]
    matches = [
        (i, item["image"]) for i, item in enumerate(containers) if item["name"] == name
    ]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one container named {name}")
    return matches[0]


@dataclass(frozen=True)
class Revision:
    uid: str
    generation: int
    index: int
    image: str
    deadline_exceeded: bool


def inspect(run, name):
    resource = run("get", f"deployment/{name}", "-o", "json")
    spec = resource["spec"]
    if spec.get("paused") or spec.get("replicas", 1) < 1:
        raise RuntimeError(f"{name} is paused or scaled down")
    meta = resource["metadata"]
    deadline_exceeded = any(
        condition.get("type") == "Progressing"
        and condition.get("status") == "False"
        and condition.get("reason") == "ProgressDeadlineExceeded"
        for condition in resource.get("status", {}).get("conditions", [])
    )
    return Revision(
        meta["uid"], meta["generation"], *container(resource, name), deadline_exceeded
    )


def replace(run, name, previous, image):
    path = f"/spec/template/spec/containers/{previous.index}/image"
    patch = [
        {"op": "test", "path": "/metadata/uid", "value": previous.uid},
        {"op": "test", "path": "/metadata/generation", "value": previous.generation},
        {"op": "test", "path": path, "value": previous.image},
        {"op": "replace", "path": path, "value": image},
    ]
    print(f"Updating {name} to {image}", flush=True)
    run("patch", f"deployment/{name}", "--type=json", "-p", json.dumps(patch))


def verify(run, name, uid, image):
    run("rollout", "status", f"deployment/{name}", "--timeout=180s")
    current = inspect(run, name)
    if current.uid != uid or current.image != image:
        raise RuntimeError(f"Unexpected deployment or image for {name}")


def release(run, wanted):
    job = run("get", "job/learnflow-migrate", "-o", "json")
    completed = any(
        c["type"] == "Complete" and c["status"] == "True"
        for c in job.get("status", {}).get("conditions", [])
    )
    if not completed or container(job, "migrate")[1] != wanted["api"]:
        raise RuntimeError(
            "Require a completed migration Job for the selected API digest"
        )
    original = {}
    for name in SERVICES:
        old = inspect(run, name)
        repo, _, digest = old.image.partition("@")
        if not DIGEST.fullmatch(digest) or repo != wanted[name].partition("@")[0]:
            raise ValueError(
                f"{name} needs a pinned recovery image in the same repository"
            )
        verify(run, name, old.uid, old.image)
        original[name] = old
        print(f"Recovery image for {name}: {old.image}", flush=True)

    attempted = []
    try:
        for name, old in original.items():
            if old.image != wanted[name]:
                # A timed-out patch can still have reached the API server.
                attempted.append(name)
                replace(run, name, old, wanted[name])
            verify(run, name, old.uid, wanted[name])
    except Exception as failure:
        unresolved = []
        for name in reversed(attempted):
            old = original[name]
            try:
                current = inspect(run, name)
                if current.uid != old.uid or current.image not in (
                    old.image,
                    wanted[name],
                ):
                    raise RuntimeError("Concurrent update")
                if current.image != old.image:
                    replace(run, name, current, old.image)
                    if current.deadline_exceeded:
                        # observedGeneration can advance before the controller clears
                        # the failed revision's deadline. rollout status fails in that gap.
                        run(
                            "wait",
                            f"deployment/{name}",
                            "--for=condition=Progressing=True",
                            "--timeout=20s",
                        )
                verify(run, name, old.uid, old.image)
            except Exception as error:  # noqa: BLE001 - continue recovery for other services
                print(
                    f"Recovery failed for {name}: {type(error).__name__}",
                    file=sys.stderr,
                )
                unresolved.append(name)
        if unresolved:
            raise RuntimeError(
                f"Recovery requires inspection: {', '.join(unresolved)}"
            ) from failure
        raise


if __name__ == "__main__":
    if os.environ.get("CONFIRM_STAGING") != "true" or not os.environ.get("KUBECONFIG"):
        sys.exit("Explicit staging confirmation and kubeconfig required")
    release(
        kubectl,
        targets(
            os.environ["STAGING_REGISTRY"],
            [os.environ[f"{service.upper()}_DIGEST"] for service in SERVICES],
        ),
    )
