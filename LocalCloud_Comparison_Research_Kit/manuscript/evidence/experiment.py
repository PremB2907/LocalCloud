"""Independent, loopback-only LocalCloud 2.0 experiment.
Run with PYTHONPATH=/path/to/LocalCloud python experiment.py > results.json.
Requires Python 3.11+ and cryptography; no SDK, Docker, or cloud account.
"""
import base64
import collections
import hashlib
import http.client
import json
import os
import platform
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path
from localcloud.engine import LocalCloudEngine

ACCOUNT = "000000000000"
REGION = "us-east-1"
PREFIXES = {"ddb": "DynamoDB_20120810", "sqs": "AmazonSQS",
            "events": "AWSEvents", "kms": "TrentService",
            "secrets": "secretsmanager"}

def request(port, method, path, data=None, headers=None, expected=200):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=data, headers=headers or {})
        resp = conn.getresponse()
        body = resp.read()
        assert resp.status == expected, (method, path, resp.status, body[:500])
        return body
    finally:
        conn.close()

def rpc(port, svc, op, payload, account=None, expected=200):
    headers = {"X-Amz-Target": PREFIXES[svc] + "." + op,
               "Content-Type": "application/x-amz-json-1." + ("0" if svc in {"ddb","sqs"} else "1")}
    if account:
        headers["X-LocalCloud-Account-Id"] = account
    body = request(port, "POST", "/", json.dumps(payload).encode(), headers, expected)
    return json.loads(body or b"{}")

def measure(fn, n):
    times = []
    for i in range(n):
        start = time.perf_counter_ns()
        fn(i)
        times.append((time.perf_counter_ns() - start)/1e6)
    return times

def stats(xs):
    ordered = sorted(xs)
    return {"n": len(xs), "p50_ms": statistics.median(xs),
            "p95_ms": ordered[__import__("math").ceil(.95*len(xs))-1],
            "p99_ms": ordered[__import__("math").ceil(.99*len(xs))-1],
            "cycles_per_second": 1000*len(xs)/sum(xs)}

