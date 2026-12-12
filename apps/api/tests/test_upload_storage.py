from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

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


class Body:
    def __init__(self, data: bytes):
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def read(self):
        return self.data


class FakeS3:
    def __init__(self):
        self.objects = {}

    async def put_object(self, *, Bucket, Key, Body, ContentLength):
        assert ContentLength == len(Body)
        self.objects[(Bucket, Key)] = Body

    async def get_object(self, *, Bucket, Key):
        return {"Body": Body(self.objects[(Bucket, Key)])}

    async def head_object(self, *, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    async def delete_object(self, *, Bucket, Key):
        self.objects.pop((Bucket, Key), None)


async def test_s3_compatible_backend_round_trip(monkeypatch):
    fake = FakeS3()

    @asynccontextmanager
    async def client():
        yield fake

    monkeypatch.setattr(settings, "upload_backend", "s3")
    monkeypatch.setattr(settings, "s3_bucket", "learnflow-private")
    monkeypatch.setattr(settings, "s3_prefix", "/originals/")
    monkeypatch.setattr(uploads, "_s3_client", client)

    tenant_id, document_id = uuid4(), uuid4()
    location = await uploads.store_upload(tenant_id, document_id, ".pdf", b"%PDF-file")
    assert location == f"s3://learnflow-private/originals/{tenant_id}/{document_id}.pdf"
    assert await uploads.upload_exists(location)
    assert await uploads.read_upload(location) == b"%PDF-file"
    await uploads.delete_upload(location)
    assert not await uploads.upload_exists(location)


async def test_s3_locations_cannot_escape_the_configured_bucket(monkeypatch):
    monkeypatch.setattr(settings, "s3_bucket", "expected")
    with pytest.raises(ValueError, match="outside"):
        await uploads.read_upload("s3://another-bucket/document.pdf")
