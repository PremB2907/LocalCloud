from __future__ import annotations

import json
import threading
import time
import uuid

from localcloud.core.outbox import TransactionalOutbox
from localcloud.persistence.database import Database


def parse_arn(arn: str) -> dict[str, str] | None:
    parts = arn.split(":", 5)
    if len(parts) != 6 or parts[0] != "arn":
        return None
    return {
        "partition": parts[1],
        "service": parts[2],
        "region": parts[3],
        "account_id": parts[4],
        "resource": parts[5],
    }


class EventDeliveryWorker:
    """Background outbox event delivery worker with leases, backoff, deduplication, and ARN validation."""

    def __init__(
        self,
        db: Database,
        outbox: TransactionalOutbox,
        sqs_service=None,
        lambda_service=None,
        max_attempts: int = 3,
        poll_interval: float = 0.25,
        lease_seconds: float = 30.0,
    ) -> None:
        self.db = db
        self.outbox = outbox
        self.sqs_service = sqs_service
        self.lambda_service = lambda_service
        self.max_attempts = max_attempts
        self.poll_interval = poll_interval
        self.lease_seconds = lease_seconds
        self.worker_id = f"worker-{uuid.uuid4().hex[:8]}"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def process_once(self) -> int:
        now = time.time()
        lease_until = now + self.lease_seconds
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM outbox_events
                WHERE (status IN ('PENDING', 'RETRY_SCHEDULED') AND next_retry_at <= ?)
                   OR (status = 'CLAIMED' AND lease_expires_at <= ?)
                ORDER BY created_at ASC LIMIT 10
                """,
                (now, now),
            ).fetchall()
            for r in rows:
                conn.execute(
                    "UPDATE outbox_events SET status='CLAIMED', worker_id=?, claim_time=?, lease_expires_at=? WHERE event_id=?",
                    (self.worker_id, now, lease_until, r["event_id"]),
                )

        processed = 0
        for r in rows:
            processed += 1
            eid = r["event_id"]
            did = r["delivery_id"] or eid
            attempts = r["attempts"] + 1
            try:
                with self.db.transaction() as conn:
                    already = conn.execute("SELECT 1 FROM outbox_dedup WHERE delivery_id=?", (did,)).fetchone()
                    if not already:
                        self._deliver(dict(r))
                        conn.execute("INSERT INTO outbox_dedup (delivery_id, processed_at) VALUES (?, ?)", (did, time.time()))
                    conn.execute(
                        "UPDATE outbox_events SET status='DELIVERED', attempts=?, completed_at=? WHERE event_id=?",
                        (attempts, time.time(), eid),
                    )
            except Exception as exc:
                if attempts >= self.max_attempts:
                    with self.db.transaction() as conn:
                        conn.execute(
                            "UPDATE outbox_events SET status='DEAD_LETTER', attempts=?, failure_reason=? WHERE event_id=?",
                            (attempts, str(exc)[:500], eid),
                        )
                else:
                    backoff = 0.5 * (2 ** (attempts - 1))
                    with self.db.transaction() as conn:
                        conn.execute(
                            "UPDATE outbox_events SET status='RETRY_SCHEDULED', attempts=?, next_retry_at=?, failure_reason=? WHERE event_id=?",
                            (attempts, time.time() + backoff, str(exc)[:500], eid),
                        )
        return processed

    def _deliver(self, ev: dict) -> None:
        parsed = parse_arn(ev["target"])
        if not parsed:
            raise RuntimeError(f"Invalid target ARN: {ev['target']}")
        if parsed["account_id"] and parsed["account_id"] != ev["account_id"]:
            raise RuntimeError("Cross-account event target delivery is not permitted")
        if parsed["region"] and parsed["region"] != ev["region"]:
            raise RuntimeError("Cross-region event target delivery is not permitted")

        payload = json.loads(ev["payload_json"])
        if parsed["service"] == "sqs" and self.sqs_service is not None:
            queue_name = parsed["resource"]
            self.sqs_service.send_to_queue(ev["account_id"], ev["region"], queue_name, json.dumps(payload))
            return
        if parsed["service"] == "lambda" and self.lambda_service is not None:
            fn_name = parsed["resource"].split(":", 1)[-1].split("/")[0]
            _, hdrs, _ = self.lambda_service.invoke_local(ev["account_id"], ev["region"], fn_name, json.dumps(payload).encode("utf-8"))
            if "X-Amz-Function-Error" in hdrs:
                raise RuntimeError(f"Target Lambda {fn_name} returned function error")
            return
        raise RuntimeError(f"Unsupported or unavailable delivery target service: {parsed['service']}")

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.process_once()
            except Exception:
                pass
            self._stop.wait(self.poll_interval)
