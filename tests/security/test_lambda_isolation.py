from __future__ import annotations

import io
import json
import zipfile

import boto3
import pytest

from localcloud.engine import LocalCloudEngine


def _zip_code(code: str, filename: str = "handler.py") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(filename, code)
    return buf.getvalue()


def test_lambda_docker_isolation_non_root_and_readonly_fs(tmp_path):
    eng = LocalCloudEngine(data_dir=tmp_path / "data", host="127.0.0.1", port=0)
    port = eng.start(background=True)
    ep = f"http://127.0.0.1:{port}"
    try:
        lam = boto3.client(
            "lambda",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id="000000000000",
            aws_secret_access_key="test",
        )
        code = (
            "import os\n"
            "def fn(event, ctx):\n"
            "    ro_blocked = False\n"
            "    try:\n"
            "        with open('/var/task/pwn.txt', 'w') as f:\n"
            "            f.write('x')\n"
            "    except OSError:\n"
            "        ro_blocked = True\n"
            "    return {'uid': os.getuid(), 'ro_blocked': ro_blocked}\n"
        )
        lam.create_function(
            FunctionName="iso-fn",
            Runtime="python3.12",
            Role="arn:aws:iam::000000000000:role/r",
            Handler="handler.fn",
            Code={"ZipFile": _zip_code(code)},
        )
        res = json.loads(lam.invoke(FunctionName="iso-fn", Payload=b"{}")["Payload"].read())
        assert res["uid"] == 65534
        assert res["ro_blocked"] is True
    finally:
        eng.stop()


def test_lambda_resource_policy_crud(tmp_path):
    from botocore.exceptions import ClientError

    eng = LocalCloudEngine(data_dir=tmp_path / "pol", host="127.0.0.1", port=0)
    port = eng.start(background=True)
    ep = f"http://127.0.0.1:{port}"
    try:
        lam = boto3.client(
            "lambda",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id="000000000000",
            aws_secret_access_key="test",
        )
        lam.create_function(
            FunctionName="pol-fn",
            Runtime="python3.12",
            Role="arn:aws:iam::000000000000:role/r",
            Handler="handler.fn",
            Code={"ZipFile": _zip_code("def fn(e, c): return {}")},
        )
        lam.add_permission(
            FunctionName="pol-fn",
            StatementId="s1",
            Action="lambda:InvokeFunction",
            Principal="apigateway.amazonaws.com",
        )
        # Duplicate StatementId must fail with 409
        with pytest.raises(ClientError) as dup:
            lam.add_permission(
                FunctionName="pol-fn",
                StatementId="s1",
                Action="lambda:InvokeFunction",
                Principal="apigateway.amazonaws.com",
            )
        assert dup.value.response["ResponseMetadata"]["HTTPStatusCode"] == 409

        pol = json.loads(lam.get_policy(FunctionName="pol-fn")["Policy"])
        assert len(pol["Statement"]) == 1
        assert pol["Statement"][0]["Sid"] == "s1"

        lam.remove_permission(FunctionName="pol-fn", StatementId="s1")
        with pytest.raises(ClientError):
            lam.get_policy(FunctionName="pol-fn")
    finally:
        eng.stop()


def test_lambda_timeout_cleans_up_container(tmp_path):
    import subprocess

    eng = LocalCloudEngine(data_dir=tmp_path / "to", host="127.0.0.1", port=0)
    port = eng.start(background=True)
    ep = f"http://127.0.0.1:{port}"
    try:
        lam = boto3.client(
            "lambda",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id="000000000000",
            aws_secret_access_key="test",
        )
        lam.create_function(
            FunctionName="sleep-fn",
            Runtime="python3.12",
            Role="arn:aws:iam::000000000000:role/r",
            Handler="handler.fn",
            Timeout=1,
            Code={"ZipFile": _zip_code("import time\ndef fn(e, c):\n    time.sleep(10)\n    return {}\n")},
        )
        res = json.loads(lam.invoke(FunctionName="sleep-fn", Payload=b"{}")["Payload"].read())
        assert res["errorType"] == "TimeoutError"

        ps = subprocess.run(
            ["docker", "ps", "-q", "--filter", "label=localcloud.lambda_function=sleep-fn"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert ps.stdout.strip() == ""
    finally:
        eng.stop()


def test_apigw_to_lambda_enforces_resource_policy(tmp_path):
    import urllib.error
    import urllib.request

    eng = LocalCloudEngine(data_dir=tmp_path / "pol_enf", host="127.0.0.1", port=0)
    port = eng.start(background=True)
    ep = f"http://127.0.0.1:{port}"
    try:
        lam = boto3.client("lambda", endpoint_url=ep, region_name="us-east-1", aws_access_key_id="000000000000", aws_secret_access_key="test")
        apigw = boto3.client("apigateway", endpoint_url=ep, region_name="us-east-1", aws_access_key_id="000000000000", aws_secret_access_key="test")

        fn_arn = lam.create_function(
            FunctionName="protected-fn",
            Runtime="python3.12",
            Role="arn:aws:iam::000000000000:role/r",
            Handler="handler.fn",
            Code={"ZipFile": _zip_code("def fn(e, c): return {'statusCode': 200, 'body': 'ok'}")},
        )["FunctionArn"]

        api_id = apigw.create_rest_api(name="p-api")["id"]
        root_id = apigw.get_resources(restApiId=api_id)["items"][0]["id"]
        res_id = apigw.create_resource(restApiId=api_id, parentId=root_id, pathPart="test")["id"]
        apigw.put_method(restApiId=api_id, resourceId=res_id, httpMethod="GET", authorizationType="NONE")
        apigw.put_integration(
            restApiId=api_id,
            resourceId=res_id,
            httpMethod="GET",
            type="AWS_PROXY",
            integrationHttpMethod="POST",
            uri=f"arn:aws:apigateway:us-east-1:lambda:path/2015-03-31/functions/{fn_arn}/invocations",
        )

        # Without AddPermission -> 403 Forbidden
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"{ep}/restapis/{api_id}/dev/_user_request_/test")
        assert err.value.code == 403

        # Grant permission -> 200 OK
        lam.add_permission(
            FunctionName="protected-fn",
            StatementId="allow-apigw",
            Action="lambda:InvokeFunction",
            Principal="apigateway.amazonaws.com",
            SourceArn=f"arn:aws:execute-api:us-east-1:000000000000:{api_id}/*/*/*",
        )
        with urllib.request.urlopen(f"{ep}/restapis/{api_id}/dev/_user_request_/test") as resp:
            assert resp.status == 200
            assert resp.read().decode("utf-8") == "ok"

        # Revoke permission -> 403 Forbidden again
        lam.remove_permission(FunctionName="protected-fn", StatementId="allow-apigw")
        with pytest.raises(urllib.error.HTTPError) as err2:
            urllib.request.urlopen(f"{ep}/restapis/{api_id}/dev/_user_request_/test")
        assert err2.value.code == 403
    finally:
        eng.stop()
