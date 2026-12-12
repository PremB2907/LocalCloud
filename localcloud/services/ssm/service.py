from __future__ import annotations

import json
import time
import uuid

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database
from localcloud.runtime.containers import ContainerRuntime


SSM_OPERATIONS = [
    OperationSpec("ssm", "PutParameter", "aws-json-1.1"),
    OperationSpec("ssm", "GetParameter", "aws-json-1.1"),
    OperationSpec("ssm", "GetParameters", "aws-json-1.1"),
    OperationSpec("ssm", "GetParametersByPath", "aws-json-1.1"),
    OperationSpec("ssm", "DeleteParameter", "aws-json-1.1"),
    OperationSpec("ssm", "DescribeParameters", "aws-json-1.1"),
    OperationSpec("ssm", "SendCommand", "aws-json-1.1"),
    OperationSpec("ssm", "GetCommandInvocation", "aws-json-1.1"),
    OperationSpec("ssm", "ListCommands", "aws-json-1.1"),
]


class SSMService:
    """Native SSM Parameter Store and container-restricted SendCommand."""

    def __init__(self, db: Database, runtime: ContainerRuntime | None = None) -> None:
        self.db = db
        self.runtime = runtime or ContainerRuntime()
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ssm_parameters (
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    name TEXT NOT NULL,
                    ptype TEXT NOT NULL,
                    value TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    last_modified REAL NOT NULL,
                    PRIMARY KEY (account_id, region, name)
                );
                CREATE TABLE IF NOT EXISTS ssm_commands (
                    command_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    instance_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    exit_code INTEGER NOT NULL,
                    stdout TEXT NOT NULL,
                    stderr TEXT NOT NULL,
                    requested_at REAL NOT NULL
                );
                """
            )

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        op = ctx.operation
        if op == "PutParameter":
            res = self._put_parameter(ctx, payload)
        elif op == "GetParameter":
            res = self._get_parameter(ctx, payload)
        elif op == "GetParameters":
            res = self._get_parameters(ctx, payload)
        elif op == "GetParametersByPath":
            res = self._get_parameters_by_path(ctx, payload)
        elif op == "DeleteParameter":
            res = self._delete_parameter(ctx, payload)
        elif op == "DescribeParameters":
            res = self._describe_parameters(ctx)
        elif op == "SendCommand":
            res = self._send_command(ctx, payload)
        elif op == "GetCommandInvocation":
            res = self._get_command_invocation(ctx, payload)
        elif op == "ListCommands":
            res = self._list_commands(ctx)
        else:
            raise AWSError("UnsupportedOperation", f"Unsupported SSM operation: {op}", 400, "aws-json-1.1")
        return 200, {"Content-Type": "application/x-amz-json-1.1"}, json.dumps(res).encode("utf-8")

    def _put_parameter(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["Name"]
        ptype = payload.get("Type", "String")
        value = payload["Value"]
        now = time.time()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT version FROM ssm_parameters WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if row and not payload.get("Overwrite", False):
                raise AWSError("ParameterAlreadyExists", f"Parameter already exists: {name}", 400, "aws-json-1.1")
            ver = (row["version"] + 1) if row else 1
            conn.execute(
                """
                INSERT INTO ssm_parameters (account_id, region, name, ptype, value, version, last_modified)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, region, name) DO UPDATE SET ptype=excluded.ptype, value=excluded.value, version=excluded.version, last_modified=excluded.last_modified
                """,
                (ctx.account_id, ctx.region, name, ptype, value, ver, now),
            )
        return {"Version": ver, "Tier": "Standard"}

    def _get_parameter(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["Name"]
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM ssm_parameters WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        if not r:
            raise AWSError("ParameterNotFound", f"Parameter not found: {name}", 400, "aws-json-1.1")
        return {
            "Parameter": {
                "Name": r["name"],
                "Type": r["ptype"],
                "Value": r["value"],
                "Version": r["version"],
                "LastModifiedDate": r["last_modified"],
                "ARN": f"arn:aws:ssm:{ctx.region}:{ctx.account_id}:parameter/{r['name'].lstrip('/')}",
            }
        }

    def _get_parameters(self, ctx: RequestContext, payload: dict) -> dict:
        names = payload.get("Names", [])
        params, invalid = [], []
        for n in names:
            try:
                params.append(self._get_parameter(ctx, {"Name": n})["Parameter"])
            except AWSError:
                invalid.append(n)
        return {"Parameters": params, "InvalidParameters": invalid}

    def _get_parameters_by_path(self, ctx: RequestContext, payload: dict) -> dict:
        path = payload["Path"]
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM ssm_parameters WHERE account_id=? AND region=? AND name LIKE ?",
                (ctx.account_id, ctx.region, f"{path}%"),
            ).fetchall()
        return {
            "Parameters": [
                {"Name": r["name"], "Type": r["ptype"], "Value": r["value"], "Version": r["version"]}
                for r in rows
            ]
        }

    def _delete_parameter(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["Name"]
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM ssm_parameters WHERE account_id=? AND region=? AND name=?",
                (ctx.account_id, ctx.region, name),
            )
            if cur.rowcount == 0:
                raise AWSError("ParameterNotFound", f"Parameter not found: {name}", 400, "aws-json-1.1")
        return {}

    def _describe_parameters(self, ctx: RequestContext) -> dict:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT name, ptype, version, last_modified FROM ssm_parameters WHERE account_id=? AND region=?",
                (ctx.account_id, ctx.region),
            ).fetchall()
        return {
            "Parameters": [
                {"Name": r["name"], "Type": r["ptype"], "Version": r["version"], "LastModifiedDate": r["last_modified"]}
                for r in rows
            ]
        }

    def _send_command(self, ctx: RequestContext, payload: dict) -> dict:
        instance_ids = payload.get("InstanceIds", [])
        if not instance_ids:
            raise AWSError("InvalidInstanceId", "InstanceIds is required", 400, "aws-json-1.1")
        iid = instance_ids[0]
        cmds = payload.get("Parameters", {}).get("commands", [])
        cmd_str = " && ".join(cmds) if cmds else "echo ok"
        cmd_id = str(uuid.uuid4())

        if self.runtime.is_available():
            owned, reason = self.runtime.verify_ownership(iid, ctx.account_id, ctx.region)
            if not owned:
                rc, out, err, status = 1, "", f"Ownership check failed: {reason}", "Failed"
            else:
                rc, out, err = self.runtime.exec_in_instance(iid, cmd_str)
                status = "Success" if rc == 0 else "Failed"
        else:
            rc, out, err = 1, "", "Container runtime unavailable; host execution is prohibited."
            status = "Failed"

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ssm_commands (command_id, account_id, region, instance_id, status, exit_code, stdout, stderr, requested_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cmd_id, ctx.account_id, ctx.region, iid, status, rc, out, err, time.time()),
            )
        return {"Command": {"CommandId": cmd_id, "InstanceIds": instance_ids, "Status": status}}

    def _get_command_invocation(self, ctx: RequestContext, payload: dict) -> dict:
        cmd_id = payload["CommandId"]
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM ssm_commands WHERE command_id=? AND account_id=? AND region=?",
                (cmd_id, ctx.account_id, ctx.region),
            ).fetchone()
        if not r:
            raise AWSError("InvocationDoesNotExist", f"Command {cmd_id} not found", 400, "aws-json-1.1")
        return {
            "CommandId": r["command_id"],
            "InstanceId": r["instance_id"],
            "Status": r["status"],
            "ResponseCode": r["exit_code"],
            "StandardOutputContent": r["stdout"],
            "StandardErrorContent": r["stderr"],
        }

    def _list_commands(self, ctx: RequestContext) -> dict:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT command_id, instance_id, status FROM ssm_commands WHERE account_id=? AND region=? ORDER BY requested_at DESC",
                (ctx.account_id, ctx.region),
            ).fetchall()
        return {
            "Commands": [
                {"CommandId": r["command_id"], "InstanceIds": [r["instance_id"]], "Status": r["status"]}
                for r in rows
            ]
        }

