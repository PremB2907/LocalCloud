from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile


class BlobStore:
    """Atomic filesystem blob store with path-traversal protection."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, account_id: str, bucket: str, key: str) -> Path:
        if not account_id or "/" in account_id or "\\" in account_id or ".." in account_id:
            raise ValueError("Invalid account_id")
        if not bucket or "/" in bucket or "\\" in bucket or ".." in bucket:
            raise ValueError("Invalid bucket name")
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        target = (self.root / account_id / bucket / digest[:2] / digest).resolve()
        if not str(target).startswith(str(self.root) + os.sep):
            raise ValueError("Path traversal detected")
        return target

    def put(self, account_id: str, bucket: str, key: str, data: bytes) -> tuple[str, str]:
        target = self._safe_path(account_id, bucket, key)
        target.parent.mkdir(parents=True, exist_ok=True)
        etag = hashlib.md5(data).hexdigest()
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return str(target), etag

    def get(self, blob_path: str) -> bytes:
        p = Path(blob_path).resolve()
        if p.is_symlink() or not str(p).startswith(str(self.root) + os.sep):
            raise ValueError("Unsafe blob path")
        return p.read_bytes()

    def delete(self, blob_path: str) -> None:
        p = Path(blob_path).resolve()
        if p.is_symlink() or not str(p).startswith(str(self.root) + os.sep):
            raise ValueError("Unsafe blob path")
        if p.exists():
            p.unlink()

