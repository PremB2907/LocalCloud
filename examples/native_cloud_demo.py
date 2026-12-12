from __future__ import annotations

import io
import json
import tempfile
import urllib.request
import zipfile

import boto3
from botocore.config import Config

from localcloud.engine import LocalCloudEngine


def _client(service: str, endpoint: str):
    cfg = Config(s3={"addressing_style": "path"} if service == "s3" else None, retries={"max_attempts": 0})
    return boto3.client(
        service,
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id="000000000000",
        aws_secret_access_key="test",
        config=cfg,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="lc-demo-") as tmp:
        eng = LocalCloudEngine(data_dir=tmp, host="127.0.0.1", port=0)
        port = eng.start(background=True)
        ep = f"http://127.0.0.1:{port}"
        results: list[tuple[str, str]] = []

        try:
            with urllib.request.urlopen(f"{ep}/_localcloud/health") as r:
                assert json.loads(r.read())["status"] == "ok"
            results.append(("1. Native health", "PASS"))

            sts = _client("sts", ep)
            assert sts.get_caller_identity()["Account"] == "000000000000"
            results.append(("2. STS GetCallerIdentity", "PASS"))

            s3 = _client("s3", ep)
            s3.create_bucket(Bucket="demo-b")
            s3.put_object(Bucket="demo-b", Key="k.txt", Body=b"localcloud")
            assert s3.get_object(Bucket="demo-b", Key="k.txt")["Body"].read() == b"localcloud"
            results.append(("3. S3 CRUD", "PASS"))

            ddb = _client("dynamodb", ep)
            ddb.create_table(
                TableName="demo-t",
                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
            ddb.put_item(TableName="demo-t", Item={"pk": {"S": "1"}, "v": {"S": "ok"}})
            assert ddb.get_item(TableName="demo-t", Key={"pk": {"S": "1"}})["Item"]["v"]["S"] == "ok"
            results.append(("4. DynamoDB CRUD", "PASS"))

            sqs = _client("sqs", ep)
            sns = _client("sns", ep)
            q_url = sqs.create_queue(QueueName="demo-q")["QueueUrl"]
            q_arn = sqs.get_queue_attributes(QueueUrl=q_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
            t_arn = sns.create_topic(Name="demo-t")["TopicArn"]
            sns.subscribe(TopicArn=t_arn, Protocol="sqs", Endpoint=q_arn)
            sns.publish(TopicArn=t_arn, Message="fanout-ok")
            msgs = sqs.receive_message(QueueUrl=q_url, MaxNumberOfMessages=1)["Messages"]
            assert json.loads(msgs[0]["Body"])["Message"] == "fanout-ok"
            results.append(("5. SQS + SNS fan-out", "PASS"))

            lam = _client("lambda", ep)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("h.py", "def fn(e, c):\n    print('demo-log')\n    return {'ok': True}\n")
            lam.create_function(
                FunctionName="demo-fn",
                Runtime="python3.12",
                Role="arn:aws:iam::000000000000:role/r",
                Handler="h.fn",
                Code={"ZipFile": buf.getvalue()},
            )
            inv = lam.invoke(FunctionName="demo-fn", Payload=b"{}")
            assert json.loads(inv["Payload"].read())["ok"] is True
            results.append(("6. Lambda invoke + Logs", "PASS"))

            cw = _client("cloudwatch", ep)
            cw.put_metric_data(Namespace="Demo", MetricData=[{"MetricName": "M1", "Value": 1.0}])
            assert len(cw.list_metrics(Namespace="Demo")["Metrics"]) == 1
            results.append(("7. CloudWatch Metrics", "PASS"))

            kms = _client("kms", ep)
            kid = kms.create_key(Description="demo")["KeyMetadata"]["KeyId"]
            ct = kms.encrypt(KeyId=kid, Plaintext=b"secret")["CiphertextBlob"]
            assert kms.decrypt(CiphertextBlob=ct)["Plaintext"] == b"secret"
            results.append(("8. KMS Encrypt/Decrypt", "PASS"))
        finally:
            eng.stop()

        for name, status in results:
            print(f"{name}: {status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

