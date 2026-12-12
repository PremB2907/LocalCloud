from __future__ import annotations

import json

import boto3
from botocore.exceptions import ClientError
import pytest

from localcloud.engine import LocalCloudEngine


@pytest.fixture
def engine(tmp_path):
    eng = LocalCloudEngine(data_dir=tmp_path / "data", host="127.0.0.1", port=0)
    port = eng.start(background=True)
    yield f"http://127.0.0.1:{port}"
    eng.stop()


def test_vpc_subnet_overlap_and_sg(engine):
    ec2 = boto3.client("ec2", endpoint_url=engine, region_name="us-east-1", aws_access_key_id="000000000000", aws_secret_access_key="test")

    vpc_id = ec2.create_vpc(CidrBlock="10.10.0.0/16")["Vpc"]["VpcId"]
    assert any(v["VpcId"] == vpc_id for v in ec2.describe_vpcs()["Vpcs"])

    sub1 = ec2.create_subnet(VpcId=vpc_id, CidrBlock="10.10.1.0/24")["Subnet"]["SubnetId"]
    # Overlapping subnet must fail
    with pytest.raises(ClientError):
        ec2.create_subnet(VpcId=vpc_id, CidrBlock="10.10.1.0/25")
    # Out-of-range subnet must fail
    with pytest.raises(ClientError):
        ec2.create_subnet(VpcId=vpc_id, CidrBlock="192.168.1.0/24")

    sg_id = ec2.create_security_group(GroupName="web-sg", Description="web", VpcId=vpc_id)["GroupId"]
    assert any(g["GroupId"] == sg_id for g in ec2.describe_security_groups()["SecurityGroups"])

    # Deleting VPC with subnet must fail
    with pytest.raises(ClientError):
        ec2.delete_vpc(VpcId=vpc_id)

    ec2.delete_security_group(GroupId=sg_id)
    ec2.delete_subnet(SubnetId=sub1)
    ec2.delete_vpc(VpcId=vpc_id)


def test_ebs_volume_attach_and_snapshot(engine):
    ec2 = boto3.client("ec2", endpoint_url=engine, region_name="us-east-1", aws_access_key_id="000000000000", aws_secret_access_key="test")

    vol_id = ec2.create_volume(AvailabilityZone="us-east-1a", Size=20, VolumeType="gp3")["VolumeId"]
    assert any(v["VolumeId"] == vol_id for v in ec2.describe_volumes()["Volumes"])

    ec2.attach_volume(VolumeId=vol_id, InstanceId="i-1234567890abcdef0", Device="/dev/sdf")
    # Deleting in-use volume must fail
    with pytest.raises(ClientError):
        ec2.delete_volume(VolumeId=vol_id)

    snap_id = ec2.create_snapshot(VolumeId=vol_id, Description="backup")["SnapshotId"]
    assert any(s["SnapshotId"] == snap_id for s in ec2.describe_snapshots()["Snapshots"])

    ec2.detach_volume(VolumeId=vol_id)
    ec2.delete_snapshot(SnapshotId=snap_id)
    ec2.delete_volume(VolumeId=vol_id)


def test_eventbridge_rule_lifecycle_and_pattern(engine):
    eb = boto3.client("events", endpoint_url=engine, region_name="us-east-1", aws_access_key_id="000000000000", aws_secret_access_key="test")

    assert eb.test_event_pattern(
        EventPattern=json.dumps({"source": ["app.billing"]}),
        Event=json.dumps({"Source": "app.billing", "DetailType": "InvoicePaid"}),
    )["Result"] is True

    eb.put_rule(Name="r1", EventPattern=json.dumps({"source": ["app.billing"]}), State="ENABLED")
    eb.disable_rule(Name="r1")
    assert eb.describe_rule(Name="r1")["State"] == "DISABLED"
    eb.enable_rule(Name="r1")
    assert eb.describe_rule(Name="r1")["State"] == "ENABLED"

    eb.put_targets(Rule="r1", Targets=[{"Id": "t1", "Arn": "arn:aws:sqs:us-east-1:000000000000:q1"}])
    assert len(eb.list_targets_by_rule(Rule="r1")["Targets"]) == 1
    eb.remove_targets(Rule="r1", Ids=["t1"])
    assert len(eb.list_targets_by_rule(Rule="r1")["Targets"]) == 0

