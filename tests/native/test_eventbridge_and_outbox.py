from __future__ import annotations

import json
import time

import boto3
import pytest

from localcloud.engine import LocalCloudEngine


@pytest.fixture
def engine(tmp_path):
    eng = LocalCloudEngine(data_dir=tmp_path / "data", host="127.0.0.1", port=0)
    port = eng.start(background=True)
    yield f"http://127.0.0.1:{port}", eng
    eng.stop()


def test_eventbridge_to_sqs_via_durable_outbox(engine):
    ep, eng = engine
    sqs = boto3.client("sqs", endpoint_url=ep, region_name="us-east-1", aws_access_key_id="000000000000", aws_secret_access_key="test")
    eb = boto3.client("events", endpoint_url=ep, region_name="us-east-1", aws_access_key_id="000000000000", aws_secret_access_key="test")

    q_url = sqs.create_queue(QueueName="eb-target-q")["QueueUrl"]
    q_arn = sqs.get_queue_attributes(QueueUrl=q_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]

    eb.put_rule(
        Name="orders-rule",
        EventPattern=json.dumps({"source": ["localcloud.orders"]}),
        State="ENABLED",
    )
    eb.put_targets(Rule="orders-rule", Targets=[{"Id": "t1", "Arn": q_arn}])

    eb.put_events(
        Entries=[
            {
                "Source": "localcloud.orders",
                "DetailType": "OrderPlaced",
                "Detail": json.dumps({"orderId": "ord-123"}),
            }
        ]
    )

    # Wait briefly for EventDeliveryWorker to deliver
    msgs = []
    for _ in range(20):
        msgs = sqs.receive_message(QueueUrl=q_url, MaxNumberOfMessages=1).get("Messages", [])
        if msgs:
            break
        time.sleep(0.1)

    assert len(msgs) == 1
    body = json.loads(msgs[0]["Body"])
    assert body["detail"]["orderId"] == "ord-123"
    events = eng.outbox.list_events()
    assert any(e["status"] == "DELIVERED" for e in events)


def test_outbox_expired_lease_recovery_and_cross_account_dead_letter(tmp_path):
    eng = LocalCloudEngine(data_dir=tmp_path / "lease", host="127.0.0.1", port=0)
    eng.event_worker.stop()
    try:
        with eng.db.transaction() as conn:
            conn.execute(
                "INSERT INTO sqs_queues (account_id, region, name, url, arn, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("000000000000", "us-east-1", "q-rec", "http://127.0.0.1:4566/000000000000/q-rec", "arn:aws:sqs:us-east-1:000000000000:q-rec", 1),
            )
            eid_rec = eng.outbox.record(conn, "Test", "src", "000000000000", "us-east-1", "arn:aws:sqs:us-east-1:000000000000:q-rec", {"ok": 1})
            # Simulate crashed worker holding an expired lease
            conn.execute(
                "UPDATE outbox_events SET status='CLAIMED', worker_id='dead-worker', lease_expires_at=? WHERE event_id=?",
                (time.time() - 60, eid_rec),
            )
            # Cross-account target must fail & dead-letter
            eid_bad = eng.outbox.record(conn, "Test", "src", "000000000000", "us-east-1", "arn:aws:sqs:us-east-1:999999999999:q-other", {"bad": 1})

        for _ in range(3):
            eng.event_worker.process_once()
            with eng.db.transaction() as conn:
                conn.execute("UPDATE outbox_events SET next_retry_at = 0 WHERE status = 'RETRY_SCHEDULED'")

        evs = {e["event_id"]: e for e in eng.outbox.list_events()}
        assert evs[eid_rec]["status"] == "DELIVERED"
        assert evs[eid_bad]["status"] == "DEAD_LETTER"
        assert "Cross-account" in evs[eid_bad]["failure_reason"]
    finally:
        eng.stop()


def test_database_nested_savepoints(tmp_path):
    from localcloud.persistence.database import Database

    db = Database(tmp_path / "sp.db")
    with db.transaction() as conn:
        conn.execute("INSERT INTO s3_buckets (account_id, region, name, created_at) VALUES ('0', 'us-east-1', 'b-outer', 'now')")
        try:
            with db.transaction() as inner:
                inner.execute("INSERT INTO s3_buckets (account_id, region, name, created_at) VALUES ('0', 'us-east-1', 'b-inner', 'now')")
                raise RuntimeError("boom")
        except RuntimeError:
            pass
    with db.transaction() as conn:
        names = [r["name"] for r in conn.execute("SELECT name FROM s3_buckets").fetchall()]
    assert names == ["b-outer"]
    db.close()

