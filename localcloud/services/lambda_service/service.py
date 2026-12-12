from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database
from localcloud.runtime.lambda_runtime import LambdaRuntimeProvider
from localcloud.services.logs.service import CloudWatchLogsService


LAMBDA_OPERATIONS = [
    OperationSpec("lambda", "CreateFunction", "rest-json"),
    OperationSpec("lambda", "GetFunction", "rest-json"),
    OperationSpec("lambda", "GetFunctionConfiguration", "rest-json"),
    OperationSpec("lambda", "ListFunctions", "rest-json"),
    OperationSpec("lambda", "UpdateFunctionCode", "rest-json"),
    OperationSpec("lambda", "UpdateFunctionConfiguration", "rest-json"),
    OperationSpec("lambda", "Invoke", "rest-json"),
    OperationSpec("lambda", "DeleteFunction", "rest-json"),
    OperationSpec("lambda", "AddPermission", "rest-json"),
    OperationSpec("lambda", "GetPolicy", "rest-json"),
    OperationSpec("lambda", "RemovePermission", "rest-json"),
]

MAX_UNZIPPED_BYTES = 50 * 1024 * 1024


def safe_extract_zip(zip_bytes: bytes, dest_dir: Path) -> None:
    """Safely extract a ZIP archive, preventing path traversal, symlinks, and zip bombs."""
    total_size = 0
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            # Reject symlinks (unix mode 0120000)
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise AWSError("InvalidParameterValueException", "Symlinks are not permitted in deployment package", 400, "rest-json")
            total_size += info.file_size
            if total_size > MAX_UNZIPPED_BYTES:
                raise AWSError("InvalidParameterValueException", "Deployment package exceeds maximum uncompressed size", 400, "rest-json")
            target = (dest_resolved / info.filename).resolve()
            if not str(target).startswith(str(dest_resolved) + os.sep):
                raise AWSError("InvalidParameterValueException", f"Unsafe path in ZIP: {info.filename}", 400, "rest-json")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                dst.write(src.read())
            os.chmod(target, 0o644)


