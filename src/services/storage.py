from __future__ import annotations

from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Protocol

from src.settings import Settings


class DocumentStorageError(Exception):
    """A document could not be stored or loaded safely."""


class DocumentStorage(Protocol):
    backend_name: str

    def put(self, key: str, data: bytes, expected_sha256: str) -> str: ...
    def get(self, key: str, expected_sha256: str) -> bytes: ...


def document_object_key(application_id: str, document_id: str, version: int, digest: str) -> str:
    return f"applications/{application_id}/documents/{document_id}/v{version}/{digest}.pdf"


def _validate_key(key: str) -> PurePosixPath:
    path = PurePosixPath(key)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise DocumentStorageError("STORAGE_KEY_INVALID")
    return path


def _verify(data: bytes, expected_sha256: str) -> None:
    if sha256(data).hexdigest() != expected_sha256:
        raise DocumentStorageError("STORAGE_HASH_MISMATCH")


class LocalDocumentStorage:
    backend_name = "local"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        relative = _validate_key(key)
        path = self.root.joinpath(*relative.parts).resolve()
        if self.root != path and self.root not in path.parents:
            raise DocumentStorageError("STORAGE_KEY_INVALID")
        return path

    def put(self, key: str, data: bytes, expected_sha256: str) -> str:
        _verify(data, expected_sha256)
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            _verify(path.read_bytes(), expected_sha256)
            return key
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            temporary.write_bytes(data)
            _verify(temporary.read_bytes(), expected_sha256)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return key

    def get(self, key: str, expected_sha256: str) -> bytes:
        try:
            data = self._path(key).read_bytes()
        except OSError:
            raise DocumentStorageError("STORAGE_OBJECT_UNAVAILABLE") from None
        _verify(data, expected_sha256)
        return data


class S3DocumentStorage:
    backend_name = "s3"

    def __init__(self, settings: Settings) -> None:
        try:
            import boto3
            from botocore.exceptions import BotoCoreError, ClientError
        except ImportError:
            raise DocumentStorageError("S3_DEPENDENCY_UNAVAILABLE") from None
        self._errors = (BotoCoreError, ClientError)
        self.bucket = settings.document_storage_s3_bucket
        self.prefix = settings.document_storage_s3_prefix.strip("/")
        credentials = {}
        if settings.document_storage_s3_access_key_id:
            credentials["aws_access_key_id"] = settings.document_storage_s3_access_key_id.get_secret_value()
        if settings.document_storage_s3_secret_access_key:
            credentials["aws_secret_access_key"] = settings.document_storage_s3_secret_access_key.get_secret_value()
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.document_storage_s3_endpoint_url or None,
            region_name=settings.document_storage_s3_region or None,
            **credentials,
        )

    def _key(self, key: str) -> str:
        normalized = str(_validate_key(key))
        return f"{self.prefix}/{normalized}" if self.prefix else normalized

    def put(self, key: str, data: bytes, expected_sha256: str) -> str:
        _verify(data, expected_sha256)
        object_key = self._key(key)
        try:
            try:
                existing = self.client.get_object(Bucket=self.bucket, Key=object_key)["Body"].read()
            except self._errors:
                existing = None
            if existing is not None:
                _verify(existing, expected_sha256)
                return key
            self.client.put_object(
                Bucket=self.bucket, Key=object_key, Body=data,
                ContentType="application/pdf", Metadata={"sha256": expected_sha256},
                ServerSideEncryption="AES256",
            )
        except self._errors:
            raise DocumentStorageError("STORAGE_WRITE_FAILED") from None
        return key

    def get(self, key: str, expected_sha256: str) -> bytes:
        try:
            data = self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read()
        except self._errors:
            raise DocumentStorageError("STORAGE_OBJECT_UNAVAILABLE") from None
        _verify(data, expected_sha256)
        return data


def create_document_storage(settings: Settings) -> DocumentStorage:
    if settings.document_storage_backend == "s3":
        return S3DocumentStorage(settings)
    return LocalDocumentStorage(settings.document_storage_local_dir)
