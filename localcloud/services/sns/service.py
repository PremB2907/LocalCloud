from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid
from xml.sax.saxutils import escape

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database
from localcloud.services.sqs.service import SQSService


SNS_OPERATIONS = [
    OperationSpec("sns", "CreateTopic", "aws-query"),
    OperationSpec("sns", "DeleteTopic", "aws-query"),
    OperationSpec("sns", "ListTopics", "aws-query"),
    OperationSpec("sns", "Subscribe", "aws-query"),
    OperationSpec("sns", "Unsubscribe", "aws-query"),
    OperationSpec("sns", "ListSubscriptions", "aws-query"),
    OperationSpec("sns", "ListSubscriptionsByTopic", "aws-query"),
    OperationSpec("sns", "Publish", "aws-query"),
]


class SNSService:
    """Native SNS pub/sub engine with durable fan-out to native SQS."""

    def __init__(self, db: Database, sqs: SQSService) -> None:
        self.db = db
        self.sqs = sqs

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        form = ctx.extra.get("form", {})
        op = ctx.operation
        if op == "CreateTopic":
            return self._create_topic(ctx, form)
        if op == "DeleteTopic":
            return self._delete_topic(ctx, form)
        if op == "ListTopics":
            return self._list_topics(ctx)
        if op == "Subscribe":
            return self._subscribe(ctx, form)
        if op == "Unsubscribe":
            return self._unsubscribe(ctx, form)
        if op == "ListSubscriptions":
            return self._list_subscriptions(ctx)
        if op == "ListSubscriptionsByTopic":
            return self._list_subscriptions_by_topic(ctx, form)
        if op == "Publish":
            return self._publish(ctx, form)
        raise AWSError("InvalidAction", f"Unsupported SNS operation: {op}", 400, "aws-query")

    def _xml(self, op: str, inner: str, request_id: str) -> tuple[int, dict[str, str], bytes]:
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<{op}Response xmlns="http://sns.amazonaws.com/doc/2010-03-31/">'
            f"<{op}Result>{inner}</{op}Result>"
            f"<ResponseMetadata><RequestId>{escape(request_id)}</RequestId></ResponseMetadata>"
            f"</{op}Response>"
        )
        return 200, {"Content-Type": "text/xml; charset=utf-8"}, body.encode("utf-8")

    def _create_topic(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("Name") or [""])[0]
        arn = f"arn:aws:sns:{ctx.region}:{ctx.account_id}:{name}"
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sns_topics (arn, account_id, region, name, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(arn) DO NOTHING
                """,
                (arn, ctx.account_id, ctx.region, name, now),
            )
        return self._xml("CreateTopic", f"<TopicArn>{escape(arn)}</TopicArn>", ctx.request_id)

    def _delete_topic(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        arn = (form.get("TopicArn") or [""])[0]
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM sns_topics WHERE arn = ? AND account_id = ?", (arn, ctx.account_id))
        return self._xml("DeleteTopic", "", ctx.request_id)

    def _list_topics(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT arn FROM sns_topics WHERE account_id = ? AND region = ? ORDER BY arn",
                (ctx.account_id, ctx.region),
            ).fetchall()
        members = "".join(f"<member><TopicArn>{escape(r['arn'])}</TopicArn></member>" for r in rows)
        return self._xml("ListTopics", f"<Topics>{members}</Topics>", ctx.request_id)

    def _subscribe(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        topic_arn = (form.get("TopicArn") or [""])[0]
        protocol = (form.get("Protocol") or [""])[0]
        endpoint = (form.get("Endpoint") or [""])[0]
        sub_arn = f"{topic_arn}:{uuid.uuid4()}"
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            t = conn.execute("SELECT 1 FROM sns_topics WHERE arn = ?", (topic_arn,)).fetchone()
            if not t:
                raise AWSError("NotFound", f"Topic does not exist: {topic_arn}", 404, "aws-query")
            conn.execute(
                """
                INSERT INTO sns_subscriptions (arn, account_id, region, topic_arn, protocol, endpoint, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (sub_arn, ctx.account_id, ctx.region, topic_arn, protocol, endpoint, now),
            )
        return self._xml("Subscribe", f"<SubscriptionArn>{escape(sub_arn)}</SubscriptionArn>", ctx.request_id)

    def _unsubscribe(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        sub_arn = (form.get("SubscriptionArn") or [""])[0]
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM sns_subscriptions WHERE arn = ? AND account_id = ?", (sub_arn, ctx.account_id))
        return self._xml("Unsubscribe", "", ctx.request_id)

    def _list_subscriptions(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT arn, topic_arn, protocol, endpoint FROM sns_subscriptions WHERE account_id = ? AND region = ?",
                (ctx.account_id, ctx.region),
            ).fetchall()
        members = "".join(
            f"<member><SubscriptionArn>{escape(r['arn'])}</SubscriptionArn>"
            f"<TopicArn>{escape(r['topic_arn'])}</TopicArn>"
            f"<Protocol>{escape(r['protocol'])}</Protocol>"
            f"<Endpoint>{escape(r['endpoint'])}</Endpoint>"
            f"<Owner>{escape(ctx.account_id)}</Owner></member>"
            for r in rows
        )
        return self._xml("ListSubscriptions", f"<Subscriptions>{members}</Subscriptions>", ctx.request_id)

    def _list_subscriptions_by_topic(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        topic_arn = (form.get("TopicArn") or [""])[0]
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT arn, topic_arn, protocol, endpoint FROM sns_subscriptions WHERE topic_arn = ? AND account_id = ?",
                (topic_arn, ctx.account_id),
            ).fetchall()
        members = "".join(
            f"<member><SubscriptionArn>{escape(r['arn'])}</SubscriptionArn>"
            f"<TopicArn>{escape(r['topic_arn'])}</TopicArn>"
            f"<Protocol>{escape(r['protocol'])}</Protocol>"
            f"<Endpoint>{escape(r['endpoint'])}</Endpoint>"
            f"<Owner>{escape(ctx.account_id)}</Owner></member>"
            for r in rows
        )
        return self._xml("ListSubscriptionsByTopic", f"<Subscriptions>{members}</Subscriptions>", ctx.request_id)

    def _publish(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        topic_arn = (form.get("TopicArn") or [""])[0]
        message = (form.get("Message") or [""])[0]
        subject = (form.get("Subject") or [""])[0]
        msg_id = str(uuid.uuid4())
        with self.db.transaction() as conn:
            t = conn.execute("SELECT 1 FROM sns_topics WHERE arn = ?", (topic_arn,)).fetchone()
            if not t:
                raise AWSError("NotFound", f"Topic does not exist: {topic_arn}", 404, "aws-query")
            subs = conn.execute(
                "SELECT protocol, endpoint FROM sns_subscriptions WHERE topic_arn = ?",
                (topic_arn,),
            ).fetchall()

        envelope = json.dumps(
            {
                "Type": "Notification",
                "MessageId": msg_id,
                "TopicArn": topic_arn,
                "Subject": subject,
                "Message": message,
                "Timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        for sub in subs:
            if sub["protocol"] == "sqs":
                queue_name = sub["endpoint"].split(":")[-1]
                self.sqs.send_to_queue(ctx.account_id, ctx.region, queue_name, envelope)

        return self._xml("Publish", f"<MessageId>{escape(msg_id)}</MessageId>", ctx.request_id)

