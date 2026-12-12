from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import secrets
from xml.sax.saxutils import escape

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


VPC_EBS_OPERATIONS = [
    OperationSpec("ec2", "CreateVpc", "ec2-query"),
    OperationSpec("ec2", "DescribeVpcs", "ec2-query"),
    OperationSpec("ec2", "DeleteVpc", "ec2-query"),
    OperationSpec("ec2", "CreateSubnet", "ec2-query"),
    OperationSpec("ec2", "DescribeSubnets", "ec2-query"),
    OperationSpec("ec2", "DeleteSubnet", "ec2-query"),
    OperationSpec("ec2", "CreateSecurityGroup", "ec2-query"),
    OperationSpec("ec2", "DescribeSecurityGroups", "ec2-query"),
    OperationSpec("ec2", "DeleteSecurityGroup", "ec2-query"),
    OperationSpec("ec2", "CreateVolume", "ec2-query"),
    OperationSpec("ec2", "DescribeVolumes", "ec2-query"),
    OperationSpec("ec2", "DeleteVolume", "ec2-query"),
    OperationSpec("ec2", "AttachVolume", "ec2-query"),
    OperationSpec("ec2", "DetachVolume", "ec2-query"),
    OperationSpec("ec2", "CreateSnapshot", "ec2-query"),
    OperationSpec("ec2", "DescribeSnapshots", "ec2-query"),
    OperationSpec("ec2", "DeleteSnapshot", "ec2-query"),
]


