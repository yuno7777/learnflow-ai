"""Store original documents and resolve the locations saved on existing ledger rows."""

from asyncio import to_thread
from pathlib import Path
from uuid import UUID

from ..config import settings


async def store_upload(tenant_id: UUID, document_id: UUID, suffix: str, data: bytes) -> str:
    path = Path(settings.upload_dir) / str(tenant_id) / f"{document_id}{suffix}"
    await to_thread(path.parent.mkdir, parents=True, exist_ok=True)
    await to_thread(path.write_bytes, data)
    return str(path)


async def read_upload(location: str) -> bytes:
    if not location:
        raise FileNotFoundError("No original file was recorded")
    return await to_thread(Path(location).read_bytes)


async def upload_exists(location: str) -> bool:
    return bool(location) and await to_thread(Path(location).is_file)


async def delete_upload(location: str) -> None:
    if location:
        await to_thread(Path(location).unlink, missing_ok=True)
