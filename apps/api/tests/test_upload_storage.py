from uuid import uuid4

import pytest

from learnflow.config import settings
from learnflow.services import uploads


async def test_existing_upload_remains_readable_after_storage_root_changes(tmp_path, monkeypatch):
    original_root = tmp_path / "original"
    monkeypatch.setattr(settings, "upload_dir", str(original_root))
    tenant_id, document_id = uuid4(), uuid4()
    location = await uploads.store_upload(tenant_id, document_id, ".md", b"handbook")
    assert location == str(original_root / str(tenant_id) / f"{document_id}.md")

    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "new"))
    assert await uploads.upload_exists(location)
    assert await uploads.read_upload(location) == b"handbook"
    await uploads.delete_upload(location)
    await uploads.delete_upload(location)
    assert not await uploads.upload_exists(location)
    with pytest.raises(FileNotFoundError):
        await uploads.read_upload(location)
