from __future__ import annotations

import base64
import json
import secrets
import time
import uuid

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


SECRETSMANAGER_OPERATIONS = [
    OperationSpec("secretsmanager", "CreateSecret", "aws-json-1.1"),
    OperationSpec("secretsmanager", "DescribeSecret", "aws-json-1.1"),
    OperationSpec("secretsmanager", "ListSecrets", "aws-json-1.1"),
    OperationSpec("secretsmanager", "GetSecretValue", "aws-json-1.1"),
    OperationSpec("secretsmanager", "PutSecretValue", "aws-json-1.1"),
    OperationSpec("secretsmanager", "DeleteSecret", "aws-json-1.1"),
    OperationSpec("secretsmanager", "RestoreSecret", "aws-json-1.1"),
]


class SecretsManagerService:
    """Native Secrets Manager with KMS-backed encrypted storage."""

    def __init__(self, db: Database, kms=None) -> None:
        self.db = db
        self.kms = kms
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sm_secrets (
                    arn TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    deleted_at REAL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sm_versions (
                    version_id TEXT PRIMARY KEY,
                    secret_arn TEXT NOT NULL,
                    secret_string TEXT NOT NULL,
                    stages_json TEXT NOT NULL DEFAULT '["AWSCURRENT"]',
                    created_at REAL NOT NULL
                );
                """
            )

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        op = ctx.operation
        if op == "CreateSecret":
            res = self._create_secret(ctx, payload)
        elif op == "DescribeSecret":
            res = self._describe_secret(ctx, payload)
        elif op == "ListSecrets":
            res = self._list_secrets(ctx)
        elif op == "GetSecretValue":
            res = self._get_secret_value(ctx, payload)
        elif op == "PutSecretValue":
            res = self._put_secret_value(ctx, payload)
        elif op == "DeleteSecret":
            res = self._delete_secret(ctx, payload)
        elif op == "RestoreSecret":
            res = self._restore_secret(ctx, payload)
        else:
            raise AWSError("InvalidAction", f"Unsupported SecretsManager operation: {op}", 400, "aws-json-1.1")
        return 200, {"Content-Type": "application/x-amz-json-1.1"}, json.dumps(res).encode("utf-8")

    def _find_secret(self, ctx: RequestContext, sid: str):
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM sm_secrets WHERE (arn=? OR name=?) AND account_id=? AND region=?",
                (sid, sid, ctx.account_id, ctx.region),
            ).fetchone()
        if not r:
            raise AWSError("ResourceNotFoundException", f"Secret {sid} not found", 400, "aws-json-1.1")
        return r

    def _encrypt_val(self, ctx: RequestContext, plaintext: str) -> str:
        if not self.kms or not plaintext:
            return plaintext
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT key_id FROM kms_keys WHERE account_id=? AND region=? AND description='secretsmanager-default' LIMIT 1",
                (ctx.account_id, ctx.region),
            ).fetchone()
        if row:
            kid = row["key_id"]
        else:
            kid = self.kms._create_key(ctx, {"Description": "secretsmanager-default"})["KeyMetadata"]["KeyId"]
        enc = self.kms._encrypt(ctx, {"KeyId": kid, "Plaintext": base64.b64encode(plaintext.encode("utf-8")).decode("ascii")})
        return "kms:" + enc["CiphertextBlob"]

    def _decrypt_val(self, ctx: RequestContext, stored: str) -> str:
        if not self.kms or not stored.startswith("kms:"):
            return stored
        dec = self.kms._decrypt(ctx, {"CiphertextBlob": stored[4:]})
        return base64.b64decode(dec["Plaintext"]).decode("utf-8")

    def _create_secret(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["Name"]
        arn = f"arn:aws:secretsmanager:{ctx.region}:{ctx.account_id}:secret:{name}-{secrets.token_hex(3)}"
        vid = str(uuid.uuid4())
        now = time.time()
        val = payload.get("SecretString", "")
        with self.db.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM sm_secrets WHERE name=? AND account_id=? AND region=?",
                (name, ctx.account_id, ctx.region),
            ).fetchone():
                raise AWSError("ResourceExistsException", f"Secret {name} already exists", 400, "aws-json-1.1")
            conn.execute(
                "INSERT INTO sm_secrets (arn, account_id, region, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (arn, ctx.account_id, ctx.region, name, payload.get("Description", ""), now),
            )
            if val:
                stored_val = self._encrypt_val(ctx, val)
                conn.execute(
                    "INSERT INTO sm_versions (version_id, secret_arn, secret_string, stages_json, created_at) VALUES (?, ?, ?, ?, ?)",
                    (vid, arn, stored_val, json.dumps(["AWSCURRENT"]), now),
                )
        return {"ARN": arn, "Name": name, "VersionId": vid}

    def _describe_secret(self, ctx: RequestContext, payload: dict) -> dict:
        r = self._find_secret(ctx, payload["SecretId"])
        return {"ARN": r["arn"], "Name": r["name"], "Description": r["description"], "CreatedDate": r["created_at"]}

    def _list_secrets(self, ctx: RequestContext) -> dict:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT arn, name, description, created_at FROM sm_secrets WHERE account_id=? AND region=? AND deleted_at IS NULL",
                (ctx.account_id, ctx.region),
            ).fetchall()
        return {"SecretList": [{"ARN": r["arn"], "Name": r["name"], "Description": r["description"]} for r in rows]}

    def _get_secret_value(self, ctx: RequestContext, payload: dict) -> dict:
        r = self._find_secret(ctx, payload["SecretId"])
        if r["deleted_at"] is not None:
            raise AWSError("InvalidRequestException", "Secret is scheduled for deletion", 400, "aws-json-1.1")
        with self.db.transaction() as conn:
            v = conn.execute(
                "SELECT * FROM sm_versions WHERE secret_arn=? ORDER BY created_at DESC LIMIT 1",
                (r["arn"],),
            ).fetchone()
        if not v:
            raise AWSError("ResourceNotFoundException", "No secret value", 400, "aws-json-1.1")
        return {
            "ARN": r["arn"],
            "Name": r["name"],
            "VersionId": v["version_id"],
            "SecretString": self._decrypt_val(ctx, v["secret_string"]),
            "VersionStages": json.loads(v["stages_json"]),
        }

    def _put_secret_value(self, ctx: RequestContext, payload: dict) -> dict:
        r = self._find_secret(ctx, payload["SecretId"])
        vid = str(uuid.uuid4())
        now = time.time()
        with self.db.transaction() as conn:
            stored_val = self._encrypt_val(ctx, payload.get("SecretString", ""))
            conn.execute(
                "INSERT INTO sm_versions (version_id, secret_arn, secret_string, stages_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (vid, r["arn"], stored_val, json.dumps(["AWSCURRENT"]), now),
            )
        return {"ARN": r["arn"], "Name": r["name"], "VersionId": vid, "VersionStages": ["AWSCURRENT"]}

    def _delete_secret(self, ctx: RequestContext, payload: dict) -> dict:
        r = self._find_secret(ctx, payload["SecretId"])
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute("UPDATE sm_secrets SET deleted_at=? WHERE arn=?", (now, r["arn"]))
        return {"ARN": r["arn"], "Name": r["name"], "DeletionDate": now}

    def _restore_secret(self, ctx: RequestContext, payload: dict) -> dict:
        r = self._find_secret(ctx, payload["SecretId"])
        with self.db.transaction() as conn:
            conn.execute("UPDATE sm_secrets SET deleted_at=NULL WHERE arn=?", (r["arn"],))
        return {"ARN": r["arn"], "Name": r["name"]}

