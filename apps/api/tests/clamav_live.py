"""Exercise a disposable clamd with one harmless, test-only signature."""

import asyncio
import subprocess
from pathlib import Path

from learnflow.config import settings

from .test_ingestion_and_rag import _create_kb
from .test_upload_controls import _post

IMAGE = "clamav/clamav@sha256:ee425afd8686954aa1cb6588d92d38ede7b26323e8a1c16b4a9fa1d05032463a"


async def test_live_scanner(client, org_a, queued_jobs, monkeypatch, tmp_path):
    tmp_path = tmp_path / "scanner"
    tmp_path.mkdir()
    marker = b"LEARNFLOW_FIXTURE_REJECT_123456"
    (tmp_path / "fixture.ndb").write_text(f"LearnflowFixture:0:*:{marker.hex()}\n", newline="\n")
    (tmp_path / "clamd.conf").write_text(
        "Foreground yes\nTCPSocket 3310\nDatabaseDirectory /fixture\nStreamMaxLength 1M\n",
        newline="\n",
    )
    cid = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "-p",
            "127.0.0.1::3310",
            "-v",
            f"{tmp_path}:/fixture:ro",
            "--entrypoint",
            "clamd",
            IMAGE,
            "--config-file=/fixture/clamd.conf",
        ],
        text=True,
    ).strip()
    try:
        address = subprocess.check_output(["docker", "port", cid, "3310"], text=True)
        port = int(address.strip().split(":")[-1])
        monkeypatch.setattr(settings, "clamav_enabled", True)
        monkeypatch.setattr(settings, "clamav_host", "127.0.0.1")
        monkeypatch.setattr(settings, "clamav_port", port)
        async with asyncio.timeout(30):
            while True:
                try:
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    try:
                        writer.write(b"zPING\0")
                        if await reader.readuntil(b"\0") == b"PONG\0":
                            break
                    finally:
                        writer.close()
                except (OSError, asyncio.IncompleteReadError):
                    pass
                await asyncio.sleep(0.2)
        kb = await _create_kb(client, org_a)
        clean = b"Training policy. " * 5000
        denied = await _post(client, org_a, kb, clean + marker)
        assert denied.status_code == 422 and "malware scan" in denied.text
        assert not queued_jobs
        assert not list((Path(settings.upload_dir) / org_a["organization_id"]).glob("*"))
        assert (await _post(client, org_a, kb, clean)).status_code == 202
        assert len(queued_jobs) == 1
    finally:
        subprocess.run(["docker", "rm", "-f", cid], check=True)
