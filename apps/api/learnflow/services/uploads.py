"""Store originals locally or in S3 while preserving existing saved locations."""

from asyncio import to_thread
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse
from uuid import UUID

from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from botocore.exceptions import ClientError

from ..config import settings


class S3Client(Protocol):
    async def put_object(self, **kwargs): ...
    async def get_object(self, **kwargs): ...
    async def head_object(self, **kwargs): ...
    async def delete_object(self, **kwargs): ...


def _object_key(tenant_id: UUID, document_id: UUID, suffix: str) -> str:
    prefix = settings.s3_prefix.strip("/")
    name = f"{tenant_id}/{document_id}{suffix}"
    return f"{prefix}/{name}" if prefix else name


def _parse_s3_location(location: str) -> tuple[str, str]:
    parsed = urlparse(location)
    if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.strip("/"):
        raise ValueError("Invalid S3 upload location")
    if parsed.netloc != settings.s3_bucket:
        raise ValueError("Upload location is outside the configured S3 bucket")
    return parsed.netloc, parsed.path.lstrip("/")


@asynccontextmanager
async def _s3_client() -> AsyncIterator[S3Client]:
    session = get_session()
    async with session.create_client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key,
        config=AioConfig(s3={"addressing_style": "path"}),
    ) as client:
        yield client


async def store_upload(tenant_id: UUID, document_id: UUID, suffix: str, data: bytes) -> str:
    if settings.upload_backend == "s3":
        if not settings.s3_bucket:
            raise ValueError("S3_BUCKET is required when UPLOAD_BACKEND=s3")
        key = _object_key(tenant_id, document_id, suffix)
        async with _s3_client() as client:
            await client.put_object(
                Bucket=settings.s3_bucket,
                Key=key,
                Body=data,
                ContentLength=len(data),
            )
        return f"s3://{settings.s3_bucket}/{key}"

    path = Path(settings.upload_dir) / str(tenant_id) / f"{document_id}{suffix}"
    await to_thread(path.parent.mkdir, parents=True, exist_ok=True)
    await to_thread(path.write_bytes, data)
    return str(path)


async def read_upload(location: str) -> bytes:
    if not location:
        raise FileNotFoundError("No original file was recorded")
    if location.startswith("s3://"):
        bucket, key = _parse_s3_location(location)
        async with _s3_client() as client:
            response = await client.get_object(Bucket=bucket, Key=key)
            async with response["Body"] as body:
                return await body.read()
    return await to_thread(Path(location).read_bytes)


async def upload_exists(location: str) -> bool:
    if location.startswith("s3://"):
        bucket, key = _parse_s3_location(location)
        try:
            async with _s3_client() as client:
                await client.head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise
        return True
    return bool(location) and await to_thread(Path(location).is_file)


async def delete_upload(location: str) -> None:
    if not location:
        return
    if location.startswith("s3://"):
        bucket, key = _parse_s3_location(location)
        async with _s3_client() as client:
            await client.delete_object(Bucket=bucket, Key=key)
        return
    await to_thread(Path(location).unlink, missing_ok=True)
