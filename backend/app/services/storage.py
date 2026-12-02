"""Content-addressed document storage. Keys are generated from the SHA-256 of the
content (never from user-supplied names), which prevents path traversal. The class
is the seam for swapping in S3/GCS/Azure Blob in production."""
from __future__ import annotations

import hashlib
from pathlib import Path

from ..config import get_settings

EXT = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "message/rfc822": ".eml"}


class LocalStorage:
    def __init__(self, root: str | None = None):
        self.root = Path(root or get_settings().storage_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, data: bytes, mime: str) -> tuple[str, str]:
        sha = hashlib.sha256(data).hexdigest()
        key = f"{sha[:2]}/{sha}{EXT.get(mime, '.bin')}"
        path = self._path(key)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        return key, sha

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise ValueError("Invalid storage key")
        return p

    def path(self, key: str) -> Path:
        return self._path(key)


_storage: LocalStorage | None = None


def storage() -> LocalStorage:
    global _storage
    if _storage is None:
        _storage = LocalStorage()
    return _storage


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
