"""Restore drills operate only on synthetic data and newly created containers."""

import hashlib
import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from ops.backup import snapshot


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.name = f"{uuid4()}/{uuid4()}.md"
        self.data = b"Remote work policy"
        self.archive = self.root / "uploads.tar"
        self.expected = {
            self.name: (len(self.data), hashlib.sha256(self.data).hexdigest())
        }

    def pack(self, names, kind=tarfile.REGTYPE):
        with tarfile.open(self.archive, "w") as tar:
            for name in names:
                info = tarfile.TarInfo(name)
                info.type = kind
                if info.isfile():
                    info.size = len(self.data)
                tar.addfile(info, io.BytesIO(self.data))

    def test_extract_verified_file(self):
        self.pack(["./" + self.name])
        target = self.root / "recovered"
        snapshot.check_uploads(self.archive, self.expected, target)
        self.assertEqual((target / self.name).read_bytes(), self.data)
        with self.assertRaises(FileExistsError):
            snapshot.check_uploads(self.archive, self.expected, target)

    def test_reject_corruption_or_incomplete_bundle(self):
        for names, expected in [
            ([], self.expected),
            ([self.name, self.name], self.expected),
            ([self.name], {self.name: (len(self.data), "0" * 64)}),
            ([self.name], {self.name: (0, "0" * 64)}),
        ]:
            self.pack(names)
            target = self.root / "recovered"
            with self.assertRaises(ValueError):
                snapshot.check_uploads(self.archive, expected, target)
            self.assertFalse(target.exists())

    def test_no_unsafe_archive_entries(self):
        for name, kind in [
            ("../escape", tarfile.REGTYPE),
            ("/etc/passwd", tarfile.REGTYPE),
            ("C:\\escape", tarfile.REGTYPE),
            (self.name, tarfile.SYMTYPE),
            (self.name, tarfile.LNKTYPE),
        ]:
            self.pack([name], kind)
            with self.assertRaises(ValueError):
                snapshot.check_uploads(self.archive, {})

    def test_manifest_checks_each_file_before_starting_restore(self):
        self.pack([self.name])
        dump = self.root / "postgres.dump"
        dump.write_bytes(b"data")
        snapshot.seal(self.root)
        snapshot.check_manifest(self.root)
        dump.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            snapshot.check_manifest(self.root)

    @unittest.skipUnless(
        os.getenv("LEARNFLOW_BACKUP_DRILL") == "1", "opt-in Docker exercise"
    )
    def test_disposable_database_roundtrip(self):
        with snapshot.disposable_postgres() as source:
            tenant, file = self.name.split("/")
            doc = file.split(".")[0]
            sql = f"""
                CREATE TABLE alembic_version(version_num text);
                INSERT INTO alembic_version VALUES ('0006');
                CREATE TABLE documents(id uuid, organization_id uuid, storage_path text,
                    size_bytes integer, checksum text);
                INSERT INTO documents VALUES ('{doc}', '{tenant}', '/data/uploads/{self.name}',
                    {len(self.data)}, '{self.expected[self.name][1]}');
            """
            subprocess.run(
                [
                    "docker",
                    "exec",
                    "-i",
                    source,
                    "psql",
                    "-U",
                    "postgres",
                    "-v",
                    "ON_ERROR_STOP=1",
                ],
                input=sql.encode(),
                check=True,
            )
            subprocess.run(
                ["docker", "exec", source, "mkdir", "-p", "/data/uploads/" + tenant],
                check=True,
            )
            subprocess.run(
                ["docker", "exec", "-i", source, "tee", "/data/uploads/" + self.name],
                input=self.data,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            bundle = snapshot.create(self.root, source, source, "postgres", "postgres")
            restored = self.root / "restore"
            snapshot.verify(bundle, restored)
            self.assertEqual((restored / self.name).read_bytes(), self.data)
            subprocess.run(
                [
                    "docker",
                    "exec",
                    source,
                    "truncate",
                    "-s",
                    "0",
                    "/data/uploads/" + self.name,
                ],
                check=True,
            )
            with self.assertRaises(ValueError):
                snapshot.create(self.root, source, source, "postgres", "postgres")
            self.assertEqual(list(self.root.glob("snapshot-*")), [bundle])
