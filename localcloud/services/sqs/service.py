from __future__ import annotations

import hashlib
import json
import time
import uuid

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


SQS_OPERATIONS = [
    OperationSpec("sqs", "CreateQueue", "aws-json-1.0"),
    OperationSpec("sqs", "DeleteQueue", "aws-json-1.0"),
    OperationSpec("sqs", "ListQueues", "aws-json-1.0"),
    OperationSpec("sqs", "GetQueueUrl", "aws-json-1.0"),
    OperationSpec("sqs", "GetQueueAttributes", "aws-json-1.0"),
    OperationSpec("sqs", "SendMessage", "aws-json-1.0"),
    OperationSpec("sqs", "ReceiveMessage", "aws-json-1.0"),
    OperationSpec("sqs", "DeleteMessage", "aws-json-1.0"),
    OperationSpec("sqs", "PurgeQueue", "aws-json-1.0"),
]


class SQSService:
    """Native persistent SQS message queue engine."""

    def __init__(self, db: Database, endpoint_base: str = "http://127.0.0.1:4566") -> None:
        self.db = db
        self.endpoint_base = endpoint_base.rstrip("/")

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        op = ctx.operation
        if op == "CreateQueue":
            res = self._create_queue(ctx, payload)
        elif op == "DeleteQueue":
            res = self._delete_queue(ctx, payload)
        elif op == "ListQueues":
            res = self._list_queues(ctx, payload)
        elif op == "GetQueueUrl":
            res = self._get_queue_url(ctx, payload)
        elif op == "GetQueueAttributes":
            res = self._get_queue_attributes(ctx, payload)
        elif op == "SendMessage":
            res = self._send_message(ctx, payload)
        elif op == "ReceiveMessage":
            res = self._receive_message(ctx, payload)
        elif op == "DeleteMessage":
            res = self._delete_message(ctx, payload)
        elif op == "PurgeQueue":
            res = self._purge_queue(ctx, payload)
        else:
            raise AWSError("UnsupportedOperation", f"Unsupported SQS operation: {op}", 400, "aws-json-1.0")
        return 200, {"Content-Type": "application/x-amz-json-1.0"}, json.dumps(res).encode("utf-8")

    def _queue_name_from_url(self, queue_url: str) -> str:
        return queue_url.rstrip("/").split("/")[-1]

    def _create_queue(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["QueueName"]
        url = f"{self.endpoint_base}/{ctx.account_id}/{name}"
        arn = f"arn:aws:sqs:{ctx.region}:{ctx.account_id}:{name}"
        attrs = payload.get("Attributes", {})
        now = int(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sqs_queues (account_id, region, name, url, arn, attributes_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, region, name) DO NOTHING
                """,
                (ctx.account_id, ctx.region, name, url, arn, json.dumps(attrs), now),
            )
        return {"QueueUrl": url}

    def _delete_queue(self, ctx: RequestContext, payload: dict) -> dict:
        name = self._queue_name_from_url(payload["QueueUrl"])
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM sqs_queues WHERE account_id = ? AND region = ? AND name = ?",
                (ctx.account_id, ctx.region, name),
            )
            if cur.rowcount == 0:
                raise AWSError("QueueDoesNotExist", f"Queue '{name}' does not exist", 400, "aws-json-1.0")
        return {}

    def _list_queues(self, ctx: RequestContext, payload: dict) -> dict:
        prefix = payload.get("QueueNamePrefix", "")
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT url FROM sqs_queues WHERE account_id = ? AND region = ? AND name LIKE ? ORDER BY name",
                (ctx.account_id, ctx.region, f"{prefix}%"),
            ).fetchall()
        return {"QueueUrls": [r["url"] for r in rows]}

    def _get_queue_url(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["QueueName"]
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT url FROM sqs_queues WHERE account_id = ? AND region = ? AND name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        if not row:
            raise AWSError("QueueDoesNotExist", f"Queue '{name}' does not exist", 400, "aws-json-1.0")
        return {"QueueUrl": row["url"]}

    def _get_queue_attributes(self, ctx: RequestContext, payload: dict) -> dict:
        name = self._queue_name_from_url(payload["QueueUrl"])
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT arn, attributes_json, created_at FROM sqs_queues WHERE account_id = ? AND region = ? AND name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if not row:
                raise AWSError("QueueDoesNotExist", f"Queue '{name}' does not exist", 400, "aws-json-1.0")
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM sqs_messages WHERE account_id = ? AND region = ? AND queue_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()["c"]
        attrs = json.loads(row["attributes_json"])
        attrs.setdefault("VisibilityTimeout", "30")
        attrs["QueueArn"] = row["arn"]
        attrs["CreatedTimestamp"] = str(row["created_at"])
        attrs["ApproximateNumberOfMessages"] = str(count)
        return {"Attributes": attrs}

    def send_to_queue(self, account_id: str, region: str, queue_name: str, body: str, msg_attrs: dict | None = None) -> dict:
        msg_id = str(uuid.uuid4())
        md5 = hashlib.md5(body.encode("utf-8")).hexdigest()
        now = time.time()
        with self.db.transaction() as conn:
            q = conn.execute(
                "SELECT 1 FROM sqs_queues WHERE account_id = ? AND region = ? AND name = ?",
                (account_id, region, queue_name),
            ).fetchone()
            if not q:
                raise AWSError("QueueDoesNotExist", f"Queue '{queue_name}' does not exist", 400, "aws-json-1.0")
            conn.execute(
                """
                INSERT INTO sqs_messages
                (message_id, account_id, region, queue_name, body, md5_of_body, message_attributes_json, visible_at, sent_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (msg_id, account_id, region, queue_name, body, md5, json.dumps(msg_attrs or {}), now, now),
            )
        return {"MessageId": msg_id, "MD5OfMessageBody": md5}

    def _send_message(self, ctx: RequestContext, payload: dict) -> dict:
        name = self._queue_name_from_url(payload["QueueUrl"])
        return self.send_to_queue(
            ctx.account_id,
            ctx.region,
            name,
            payload["MessageBody"],
            payload.get("MessageAttributes"),
        )

    def _receive_message(self, ctx: RequestContext, payload: dict) -> dict:
        name = self._queue_name_from_url(payload["QueueUrl"])
        max_msgs = min(int(payload.get("MaxNumberOfMessages", 1)), 10)
        vis_timeout = int(payload.get("VisibilityTimeout", 30))
        now = time.time()
        messages = []
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT message_id, body, md5_of_body, message_attributes_json, receive_count
                FROM sqs_messages
                WHERE account_id = ? AND region = ? AND queue_name = ? AND visible_at <= ?
                ORDER BY sent_at ASC LIMIT ?
                """,
                (ctx.account_id, ctx.region, name, now, max_msgs),
            ).fetchall()
            for r in rows:
                receipt = str(uuid.uuid4())
                conn.execute(
                    "UPDATE sqs_messages SET receipt_handle = ?, visible_at = ?, receive_count = ? WHERE message_id = ?",
                    (receipt, now + vis_timeout, r["receive_count"] + 1, r["message_id"]),
                )
                msg = {
                    "MessageId": r["message_id"],
                    "ReceiptHandle": receipt,
                    "MD5OfBody": r["md5_of_body"],
                    "Body": r["body"],
                }
                attrs = json.loads(r["message_attributes_json"])
                if attrs:
                    msg["MessageAttributes"] = attrs
                messages.append(msg)
        return {"Messages": messages}

    def _delete_message(self, ctx: RequestContext, payload: dict) -> dict:
        name = self._queue_name_from_url(payload["QueueUrl"])
        receipt = payload["ReceiptHandle"]
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM sqs_messages WHERE account_id = ? AND region = ? AND queue_name = ? AND receipt_handle = ?",
                (ctx.account_id, ctx.region, name, receipt),
            )
        return {}

    def _purge_queue(self, ctx: RequestContext, payload: dict) -> dict:
        name = self._queue_name_from_url(payload["QueueUrl"])
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM sqs_messages WHERE account_id = ? AND region = ? AND queue_name = ?",
                (ctx.account_id, ctx.region, name),
            )
        return {}

