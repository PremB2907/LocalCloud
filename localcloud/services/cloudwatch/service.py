from __future__ import annotations

from datetime import datetime, timezone
import json
from xml.sax.saxutils import escape

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


CLOUDWATCH_OPERATIONS = [
    OperationSpec("monitoring", "PutMetricData", "aws-query"),
    OperationSpec("monitoring", "ListMetrics", "aws-query"),
    OperationSpec("monitoring", "GetMetricStatistics", "aws-query"),
    OperationSpec("monitoring", "PutMetricAlarm", "aws-query"),
    OperationSpec("monitoring", "DescribeAlarms", "aws-query"),
    OperationSpec("monitoring", "DeleteAlarms", "aws-query"),
]


class CloudWatchService:
    """Native CloudWatch Metrics and Alarms engine."""

    def __init__(self, db: Database) -> None:
        self.db = db
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS cw_metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    metric_name TEXT NOT NULL,
                    dimensions_json TEXT NOT NULL DEFAULT '[]',
                    value REAL NOT NULL,
                    unit TEXT NOT NULL DEFAULT 'None',
                    timestamp TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cw_alarms (
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    alarm_name TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    metric_name TEXT NOT NULL,
                    threshold REAL NOT NULL,
                    comparison TEXT NOT NULL,
                    state_value TEXT NOT NULL DEFAULT 'INSUFFICIENT_DATA',
                    PRIMARY KEY (account_id, region, alarm_name)
                );
                """
            )

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        is_json = "json" in ctx.header("Content-Type").lower() or ctx.protocol == "aws-json-1.0"
        if is_json:
            payload = json.loads(ctx.body.decode("utf-8") or "{}")
            return self._handle_json(ctx, payload)
        form = ctx.extra.get("form", {})
        op = ctx.operation
        if op == "PutMetricData":
            return self._put_metric_data(ctx, form)
        if op == "ListMetrics":
            return self._list_metrics(ctx, form)
        if op == "GetMetricStatistics":
            return self._get_metric_statistics(ctx, form)
        if op == "PutMetricAlarm":
            return self._put_metric_alarm(ctx, form)
        if op == "DescribeAlarms":
            return self._describe_alarms(ctx)
        if op == "DeleteAlarms":
            return self._delete_alarms(ctx, form)
        raise AWSError("InvalidAction", f"Unsupported CloudWatch operation: {op}", 400, "aws-query")

    def _handle_json(self, ctx: RequestContext, payload: dict) -> tuple[int, dict[str, str], bytes]:
        op = ctx.operation
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        res: dict = {}
        if op == "PutMetricData":
            ns = payload.get("Namespace", "Custom")
            with self.db.transaction() as conn:
                for m in payload.get("MetricData", []):
                    conn.execute(
                        "INSERT INTO cw_metrics (account_id, region, namespace, metric_name, dimensions_json, value, unit, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (ctx.account_id, ctx.region, ns, m["MetricName"], json.dumps(m.get("Dimensions", [])), float(m.get("Value", 0.0)), m.get("Unit", "None"), now),
                    )
        elif op == "ListMetrics":
            ns = payload.get("Namespace", "")
            with self.db.transaction() as conn:
                if ns:
                    rows = conn.execute(
                        "SELECT DISTINCT namespace, metric_name, dimensions_json FROM cw_metrics WHERE account_id=? AND region=? AND namespace=?",
                        (ctx.account_id, ctx.region, ns),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT DISTINCT namespace, metric_name, dimensions_json FROM cw_metrics WHERE account_id=? AND region=?",
                        (ctx.account_id, ctx.region),
                    ).fetchall()
            res = {"Metrics": [{"Namespace": r["namespace"], "MetricName": r["metric_name"], "Dimensions": json.loads(r["dimensions_json"])} for r in rows]}
        elif op == "GetMetricStatistics":
            ns = payload.get("Namespace", "")
            mname = payload.get("MetricName", "")
            with self.db.transaction() as conn:
                rows = conn.execute(
                    "SELECT value, unit, timestamp FROM cw_metrics WHERE account_id=? AND region=? AND namespace=? AND metric_name=?",
                    (ctx.account_id, ctx.region, ns, mname),
                ).fetchall()
            if rows:
                vals = [r["value"] for r in rows]
                res = {
                    "Label": mname,
                    "Datapoints": [{
                        "Timestamp": rows[-1]["timestamp"],
                        "SampleCount": len(vals),
                        "Average": sum(vals) / len(vals),
                        "Sum": sum(vals),
                        "Minimum": min(vals),
                        "Maximum": max(vals),
                        "Unit": rows[-1]["unit"],
                    }],
                }
            else:
                res = {"Label": mname, "Datapoints": []}
        elif op == "PutMetricAlarm":
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO cw_alarms (account_id, region, alarm_name, namespace, metric_name, threshold, comparison, state_value)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'OK')
                    ON CONFLICT(account_id, region, alarm_name) DO UPDATE SET threshold=excluded.threshold, comparison=excluded.comparison
                    """,
                    (ctx.account_id, ctx.region, payload["AlarmName"], payload.get("Namespace", "Custom"), payload.get("MetricName", ""), float(payload.get("Threshold", 0.0)), payload.get("ComparisonOperator", "GreaterThanThreshold")),
                )
        elif op == "DescribeAlarms":
            with self.db.transaction() as conn:
                rows = conn.execute("SELECT * FROM cw_alarms WHERE account_id=? AND region=?", (ctx.account_id, ctx.region)).fetchall()
            res = {"MetricAlarms": [{"AlarmName": r["alarm_name"], "Namespace": r["namespace"], "MetricName": r["metric_name"], "Threshold": r["threshold"], "StateValue": r["state_value"]} for r in rows]}
        elif op == "DeleteAlarms":
            with self.db.transaction() as conn:
                for n in payload.get("AlarmNames", []):
                    conn.execute("DELETE FROM cw_alarms WHERE account_id=? AND region=? AND alarm_name=?", (ctx.account_id, ctx.region, n))
        else:
            raise AWSError("InvalidAction", f"Unsupported CloudWatch operation: {op}", 400, "aws-json-1.0")
        return 200, {"Content-Type": "application/x-amz-json-1.0"}, json.dumps(res).encode("utf-8")

    def _xml(self, op: str, inner: str, request_id: str) -> tuple[int, dict[str, str], bytes]:
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<{op}Response xmlns="http://monitoring.amazonaws.com/doc/2010-08-01/">'
            f"<{op}Result>{inner}</{op}Result>"
            f"<ResponseMetadata><RequestId>{escape(request_id)}</RequestId></ResponseMetadata>"
            f"</{op}Response>"
        )
        return 200, {"Content-Type": "text/xml; charset=utf-8"}, body.encode("utf-8")

    def _put_metric_data(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        ns = (form.get("Namespace") or ["Custom"])[0]
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        idx = 1
        with self.db.transaction() as conn:
            while True:
                prefix = None
                if f"MetricData.member.{idx}.MetricName" in form:
                    prefix = f"MetricData.member.{idx}"
                elif f"MetricData.{idx}.MetricName" in form:
                    prefix = f"MetricData.{idx}"
                if not prefix:
                    break
                mname = form[f"{prefix}.MetricName"][0]
                val = float((form.get(f"{prefix}.Value") or ["0"])[0])
                unit = (form.get(f"{prefix}.Unit") or ["None"])[0]
                ts = (form.get(f"{prefix}.Timestamp") or [now])[0]
                dims = []
                d_idx = 1
                while f"{prefix}.Dimensions.member.{d_idx}.Name" in form:
                    dims.append({
                        "Name": form[f"{prefix}.Dimensions.member.{d_idx}.Name"][0],
                        "Value": (form.get(f"{prefix}.Dimensions.member.{d_idx}.Value") or [""])[0],
                    })
                    d_idx += 1
                conn.execute(
                    "INSERT INTO cw_metrics (account_id, region, namespace, metric_name, dimensions_json, value, unit, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (ctx.account_id, ctx.region, ns, mname, json.dumps(dims), val, unit, ts),
                )
                idx += 1
        return self._xml("PutMetricData", "", ctx.request_id)

    def _list_metrics(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        ns = (form.get("Namespace") or [""])[0]
        with self.db.transaction() as conn:
            if ns:
                rows = conn.execute(
                    "SELECT DISTINCT namespace, metric_name FROM cw_metrics WHERE account_id=? AND region=? AND namespace=?",
                    (ctx.account_id, ctx.region, ns),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT DISTINCT namespace, metric_name FROM cw_metrics WHERE account_id=? AND region=?",
                    (ctx.account_id, ctx.region),
                ).fetchall()
        members = "".join(
            f"<member><Namespace>{escape(r['namespace'])}</Namespace><MetricName>{escape(r['metric_name'])}</MetricName></member>"
            for r in rows
        )
        return self._xml("ListMetrics", f"<Metrics>{members}</Metrics>", ctx.request_id)

    def _get_metric_statistics(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        ns = (form.get("Namespace") or [""])[0]
        mname = (form.get("MetricName") or [""])[0]
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT value, unit, timestamp FROM cw_metrics WHERE account_id=? AND region=? AND namespace=? AND metric_name=?",
                (ctx.account_id, ctx.region, ns, mname),
            ).fetchall()
        if not rows:
            return self._xml("GetMetricStatistics", f"<Label>{escape(mname)}</Label><Datapoints/>", ctx.request_id)
        vals = [r["value"] for r in rows]
        dp = (
            f"<member><Timestamp>{escape(rows[-1]['timestamp'])}</Timestamp>"
            f"<SampleCount>{len(vals)}</SampleCount>"
            f"<Average>{sum(vals)/len(vals)}</Average>"
            f"<Sum>{sum(vals)}</Sum>"
            f"<Minimum>{min(vals)}</Minimum>"
            f"<Maximum>{max(vals)}</Maximum>"
            f"<Unit>{escape(rows[-1]['unit'])}</Unit></member>"
        )
        return self._xml("GetMetricStatistics", f"<Label>{escape(mname)}</Label><Datapoints>{dp}</Datapoints>", ctx.request_id)

    def _put_metric_alarm(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("AlarmName") or [""])[0]
        ns = (form.get("Namespace") or ["Custom"])[0]
        mname = (form.get("MetricName") or [""])[0]
        thresh = float((form.get("Threshold") or ["0"])[0])
        comp = (form.get("ComparisonOperator") or ["GreaterThanThreshold"])[0]
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cw_alarms (account_id, region, alarm_name, namespace, metric_name, threshold, comparison, state_value)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'OK')
                ON CONFLICT(account_id, region, alarm_name) DO UPDATE SET threshold=excluded.threshold, comparison=excluded.comparison
                """,
                (ctx.account_id, ctx.region, name, ns, mname, thresh, comp),
            )
        return self._xml("PutMetricAlarm", "", ctx.request_id)

    def _describe_alarms(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM cw_alarms WHERE account_id=? AND region=?",
                (ctx.account_id, ctx.region),
            ).fetchall()
        members = "".join(
            f"<member><AlarmName>{escape(r['alarm_name'])}</AlarmName>"
            f"<Namespace>{escape(r['namespace'])}</Namespace>"
            f"<MetricName>{escape(r['metric_name'])}</MetricName>"
            f"<Threshold>{r['threshold']}</Threshold>"
            f"<StateValue>{escape(r['state_value'])}</StateValue></member>"
            for r in rows
        )
        return self._xml("DescribeAlarms", f"<MetricAlarms>{members}</MetricAlarms>", ctx.request_id)

    def _delete_alarms(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        names = [v[0] for k, v in form.items() if k.startswith("AlarmNames.member.") and v]
        with self.db.transaction() as conn:
            for n in names:
                conn.execute("DELETE FROM cw_alarms WHERE account_id=? AND region=? AND alarm_name=?", (ctx.account_id, ctx.region, n))
        return self._xml("DeleteAlarms", "", ctx.request_id)

