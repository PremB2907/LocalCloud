from __future__ import annotations

import io
import json
import urllib.request
import zipfile

import boto3
from botocore.config import Config
import pytest

from localcloud.auth.iam_eval import evaluate_policies
from localcloud.auth.sigv4 import verify_sigv4
from localcloud.core.context import RequestContext
from localcloud.engine import LocalCloudEngine


@pytest.fixture
def engine(tmp_path):
    eng = LocalCloudEngine(data_dir=tmp_path / "data", host="127.0.0.1", port=0)
    port = eng.start(background=True)
    yield f"http://127.0.0.1:{port}"
    eng.stop()


def _client(service: str, endpoint: str):
    return boto3.client(
        service,
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id="000000000000",
        aws_secret_access_key="test",
        config=Config(retries={"max_attempts": 0}),
    )


def _make_lambda_zip(code: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("handler.py", code)
    return buf.getvalue()


def test_iam_and_policy_eval(engine):
    iam = _client("iam", engine)
    iam.create_user(UserName="alice")
    users = [u["UserName"] for u in iam.list_users()["Users"]]
    assert "alice" in users

    pol = {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": "s3:*", "Resource": "*"},
            {"Effect": "Deny", "Action": "s3:DeleteBucket", "Resource": "*"},
        ],
    }
    iam.put_user_policy(UserName="alice", PolicyName="p1", PolicyDocument=json.dumps(pol))
    got = iam.get_user_policy(UserName="alice", PolicyName="p1")
    assert got["PolicyName"] == "p1"

    ok, _ = evaluate_policies([pol], "s3:GetObject", "*")
    assert ok is True
    ok_deny, _ = evaluate_policies([pol], "s3:DeleteBucket", "*")
    assert ok_deny is False


def test_sigv4_rejects_missing_and_invalid():
    ctx = RequestContext(method="GET", path="/", headers={}, query_params={}, body=b"")
    ok, msg = verify_sigv4(ctx, lambda _ak: "secret")
    assert ok is False
    assert "Missing" in msg


def test_ec2_and_ssm_parameters(engine):
    ec2 = _client("ec2", engine)
    imgs = ec2.describe_images()["Images"]
    assert any(i["ImageId"] == "ami-localcloud-alpine-320" for i in imgs)

    run = ec2.run_instances(ImageId="ami-localcloud-alpine-320", InstanceType="t3.micro", MinCount=1, MaxCount=1)
    iid = run["Instances"][0]["InstanceId"]
    assert iid.startswith("i-")

    ec2.stop_instances(InstanceIds=[iid])
    ec2.start_instances(InstanceIds=[iid])
    ec2.terminate_instances(InstanceIds=[iid])

    ssm = _client("ssm", engine)
    ssm.put_parameter(Name="/app/env", Value="local", Type="String")
    assert ssm.get_parameter(Name="/app/env")["Parameter"]["Value"] == "local"
    ssm.delete_parameter(Name="/app/env")


def test_lambda_apigw_and_cloudwatch_logs_e2e(engine):
    lam = _client("lambda", engine)
    apigw = _client("apigateway", engine)
    logs = _client("logs", engine)

    code = (
        "def lambda_handler(event, context):\n"
        "    print('apigw-lambda-log-line')\n"
        "    return {'statusCode': 200, 'body': 'hello from native lambda'}\n"
    )
    fn = lam.create_function(
        FunctionName="hello-fn",
        Runtime="python3.12",
        Role="arn:aws:iam::000000000000:role/r",
        Handler="handler.lambda_handler",
        Code={"ZipFile": _make_lambda_zip(code)},
    )
    fn_arn = fn["FunctionArn"]

    inv = lam.invoke(FunctionName="hello-fn", Payload=b"{}")
    assert json.loads(inv["Payload"].read())["body"] == "hello from native lambda"

    # Verify CloudWatch Logs captured stdout
    ev = logs.get_log_events(logGroupName="/aws/lambda/hello-fn", logStreamName="2026/12/11/[$LATEST]")
    # Stream name uses current UTC date, so describe streams to be date-independent
    streams = logs.describe_log_streams(logGroupName="/aws/lambda/hello-fn")["logStreams"]
    assert len(streams) >= 1
    ev = logs.get_log_events(logGroupName="/aws/lambda/hello-fn", logStreamName=streams[0]["logStreamName"])
    assert any("apigw-lambda-log-line" in e["message"] for e in ev["events"])

    # Wire API Gateway -> Lambda and invoke
    api = apigw.create_rest_api(name="demo-api")
    api_id = api["id"]
    lam.add_permission(
        FunctionName="hello-fn",
        StatementId="apigw-rest-allow",
        Action="lambda:InvokeFunction",
        Principal="apigateway.amazonaws.com",
        SourceArn=f"arn:aws:execute-api:us-east-1:000000000000:{api_id}/*/*/*",
    )
    root_id = apigw.get_resources(restApiId=api_id)["items"][0]["id"]
    res = apigw.create_resource(restApiId=api_id, parentId=root_id, pathPart="hello")
    apigw.put_method(restApiId=api_id, resourceId=res["id"], httpMethod="GET", authorizationType="NONE")
    apigw.put_integration(
        restApiId=api_id,
        resourceId=res["id"],
        httpMethod="GET",
        type="AWS_PROXY",
        integrationHttpMethod="POST",
        uri=f"arn:aws:apigateway:us-east-1:lambda:path/2015-03-31/functions/{fn_arn}/invocations",
    )
    with urllib.request.urlopen(f"{engine}/restapis/{api_id}/dev/_user_request_/hello") as resp:
        assert resp.status == 200
        assert resp.read().decode("utf-8") == "hello from native lambda"


def test_cloudwatch_metrics(engine):
    cw = _client("cloudwatch", engine)
    cw.put_metric_data(
        Namespace="LocalCloud/Test",
        MetricData=[{"MetricName": "Latency", "Value": 12.5, "Unit": "Milliseconds"}],
    )
    metrics = cw.list_metrics(Namespace="LocalCloud/Test")["Metrics"]
    assert len(metrics) == 1
    assert metrics[0]["MetricName"] == "Latency"

