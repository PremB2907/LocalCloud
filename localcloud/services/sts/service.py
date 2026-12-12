from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import secrets
import time
from xml.sax.saxutils import escape

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


STS_OPERATIONS = [
    OperationSpec("sts", "GetCallerIdentity", "aws-query"),
    OperationSpec("sts", "AssumeRole", "aws-query"),
    OperationSpec("sts", "GetSessionToken", "aws-query"),
]


class STSService:
    """Native AWS Security Token Service (STS) with persistent temporary sessions."""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db
        if self.db is not None:
            with self.db.transaction() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS sts_sessions (
                        access_key_id TEXT PRIMARY KEY,
                        secret_access_key TEXT NOT NULL,
                        session_token TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        principal_arn TEXT NOT NULL,
                        role_arn TEXT DEFAULT '',
                        session_policy_json TEXT DEFAULT '',
                        created_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        status TEXT NOT NULL DEFAULT 'Active'
                    );
                    """
                )

    def lookup_session(self, access_key_id: str) -> dict | None:
        if self.db is None:
            return None
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM sts_sessions WHERE access_key_id = ? AND status = 'Active'",
                (access_key_id,),
            ).fetchone()
        return dict(row) if row else None

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        op = ctx.operation
        if op == "GetCallerIdentity":
            return self._get_caller_identity(ctx)
        if op == "AssumeRole":
            return self._assume_role(ctx)
        if op == "GetSessionToken":
            return self._get_session_token(ctx)
        raise AWSError("InvalidAction", f"Unsupported STS operation: {op}", status_code=400, protocol="aws-query")

    def _get_caller_identity(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        arn = ctx.extra.get("principal_arn") or f"arn:aws:iam::{ctx.account_id}:root"
        user_id = f"AIDA{ctx.account_id}"
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
            "<GetCallerIdentityResult>"
            f"<Arn>{escape(arn)}</Arn>"
            f"<UserId>{escape(user_id)}</UserId>"
            f"<Account>{escape(ctx.account_id)}</Account>"
            "</GetCallerIdentityResult>"
            f"<ResponseMetadata><RequestId>{escape(ctx.request_id)}</RequestId></ResponseMetadata>"
            "</GetCallerIdentityResponse>"
        )
        return 200, {"Content-Type": "text/xml; charset=utf-8"}, xml.encode("utf-8")

    def _assume_role(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        form = ctx.extra.get("form", {})
        role_arn = (form.get("RoleArn") or [""])[0]
        session_name = (form.get("RoleSessionName") or ["localcloud-session"])[0]
        duration = int((form.get("DurationSeconds") or ["3600"])[0])
        policy_doc = (form.get("Policy") or [""])[0]
        if not role_arn:
            raise AWSError("ValidationError", "RoleArn is required", status_code=400, protocol="aws-query")
        if duration < 900 or duration > 43200:
            raise AWSError("ValidationError", "DurationSeconds must be between 900 and 43200", status_code=400, protocol="aws-query")

        if self.db is not None:
            role_name = role_arn.split("/")[-1]
            with self.db.transaction() as conn:
                r = conn.execute(
                    "SELECT assume_role_policy_json FROM iam_roles WHERE account_id=? AND role_name=?",
                    (ctx.account_id, role_name),
                ).fetchone()
                if not r:
                    raise AWSError("NoSuchEntity", f"Role not found: {role_arn}", status_code=404, protocol="aws-query")
                trust = json.loads(r["assume_role_policy_json"] or "{}")
                stmts = trust.get("Statement", [])
                if stmts:
                    allowed = any(s.get("Effect") == "Allow" for s in stmts)
                    denied = any(s.get("Effect") == "Deny" for s in stmts)
                    if denied or not allowed:
                        raise AWSError("AccessDenied", f"Not authorized to assume role {role_arn}", status_code=403, protocol="aws-query")

        now_ts = time.time()
        exp_ts = now_ts + duration
        exp = datetime.fromtimestamp(exp_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ak = "ASIA" + secrets.token_hex(8).upper()
        sk = secrets.token_urlsafe(30)
        token = secrets.token_urlsafe(48)
        assumed_arn = f"arn:aws:sts::{ctx.account_id}:assumed-role/{role_arn.split('/')[-1]}/{session_name}"

        if self.db is not None:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO sts_sessions
                    (access_key_id, secret_access_key, session_token, account_id, principal_arn, role_arn, session_policy_json, created_at, expires_at, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active')
                    """,
                    (ak, sk, token, ctx.account_id, assumed_arn, role_arn, policy_doc, now_ts, exp_ts),
                )

        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
            "<AssumeRoleResult>"
            "<Credentials>"
            f"<AccessKeyId>{escape(ak)}</AccessKeyId>"
            f"<SecretAccessKey>{escape(sk)}</SecretAccessKey>"
            f"<SessionToken>{escape(token)}</SessionToken>"
            f"<Expiration>{exp}</Expiration>"
            "</Credentials>"
            "<AssumedRoleUser>"
            f"<AssumedRoleId>AROA{ctx.account_id}:{escape(session_name)}</AssumedRoleId>"
            f"<Arn>{escape(assumed_arn)}</Arn>"
            "</AssumedRoleUser>"
            "</AssumeRoleResult>"
            f"<ResponseMetadata><RequestId>{escape(ctx.request_id)}</RequestId></ResponseMetadata>"
            "</AssumeRoleResponse>"
        )
        return 200, {"Content-Type": "text/xml; charset=utf-8"}, xml.encode("utf-8")

    def _get_session_token(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        form = ctx.extra.get("form", {})
        duration = int((form.get("DurationSeconds") or ["43200"])[0])
        now_ts = time.time()
        exp_ts = now_ts + duration
        exp = datetime.fromtimestamp(exp_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ak = "ASIA" + secrets.token_hex(8).upper()
        sk = secrets.token_urlsafe(30)
        token = secrets.token_urlsafe(48)
        principal_arn = ctx.extra.get("principal_arn") or f"arn:aws:iam::{ctx.account_id}:root"

        if self.db is not None:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO sts_sessions
                    (access_key_id, secret_access_key, session_token, account_id, principal_arn, role_arn, session_policy_json, created_at, expires_at, status)
                    VALUES (?, ?, ?, ?, ?, '', '', ?, ?, 'Active')
                    """,
                    (ak, sk, token, ctx.account_id, principal_arn, now_ts, exp_ts),
                )

        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<GetSessionTokenResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
            "<GetSessionTokenResult>"
            "<Credentials>"
            f"<AccessKeyId>{escape(ak)}</AccessKeyId>"
            f"<SecretAccessKey>{escape(sk)}</SecretAccessKey>"
            f"<SessionToken>{escape(token)}</SessionToken>"
            f"<Expiration>{exp}</Expiration>"
            "</Credentials>"
            "</GetSessionTokenResult>"
            f"<ResponseMetadata><RequestId>{escape(ctx.request_id)}</RequestId></ResponseMetadata>"
            "</GetSessionTokenResponse>"
        )
        return 200, {"Content-Type": "text/xml; charset=utf-8"}, xml.encode("utf-8")
