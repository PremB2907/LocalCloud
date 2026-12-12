from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import secrets
import time
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


KMS_OPERATIONS = [
    OperationSpec("kms", "CreateKey", "aws-json-1.1"),
    OperationSpec("kms", "DescribeKey", "aws-json-1.1"),
    OperationSpec("kms", "ListKeys", "aws-json-1.1"),
    OperationSpec("kms", "EnableKey", "aws-json-1.1"),
    OperationSpec("kms", "DisableKey", "aws-json-1.1"),
    OperationSpec("kms", "Encrypt", "aws-json-1.1"),
    OperationSpec("kms", "Decrypt", "aws-json-1.1"),
    OperationSpec("kms", "GenerateDataKey", "aws-json-1.1"),
]


class KMSService:
    """Native Key Management Service (KMS) with local master-key wrapping."""

    def __init__(self, db: Database, master_key_path: str | Path | None = None) -> None:
        self.db = db
        self.master_key_path = Path(master_key_path) if master_key_path else (self.db.db_path.parent / "kms_master.key")
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kms_keys (
                    key_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    arn TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    key_material BLOB NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    key_state TEXT NOT NULL DEFAULT 'Enabled',
                    created_at REAL NOT NULL
                );
                """
            )
        self._master_key = self._load_or_init_master_key()

    def _load_or_init_master_key(self) -> bytes:
        if self.master_key_path.exists():
            return base64.b64decode(self.master_key_path.read_bytes().strip())
        with self.db.transaction() as conn:
            existing = conn.execute("SELECT COUNT(*) AS c FROM kms_keys").fetchone()["c"]
        if existing > 0:
            raise RuntimeError("LocalCloud KMS master key is missing while encrypted keys exist in database; refusing to regenerate.")
        key = secrets.token_bytes(32)
        self.master_key_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.master_key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(base64.b64encode(key))
        return key

    def _wrap_key(self, raw_key: bytes, key_id: str) -> bytes:
        nonce = secrets.token_bytes(12)
        ct = AESGCM(self._master_key).encrypt(nonce, raw_key, key_id.encode("utf-8"))
        return b"mk1:" + nonce + ct

    def _unwrap_key(self, stored: bytes, key_id: str) -> bytes:
        if stored.startswith(b"mk1:"):
            rest = stored[4:]
            nonce, ct = rest[:12], rest[12:]
            return AESGCM(self._master_key).decrypt(nonce, ct, key_id.encode("utf-8"))
        return stored

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        op = ctx.operation
        if op == "CreateKey":
            res = self._create_key(ctx, payload)
        elif op == "DescribeKey":
            res = self._describe_key(ctx, payload)
        elif op == "ListKeys":
            res = self._list_keys(ctx)
        elif op == "EnableKey":
            res = self._set_enabled(ctx, payload, True)
        elif op == "DisableKey":
            res = self._set_enabled(ctx, payload, False)
        elif op == "Encrypt":
            res = self._encrypt(ctx, payload)
        elif op == "Decrypt":
            res = self._decrypt(ctx, payload)
        elif op == "GenerateDataKey":
            res = self._generate_data_key(ctx, payload)
        else:
            raise AWSError("InvalidAction", f"Unsupported KMS operation: {op}", 400, "aws-json-1.1")
        return 200, {"Content-Type": "application/x-amz-json-1.1"}, json.dumps(res).encode("utf-8")

    def _get_key(self, account_id: str, region: str, key_id: str):
        kid = key_id.split("/")[-1]
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM kms_keys WHERE (key_id=? OR arn=?) AND account_id=? AND region=?",
                (kid, key_id, account_id, region),
            ).fetchone()
        if not r:
            raise AWSError("NotFoundException", f"Key {key_id} not found", 400, "aws-json-1.1")
        return r

    def _create_key(self, ctx: RequestContext, payload: dict) -> dict:
        kid = str(uuid.uuid4())
        arn = f"arn:aws:kms:{ctx.region}:{ctx.account_id}:key/{kid}"
        mat = self._wrap_key(secrets.token_bytes(32), kid)
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO kms_keys (key_id, account_id, region, arn, description, key_material, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (kid, ctx.account_id, ctx.region, arn, payload.get("Description", ""), mat, now),
            )
        return {
            "KeyMetadata": {
                "AWSAccountId": ctx.account_id,
                "KeyId": kid,
                "Arn": arn,
                "CreationDate": now,
                "Enabled": True,
                "KeyState": "Enabled",
                "KeyUsage": "ENCRYPT_DECRYPT",
            }
        }

    def _describe_key(self, ctx: RequestContext, payload: dict) -> dict:
        r = self._get_key(ctx.account_id, ctx.region, payload["KeyId"])
        return {
            "KeyMetadata": {
                "AWSAccountId": r["account_id"],
                "KeyId": r["key_id"],
                "Arn": r["arn"],
                "CreationDate": r["created_at"],
                "Enabled": bool(r["enabled"]),
                "KeyState": r["key_state"],
            }
        }

    def _list_keys(self, ctx: RequestContext) -> dict:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT key_id, arn FROM kms_keys WHERE account_id=? AND region=?", (ctx.account_id, ctx.region)).fetchall()
        return {"Keys": [{"KeyId": r["key_id"], "KeyArn": r["arn"]} for r in rows], "Truncated": False}

    def _set_enabled(self, ctx: RequestContext, payload: dict, enabled: bool) -> dict:
        r = self._get_key(ctx.account_id, ctx.region, payload["KeyId"])
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE kms_keys SET enabled=?, key_state=? WHERE key_id=?",
                (1 if enabled else 0, "Enabled" if enabled else "Disabled", r["key_id"]),
            )
        return {}

    def _encrypt(self, ctx: RequestContext, payload: dict) -> dict:
        r = self._get_key(ctx.account_id, ctx.region, payload["KeyId"])
        if not r["enabled"]:
            raise AWSError("DisabledException", f"Key {r['key_id']} is disabled", 400, "aws-json-1.1")
        pt = base64.b64decode(payload["Plaintext"])
        aad = json.dumps(payload.get("EncryptionContext") or {}, sort_keys=True).encode("utf-8")
        nonce = secrets.token_bytes(12)
        raw_key = self._unwrap_key(r["key_material"], r["key_id"])
        ct = AESGCM(raw_key).encrypt(nonce, pt, aad)
        blob = b"v1:" + r["key_id"].encode("utf-8") + b":" + nonce + ct
        return {"CiphertextBlob": base64.b64encode(blob).decode("ascii"), "KeyId": r["arn"]}

    def _decrypt(self, ctx: RequestContext, payload: dict) -> dict:
        raw = base64.b64decode(payload["CiphertextBlob"])
        if not raw.startswith(b"v1:"):
            raise AWSError("InvalidCiphertextException", "Unsupported ciphertext version", 400, "aws-json-1.1")
        _, kid_bytes, rest = raw.split(b":", 2)
        kid = kid_bytes.decode("utf-8")
        if "KeyId" in payload and payload["KeyId"]:
            expected_kid = payload["KeyId"].split("/")[-1]
            if expected_kid != kid:
                raise AWSError("IncorrectKeyException", "KeyId does not match ciphertext key", 400, "aws-json-1.1")
        r = self._get_key(ctx.account_id, ctx.region, kid)
        if not r["enabled"]:
            raise AWSError("DisabledException", f"Key {r['key_id']} is disabled", 400, "aws-json-1.1")
        aad = json.dumps(payload.get("EncryptionContext") or {}, sort_keys=True).encode("utf-8")
        nonce, ct = rest[:12], rest[12:]
        try:
            raw_key = self._unwrap_key(r["key_material"], r["key_id"])
            pt = AESGCM(raw_key).decrypt(nonce, ct, aad)
        except Exception:
            raise AWSError("InvalidCiphertextException", "Ciphertext integrity check failed", 400, "aws-json-1.1")
        return {"KeyId": r["arn"], "Plaintext": base64.b64encode(pt).decode("ascii")}

    def _generate_data_key(self, ctx: RequestContext, payload: dict) -> dict:
        pt_key = secrets.token_bytes(32)
        enc = self._encrypt(
            ctx,
            {
                "KeyId": payload["KeyId"],
                "Plaintext": base64.b64encode(pt_key).decode("ascii"),
                "EncryptionContext": payload.get("EncryptionContext") or {},
            },
        )
        return {
            "KeyId": enc["KeyId"],
            "Plaintext": base64.b64encode(pt_key).decode("ascii"),
            "CiphertextBlob": enc["CiphertextBlob"],
        }

