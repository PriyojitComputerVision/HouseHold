"""Object storage for receipts and ML model artifacts.

* ``local`` - files under STORAGE_DIR (works offline, self-hosted).
* ``s3``    - any S3-compatible service (e.g. Neon object storage, MinIO, Cloudflare R2),
              configured with AWS_ENDPOINT_URL_S3 / AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY /
              AWS_REGION / S3_BUCKET. Objects are private; the app never hands out bucket URLs.

boto3 is synchronous, so every call runs in a worker thread to keep the server async.
"""

from __future__ import annotations

import asyncio
import logging
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from app.core.config import get_settings

log = logging.getLogger("app.storage")


class StorageError(Exception):
    pass


class ObjectNotFound(StorageError):
    pass


class Storage(Protocol):
    name: str

    async def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None: ...
    async def get(self, key: str) -> bytes: ...
    async def exists(self, key: str) -> bool: ...
    async def delete(self, key: str) -> None: ...


def _safe_key(key: str) -> str:
    key = key.replace("\\", "/").lstrip("/")
    if ".." in key.split("/"):
        raise StorageError("Invalid storage key")
    return key


class LocalStorage:
    name = "local"

    def __init__(self, root: Path):
        self.root = root

    def _path(self, key: str) -> Path:
        return self.root / _safe_key(key)

    async def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        path = self._path(key)

        def _write():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)  # atomic on the same filesystem

        await asyncio.to_thread(_write)

    async def get(self, key: str) -> bytes:
        path = self._path(key)
        if not path.exists():
            raise ObjectNotFound(key)
        return await asyncio.to_thread(path.read_bytes)

    async def exists(self, key: str) -> bool:
        return self._path(key).exists()

    async def delete(self, key: str) -> None:
        path = self._path(key)
        if path.exists():
            await asyncio.to_thread(path.unlink)


class S3Storage:
    name = "s3"

    def __init__(self, bucket: str, prefix: str, endpoint_url: str | None, access_key: str | None,
                 secret_key: str | None, region: str | None):
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.client = boto3.client(
            "s3", endpoint_url=endpoint_url, aws_access_key_id=access_key, aws_secret_access_key=secret_key,
            region_name=region, config=Config(retries={"max_attempts": 4, "mode": "standard"},
                                              connect_timeout=10, read_timeout=60))

    def _key(self, key: str) -> str:
        key = _safe_key(key)
        return f"{self.prefix}/{key}" if self.prefix else key

    async def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        try:
            await asyncio.to_thread(self.client.put_object, Bucket=self.bucket, Key=self._key(key), Body=data,
                                    ContentType=content_type)
        except Exception as exc:
            log.error("S3 upload failed for %s: %s", key, exc)
            raise StorageError(f"Could not store the file: {exc}") from exc

    async def get(self, key: str) -> bytes:
        from botocore.exceptions import ClientError

        def _get():
            return self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read()

        try:
            return await asyncio.to_thread(_get)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
                raise ObjectNotFound(key) from exc
            log.error("S3 download failed for %s: %s", key, exc)
            raise StorageError(str(exc)) from exc

    async def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            await asyncio.to_thread(self.client.head_object, Bucket=self.bucket, Key=self._key(key))
            return True
        except ClientError:
            return False

    async def delete(self, key: str) -> None:
        try:
            await asyncio.to_thread(self.client.delete_object, Bucket=self.bucket, Key=self._key(key))
        except Exception as exc:
            log.warning("S3 delete failed for %s: %s", key, exc)


@lru_cache
def get_storage() -> Storage:
    s = get_settings()
    if s.storage_backend == "s3":
        if not s.s3_bucket:
            raise RuntimeError("STORAGE_BACKEND=s3 requires S3_BUCKET")
        return S3Storage(s.s3_bucket, s.s3_prefix, s.aws_endpoint_url_s3, s.aws_access_key_id,
                         s.aws_secret_access_key, s.aws_region)
    return LocalStorage(s.storage_dir)


def set_storage(storage: Storage | None) -> None:
    """Tests can override the storage backend."""
    get_storage.cache_clear()
    if storage is not None:
        get_storage.cache_clear()
        _override.append(storage)


_override: list[Storage] = []


def storage() -> Storage:
    return _override[-1] if _override else get_storage()
