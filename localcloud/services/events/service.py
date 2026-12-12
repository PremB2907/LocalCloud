from __future__ import annotations

import json
import time
import uuid

from localcloud.core.context import RequestContext
from localcloud.core.outbox import TransactionalOutbox
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


EVENTS_OPERATIONS = [
    OperationSpec("events", "CreateEventBus", "aws-json-1.1"),
    OperationSpec("events", "DescribeEventBus", "aws-json-1.1"),
    OperationSpec("events", "ListEventBuses", "aws-json-1.1"),
    OperationSpec("events", "DeleteEventBus", "aws-json-1.1"),
    OperationSpec("events", "PutRule", "aws-json-1.1"),
    OperationSpec("events", "DescribeRule", "aws-json-1.1"),
    OperationSpec("events", "ListRules", "aws-json-1.1"),
    OperationSpec("events", "DeleteRule", "aws-json-1.1"),
    OperationSpec("events", "PutTargets", "aws-json-1.1"),
    OperationSpec("events", "RemoveTargets", "aws-json-1.1"),
    OperationSpec("events", "ListTargetsByRule", "aws-json-1.1"),
    OperationSpec("events", "EnableRule", "aws-json-1.1"),
    OperationSpec("events", "DisableRule", "aws-json-1.1"),
    OperationSpec("events", "TestEventPattern", "aws-json-1.1"),
    OperationSpec("events", "PutEvents", "aws-json-1.1"),
]


