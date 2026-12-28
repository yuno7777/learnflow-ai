"""Create and rehearse trusted LearnFlow PostgreSQL and filesystem snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

FILES = ("postgres.dump", "uploads.tar")
PG_IMAGE = "postgres:16-alpine"
ROOT = "/data/uploads/"


def digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular snapshot file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def seal(bundle: Path) -> None:
    checks = {name: digest(bundle / name) for name in FILES}
    with (bundle / "manifest.json").open("x", encoding="utf8") as output:
        json.dump({"version": 1, "sha256": checks}, output, indent=2)


def check_manifest(bundle: Path) -> None:
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf8"))
    expected = {name: digest(bundle / name) for name in FILES}
    if manifest != {"version": 1, "sha256": expected}:
        raise ValueError("Snapshot integrity check failed")


@contextmanager
def staging(destination: Path):
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".pending-") as tmp:
        folder = Path(tmp) / "data"
        folder.mkdir(mode=0o700)
        yield folder
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        folder.rename(destination)


@contextmanager
def disposable_postgres():
    """No ports, bind mounts or connection to the application network."""
    cid = subprocess.check_output(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--network",
            "none",
            "--name",
            f"lf-restore-{uuid4().hex}",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            PG_IMAGE,
        ],
        text=True,
        timeout=180,
    ).strip()
    if not re.fullmatch("[a-f0-9]{64}", cid):
        raise ValueError("Invalid Docker container ID")
    try:
        # TCP only comes up after the image's temporary bootstrap server exits.
        for _ in range(60):
            if (
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        cid,
                        "pg_isready",
                        "-q",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        "postgres",
                    ],
                    check=False,
                    timeout=10,
                ).returncode
                == 0
            ):
                break
            time.sleep(1)
        else:
            raise TimeoutError("Restore server did not start")
        yield cid
    finally:
        subprocess.run(
            ["docker", "rm", "-f", cid],
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=60,
        )


def restore_inventory(dump: Path) -> dict[str, tuple[int, str]]:
    with disposable_postgres() as cid:
        with dump.open("rb") as stream:
            subprocess.run(
                [
                    "docker",
                    "exec",
                    "-i",
                    cid,
                    "pg_restore",
                    "-U",
                    "postgres",
                    "-d",
                    "postgres",
                    "--single-transaction",
                    "--exit-on-error",
                    "--no-owner",
                    "--no-privileges",
                ],
                stdin=stream,
                timeout=3600,
                check=True,
            )
        psql = [
            "docker",
            "exec",
            cid,
            "psql",
            "-XAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-c",
        ]
        revision = subprocess.check_output(
            [*psql, "SELECT version_num FROM public.alembic_version"],
            text=True,
            timeout=30,
        ).strip()
        if not re.fullmatch("[a-zA-Z0-9_]+", revision):
            raise ValueError("Expected a single migration revision")
        rows = subprocess.check_output(
            [
                *psql,
                (
                    "SELECT json_build_array(organization_id,id,storage_path,size_bytes,checksum) "
                    "FROM public.documents"
                ),
            ],
            text=True,
            timeout=300,
        )
    expected = {}
    for row in rows.splitlines():
        org, doc, location, size, checksum = json.loads(row)
        if not location.startswith(ROOT):
            raise ValueError(
                "Snapshot requires filesystem documents under /data/uploads"
            )
        name = location[len(ROOT) :]
        validate_name(name, org, doc)
        if name in expected:
            raise ValueError("Duplicate document path")
        expected[name] = (size, checksum)
    print(f"Restored schema {revision} with {len(expected)} documents")
    return expected


def validate_name(name: str, org: str, doc: str) -> None:
    prefix = f"{UUID(org)}/{UUID(doc)}"
    if not re.fullmatch(re.escape(prefix) + r"(?:\.[a-zA-Z0-9]{1,16})?", name):
        raise ValueError("Document path does not match tenant and document IDs")


def check_uploads(
    archive: Path, expected: dict[str, tuple[int, str]], target: Path | None = None
):
    """Never use extractall. Write only files referenced by the verified database."""
    from contextlib import nullcontext

    seen = set()
    with staging(target) if target is not None else nullcontext() as directory:
        with tarfile.open(archive, mode="r|") as tar:
            for item in tar:
                name = item.name.removeprefix("./")
                if item.isdir() and (name == "." or str(UUID(name)) == name):
                    continue
                if not item.isfile() or item.issparse() or name in seen:
                    raise ValueError("Unexpected archive entry")
                org, filename = name.split("/")
                validate_name(name, org, filename.split(".")[0])
                seen.add(name)
                if name not in expected:
                    continue
                size, checksum = expected[name]
                if item.size != size:
                    raise ValueError("Original file size mismatch")
                digest_value = hashlib.sha256()
                source = tar.extractfile(item)
                if source is None:
                    raise ValueError("Unreadable original")
                destination = nullcontext()
                if directory is not None:
                    (directory / org).mkdir(mode=0o700, exist_ok=True)
                    destination = (directory / name).open("xb")
                with source, destination as output:
                    while chunk := source.read(1024 * 1024):
                        digest_value.update(chunk)
                        if output is not None:
                            output.write(chunk)
                if digest_value.hexdigest() != checksum:
                    raise ValueError("Original file checksum mismatch")
        if expected.keys() - seen:
            raise ValueError("Missing original files")
    print(
        f"Verified {len(expected)} originals, excluded {len(seen) - len(expected)} orphan files"
    )


def verify(bundle: Path, target: Path | None = None) -> None:
    check_manifest(bundle)
    expected = restore_inventory(bundle / "postgres.dump")
    check_uploads(bundle / "uploads.tar", expected, target)


def create(root: Path, postgres: str, api: str, user: str, database: str) -> Path:
    for value in (postgres, api, user, database):
        if not re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_.-]*", value):
            raise ValueError("Invalid container, user or database name")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    bundle = root / f"snapshot-{stamp}-{uuid4().hex[:8]}"
    with staging(bundle) as tmp:
        with (tmp / "postgres.dump").open("xb") as output:
            subprocess.run(
                [
                    "docker",
                    "exec",
                    postgres,
                    "pg_dump",
                    "--no-password",
                    "-U",
                    user,
                    "-Fc",
                    "-d",
                    database,
                ],
                check=True,
                stdout=output,
                timeout=3600,
            )
        with (tmp / "uploads.tar").open("xb") as output:
            subprocess.run(
                ["docker", "exec", api, "tar", "-C", ROOT, "-cf", "-", "."],
                check=True,
                stdout=output,
                timeout=3600,
            )
        seal(tmp)
        verify(tmp)
    return bundle


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    backup = commands.add_parser("create")
    backup.add_argument("root", type=Path)
    backup.add_argument("--postgres", required=True)
    backup.add_argument("--api", required=True)
    backup.add_argument("--user", default="learnflow")
    backup.add_argument("--database", default="learnflow")
    drill = commands.add_parser("verify")
    drill.add_argument("bundle", type=Path)
    drill.add_argument("--restore-uploads", type=Path)
    args = parser.parse_args()
    if args.action == "create":
        print(create(args.root, args.postgres, args.api, args.user, args.database))
    else:
        verify(args.bundle, args.restore_uploads)


if __name__ == "__main__":
    main()