class LambdaService:
    """Native Lambda function execution engine with isolated subprocess workers."""

    def __init__(self, db: Database, logs: CloudWatchLogsService | None = None, runtime_provider: LambdaRuntimeProvider | None = None) -> None:
        self.db = db
        self.logs = logs
        mode = os.environ.get("LOCALCLOUD_LAMBDA_RUNTIME", "docker")
        self.runtime_provider = runtime_provider or LambdaRuntimeProvider(mode=mode)
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS lambda_functions (
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    name TEXT NOT NULL,
                    arn TEXT NOT NULL,
                    runtime TEXT NOT NULL,
                    role TEXT NOT NULL,
                    handler TEXT NOT NULL,
                    timeout INTEGER NOT NULL DEFAULT 3,
                    memory_size INTEGER NOT NULL DEFAULT 128,
                    env_json TEXT NOT NULL DEFAULT '{}',
                    code_zip BLOB NOT NULL,
                    code_sha256 TEXT NOT NULL,
                    last_modified TEXT NOT NULL,
                    PRIMARY KEY (account_id, region, name)
                );
                CREATE TABLE IF NOT EXISTS lambda_policies (
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    function_name TEXT NOT NULL,
                    statement_id TEXT NOT NULL,
                    statement_json TEXT NOT NULL,
                    PRIMARY KEY (account_id, region, function_name, statement_id)
                );
                """
            )

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        parts = [p for p in ctx.path.split("/") if p]
        # /2015-03-31/functions
        if len(parts) == 2 and parts[1] == "functions":
            if ctx.method == "POST":
                return self._create_function(ctx)
            if ctx.method == "GET":
                return self._list_functions(ctx)

        # /2015-03-31/functions/{name}
        if len(parts) == 3 and parts[1] == "functions":
            name = parts[2]
            if ctx.method == "GET":
                return self._get_function(ctx, name)
            if ctx.method == "DELETE":
                return self._delete_function(ctx, name)

        # /2015-03-31/functions/{name}/configuration
        if len(parts) == 4 and parts[1] == "functions" and parts[3] == "configuration":
            name = parts[2]
            if ctx.method == "GET":
                return self._get_configuration(ctx, name)
            if ctx.method == "PUT":
                return self._update_configuration(ctx, name)

        # /2015-03-31/functions/{name}/code
        if len(parts) == 4 and parts[1] == "functions" and parts[3] == "code" and ctx.method == "PUT":
            return self._update_code(ctx, parts[2])

        # /2015-03-31/functions/{name}/invocations
        if len(parts) == 4 and parts[1] == "functions" and parts[3] == "invocations" and ctx.method == "POST":
            return self._invoke(ctx, parts[2])

        # /2015-03-31/functions/{name}/policy (AddPermission / GetPolicy)
        if len(parts) == 4 and parts[1] == "functions" and parts[3] == "policy":
            if ctx.method == "POST":
                return self._add_permission(ctx, parts[2])
            if ctx.method == "GET":
                return self._get_policy(ctx, parts[2])

        # /2015-03-31/functions/{name}/policy/{sid} (RemovePermission)
        if len(parts) == 5 and parts[1] == "functions" and parts[3] == "policy" and ctx.method == "DELETE":
            return self._remove_permission(ctx, parts[2], parts[4])

        raise AWSError("UnknownOperationException", f"Unsupported Lambda path: {ctx.method} {ctx.path}", 404, "rest-json")

    def _fn_config(self, r) -> dict:
        return {
            "FunctionName": r["name"],
            "FunctionArn": r["arn"],
            "Runtime": r["runtime"],
            "Role": r["role"],
            "Handler": r["handler"],
            "CodeSize": len(r["code_zip"]),
            "Timeout": r["timeout"],
            "MemorySize": r["memory_size"],
            "LastModified": r["last_modified"],
            "CodeSha256": r["code_sha256"],
            "Version": "$LATEST",
            "State": "Active",
            "Environment": {"Variables": json.loads(r["env_json"])},
        }

    def _create_function(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        name = payload["FunctionName"]
        arn = f"arn:aws:lambda:{ctx.region}:{ctx.account_id}:function:{name}"
        zip_bytes = base64.b64decode(payload["Code"]["ZipFile"])
        sha = base64.b64encode(hashlib.sha256(zip_bytes).digest()).decode("ascii")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")
        env = payload.get("Environment", {}).get("Variables", {})

        with self.db.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone():
                raise AWSError("ResourceConflictException", f"Function already exists: {name}", 409, "rest-json")
            conn.execute(
                """
                INSERT INTO lambda_functions
                (account_id, region, name, arn, runtime, role, handler, timeout, memory_size, env_json, code_zip, code_sha256, last_modified)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ctx.account_id,
                    ctx.region,
                    name,
                    arn,
                    payload.get("Runtime", "python3.12"),
                    payload.get("Role", ""),
                    payload["Handler"],
                    int(payload.get("Timeout", 3)),
                    int(payload.get("MemorySize", 128)),
                    json.dumps(env),
                    zip_bytes,
                    sha,
                    now,
                ),
            )
            r = conn.execute(
                "SELECT * FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        return 201, {"Content-Type": "application/json"}, json.dumps(self._fn_config(r)).encode("utf-8")

    def _list_functions(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM lambda_functions WHERE account_id=? AND region=? ORDER BY name",
                (ctx.account_id, ctx.region),
            ).fetchall()
        return 200, {"Content-Type": "application/json"}, json.dumps({"Functions": [self._fn_config(r) for r in rows]}).encode("utf-8")

    def _get_function(self, ctx: RequestContext, name: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        if not r:
            raise AWSError("ResourceNotFoundException", f"Function not found: {name}", 404, "rest-json")
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"Configuration": self._fn_config(r), "Code": {"RepositoryType": "LocalCloud"}}
        ).encode("utf-8")

    def _get_configuration(self, ctx: RequestContext, name: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        if not r:
            raise AWSError("ResourceNotFoundException", f"Function not found: {name}", 404, "rest-json")
        return 200, {"Content-Type": "application/json"}, json.dumps(self._fn_config(r)).encode("utf-8")

    def _update_configuration(self, ctx: RequestContext, name: str) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if not r:
                raise AWSError("ResourceNotFoundException", f"Function not found: {name}", 404, "rest-json")
            timeout = int(payload.get("Timeout", r["timeout"]))
            mem = int(payload.get("MemorySize", r["memory_size"]))
            handler = payload.get("Handler", r["handler"])
            env = json.dumps(payload.get("Environment", {}).get("Variables", json.loads(r["env_json"])))
            conn.execute(
                "UPDATE lambda_functions SET timeout=?, memory_size=?, handler=?, env_json=? WHERE account_id=? AND region=? AND name=?",
                (timeout, mem, handler, env, ctx.account_id, ctx.region, name),
            )
            r = conn.execute(
                "SELECT * FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        return 200, {"Content-Type": "application/json"}, json.dumps(self._fn_config(r)).encode("utf-8")

    def _update_code(self, ctx: RequestContext, name: str) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        zip_bytes = base64.b64decode(payload["ZipFile"])
        sha = base64.b64encode(hashlib.sha256(zip_bytes).digest()).decode("ascii")
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE lambda_functions SET code_zip=?, code_sha256=? WHERE account_id=? AND region=? AND name=?",
                (zip_bytes, sha, ctx.account_id, ctx.region, name),
            )
            if cur.rowcount == 0:
                raise AWSError("ResourceNotFoundException", f"Function not found: {name}", 404, "rest-json")
            r = conn.execute(
                "SELECT * FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        return 200, {"Content-Type": "application/json"}, json.dumps(self._fn_config(r)).encode("utf-8")

    def _delete_function(self, ctx: RequestContext, name: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            )
            if cur.rowcount == 0:
                raise AWSError("ResourceNotFoundException", f"Function not found: {name}", 404, "rest-json")
        return 204, {}, b""

    def authorize_service_invocation(
        self,
        account_id: str,
        region: str,
        function_name: str,
        caller_principal: str,
        source_arn: str | None = None,
        source_account: str | None = None,
    ) -> None:
        from fnmatch import fnmatch

        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT statement_json FROM lambda_policies WHERE account_id=? AND region=? AND function_name=?",
                (account_id, region, function_name),
            ).fetchall()
        for r in rows:
            stmt = json.loads(r["statement_json"])
            if stmt.get("Effect") != "Allow":
                continue
            p = stmt.get("Principal", {})
            svc_p = p.get("Service") if isinstance(p, dict) else p
            if svc_p not in (caller_principal, "*"):
                continue
            cond = stmt.get("Condition", {})
            arn_like = cond.get("ArnLike", {}).get("AWS:SourceArn")
            if arn_like and source_arn and not fnmatch(source_arn, arn_like):
                continue
            if arn_like and not source_arn:
                continue
            acct_eq = cond.get("StringEquals", {}).get("AWS:SourceAccount")
            if acct_eq and source_account != acct_eq:
                continue
            return
        raise AWSError(
            "AccessDeniedException",
            f"Principal {caller_principal} is not authorized to invoke {function_name}",
            403,
            "rest-json",
        )

    def invoke_local(
        self,
        account_id: str,
        region: str,
        name: str,
        event_bytes: bytes,
        caller_principal: str | None = None,
        source_arn: str | None = None,
        source_account: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        if caller_principal is not None:
            self.authorize_service_invocation(
                account_id, region, name, caller_principal, source_arn=source_arn, source_account=source_account
            )
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (account_id, region, name),
            ).fetchone()
        if not r:
            raise AWSError("ResourceNotFoundException", f"Function not found: {name}", 404, "rest-json")

        with tempfile.TemporaryDirectory(prefix="lc-lambda-") as tmp:
            tmp_path = Path(tmp)
            os.chmod(tmp_path, 0o755)
            safe_extract_zip(r["code_zip"], tmp_path)
            rc, stdout, stderr, timed_out = self.runtime_provider.execute(
                code_dir=tmp_path,
                function_name=name,
                handler=r["handler"],
                region=region,
                env_vars=json.loads(r["env_json"]),
                event_bytes=event_bytes,
                timeout=r["timeout"],
                memory_mb=r["memory_size"],
            )
            if timed_out:
                return 200, {"Content-Type": "application/json", "X-Amz-Function-Error": "Unhandled"}, json.dumps(
                    {"errorMessage": "Task timed out", "errorType": "TimeoutError"}
                ).encode("utf-8")

        result_payload = b"null"
        log_lines = []
        for line in stdout.splitlines():
            if line.startswith("__LC_RESULT__"):
                result_payload = line[len("__LC_RESULT__"):].encode("utf-8")
            else:
                log_lines.append(line)
        if stderr:
            log_lines.extend(stderr.splitlines())

        if self.logs and log_lines:
            self._write_logs(account_id, region, f"/aws/lambda/{name}", log_lines)

        headers = {"Content-Type": "application/json", "X-Amz-Executed-Version": "$LATEST"}
        if rc != 0:
            headers["X-Amz-Function-Error"] = "Unhandled"
            result_payload = json.dumps({"errorMessage": stderr.strip() or "Lambda execution failed", "errorType": "RuntimeError"}).encode("utf-8")
        return 200, headers, result_payload

    def _write_logs(self, account_id: str, region: str, group_name: str, lines: list[str]) -> None:
        now_ms = int(time.time() * 1000)
        stream = datetime.now(timezone.utc).strftime("%Y/%m/%d/[$LATEST]")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO logs_groups (account_id, region, name, arn, created_at) VALUES (?, ?, ?, ?, ?)",
                (account_id, region, group_name, f"arn:aws:logs:{region}:{account_id}:log-group:{group_name}:*", now_ms),
            )
            conn.execute(
                "INSERT OR IGNORE INTO logs_streams (account_id, region, group_name, stream_name, arn, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (account_id, region, group_name, stream, f"arn:aws:logs:{region}:{account_id}:log-group:{group_name}:log-stream:{stream}", now_ms),
            )
            for ln in lines:
                conn.execute(
                    "INSERT INTO logs_events (account_id, region, group_name, stream_name, timestamp_ms, ingestion_time_ms, message) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (account_id, region, group_name, stream, now_ms, now_ms, ln),
                )

    def _add_permission(self, ctx: RequestContext, name: str) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        sid = payload.get("StatementId", "")
        if not sid:
            raise AWSError("InvalidParameterValueException", "StatementId is required", 400, "rest-json")
        with self.db.transaction() as conn:
            fn = conn.execute(
                "SELECT arn FROM lambda_functions WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if not fn:
                raise AWSError("ResourceNotFoundException", f"Function not found: {name}", 404, "rest-json")
            if conn.execute(
                "SELECT 1 FROM lambda_policies WHERE account_id=? AND region=? AND function_name=? AND statement_id=?",
                (ctx.account_id, ctx.region, name, sid),
            ).fetchone():
                raise AWSError("ResourceConflictException", f"Statement {sid} already exists", 409, "rest-json")
            stmt = {
                "Sid": sid,
                "Effect": "Allow",
                "Principal": {"Service": payload.get("Principal", "*")},
                "Action": payload.get("Action", "lambda:InvokeFunction"),
                "Resource": fn["arn"],
            }
            if payload.get("SourceArn"):
                stmt["Condition"] = {"ArnLike": {"AWS:SourceArn": payload["SourceArn"]}}
            conn.execute(
                "INSERT INTO lambda_policies (account_id, region, function_name, statement_id, statement_json) VALUES (?, ?, ?, ?, ?)",
                (ctx.account_id, ctx.region, name, sid, json.dumps(stmt)),
            )
        return 201, {"Content-Type": "application/json"}, json.dumps({"Statement": json.dumps(stmt)}).encode("utf-8")

    def _get_policy(self, ctx: RequestContext, name: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT statement_json FROM lambda_policies WHERE account_id=? AND region=? AND function_name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchall()
        if not rows:
            raise AWSError("ResourceNotFoundException", f"No policy found for function {name}", 404, "rest-json")
        policy = {"Version": "2012-10-17", "Id": "default", "Statement": [json.loads(r["statement_json"]) for r in rows]}
        return 200, {"Content-Type": "application/json"}, json.dumps({"Policy": json.dumps(policy)}).encode("utf-8")

    def _remove_permission(self, ctx: RequestContext, name: str, sid: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM lambda_policies WHERE account_id=? AND region=? AND function_name=? AND statement_id=?",
                (ctx.account_id, ctx.region, name, sid),
            )
            if cur.rowcount == 0:
                raise AWSError("ResourceNotFoundException", f"Statement {sid} not found", 404, "rest-json")
        return 204, {}, b""

    def _invoke(self, ctx: RequestContext, name: str) -> tuple[int, dict[str, str], bytes]:
        return self.invoke_local(ctx.account_id, ctx.region, name, ctx.body)

