from __future__ import annotations

from datetime import datetime, timezone
import json
import secrets
from xml.sax.saxutils import escape

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


IAM_OPERATIONS = [
    OperationSpec("iam", "CreateUser", "aws-query"),
    OperationSpec("iam", "GetUser", "aws-query"),
    OperationSpec("iam", "ListUsers", "aws-query"),
    OperationSpec("iam", "DeleteUser", "aws-query"),
    OperationSpec("iam", "CreateRole", "aws-query"),
    OperationSpec("iam", "GetRole", "aws-query"),
    OperationSpec("iam", "ListRoles", "aws-query"),
    OperationSpec("iam", "DeleteRole", "aws-query"),
    OperationSpec("iam", "CreateAccessKey", "aws-query"),
    OperationSpec("iam", "DeleteAccessKey", "aws-query"),
    OperationSpec("iam", "PutUserPolicy", "aws-query"),
    OperationSpec("iam", "GetUserPolicy", "aws-query"),
    OperationSpec("iam", "PutRolePolicy", "aws-query"),
    OperationSpec("iam", "GetRolePolicy", "aws-query"),
]


class IAMService:
    """Native Identity and Access Management (IAM) service."""

    def __init__(self, db: Database) -> None:
        self.db = db
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS iam_users (
                    account_id TEXT NOT NULL,
                    user_name TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    arn TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, user_name)
                );
                CREATE TABLE IF NOT EXISTS iam_roles (
                    account_id TEXT NOT NULL,
                    role_name TEXT NOT NULL,
                    role_id TEXT NOT NULL,
                    arn TEXT NOT NULL,
                    assume_role_policy_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, role_name)
                );
                CREATE TABLE IF NOT EXISTS iam_access_keys (
                    access_key_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    user_name TEXT NOT NULL,
                    secret_access_key TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Active',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS iam_inline_policies (
                    account_id TEXT NOT NULL,
                    principal_type TEXT NOT NULL,
                    principal_name TEXT NOT NULL,
                    policy_name TEXT NOT NULL,
                    policy_json TEXT NOT NULL,
                    PRIMARY KEY (account_id, principal_type, principal_name, policy_name)
                );
                """
            )

    def lookup_secret(self, access_key_id: str) -> str | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT secret_access_key FROM iam_access_keys WHERE access_key_id = ? AND status = 'Active'",
                (access_key_id,),
            ).fetchone()
        return row["secret_access_key"] if row else None

    def resolve_principal(self, access_key_id: str) -> tuple[str, str] | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT account_id, user_name FROM iam_access_keys WHERE access_key_id = ? AND status = 'Active'",
                (access_key_id,),
            ).fetchone()
        return (row["account_id"], row["user_name"]) if row else None

    def get_user_policies(self, account_id: str, user_name: str) -> list[dict]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT policy_json FROM iam_inline_policies WHERE account_id = ? AND principal_type = 'user' AND principal_name = ?",
                (account_id, user_name),
            ).fetchall()
        return [json.loads(r["policy_json"]) for r in rows]

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        form = ctx.extra.get("form", {})
        op = ctx.operation
        if op == "CreateUser":
            return self._create_user(ctx, form)
        if op == "GetUser":
            return self._get_user(ctx, form)
        if op == "ListUsers":
            return self._list_users(ctx)
        if op == "DeleteUser":
            return self._delete_user(ctx, form)
        if op == "CreateRole":
            return self._create_role(ctx, form)
        if op == "GetRole":
            return self._get_role(ctx, form)
        if op == "ListRoles":
            return self._list_roles(ctx)
        if op == "DeleteRole":
            return self._delete_role(ctx, form)
        if op == "CreateAccessKey":
            return self._create_access_key(ctx, form)
        if op == "DeleteAccessKey":
            return self._delete_access_key(ctx, form)
        if op == "PutUserPolicy":
            return self._put_policy(ctx, "user", (form.get("UserName") or [""])[0], form)
        if op == "GetUserPolicy":
            return self._get_policy(ctx, "user", (form.get("UserName") or [""])[0], form)
        if op == "PutRolePolicy":
            return self._put_policy(ctx, "role", (form.get("RoleName") or [""])[0], form)
        if op == "GetRolePolicy":
            return self._get_policy(ctx, "role", (form.get("RoleName") or [""])[0], form)
        raise AWSError("InvalidAction", f"Unsupported IAM operation: {op}", 400, "aws-query")

    def _xml(self, op: str, inner: str, request_id: str) -> tuple[int, dict[str, str], bytes]:
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<{op}Response xmlns="https://iam.amazonaws.com/doc/2010-05-08/">'
            f"<{op}Result>{inner}</{op}Result>"
            f"<ResponseMetadata><RequestId>{escape(request_id)}</RequestId></ResponseMetadata>"
            f"</{op}Response>"
        )
        return 200, {"Content-Type": "text/xml; charset=utf-8"}, body.encode("utf-8")

    def _create_user(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("UserName") or [""])[0]
        uid = "AIDA" + secrets.token_hex(8).upper()
        arn = f"arn:aws:iam::{ctx.account_id}:user/{name}"
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM iam_users WHERE account_id=? AND user_name=?", (ctx.account_id, name)).fetchone():
                raise AWSError("EntityAlreadyExists", f"User {name} already exists", 409, "aws-query")
            conn.execute(
                "INSERT INTO iam_users (account_id, user_name, user_id, arn, created_at) VALUES (?, ?, ?, ?, ?)",
                (ctx.account_id, name, uid, arn, now),
            )
        return self._xml(
            "CreateUser",
            f"<User><Path>/</Path><UserName>{escape(name)}</UserName><UserId>{uid}</UserId><Arn>{escape(arn)}</Arn><CreateDate>{now}</CreateDate></User>",
            ctx.request_id,
        )

    def _get_user(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("UserName") or [""])[0]
        with self.db.transaction() as conn:
            r = conn.execute("SELECT * FROM iam_users WHERE account_id=? AND user_name=?", (ctx.account_id, name)).fetchone()
        if not r:
            raise AWSError("NoSuchEntity", f"User {name} not found", 404, "aws-query")
        return self._xml(
            "GetUser",
            f"<User><Path>/</Path><UserName>{escape(r['user_name'])}</UserName><UserId>{r['user_id']}</UserId><Arn>{escape(r['arn'])}</Arn><CreateDate>{r['created_at']}</CreateDate></User>",
            ctx.request_id,
        )

    def _list_users(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM iam_users WHERE account_id=? ORDER BY user_name", (ctx.account_id,)).fetchall()
        members = "".join(
            f"<member><Path>/</Path><UserName>{escape(r['user_name'])}</UserName><UserId>{r['user_id']}</UserId><Arn>{escape(r['arn'])}</Arn><CreateDate>{r['created_at']}</CreateDate></member>"
            for r in rows
        )
        return self._xml("ListUsers", f"<Users>{members}</Users><IsTruncated>false</IsTruncated>", ctx.request_id)

    def _delete_user(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("UserName") or [""])[0]
        with self.db.transaction() as conn:
            cur = conn.execute("DELETE FROM iam_users WHERE account_id=? AND user_name=?", (ctx.account_id, name))
            if cur.rowcount == 0:
                raise AWSError("NoSuchEntity", f"User {name} not found", 404, "aws-query")
        return self._xml("DeleteUser", "", ctx.request_id)

    def _create_role(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("RoleName") or [""])[0]
        policy = (form.get("AssumeRolePolicyDocument") or ["{}"])[0]
        rid = "AROA" + secrets.token_hex(8).upper()
        arn = f"arn:aws:iam::{ctx.account_id}:role/{name}"
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM iam_roles WHERE account_id=? AND role_name=?", (ctx.account_id, name)).fetchone():
                raise AWSError("EntityAlreadyExists", f"Role {name} already exists", 409, "aws-query")
            conn.execute(
                "INSERT INTO iam_roles (account_id, role_name, role_id, arn, assume_role_policy_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (ctx.account_id, name, rid, arn, policy, now),
            )
        return self._xml(
            "CreateRole",
            f"<Role><Path>/</Path><RoleName>{escape(name)}</RoleName><RoleId>{rid}</RoleId><Arn>{escape(arn)}</Arn><CreateDate>{now}</CreateDate><AssumeRolePolicyDocument>{escape(policy)}</AssumeRolePolicyDocument></Role>",
            ctx.request_id,
        )

    def _get_role(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("RoleName") or [""])[0]
        with self.db.transaction() as conn:
            r = conn.execute("SELECT * FROM iam_roles WHERE account_id=? AND role_name=?", (ctx.account_id, name)).fetchone()
        if not r:
            raise AWSError("NoSuchEntity", f"Role {name} not found", 404, "aws-query")
        return self._xml(
            "GetRole",
            f"<Role><Path>/</Path><RoleName>{escape(r['role_name'])}</RoleName><RoleId>{r['role_id']}</RoleId><Arn>{escape(r['arn'])}</Arn><CreateDate>{r['created_at']}</CreateDate><AssumeRolePolicyDocument>{escape(r['assume_role_policy_json'])}</AssumeRolePolicyDocument></Role>",
            ctx.request_id,
        )

    def _list_roles(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM iam_roles WHERE account_id=? ORDER BY role_name", (ctx.account_id,)).fetchall()
        members = "".join(
            f"<member><Path>/</Path><RoleName>{escape(r['role_name'])}</RoleName><RoleId>{r['role_id']}</RoleId><Arn>{escape(r['arn'])}</Arn><CreateDate>{r['created_at']}</CreateDate></member>"
            for r in rows
        )
        return self._xml("ListRoles", f"<Roles>{members}</Roles><IsTruncated>false</IsTruncated>", ctx.request_id)

    def _delete_role(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("RoleName") or [""])[0]
        with self.db.transaction() as conn:
            cur = conn.execute("DELETE FROM iam_roles WHERE account_id=? AND role_name=?", (ctx.account_id, name))
            if cur.rowcount == 0:
                raise AWSError("NoSuchEntity", f"Role {name} not found", 404, "aws-query")
        return self._xml("DeleteRole", "", ctx.request_id)

    def _create_access_key(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        user_name = (form.get("UserName") or ["root"])[0]
        ak = "AKIA" + secrets.token_hex(8).upper()
        sk = secrets.token_urlsafe(30)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO iam_access_keys (access_key_id, account_id, user_name, secret_access_key, status, created_at) VALUES (?, ?, ?, ?, 'Active', ?)",
                (ak, ctx.account_id, user_name, sk, now),
            )
        return self._xml(
            "CreateAccessKey",
            f"<AccessKey><UserName>{escape(user_name)}</UserName><AccessKeyId>{ak}</AccessKeyId><Status>Active</Status><SecretAccessKey>{escape(sk)}</SecretAccessKey><CreateDate>{now}</CreateDate></AccessKey>",
            ctx.request_id,
        )

    def _delete_access_key(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        ak = (form.get("AccessKeyId") or [""])[0]
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM iam_access_keys WHERE access_key_id=? AND account_id=?", (ak, ctx.account_id))
        return self._xml("DeleteAccessKey", "", ctx.request_id)

    def _put_policy(self, ctx: RequestContext, ptype: str, pname: str, form: dict) -> tuple[int, dict[str, str], bytes]:
        pol_name = (form.get("PolicyName") or [""])[0]
        pol_doc = (form.get("PolicyDocument") or ["{}"])[0]
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO iam_inline_policies (account_id, principal_type, principal_name, policy_name, policy_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_id, principal_type, principal_name, policy_name) DO UPDATE SET policy_json=excluded.policy_json
                """,
                (ctx.account_id, ptype, pname, pol_name, pol_doc),
            )
        op = "PutUserPolicy" if ptype == "user" else "PutRolePolicy"
        return self._xml(op, "", ctx.request_id)

    def _get_policy(self, ctx: RequestContext, ptype: str, pname: str, form: dict) -> tuple[int, dict[str, str], bytes]:
        pol_name = (form.get("PolicyName") or [""])[0]
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT policy_json FROM iam_inline_policies WHERE account_id=? AND principal_type=? AND principal_name=? AND policy_name=?",
                (ctx.account_id, ptype, pname, pol_name),
            ).fetchone()
        if not r:
            raise AWSError("NoSuchEntity", f"Policy {pol_name} not found", 404, "aws-query")
        op = "GetUserPolicy" if ptype == "user" else "GetRolePolicy"
        tag = "UserName" if ptype == "user" else "RoleName"
        return self._xml(
            op,
            f"<{tag}>{escape(pname)}</{tag}><PolicyName>{escape(pol_name)}</PolicyName><PolicyDocument>{escape(r['policy_json'])}</PolicyDocument>",
            ctx.request_id,
        )

