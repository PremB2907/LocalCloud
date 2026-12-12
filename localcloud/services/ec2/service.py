from __future__ import annotations

from datetime import datetime, timezone
import json
import secrets
from xml.sax.saxutils import escape

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database
from localcloud.runtime.containers import ContainerRuntime
from localcloud.services.ec2.networking_and_ebs import VPC_EBS_OPERATIONS, VPCEBSHandler


EC2_OPERATIONS = [
    OperationSpec("ec2", "DescribeImages", "ec2-query"),
    OperationSpec("ec2", "DescribeInstanceTypes", "ec2-query"),
    OperationSpec("ec2", "RunInstances", "ec2-query"),
    OperationSpec("ec2", "DescribeInstances", "ec2-query"),
    OperationSpec("ec2", "StartInstances", "ec2-query"),
    OperationSpec("ec2", "StopInstances", "ec2-query"),
    OperationSpec("ec2", "RebootInstances", "ec2-query"),
    OperationSpec("ec2", "TerminateInstances", "ec2-query"),
    OperationSpec("ec2", "DescribeInstanceStatus", "ec2-query"),
    OperationSpec("ec2", "CreateTags", "ec2-query"),
    OperationSpec("ec2", "DeleteTags", "ec2-query"),
    OperationSpec("ec2", "CreateKeyPair", "ec2-query"),
    OperationSpec("ec2", "DescribeKeyPairs", "ec2-query"),
    OperationSpec("ec2", "DeleteKeyPair", "ec2-query"),
] + VPC_EBS_OPERATIONS

NATIVE_AMIS = [
    {"ImageId": "ami-localcloud-ubuntu-2404", "Name": "localcloud-ubuntu-24.04", "DockerImage": "ubuntu:24.04"},
    {"ImageId": "ami-localcloud-alpine-320", "Name": "localcloud-alpine-3.20", "DockerImage": "alpine:3.20"},
]

INSTANCE_TYPES = [
    {"InstanceType": "t3.micro", "VCpus": 1, "MemoryMiB": 1024},
    {"InstanceType": "t3.small", "VCpus": 2, "MemoryMiB": 2048},
    {"InstanceType": "t3.medium", "VCpus": 2, "MemoryMiB": 4096},
]


