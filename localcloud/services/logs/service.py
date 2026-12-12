from __future__ import annotations

import json
import time

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


LOGS_OPERATIONS = [
    OperationSpec("logs", "CreateLogGroup", "aws-json-1.1"),
    OperationSpec("logs", "DeleteLogGroup", "aws-json-1.1"),
    OperationSpec("logs", "DescribeLogGroups", "aws-json-1.1"),
    OperationSpec("logs", "CreateLogStream", "aws-json-1.1"),
    OperationSpec("logs", "DescribeLogStreams", "aws-json-1.1"),
    OperationSpec("logs", "PutLogEvents", "aws-json-1.1"),
    OperationSpec("logs", "GetLogEvents", "aws-json-1.1"),
]


class CloudWatchLogsService:
    """Native CloudWatch Logs engine."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        op = ctx.operation
        if op == "CreateLogGroup":
            res = self._create_log_group(ctx, payload)
        elif op == "DeleteLogGroup":
            res = self._delete_log_group(ctx, payload)
        elif op == "DescribeLogGroups":
            res = self._describe_log_groups(ctx, payload)
        elif op == "CreateLogStream":
            res = self._create_log_stream(ctx, payload)
        elif op == "DescribeLogStreams":
            res = self._describe_log_streams(ctx, payload)
        elif op == "PutLogEvents":
            res = self._put_log_events(ctx, payload)
        elif op == "GetLogEvents":
            res = self._get_log_events(ctx, payload)
        else:
            raise AWSError("InvalidOperationException", f"Unsupported Logs operation: {op}", 400, "aws-json-1.1")
        return 200, {"Content-Type": "application/x-amz-json-1.1"}, json.dumps(res).encode("utf-8")

    def _create_log_group(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["logGroupName"]
        arn = f"arn:aws:logs:{ctx.region}:{ctx.account_id}:log-group:{name}:*"
        now_ms = int(time.time() * 1000)
        with self.db.transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM logs_groups WHERE account_id = ? AND region = ? AND name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if exists:
                raise AWSError("ResourceAlreadyExistsException", f"Log group already exists: {name}", 400, "aws-json-1.1")
            conn.execute(
                "INSERT INTO logs_groups (account_id, region, name, arn, created_at) VALUES (?, ?, ?, ?, ?)",
                (ctx.account_id, ctx.region, name, arn, now_ms),
            )
        return {}

    def _delete_log_group(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["logGroupName"]
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM logs_groups WHERE account_id = ? AND region = ? AND name = ?",
                (ctx.account_id, ctx.region, name),
            )
            if cur.rowcount == 0:
                raise AWSError("ResourceNotFoundException", f"Log group not found: {name}", 400, "aws-json-1.1")
        return {}

    def _describe_log_groups(self, ctx: RequestContext, payload: dict) -> dict:
        prefix = payload.get("logGroupNamePrefix", "")
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT name, arn, created_at FROM logs_groups WHERE account_id = ? AND region = ? AND name LIKE ? ORDER BY name",
                (ctx.account_id, ctx.region, f"{prefix}%"),
            ).fetchall()
        return {
            "logGroups": [
                {"logGroupName": r["name"], "arn": r["arn"], "creationTime": r["created_at"]}
                for r in rows
            ]
        }

    def _create_log_stream(self, ctx: RequestContext, payload: dict) -> dict:
        gname = payload["logGroupName"]
        sname = payload["logStreamName"]
        arn = f"arn:aws:logs:{ctx.region}:{ctx.account_id}:log-group:{gname}:log-stream:{sname}"
        now_ms = int(time.time() * 1000)
        with self.db.transaction() as conn:
            g = conn.execute(
                "SELECT 1 FROM logs_groups WHERE account_id = ? AND region = ? AND name = ?",
                (ctx.account_id, ctx.region, gname),
            ).fetchone()
            if not g:
                raise AWSError("ResourceNotFoundException", f"Log group not found: {gname}", 400, "aws-json-1.1")
            conn.execute(
                """
                INSERT INTO logs_streams (account_id, region, group_name, stream_name, arn, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (ctx.account_id, ctx.region, gname, sname, arn, now_ms),
            )
        return {}

    def _describe_log_streams(self, ctx: RequestContext, payload: dict) -> dict:
        gname = payload["logGroupName"]
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT stream_name, arn, created_at FROM logs_streams WHERE account_id = ? AND region = ? AND group_name = ? ORDER BY stream_name",
                (ctx.account_id, ctx.region, gname),
            ).fetchall()
        return {
            "logStreams": [
                {"logStreamName": r["stream_name"], "arn": r["arn"], "creationTime": r["created_at"]}
                for r in rows
            ]
        }

    def _put_log_events(self, ctx: RequestContext, payload: dict) -> dict:
        gname = payload["logGroupName"]
        sname = payload["logStreamName"]
        events = payload.get("logEvents", [])
        now_ms = int(time.time() * 1000)
        with self.db.transaction() as conn:
            s = conn.execute(
                "SELECT 1 FROM logs_streams WHERE account_id = ? AND region = ? AND group_name = ? AND stream_name = ?",
                (ctx.account_id, ctx.region, gname, sname),
            ).fetchone()
            if not s:
                raise AWSError("ResourceNotFoundException", f"Log stream not found: {sname}", 400, "aws-json-1.1")
            for ev in events:
                conn.execute(
                    """
                    INSERT INTO logs_events (account_id, region, group_name, stream_name, timestamp_ms, ingestion_time_ms, message)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ctx.account_id, ctx.region, gname, sname, ev["timestamp"], now_ms, ev["message"]),
                )
        return {"nextSequenceToken": str(now_ms)}

    def _get_log_events(self, ctx: RequestContext, payload: dict) -> dict:
        gname = payload["logGroupName"]
        sname = payload["logStreamName"]
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT timestamp_ms, ingestion_time_ms, message FROM logs_events
                WHERE account_id = ? AND region = ? AND group_name = ? AND stream_name = ?
                ORDER BY timestamp_ms ASC, id ASC
                """,
                (ctx.account_id, ctx.region, gname, sname),
            ).fetchall()
        return {
            "events": [
                {
                    "timestamp": r["timestamp_ms"],
                    "ingestionTime": r["ingestion_time_ms"],
                    "message": r["message"],
                }
                for r in rows
            ],
            "nextForwardToken": "f/0",
            "nextBackwardToken": "b/0",
        }