class EventBridgeService:
    """Native EventBridge service backed by TransactionalOutbox."""

    def __init__(self, db: Database, outbox: TransactionalOutbox) -> None:
        self.db = db
        self.outbox = outbox
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS eb_buses (
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    name TEXT NOT NULL,
                    arn TEXT NOT NULL,
                    PRIMARY KEY (account_id, region, name)
                );
                CREATE TABLE IF NOT EXISTS eb_rules (
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    bus_name TEXT NOT NULL,
                    name TEXT NOT NULL,
                    arn TEXT NOT NULL,
                    pattern_json TEXT DEFAULT '{}',
                    state TEXT NOT NULL DEFAULT 'ENABLED',
                    PRIMARY KEY (account_id, region, bus_name, name)
                );
                CREATE TABLE IF NOT EXISTS eb_targets (
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    bus_name TEXT NOT NULL,
                    rule_name TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    arn TEXT NOT NULL,
                    PRIMARY KEY (account_id, region, bus_name, rule_name, target_id)
                );
                """
            )

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        op = ctx.operation
        if op == "CreateEventBus":
            res = self._create_bus(ctx, payload)
        elif op == "DescribeEventBus":
            res = self._describe_bus(ctx, payload)
        elif op == "ListEventBuses":
            res = self._list_buses(ctx)
        elif op == "DeleteEventBus":
            res = self._delete_bus(ctx, payload)
        elif op == "PutRule":
            res = self._put_rule(ctx, payload)
        elif op == "DescribeRule":
            res = self._describe_rule(ctx, payload)
        elif op == "ListRules":
            res = self._list_rules(ctx, payload)
        elif op == "DeleteRule":
            res = self._delete_rule(ctx, payload)
        elif op == "PutTargets":
            res = self._put_targets(ctx, payload)
        elif op == "RemoveTargets":
            res = self._remove_targets(ctx, payload)
        elif op == "ListTargetsByRule":
            res = self._list_targets(ctx, payload)
        elif op == "EnableRule":
            res = self._set_rule_state(ctx, payload, "ENABLED")
        elif op == "DisableRule":
            res = self._set_rule_state(ctx, payload, "DISABLED")
        elif op == "TestEventPattern":
            res = {"Result": self._matches_pattern(payload.get("EventPattern", "{}"), json.loads(payload.get("Event", "{}")))}
        elif op == "PutEvents":
            res = self._put_events(ctx, payload)
        else:
            raise AWSError("InvalidAction", f"Unsupported EventBridge operation: {op}", 400, "aws-json-1.1")
        return 200, {"Content-Type": "application/x-amz-json-1.1"}, json.dumps(res).encode("utf-8")

    def _create_bus(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["Name"]
        arn = f"arn:aws:events:{ctx.region}:{ctx.account_id}:event-bus/{name}"
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO eb_buses (account_id, region, name, arn) VALUES (?, ?, ?, ?)",
                (ctx.account_id, ctx.region, name, arn),
            )
        return {"EventBusArn": arn}

    def _describe_bus(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload.get("Name", "default")
        arn = f"arn:aws:events:{ctx.region}:{ctx.account_id}:event-bus/{name}"
        return {"Name": name, "Arn": arn}

    def _list_buses(self, ctx: RequestContext) -> dict:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT name, arn FROM eb_buses WHERE account_id=? AND region=?", (ctx.account_id, ctx.region)).fetchall()
        buses = [{"Name": "default", "Arn": f"arn:aws:events:{ctx.region}:{ctx.account_id}:event-bus/default"}]
        buses.extend({"Name": r["name"], "Arn": r["arn"]} for r in rows)
        return {"EventBuses": buses}

    def _delete_bus(self, ctx: RequestContext, payload: dict) -> dict:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM eb_buses WHERE account_id=? AND region=? AND name=?", (ctx.account_id, ctx.region, payload["Name"]))
        return {}

    def _put_rule(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["Name"]
        bus = payload.get("EventBusName", "default")
        arn = f"arn:aws:events:{ctx.region}:{ctx.account_id}:rule/{name}"
        pat = payload.get("EventPattern", "{}")
        state = payload.get("State", "ENABLED")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO eb_rules (account_id, region, bus_name, name, arn, pattern_json, state) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ctx.account_id, ctx.region, bus, name, arn, pat, state),
            )
        return {"RuleArn": arn}

    def _describe_rule(self, ctx: RequestContext, payload: dict) -> dict:
        name = payload["Name"]
        bus = payload.get("EventBusName", "default")
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT * FROM eb_rules WHERE account_id=? AND region=? AND bus_name=? AND name=?",
                (ctx.account_id, ctx.region, bus, name),
            ).fetchone()
        if not r:
            raise AWSError("ResourceNotFoundException", f"Rule {name} not found", 400, "aws-json-1.1")
        return {"Name": r["name"], "Arn": r["arn"], "EventPattern": r["pattern_json"], "State": r["state"], "EventBusName": bus}

    def _list_rules(self, ctx: RequestContext, payload: dict) -> dict:
        bus = payload.get("EventBusName", "default")
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM eb_rules WHERE account_id=? AND region=? AND bus_name=?", (ctx.account_id, ctx.region, bus)).fetchall()
        return {"Rules": [{"Name": r["name"], "Arn": r["arn"], "State": r["state"], "EventBusName": bus} for r in rows]}

    def _delete_rule(self, ctx: RequestContext, payload: dict) -> dict:
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM eb_rules WHERE account_id=? AND region=? AND bus_name=? AND name=?",
                (ctx.account_id, ctx.region, payload.get("EventBusName", "default"), payload["Name"]),
            )
        return {}

    def _put_targets(self, ctx: RequestContext, payload: dict) -> dict:
        bus = payload.get("EventBusName", "default")
        rule = payload["Rule"]
        with self.db.transaction() as conn:
            for t in payload.get("Targets", []):
                conn.execute(
                    "INSERT OR REPLACE INTO eb_targets (account_id, region, bus_name, rule_name, target_id, arn) VALUES (?, ?, ?, ?, ?, ?)",
                    (ctx.account_id, ctx.region, bus, rule, t["Id"], t["Arn"]),
                )
        return {"FailedEntryCount": 0, "FailedEntries": []}

    def _remove_targets(self, ctx: RequestContext, payload: dict) -> dict:
        bus = payload.get("EventBusName", "default")
        rule = payload["Rule"]
        with self.db.transaction() as conn:
            for tid in payload.get("Ids", []):
                conn.execute(
                    "DELETE FROM eb_targets WHERE account_id=? AND region=? AND bus_name=? AND rule_name=? AND target_id=?",
                    (ctx.account_id, ctx.region, bus, rule, tid),
                )
        return {"FailedEntryCount": 0, "FailedEntries": []}

    def _set_rule_state(self, ctx: RequestContext, payload: dict, state: str) -> dict:
        bus = payload.get("EventBusName", "default")
        name = payload["Name"]
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE eb_rules SET state=? WHERE account_id=? AND region=? AND bus_name=? AND name=?",
                (state, ctx.account_id, ctx.region, bus, name),
            )
            if cur.rowcount == 0:
                raise AWSError("ResourceNotFoundException", f"Rule {name} not found", 400, "aws-json-1.1")
        return {}

    def _list_targets(self, ctx: RequestContext, payload: dict) -> dict:
        bus = payload.get("EventBusName", "default")
        rule = payload["Rule"]
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT target_id, arn FROM eb_targets WHERE account_id=? AND region=? AND bus_name=? AND rule_name=?",
                (ctx.account_id, ctx.region, bus, rule),
            ).fetchall()
        return {"Targets": [{"Id": r["target_id"], "Arn": r["arn"]} for r in rows]}

    def _matches_pattern(self, pattern_json: str, entry: dict) -> bool:
        try:
            pat = json.loads(pattern_json or "{}")
        except json.JSONDecodeError:
            return False
        if not pat:
            return True
        if "source" in pat and entry.get("Source") not in pat["source"]:
            return False
        if "detail-type" in pat and entry.get("DetailType") not in pat["detail-type"]:
            return False
        return True

    def _put_events(self, ctx: RequestContext, payload: dict) -> dict:
        entries = []
        with self.db.transaction() as conn:
            for e in payload.get("Entries", []):
                eid = str(uuid.uuid4())
                bus = e.get("EventBusName", "default")
                rules = conn.execute(
                    "SELECT name, pattern_json FROM eb_rules WHERE account_id=? AND region=? AND bus_name=? AND state='ENABLED'",
                    (ctx.account_id, ctx.region, bus),
                ).fetchall()
                for r in rules:
                    if self._matches_pattern(r["pattern_json"], e):
                        targets = conn.execute(
                            "SELECT arn FROM eb_targets WHERE account_id=? AND region=? AND bus_name=? AND rule_name=?",
                            (ctx.account_id, ctx.region, bus, r["name"]),
                        ).fetchall()
                        for t in targets:
                            self.outbox.record(
                                conn,
                                event_type=e.get("DetailType", "Event"),
                                source=e.get("Source", "custom"),
                                account_id=ctx.account_id,
                                region=ctx.region,
                                target=t["arn"],
                                payload={"id": eid, "source": e.get("Source"), "detail-type": e.get("DetailType"), "detail": json.loads(e.get("Detail") or "{}")},
                            )
                entries.append({"EventId": eid})
        return {"FailedEntryCount": 0, "Entries": entries}

