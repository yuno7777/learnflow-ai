"""Tenant quota enforcement and bounded ClamAV protocol tests using harmless input."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from learnflow.config import settings

from .conftest import auth
from .test_ingestion_and_rag import _create_kb, _upload


async def _post(client, tokens, kb, data):
    return await client.post(
        f"/api/v1/documents?knowledge_base_id={kb}",
        headers=auth(tokens),
        files={"file": ("policy.md", data, "text/markdown")},
    )


async def test_quota_is_tenant_scoped_and_released_on_delete(client, org_a, org_b, monkeypatch):
    monkeypatch.setattr(settings, "upload_quota_bytes", 8)
    kb = await _create_kb(client, org_a)
    first = await _upload(client, org_a, kb, b"abc")
    await _upload(client, org_a, kb, b"12345")
    blocked = await _post(client, org_a, kb, b"!")
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "upload_quota_exceeded"
    await _upload(client, org_b, await _create_kb(client, org_b), b"12345678")
    deleted = await client.delete(f"/api/v1/documents/{first['id']}", headers=auth(org_a))
    assert deleted.status_code == 204
    await _upload(client, org_a, kb, b"xyz")


async def test_parallel_uploads_cannot_exceed_quota(client, org_a, monkeypatch, queued_jobs):
    monkeypatch.setattr(settings, "upload_quota_bytes", 5)
    kb = await _create_kb(client, org_a)
    replies = await asyncio.gather(
        *(_post(client, org_a, kb, data) for data in (b"hello", b"world"))
    )
    assert sorted(item.status_code for item in replies) == [202, 409]
    assert len(queued_jobs) == 1


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (b"stream: OK\0", 202),
        (b"stream: simulated FOUND\0", 422),
        (b"stream: internal ERROR\0", 503),
        (b"unexpected OK\0", 503),
        (b"stream: OK", 503),
        (b"x" * 2048 + b"\0", 503),
        (None, 503),
    ],
)
async def test_upload_scan(client, org_a, monkeypatch, queued_jobs, reply, status):
    kb = await _create_kb(client, org_a)
    monkeypatch.setattr(settings, "clamav_enabled", True)
    monkeypatch.setattr(settings, "clamav_timeout_seconds", 0.1)
    reader = asyncio.StreamReader(limit=1024)
    if reply is not None:
        reader.feed_data(reply)
        reader.feed_eof()
    writer = Mock(spec=asyncio.StreamWriter)
    connect = AsyncMock(return_value=(reader, writer))
    monkeypatch.setattr("learnflow.services.upload_controls.open_connection", connect)
    result = await _post(client, org_a, kb, b"hello")
    assert result.status_code == status
    assert len(queued_jobs) == int(status == 202)
    connect.assert_awaited_once_with(settings.clamav_host, settings.clamav_port, limit=1024)
    assert b"".join(call.args[0] for call in writer.write.call_args_list) == (
        b"zINSTREAM\0\0\0\0\x05hello\0\0\0\0"
    )
    writer.close.assert_called_once()
    if status != 202:
        assert "internal" not in result.text
        monkeypatch.setattr(settings, "clamav_enabled", False)
        await _upload(client, org_a, kb, b"hello")


async def test_kb_delete_removes_original_uploads(client, org_a):
    from pathlib import Path

    kb = await _create_kb(client, org_a)
    first = await _upload(client, org_a, kb, b"first")
    second = await _upload(client, org_a, kb, b"second")
    files = [
        Path(settings.upload_dir) / org_a["organization_id"] / f"{doc['id']}.md"
        for doc in (first, second)
    ]
    assert all(path.is_file() for path in files)
    deleted = await client.delete(f"/api/v1/knowledge-bases/{kb}", headers=auth(org_a))
    assert deleted.status_code == 204
    assert not any(path.exists() for path in files)


async def test_scan_size_and_connection_failure(monkeypatch):
    from learnflow.errors import ValidationFailed
    from learnflow.services import upload_controls

    connect = AsyncMock(side_effect=ConnectionRefusedError)
    monkeypatch.setattr(upload_controls, "open_connection", connect)
    monkeypatch.setattr(settings, "clamav_enabled", True)
    monkeypatch.setattr(settings, "max_upload_bytes", 5)
    with pytest.raises(ValidationFailed):
        await upload_controls.scan_upload(b"longer")
    connect.assert_not_awaited()
    with pytest.raises(upload_controls.ScanUnavailable):
        await upload_controls.scan_upload(b"hello")