class EC2Service:
    """Native EC2 compute orchestrator (container-backed simulation)."""

    def __init__(self, db: Database, runtime: ContainerRuntime | None = None) -> None:
        self.db = db
        self.runtime = runtime or ContainerRuntime()
        self._vpc_ebs = VPCEBSHandler(db)
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ec2_instances (
                    instance_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    image_id TEXT NOT NULL,
                    instance_type TEXT NOT NULL,
                    state TEXT NOT NULL,
                    private_ip TEXT NOT NULL,
                    key_name TEXT DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '{}',
                    launch_time TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ec2_key_pairs (
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    key_name TEXT NOT NULL,
                    key_pair_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    PRIMARY KEY (account_id, region, key_name)
                );
                """
            )

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        form = ctx.extra.get("form", {})
        op = ctx.operation
        if op == "DescribeImages":
            return self._describe_images(ctx)
        if op == "DescribeInstanceTypes":
            return self._describe_instance_types(ctx)
        if op == "RunInstances":
            return self._run_instances(ctx, form)
        if op == "DescribeInstances":
            return self._describe_instances(ctx)
        if op == "StartInstances":
            return self._transition(ctx, form, "running", "StartInstances")
        if op == "StopInstances":
            return self._transition(ctx, form, "stopped", "StopInstances")
        if op == "RebootInstances":
            return self._xml("RebootInstances", "<return>true</return>", ctx.request_id)
        if op == "TerminateInstances":
            return self._transition(ctx, form, "terminated", "TerminateInstances")
        if op == "DescribeInstanceStatus":
            return self._describe_instance_status(ctx)
        if op == "CreateTags":
            return self._create_tags(ctx, form)
        if op == "DeleteTags":
            return self._delete_tags(ctx, form)
        if op == "CreateKeyPair":
            return self._create_key_pair(ctx, form)
        if op == "DescribeKeyPairs":
            return self._describe_key_pairs(ctx)
        if op == "DeleteKeyPair":
            return self._delete_key_pair(ctx, form)
        vpc_ebs_resp = self._vpc_ebs.handle(ctx, form)
        if vpc_ebs_resp is not None:
            return vpc_ebs_resp
        raise AWSError("InvalidAction", f"Unsupported EC2 operation: {op}", 400, "ec2-query")

    def _xml(self, op: str, inner: str, request_id: str) -> tuple[int, dict[str, str], bytes]:
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<{op}Response xmlns="http://ec2.amazonaws.com/doc/2016-11-15/">'
            f"<requestId>{escape(request_id)}</requestId>"
            f"{inner}"
            f"</{op}Response>"
        )
        return 200, {"Content-Type": "text/xml; charset=utf-8"}, body.encode("utf-8")

    def _describe_images(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        items = "".join(
            f"<item><imageId>{a['ImageId']}</imageId><name>{a['Name']}</name><imageState>available</imageState></item>"
            for a in NATIVE_AMIS
        )
        return self._xml("DescribeImages", f"<imagesSet>{items}</imagesSet>", ctx.request_id)

    def _describe_instance_types(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        items = "".join(
            f"<item><instanceType>{t['InstanceType']}</instanceType>"
            f"<vCpuInfo><defaultVCpus>{t['VCpus']}</defaultVCpus></vCpuInfo>"
            f"<memoryInfo><sizeInMiB>{t['MemoryMiB']}</sizeInMiB></memoryInfo></item>"
            for t in INSTANCE_TYPES
        )
        return self._xml("DescribeInstanceTypes", f"<instanceTypeSet>{items}</instanceTypeSet>", ctx.request_id)

    def _instance_xml(self, r) -> str:
        code = {"pending": 0, "running": 16, "shutting-down": 32, "terminated": 48, "stopped": 80}.get(r["state"], 16)
        tags = json.loads(r["tags_json"])
        tag_xml = "".join(f"<item><key>{escape(k)}</key><value>{escape(v)}</value></item>" for k, v in tags.items())
        return (
            "<item>"
            f"<instanceId>{escape(r['instance_id'])}</instanceId>"
            f"<imageId>{escape(r['image_id'])}</imageId>"
            f"<instanceState><code>{code}</code><name>{escape(r['state'])}</name></instanceState>"
            f"<instanceType>{escape(r['instance_type'])}</instanceType>"
            f"<privateIpAddress>{escape(r['private_ip'])}</privateIpAddress>"
            f"<keyName>{escape(r['key_name'])}</keyName>"
            f"<launchTime>{escape(r['launch_time'])}</launchTime>"
            f"<tagSet>{tag_xml}</tagSet>"
            "</item>"
        )

    def _run_instances(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        image_id = (form.get("ImageId") or ["ami-localcloud-alpine-320"])[0]
        inst_type = (form.get("InstanceType") or ["t3.micro"])[0]
        key_name = (form.get("KeyName") or [""])[0]
        count = max(1, min(int((form.get("MaxCount") or ["1"])[0]), 5))
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        docker_img = next((a["DockerImage"] for a in NATIVE_AMIS if a["ImageId"] == image_id), "alpine:3.20")
        use_docker = self.runtime.is_available()

        created_rows = []
        with self.db.transaction() as conn:
            for _ in range(count):
                iid = "i-" + secrets.token_hex(8)
                ip = f"10.0.0.{secrets.randbelow(200) + 10}"
                conn.execute(
                    """
                    INSERT INTO ec2_instances (instance_id, account_id, region, image_id, instance_type, state, private_ip, key_name, launch_time)
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                    """,
                    (iid, ctx.account_id, ctx.region, image_id, inst_type, ip, key_name, now),
                )
                if use_docker:
                    ok, msg = self.runtime.run_instance(
                        iid, image=docker_img, account_id=ctx.account_id, region=ctx.region
                    )
                    if not ok:
                        conn.execute("UPDATE ec2_instances SET state='terminated' WHERE instance_id=?", (iid,))
                        raise AWSError("InternalError", f"EC2 runtime startup failed: {msg}", 500, "ec2-query")
                conn.execute("UPDATE ec2_instances SET state='running' WHERE instance_id=?", (iid,))
                created_rows.append(
                    conn.execute("SELECT * FROM ec2_instances WHERE instance_id=?", (iid,)).fetchone()
                )
        items = "".join(self._instance_xml(r) for r in created_rows)
        return self._xml("RunInstances", f"<instancesSet>{items}</instancesSet>", ctx.request_id)

    def _describe_instances(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM ec2_instances WHERE account_id=? AND region=? ORDER BY launch_time DESC",
                (ctx.account_id, ctx.region),
            ).fetchall()
        items = "".join(self._instance_xml(r) for r in rows)
        res_xml = f"<reservationSet><item><reservationId>r-localcloud</reservationId><instancesSet>{items}</instancesSet></item></reservationSet>" if rows else "<reservationSet/>"
        return self._xml("DescribeInstances", res_xml, ctx.request_id)

    def _transition(self, ctx: RequestContext, form: dict, target_state: str, op: str) -> tuple[int, dict[str, str], bytes]:
        ids = [v[0] for k, v in form.items() if k.startswith("InstanceId.") and v]
        use_docker = self.runtime.is_available()
        items = []
        with self.db.transaction() as conn:
            for iid in ids:
                r = conn.execute(
                    "SELECT state FROM ec2_instances WHERE instance_id=? AND account_id=? AND region=?",
                    (iid, ctx.account_id, ctx.region),
                ).fetchone()
                if not r:
                    raise AWSError("InvalidInstanceID.NotFound", f"Instance {iid} not found", 400, "ec2-query")
                prev = r["state"]
                if use_docker:
                    owned, reason = self.runtime.verify_ownership(iid, ctx.account_id, ctx.region)
                    if not owned:
                        raise AWSError("UnauthorizedOperation", f"Runtime ownership check failed: {reason}", 403, "ec2-query")
                    if target_state == "running":
                        self.runtime.start_instance(iid)
                    elif target_state == "stopped":
                        self.runtime.stop_instance(iid)
                    elif target_state == "terminated":
                        self.runtime.terminate_instance(iid)
                conn.execute("UPDATE ec2_instances SET state=? WHERE instance_id=?", (target_state, iid))
                items.append(
                    f"<item><instanceId>{escape(iid)}</instanceId>"
                    f"<currentState><name>{target_state}</name></currentState>"
                    f"<previousState><name>{prev}</name></previousState></item>"
                )
        return self._xml(op, f"<instancesSet>{''.join(items)}</instancesSet>", ctx.request_id)

    def _describe_instance_status(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT instance_id, state FROM ec2_instances WHERE account_id=? AND region=? AND state='running'",
                (ctx.account_id, ctx.region),
            ).fetchall()
        items = "".join(
            f"<item><instanceId>{escape(r['instance_id'])}</instanceId>"
            "<instanceState><code>16</code><name>running</name></instanceState>"
            "<systemStatus><status>ok</status></systemStatus>"
            "<instanceStatus><status>ok</status></instanceStatus></item>"
            for r in rows
        )
        return self._xml("DescribeInstanceStatus", f"<instanceStatusSet>{items}</instanceStatusSet>", ctx.request_id)

    def _create_tags(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        rids = [v[0] for k, v in form.items() if k.startswith("ResourceId.") and v]
        tags = {}
        for k, v in form.items():
            if k.startswith("Tag.") and k.endswith(".Key") and v:
                prefix = k[:-4]
                tags[v[0]] = (form.get(f"{prefix}.Value") or [""])[0]
        with self.db.transaction() as conn:
            for rid in rids:
                r = conn.execute("SELECT tags_json FROM ec2_instances WHERE instance_id=?", (rid,)).fetchone()
                if r:
                    cur = json.loads(r["tags_json"])
                    cur.update(tags)
                    conn.execute("UPDATE ec2_instances SET tags_json=? WHERE instance_id=?", (json.dumps(cur), rid))
        return self._xml("CreateTags", "<return>true</return>", ctx.request_id)

    def _delete_tags(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        rids = [v[0] for k, v in form.items() if k.startswith("ResourceId.") and v]
        keys = [v[0] for k, v in form.items() if k.startswith("Tag.") and k.endswith(".Key") and v]
        with self.db.transaction() as conn:
            for rid in rids:
                r = conn.execute("SELECT tags_json FROM ec2_instances WHERE instance_id=?", (rid,)).fetchone()
                if r:
                    cur = json.loads(r["tags_json"])
                    for k in keys:
                        cur.pop(k, None)
                    conn.execute("UPDATE ec2_instances SET tags_json=? WHERE instance_id=?", (json.dumps(cur), rid))
        return self._xml("DeleteTags", "<return>true</return>", ctx.request_id)

    def _create_key_pair(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("KeyName") or [""])[0]
        kpid = "key-" + secrets.token_hex(8)
        fp = ":".join(secrets.token_hex(1) for _ in range(16))
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO ec2_key_pairs (account_id, region, key_name, key_pair_id, fingerprint) VALUES (?, ?, ?, ?, ?)",
                (ctx.account_id, ctx.region, name, kpid, fp),
            )
        return self._xml(
            "CreateKeyPair",
            f"<keyName>{escape(name)}</keyName><keyPairId>{kpid}</keyPairId><keyFingerprint>{fp}</keyFingerprint><keyMaterial>-----BEGIN RSA PRIVATE KEY-----\nlocalcloud-key\n-----END RSA PRIVATE KEY-----</keyMaterial>",
            ctx.request_id,
        )

    def _describe_key_pairs(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT key_name, key_pair_id, fingerprint FROM ec2_key_pairs WHERE account_id=? AND region=?",
                (ctx.account_id, ctx.region),
            ).fetchall()
        items = "".join(
            f"<item><keyName>{escape(r['key_name'])}</keyName><keyPairId>{r['key_pair_id']}</keyPairId><keyFingerprint>{r['fingerprint']}</keyFingerprint></item>"
            for r in rows
        )
        return self._xml("DescribeKeyPairs", f"<keySet>{items}</keySet>", ctx.request_id)

    def _delete_key_pair(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes]:
        name = (form.get("KeyName") or [""])[0]
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM ec2_key_pairs WHERE account_id=? AND region=? AND key_name=?", (ctx.account_id, ctx.region, name))
        return self._xml("DeleteKeyPair", "<return>true</return>", ctx.request_id)