def main():
    import cryptography
    result = {"environment": {"platform": platform.platform(),
              "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
              "cryptography": cryptography.__version__,
              "cpu_count": os.cpu_count(), "affinity_cpus": len(os.sched_getaffinity(0)),
              "cpu_model": next((l.split(":",1)[1].strip() for l in Path("/proc/cpuinfo").read_text().splitlines() if l.startswith("model name")), "unknown"),
              "cgroup_cpu_max": Path("/sys/fs/cgroup/cpu.max").read_text().strip() if Path("/sys/fs/cgroup/cpu.max").exists() else None,
              "cgroup_memory_max": Path("/sys/fs/cgroup/memory.max").read_text().strip() if Path("/sys/fs/cgroup/memory.max").exists() else None},
              "inventory": {}, "samples_ms": {}, "checks": {}}
    with tempfile.TemporaryDirectory() as d:
        eng = LocalCloudEngine(Path(d)/"data", port=0)
        port = eng.start()
        try:
            report = json.loads(request(port,"GET","/_localcloud/compatibility"))
            result["inventory"] = {"services":len(report["services"]),
                "operations":len(report["operations"]),
                "by_service":dict(collections.Counter(x["service"] for x in report["operations"])),
                "by_protocol":dict(collections.Counter(x["protocol"] for x in report["operations"])),
                "by_status":dict(collections.Counter(x["status"] for x in report["operations"]))}
            request(port,"PUT","/bench-bucket")
            rpc(port,"ddb","CreateTable",{"TableName":"bench-table","KeySchema":[{"AttributeName":"id","KeyType":"HASH"}],"AttributeDefinitions":[{"AttributeName":"id","AttributeType":"S"}],"BillingMode":"PAY_PER_REQUEST"})
            queue = rpc(port,"sqs","CreateQueue",{"QueueName":"bench-q"})["QueueUrl"]
            data = b"x"*4096
            def s3(i):
                path = f"/bench-bucket/obj-{i}"
                request(port,"PUT",path,data)
                assert request(port,"GET",path)==data
            def ddb(i):
                item = {"id":{"S":f"item-{i}"},"payload":{"S":"x"*1024}}
                rpc(port,"ddb","PutItem",{"TableName":"bench-table","Item":item})
                assert rpc(port,"ddb","GetItem",{"TableName":"bench-table","Key":{"id":item["id"]}})["Item"]==item
            def sqs(i):
                msg = "m"*1024 + str(i)
                rpc(port,"sqs","SendMessage",{"QueueUrl":queue,"MessageBody":msg})
                r = rpc(port,"sqs","ReceiveMessage",{"QueueUrl":queue,"MaxNumberOfMessages":1})["Messages"][0]
                assert r["Body"]==msg
                rpc(port,"sqs","DeleteMessage",{"QueueUrl":queue,"ReceiptHandle":r["ReceiptHandle"]})
            # Warm every path; overwrite the same 100 keys across 5 timed rounds.
            workloads = {"s3_put_get":s3,"ddb_put_get":ddb,"sqs_send_receive_delete":sqs}
            for f in workloads.values():
                measure(f, 10)
            for name in workloads:
                result["samples_ms"][name] = []
            for _ in range(5):
                for name,f in workloads.items():
                    result["samples_ms"][name].extend(measure(f,100))
            # Synchronous publish to async queue, with 10 ms polling and a 5 s deadline.
            arn = f"arn:aws:sqs:{REGION}:{ACCOUNT}:bench-q"
            rpc(port,"events","PutRule",{"Name":"bench-rule","EventPattern":json.dumps({"source":["bench"]}),"State":"ENABLED"})
            rpc(port,"events","PutTargets",{"Rule":"bench-rule","Targets":[{"Id":"target","Arn":arn}]})
            def event(i):
                r = rpc(port,"events","PutEvents",{"Entries":[{"Source":"bench","DetailType":"sample","Detail":json.dumps({"i":i})}]})
                assert r["FailedEntryCount"]==0
                deadline = time.monotonic()+5
                while time.monotonic()<deadline:
                    msgs = rpc(port,"sqs","ReceiveMessage",{"QueueUrl":queue,"MaxNumberOfMessages":1}).get("Messages",[])
                    if msgs:
                        assert json.loads(msgs[0]["Body"])["detail"]["i"]==i
                        rpc(port,"sqs","DeleteMessage",{"QueueUrl":queue,"ReceiptHandle":msgs[0]["ReceiptHandle"]})
                        return
                    time.sleep(.01)
                raise AssertionError("event delivery timeout")
            measure(event,3)
            result["samples_ms"]["event_to_sqs_ack"] = measure(event,50)
            result["checks"]["account_isolation_s3"] = request(port,"GET","/bench-bucket/obj-0",headers={"X-LocalCloud-Account-Id":"111111111111"},expected=404) is not None
            # KMS round trip + wrong context; secret storage uses the same local KMS.
            key = rpc(port,"kms","CreateKey",{})["KeyMetadata"]["KeyId"]
            plain = base64.b64encode(b"bench synthetic secret").decode()
            enc = rpc(port,"kms","Encrypt",{"KeyId":key,"Plaintext":plain,"EncryptionContext":{"test":"yes"}})["CiphertextBlob"]
            assert rpc(port,"kms","Decrypt",{"CiphertextBlob":enc,"EncryptionContext":{"test":"yes"}})["Plaintext"]==plain
            rpc(port,"kms","Decrypt",{"CiphertextBlob":enc,"EncryptionContext":{"test":"no"}},expected=400)
            result["checks"]["kms_context_roundtrip_and_rejection"] = True
            rpc(port,"secrets","CreateSecret",{"Name":"bench-secret","SecretString":"synthetic-plaintext-only"})
            assert rpc(port,"secrets","GetSecretValue",{"SecretId":"bench-secret"})["SecretString"]=="synthetic-plaintext-only"
            with eng.db.transaction() as c:
                assert "synthetic-plaintext-only" not in c.execute("SELECT secret_string FROM sm_versions").fetchone()[0]
            result["checks"]["secret_ciphertext_storage"] = True
        finally:
            eng.stop()
        eng = LocalCloudEngine(Path(d)/"data",port=0)
        port = eng.start()
        try:
            assert request(port,"GET","/bench-bucket/obj-0")==data
            assert rpc(port,"ddb","GetItem",{"TableName":"bench-table","Key":{"id":{"S":"item-0"}}})["Item"]["payload"]["S"]=="x"*1024
            assert rpc(port,"secrets","GetSecretValue",{"SecretId":"bench-secret"})["SecretString"]=="synthetic-plaintext-only"
            result["checks"]["engine_restart_persistence_s3_ddb_secret"] = True
            eng.event_worker.stop()
            with eng.db.transaction() as c:
                rec = eng.outbox.record(c,"Test","bench",ACCOUNT,REGION,arn,{"recover":True})
                c.execute("UPDATE outbox_events SET status='CLAIMED',worker_id='stale',lease_expires_at=? WHERE event_id=?",(time.time()-60,rec))
                bad = eng.outbox.record(c,"Test","bench",ACCOUNT,REGION,"arn:aws:sqs:us-east-1:111111111111:other",{"bad":True})
            for _ in range(3):
                eng.event_worker.process_once()
                with eng.db.transaction() as c:
                    c.execute("UPDATE outbox_events SET next_retry_at=0 WHERE status='RETRY_SCHEDULED'")
            with eng.db.transaction() as c:
                assert c.execute("SELECT status FROM outbox_events WHERE event_id=?",(rec,)).fetchone()[0]=="DELIVERED"
                assert c.execute("SELECT status FROM outbox_events WHERE event_id=?",(bad,)).fetchone()[0]=="DEAD_LETTER"
                assert c.execute("SELECT count(*) FROM sqs_messages WHERE queue_name='bench-q'").fetchone()[0]==1
                # Replay the same delivery ID: local database-backed delivery should deduplicate.
                c.execute("UPDATE outbox_events SET status='CLAIMED',lease_expires_at=? WHERE event_id=?",(time.time()-60,rec))
            eng.event_worker.process_once()
            with eng.db.transaction() as c:
                assert c.execute("SELECT count(*) FROM sqs_messages WHERE queue_name='bench-q'").fetchone()[0]==1
            result["checks"]["expired_lease_recovery_and_replay_dedup"] = True
            result["checks"]["cross_account_target_dead_letter"] = True
        finally:
            eng.stop()
        strict = LocalCloudEngine(Path(d)/"strict",port=0,auth_mode="strict")
        port = strict.start()
        try:
            request(port,"GET","/",expected=403)
            result["checks"]["strict_missing_signature_rejected"] = True
        finally:
            strict.stop()
    result["summary"] = {name:stats(times) for name,times in result["samples_ms"].items()}
    print(json.dumps(result, indent=2))

if __name__=="__main__":
    main()