class VPCEBSHandler:
    """Native VPC and EBS resource operations within the EC2 namespace."""

    def __init__(self, db: Database) -> None:
        self.db = db
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ec2_vpcs (
                    vpc_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    cidr_block TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'available'
                );
                CREATE TABLE IF NOT EXISTS ec2_subnets (
                    subnet_id TEXT PRIMARY KEY,
                    vpc_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    cidr_block TEXT NOT NULL,
                    az TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'available'
                );
                CREATE TABLE IF NOT EXISTS ec2_security_groups (
                    group_id TEXT PRIMARY KEY,
                    vpc_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    group_name TEXT NOT NULL,
                    description TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ec2_volumes (
                    volume_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    az TEXT NOT NULL,
                    size_gib INTEGER NOT NULL,
                    volume_type TEXT NOT NULL DEFAULT 'gp3',
                    state TEXT NOT NULL DEFAULT 'available',
                    attached_instance_id TEXT DEFAULT '',
                    device TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ec2_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    volume_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    volume_size INTEGER NOT NULL,
                    description TEXT DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'completed',
                    start_time TEXT NOT NULL
                );
                """
            )

    def _xml(self, op: str, inner: str, request_id: str) -> tuple[int, dict[str, str], bytes]:
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<{op}Response xmlns="http://ec2.amazonaws.com/doc/2016-11-15/">'
            f"<requestId>{escape(request_id)}</requestId>"
            f"{inner}"
            f"</{op}Response>"
        )
        return 200, {"Content-Type": "text/xml; charset=utf-8"}, body.encode("utf-8")

    def handle(self, ctx: RequestContext, form: dict) -> tuple[int, dict[str, str], bytes] | None:
        op = ctx.operation
        if op == "CreateVpc":
            return self._create_vpc(ctx, form)
        if op == "DescribeVpcs":
            return self._describe_vpcs(ctx)
        if op == "DeleteVpc":
            return self._delete_vpc(ctx, form)
        if op == "CreateSubnet":
            return self._create_subnet(ctx, form)
        if op == "DescribeSubnets":
            return self._describe_subnets(ctx)
        if op == "DeleteSubnet":
            return self._delete_subnet(ctx, form)
        if op == "CreateSecurityGroup":
            return self._create_sg(ctx, form)
        if op == "DescribeSecurityGroups":
            return self._describe_sgs(ctx)
        if op == "DeleteSecurityGroup":
            return self._delete_sg(ctx, form)
        if op == "CreateVolume":
            return self._create_volume(ctx, form)
        if op == "DescribeVolumes":
            return self._describe_volumes(ctx)
        if op == "DeleteVolume":
            return self._delete_volume(ctx, form)
        if op == "AttachVolume":
            return self._attach_volume(ctx, form)
        if op == "DetachVolume":
            return self._detach_volume(ctx, form)
        if op == "CreateSnapshot":
            return self._create_snapshot(ctx, form)
        if op == "DescribeSnapshots":
            return self._describe_snapshots(ctx)
        if op == "DeleteSnapshot":
            return self._delete_snapshot(ctx, form)
        return None

    def _create_vpc(self, ctx: RequestContext, form: dict):
        cidr = (form.get("CidrBlock") or [""])[0]
        try:
            ipaddress.ip_network(cidr, strict=True)
        except ValueError as exc:
            raise AWSError("InvalidParameterValue", f"Invalid CIDR block: {exc}", 400, "ec2-query")
        vid = "vpc-" + secrets.token_hex(8)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO ec2_vpcs (vpc_id, account_id, region, cidr_block) VALUES (?, ?, ?, ?)",
                (vid, ctx.account_id, ctx.region, cidr),
            )
        return self._xml("CreateVpc", f"<vpc><vpcId>{vid}</vpcId><state>available</state><cidrBlock>{escape(cidr)}</cidrBlock></vpc>", ctx.request_id)

    def _describe_vpcs(self, ctx: RequestContext):
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM ec2_vpcs WHERE account_id=? AND region=?", (ctx.account_id, ctx.region)).fetchall()
        items = "".join(f"<item><vpcId>{r['vpc_id']}</vpcId><state>{r['state']}</state><cidrBlock>{escape(r['cidr_block'])}</cidrBlock></item>" for r in rows)
        return self._xml("DescribeVpcs", f"<vpcSet>{items}</vpcSet>", ctx.request_id)

    def _delete_vpc(self, ctx: RequestContext, form: dict):
        vid = (form.get("VpcId") or [""])[0]
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM ec2_subnets WHERE vpc_id=?", (vid,)).fetchone():
                raise AWSError("DependencyViolation", f"VPC {vid} has subnets", 400, "ec2-query")
            conn.execute("DELETE FROM ec2_vpcs WHERE vpc_id=? AND account_id=? AND region=?", (vid, ctx.account_id, ctx.region))
        return self._xml("DeleteVpc", "<return>true</return>", ctx.request_id)

    def _create_subnet(self, ctx: RequestContext, form: dict):
        vid = (form.get("VpcId") or [""])[0]
        cidr = (form.get("CidrBlock") or [""])[0]
        az = (form.get("AvailabilityZone") or [f"{ctx.region}a"])[0]
        try:
            sub_net = ipaddress.ip_network(cidr, strict=True)
        except ValueError as exc:
            raise AWSError("InvalidParameterValue", f"Invalid subnet CIDR: {exc}", 400, "ec2-query")

        with self.db.transaction() as conn:
            vpc = conn.execute("SELECT cidr_block FROM ec2_vpcs WHERE vpc_id=? AND account_id=? AND region=?", (vid, ctx.account_id, ctx.region)).fetchone()
            if not vpc:
                raise AWSError("InvalidVpcID.NotFound", f"VPC {vid} not found", 400, "ec2-query")
            vpc_net = ipaddress.ip_network(vpc["cidr_block"], strict=True)
            if not sub_net.subnet_of(vpc_net):
                raise AWSError("InvalidSubnet.Range", f"Subnet {cidr} is outside VPC {vpc['cidr_block']}", 400, "ec2-query")
            for existing in conn.execute("SELECT cidr_block FROM ec2_subnets WHERE vpc_id=?", (vid,)).fetchall():
                if sub_net.overlaps(ipaddress.ip_network(existing["cidr_block"], strict=True)):
                    raise AWSError("InvalidSubnet.Conflict", f"Subnet {cidr} overlaps {existing['cidr_block']}", 400, "ec2-query")
            sid = "subnet-" + secrets.token_hex(8)
            conn.execute(
                "INSERT INTO ec2_subnets (subnet_id, vpc_id, account_id, region, cidr_block, az) VALUES (?, ?, ?, ?, ?, ?)",
                (sid, vid, ctx.account_id, ctx.region, cidr, az),
            )
        return self._xml("CreateSubnet", f"<subnet><subnetId>{sid}</subnetId><vpcId>{vid}</vpcId><state>available</state><cidrBlock>{escape(cidr)}</cidrBlock><availabilityZone>{escape(az)}</availabilityZone></subnet>", ctx.request_id)

    def _describe_subnets(self, ctx: RequestContext):
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM ec2_subnets WHERE account_id=? AND region=?", (ctx.account_id, ctx.region)).fetchall()
        items = "".join(f"<item><subnetId>{r['subnet_id']}</subnetId><vpcId>{r['vpc_id']}</vpcId><state>{r['state']}</state><cidrBlock>{escape(r['cidr_block'])}</cidrBlock><availabilityZone>{escape(r['az'])}</availabilityZone></item>" for r in rows)
        return self._xml("DescribeSubnets", f"<subnetSet>{items}</subnetSet>", ctx.request_id)

    def _delete_subnet(self, ctx: RequestContext, form: dict):
        sid = (form.get("SubnetId") or [""])[0]
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM ec2_subnets WHERE subnet_id=? AND account_id=? AND region=?", (sid, ctx.account_id, ctx.region))
        return self._xml("DeleteSubnet", "<return>true</return>", ctx.request_id)

    def _create_sg(self, ctx: RequestContext, form: dict):
        gname = (form.get("GroupName") or [""])[0]
        desc = (form.get("GroupDescription") or [""])[0]
        vid = (form.get("VpcId") or ["vpc-default"])[0]
        gid = "sg-" + secrets.token_hex(8)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO ec2_security_groups (group_id, vpc_id, account_id, region, group_name, description) VALUES (?, ?, ?, ?, ?, ?)",
                (gid, vid, ctx.account_id, ctx.region, gname, desc),
            )
        return self._xml("CreateSecurityGroup", f"<return>true</return><groupId>{gid}</groupId>", ctx.request_id)

    def _describe_sgs(self, ctx: RequestContext):
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM ec2_security_groups WHERE account_id=? AND region=?", (ctx.account_id, ctx.region)).fetchall()
        items = "".join(f"<item><groupId>{r['group_id']}</groupId><groupName>{escape(r['group_name'])}</groupName><groupDescription>{escape(r['description'])}</groupDescription><vpcId>{r['vpc_id']}</vpcId></item>" for r in rows)
        return self._xml("DescribeSecurityGroups", f"<securityGroupInfo>{items}</securityGroupInfo>", ctx.request_id)

    def _delete_sg(self, ctx: RequestContext, form: dict):
        gid = (form.get("GroupId") or [""])[0]
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM ec2_security_groups WHERE group_id=? AND account_id=? AND region=?", (gid, ctx.account_id, ctx.region))
        return self._xml("DeleteSecurityGroup", "<return>true</return>", ctx.request_id)

    def _create_volume(self, ctx: RequestContext, form: dict):
        size = int((form.get("Size") or ["8"])[0])
        if size <= 0:
            raise AWSError("InvalidParameterValue", "Volume size must be positive", 400, "ec2-query")
        az = (form.get("AvailabilityZone") or [f"{ctx.region}a"])[0]
        vtype = (form.get("VolumeType") or ["gp3"])[0]
        vid = "vol-" + secrets.token_hex(8)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO ec2_volumes (volume_id, account_id, region, az, size_gib, volume_type, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (vid, ctx.account_id, ctx.region, az, size, vtype, now),
            )
        return self._xml("CreateVolume", f"<volumeId>{vid}</volumeId><size>{size}</size><availabilityZone>{escape(az)}</availabilityZone><volumeType>{escape(vtype)}</volumeType><status>available</status><createTime>{now}</createTime>", ctx.request_id)

    def _describe_volumes(self, ctx: RequestContext):
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM ec2_volumes WHERE account_id=? AND region=?", (ctx.account_id, ctx.region)).fetchall()
        items = []
        for r in rows:
            att = (
                f"<attachmentSet><item><volumeId>{r['volume_id']}</volumeId><instanceId>{r['attached_instance_id']}</instanceId><device>{escape(r['device'])}</device><status>attached</status></item></attachmentSet>"
                if r["attached_instance_id"]
                else "<attachmentSet/>"
            )
            items.append(f"<item><volumeId>{r['volume_id']}</volumeId><size>{r['size_gib']}</size><availabilityZone>{escape(r['az'])}</availabilityZone><volumeType>{escape(r['volume_type'])}</volumeType><status>{r['state']}</status><createTime>{r['created_at']}</createTime>{att}</item>")
        return self._xml("DescribeVolumes", f"<volumeSet>{''.join(items)}</volumeSet>", ctx.request_id)

    def _delete_volume(self, ctx: RequestContext, form: dict):
        vid = (form.get("VolumeId") or [""])[0]
        with self.db.transaction() as conn:
            r = conn.execute("SELECT state FROM ec2_volumes WHERE volume_id=? AND account_id=? AND region=?", (vid, ctx.account_id, ctx.region)).fetchone()
            if not r:
                raise AWSError("InvalidVolume.NotFound", f"Volume {vid} not found", 400, "ec2-query")
            if r["state"] == "in-use":
                raise AWSError("VolumeInUse", f"Volume {vid} is currently attached", 400, "ec2-query")
            conn.execute("DELETE FROM ec2_volumes WHERE volume_id=?", (vid,))
        return self._xml("DeleteVolume", "<return>true</return>", ctx.request_id)

    def _attach_volume(self, ctx: RequestContext, form: dict):
        vid = (form.get("VolumeId") or [""])[0]
        iid = (form.get("InstanceId") or [""])[0]
        dev = (form.get("Device") or ["/dev/sdf"])[0]
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE ec2_volumes SET state='in-use', attached_instance_id=?, device=? WHERE volume_id=? AND account_id=? AND region=?",
                (iid, dev, vid, ctx.account_id, ctx.region),
            )
        return self._xml("AttachVolume", f"<volumeId>{vid}</volumeId><instanceId>{iid}</instanceId><device>{escape(dev)}</device><status>attached</status>", ctx.request_id)

    def _detach_volume(self, ctx: RequestContext, form: dict):
        vid = (form.get("VolumeId") or [""])[0]
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE ec2_volumes SET state='available', attached_instance_id='', device='' WHERE volume_id=? AND account_id=? AND region=?",
                (vid, ctx.account_id, ctx.region),
            )
        return self._xml("DetachVolume", f"<volumeId>{vid}</volumeId><status>detached</status>", ctx.request_id)

    def _create_snapshot(self, ctx: RequestContext, form: dict):
        vid = (form.get("VolumeId") or [""])[0]
        desc = (form.get("Description") or [""])[0]
        sid = "snap-" + secrets.token_hex(8)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.db.transaction() as conn:
            v = conn.execute("SELECT size_gib FROM ec2_volumes WHERE volume_id=? AND account_id=? AND region=?", (vid, ctx.account_id, ctx.region)).fetchone()
            if not v:
                raise AWSError("InvalidVolume.NotFound", f"Volume {vid} not found", 400, "ec2-query")
            conn.execute(
                "INSERT INTO ec2_snapshots (snapshot_id, volume_id, account_id, region, volume_size, description, start_time) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, vid, ctx.account_id, ctx.region, v["size_gib"], desc, now),
            )
        return self._xml("CreateSnapshot", f"<snapshotId>{sid}</snapshotId><volumeId>{vid}</volumeId><status>completed</status><volumeSize>{v['size_gib']}</volumeSize><description>{escape(desc)}</description><startTime>{now}</startTime>", ctx.request_id)

    def _describe_snapshots(self, ctx: RequestContext):
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM ec2_snapshots WHERE account_id=? AND region=?", (ctx.account_id, ctx.region)).fetchall()
        items = "".join(f"<item><snapshotId>{r['snapshot_id']}</snapshotId><volumeId>{r['volume_id']}</volumeId><status>{r['state']}</status><volumeSize>{r['volume_size']}</volumeSize><description>{escape(r['description'])}</description><startTime>{r['start_time']}</startTime></item>" for r in rows)
        return self._xml("DescribeSnapshots", f"<snapshotSet>{items}</snapshotSet>", ctx.request_id)

    def _delete_snapshot(self, ctx: RequestContext, form: dict):
        sid = (form.get("SnapshotId") or [""])[0]
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM ec2_snapshots WHERE snapshot_id=? AND account_id=? AND region=?", (sid, ctx.account_id, ctx.region))
        return self._xml("DeleteSnapshot", "<return>true</return>", ctx.request_id)

