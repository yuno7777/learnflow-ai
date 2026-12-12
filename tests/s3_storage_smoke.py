"""Exercise the configured upload service against an S3-compatible server."""

import asyncio
from uuid import uuid4

from learnflow.config import settings
from learnflow.services import uploads


async def main() -> None:
    assert settings.upload_backend == "s3"
    assert settings.s3_bucket
    async with uploads._s3_client() as client:
        await client.create_bucket(Bucket=settings.s3_bucket)

    tenant_id, document_id = uuid4(), uuid4()
    content = b"%PDF-1.7 LearnFlow S3 lifecycle smoke"
    location = await uploads.store_upload(tenant_id, document_id, ".pdf", content)
    assert location.startswith(f"s3://{settings.s3_bucket}/")
    assert await uploads.upload_exists(location)
    assert await uploads.read_upload(location) == content
    await uploads.delete_upload(location)
    assert not await uploads.upload_exists(location)

    async with uploads._s3_client() as client:
        await client.delete_bucket(Bucket=settings.s3_bucket)


if __name__ == "__main__":
    asyncio.run(main())
