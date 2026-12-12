from __future__ import annotations

import json
import urllib.request
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
import pytest

from localcloud.engine import LocalCloudEngine


@pytest.fixture
def native_engine(tmp_path):
    engine = LocalCloudEngine(data_dir=tmp_path / "data", host="127.0.0.1", port=0)
    port = engine.start(background=True)
    yield f"http://127.0.0.1:{port}", tmp_path / "data"
    engine.stop()


def _client(service: str, endpoint: str, region: str = "us-east-1", access_key: str = "000000000000"):
    cfg = Config(
        s3={"addressing_style": "path"} if service == "s3" else None,
        retries={"max_attempts": 0},
    )
    return boto3.client(
        service,
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=access_key,
        aws_secret_access_key="test",
        config=cfg,
    )


def test_health_and_compatibility(native_engine):
    endpoint, _ = native_engine
    with urllib.request.urlopen(f"{endpoint}/_localcloud/health") as resp:
        health = json.loads(resp.read().decode("utf-8"))
    assert health["status"] == "ok"
    assert health["engine"] == "localcloud-native"
    assert set(["sts", "s3", "dynamodb", "sqs", "sns", "logs"]).issubset(health["services"])

    with urllib.request.urlopen(f"{endpoint}/_localcloud/compatibility") as resp:
        compat = json.loads(resp.read().decode("utf-8"))
    assert len(compat["operations"]) >= 30


def test_sts_operations(native_engine):
    endpoint, _ = native_engine
    iam = _client("iam", endpoint, access_key="111122223333")
    iam.create_role(
        RoleName="dev",
        AssumeRolePolicyDocument=json.dumps(
            {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "sts:AssumeRole"}]}
        ),
    )
    sts = _client("sts", endpoint, access_key="111122223333")
    ident = sts.get_caller_identity()
    assert ident["Account"] == "111122223333"
    assert ident["Arn"] == "arn:aws:iam::111122223333:root"

    assumed = sts.assume_role(RoleArn="arn:aws:iam::111122223333:role/dev", RoleSessionName="s1")
    assert assumed["Credentials"]["AccessKeyId"].startswith("ASIA")

    sess = sts.get_session_token()
    assert sess["Credentials"]["SessionToken"]


def test_s3_crud_and_errors(native_engine):
    endpoint, _ = native_engine
    s3 = _client("s3", endpoint)

    s3.create_bucket(Bucket="demo-bucket")
    buckets = [b["Name"] for b in s3.list_buckets()["Buckets"]]
    assert "demo-bucket" in buckets
    s3.head_bucket(Bucket="demo-bucket")

    s3.put_object(Bucket="demo-bucket", Key="hello/world.txt", Body=b"hello localcloud", ContentType="text/plain")
    obj = s3.get_object(Bucket="demo-bucket", Key="hello/world.txt")
    assert obj["Body"].read() == b"hello localcloud"
    assert obj["ContentType"] == "text/plain"

    head = s3.head_object(Bucket="demo-bucket", Key="hello/world.txt")
    assert head["ContentLength"] == 16

    listed = s3.list_objects_v2(Bucket="demo-bucket", Prefix="hello/")
    assert [c["Key"] for c in listed["Contents"]] == ["hello/world.txt"]

    s3.delete_object(Bucket="demo-bucket", Key="hello/world.txt")
    s3.delete_bucket(Bucket="demo-bucket")

    with pytest.raises(ClientError) as exc:
        s3.head_bucket(Bucket="demo-bucket")
    assert exc.value.response["Error"]["Code"] == "404"


def test_dynamodb_crud_and_isolation(native_engine):
    endpoint, _ = native_engine
    ddb_east = _client("dynamodb", endpoint, region="us-east-1")
    ddb_west = _client("dynamodb", endpoint, region="us-west-2")

    ddb_east.create_table(
        TableName="Users",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    assert "Users" in ddb_east.list_tables()["TableNames"]
    assert "Users" not in ddb_west.list_tables()["TableNames"]

    ddb_east.put_item(TableName="Users", Item={"pk": {"S": "u1"}, "score": {"N": "42"}})
    got = ddb_east.get_item(TableName="Users", Key={"pk": {"S": "u1"}})
    assert got["Item"]["score"] == {"N": "42"}

    scanned = ddb_east.scan(TableName="Users")
    assert scanned["Count"] == 1

    ddb_east.delete_item(TableName="Users", Key={"pk": {"S": "u1"}})
    ddb_east.delete_table(TableName="Users")


def test_sqs_and_sns_fanout(native_engine):
    endpoint, _ = native_engine
    sqs = _client("sqs", endpoint)
    sns = _client("sns", endpoint)

    q_url = sqs.create_queue(QueueName="events-q")["QueueUrl"]
    q_arn = sqs.get_queue_attributes(QueueUrl=q_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]

    topic_arn = sns.create_topic(Name="events-topic")["TopicArn"]
    sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=q_arn)
    sns.publish(TopicArn=topic_arn, Message="hello fanout", Subject="subj")

    msgs = sqs.receive_message(QueueUrl=q_url, MaxNumberOfMessages=1)["Messages"]
    assert len(msgs) == 1
    body = json.loads(msgs[0]["Body"])
    assert body["Message"] == "hello fanout"
    assert body["Subject"] == "subj"

    sqs.delete_message(QueueUrl=q_url, ReceiptHandle=msgs[0]["ReceiptHandle"])
    assert sqs.receive_message(QueueUrl=q_url, MaxNumberOfMessages=1).get("Messages", []) == []


def test_cloudwatch_logs_and_persistence_across_restart(tmp_path):
    data_dir = tmp_path / "persist"
    e1 = LocalCloudEngine(data_dir=data_dir, host="127.0.0.1", port=0)
    p1 = e1.start(background=True)
    ep1 = f"http://127.0.0.1:{p1}"

    s3_1 = _client("s3", ep1)
    s3_1.create_bucket(Bucket="persist-b")
    s3_1.put_object(Bucket="persist-b", Key="k1", Body=b"survives")

    logs_1 = _client("logs", ep1)
    logs_1.create_log_group(logGroupName="/localcloud/test")
    logs_1.create_log_stream(logGroupName="/localcloud/test", logStreamName="s1")
    logs_1.put_log_events(
        logGroupName="/localcloud/test",
        logStreamName="s1",
        logEvents=[{"timestamp": 1700000000000, "message": "boot ok"}],
    )
    e1.stop()

    # Restart on same data_dir
    e2 = LocalCloudEngine(data_dir=data_dir, host="127.0.0.1", port=0)
    p2 = e2.start(background=True)
    ep2 = f"http://127.0.0.1:{p2}"
    try:
        s3_2 = _client("s3", ep2)
        assert s3_2.get_object(Bucket="persist-b", Key="k1")["Body"].read() == b"survives"

        logs_2 = _client("logs", ep2)
        events = logs_2.get_log_events(logGroupName="/localcloud/test", logStreamName="s1")["events"]
        assert len(events) == 1
        assert events[0]["message"] == "boot ok"
    finally:
        e2.stop()
