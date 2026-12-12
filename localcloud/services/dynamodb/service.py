from __future__ import annotations

import json
import time

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


DYNAMODB_OPERATIONS = [
    OperationSpec("dynamodb", "CreateTable", "aws-json-1.0"),
    OperationSpec("dynamodb", "DeleteTable", "aws-json-1.0"),
    OperationSpec("dynamodb", "DescribeTable", "aws-json-1.0"),
    OperationSpec("dynamodb", "ListTables", "aws-json-1.0"),
    OperationSpec("dynamodb", "PutItem", "aws-json-1.0"),
    OperationSpec("dynamodb", "GetItem", "aws-json-1.0"),
    OperationSpec("dynamodb", "DeleteItem", "aws-json-1.0"),
    OperationSpec("dynamodb", "Scan", "aws-json-1.0"),
]


class DynamoDBService:
    """Native DynamoDB-compatible NoSQL storage engine."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        op = ctx.operation
        if op == "CreateTable":
            res = self._create_table(ctx, payload)
        elif op == "DeleteTable":
            res = self._delete_table(ctx, payload)
        elif op == "DescribeTable":
            res = self._describe_table(ctx, payload)
        elif op == "ListTables":
            res = self._list_tables(ctx)
        elif op == "PutItem":
            res = self._put_item(ctx, payload)
        elif op == "GetItem":
            res = self._get_item(ctx, payload)
        elif op == "DeleteItem":
            res = self._delete_item(ctx, payload)
        elif op == "Scan":
            res = self._scan(ctx, payload)
        else:
            raise AWSError("UnknownOperationException", f"Unsupported DynamoDB operation: {op}", 400, "aws-json-1.0")
        return 200, {"Content-Type": "application/x-amz-json-1.0"}, json.dumps(res).encode("utf-8")

    def _table_desc(self, row) -> dict:
        return {
            "TableName": row["table_name"],
            "TableArn": row["arn"],
            "TableStatus": row["status"],
            "CreationDateTime": row["created_at"],
            "KeySchema": json.loads(row["key_schema_json"]),
            "AttributeDefinitions": json.loads(row["attr_defs_json"]),
            "BillingModeSummary": {"BillingMode": row["billing_mode"]},
            "ItemCount": 0,
        }

    def _extract_keys(self, key_schema: list[dict], item: dict) -> tuple[str, str]:
        pk_name = next((k["AttributeName"] for k in key_schema if k["KeyType"] == "HASH"), None)
        sk_name = next((k["AttributeName"] for k in key_schema if k["KeyType"] == "RANGE"), None)
        if not pk_name or pk_name not in item:
            raise AWSError("ValidationException", f"Missing partition key '{pk_name}'", 400, "aws-json-1.0")
        pk_val = json.dumps(item[pk_name], sort_keys=True)
        sk_val = json.dumps(item[sk_name], sort_keys=True) if sk_name and sk_name in item else ""
        return pk_val, sk_val

    def _create_table(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["TableName"]
        arn = f"arn:aws:dynamodb:{ctx.region}:{ctx.account_id}:table/{name}"
        now = time.time()
        with self.db.transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if exists:
                raise AWSError("ResourceInUseException", f"Table already exists: {name}", 400, "aws-json-1.0")
            conn.execute(
                """
                INSERT INTO dynamodb_tables
                (account_id, region, table_name, arn, key_schema_json, attr_defs_json, billing_mode, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                """,
                (
                    ctx.account_id,
                    ctx.region,
                    name,
                    arn,
                    json.dumps(payload.get("KeySchema", [])),
                    json.dumps(payload.get("AttributeDefinitions", [])),
                    payload.get("BillingMode", "PAY_PER_REQUEST"),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        return {"TableDescription": self._table_desc(row)}

    def _describe_table(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["TableName"]
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
        if not row:
            raise AWSError("ResourceNotFoundException", f"Table not found: {name}", 400, "aws-json-1.0")
        return {"Table": self._table_desc(row)}

    def _delete_table(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["TableName"]
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if not row:
                raise AWSError("ResourceNotFoundException", f"Table not found: {name}", 400, "aws-json-1.0")
            desc = self._table_desc(row)
            desc["TableStatus"] = "DELETING"
            conn.execute(
                "DELETE FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            )
        return {"TableDescription": desc}

    def _list_tables(self, ctx: RequestContext) -> dict:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT table_name FROM dynamodb_tables WHERE account_id = ? AND region = ? ORDER BY table_name",
                (ctx.account_id, ctx.region),
            ).fetchall()
        return {"TableNames": [r["table_name"] for r in rows]}

    def _put_item(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["TableName"]
        item = payload["Item"]
        with self.db.transaction() as conn:
            t_row = conn.execute(
                "SELECT key_schema_json FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if not t_row:
                raise AWSError("ResourceNotFoundException", f"Table not found: {name}", 400, "aws-json-1.0")
            pk_key, sk_key = self._extract_keys(json.loads(t_row["key_schema_json"]), item)
            conn.execute(
                """
                INSERT INTO dynamodb_items (account_id, region, table_name, pk_key, sk_key, item_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, region, table_name, pk_key, sk_key) DO UPDATE SET item_json=excluded.item_json
                """,
                (ctx.account_id, ctx.region, name, pk_key, sk_key, json.dumps(item)),
            )
        return {}

    def _get_item(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["TableName"]
        key = payload["Key"]
        with self.db.transaction() as conn:
            t_row = conn.execute(
                "SELECT key_schema_json FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if not t_row:
                raise AWSError("ResourceNotFoundException", f"Table not found: {name}", 400, "aws-json-1.0")
            pk_key, sk_key = self._extract_keys(json.loads(t_row["key_schema_json"]), key)
            row = conn.execute(
                "SELECT item_json FROM dynamodb_items WHERE account_id = ? AND region = ? AND table_name = ? AND pk_key = ? AND sk_key = ?",
                (ctx.account_id, ctx.region, name, pk_key, sk_key),
            ).fetchone()
        if not row:
            return {}
        return {"Item": json.loads(row["item_json"])}

    def _delete_item(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["TableName"]
        key = payload["Key"]
        with self.db.transaction() as conn:
            t_row = conn.execute(
                "SELECT key_schema_json FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if not t_row:
                raise AWSError("ResourceNotFoundException", f"Table not found: {name}", 400, "aws-json-1.0")
            pk_key, sk_key = self._extract_keys(json.loads(t_row["key_schema_json"]), key)
            conn.execute(
                "DELETE FROM dynamodb_items WHERE account_id = ? AND region = ? AND table_name = ? AND pk_key = ? AND sk_key = ?",
                (ctx.account_id, ctx.region, name, pk_key, sk_key),
            )
        return {}

    def _scan(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["TableName"]
        with self.db.transaction() as conn:
            t_row = conn.execute(
                "SELECT 1 FROM dynamodb_tables WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchone()
            if not t_row:
                raise AWSError("ResourceNotFoundException", f"Table not found: {name}", 400, "aws-json-1.0")
            rows = conn.execute(
                "SELECT item_json FROM dynamodb_items WHERE account_id = ? AND region = ? AND table_name = ?",
                (ctx.account_id, ctx.region, name),
            ).fetchall()
        items = [json.loads(r["item_json"]) for r in rows]
        return {"Items": items, "Count": len(items), "ScannedCount": len(items)}

