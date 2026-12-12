from __future__ import annotations

import boto3
from botocore.exceptions import ClientError
import pytest

from localcloud.engine import LocalCloudEngine


def test_strict_auth_rejects_unknown_credentials(tmp_path):
    engine = LocalCloudEngine(data_dir=tmp_path / "strict", host="127.0.0.1", port=0, auth_mode="strict")
    port = engine.start(background=True)
    try:
        s3 = boto3.client(
            "s3",
            endpoint_url=f"http://127.0.0.1:{port}",
            region_name="us-east-1",
            aws_access_key_id="AKIAUNKNOWN00000000",
            aws_secret_access_key="invalid-secret",
        )
        with pytest.raises(ClientError) as exc:
            s3.list_buckets()
        assert exc.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403
    finally:
        engine.stop()


def test_strict_sts_assume_role_and_iam_enforcement(tmp_path):
    import json
    import time

    engine = LocalCloudEngine(data_dir=tmp_path / "strict_sts", host="127.0.0.1", port=0, auth_mode="strict")
    port = engine.start(background=True)
    ep = f"http://127.0.0.1:{port}"
    try:
        # Bootstrap root access key for strict mode
        with engine.db.transaction() as conn:
            conn.execute(
                "INSERT INTO iam_access_keys (access_key_id, account_id, user_name, secret_access_key, status, created_at) VALUES (?, ?, ?, ?, 'Active', '2026-01-01T00:00:00Z')",
                ("AKIAROOT000000000001", "000000000000", "root", "root-secret-key-for-localcloud"),
            )

        iam = boto3.client(
            "iam",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id="AKIAROOT000000000001",
            aws_secret_access_key="root-secret-key-for-localcloud",
        )
        sts = boto3.client(
            "sts",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id="AKIAROOT000000000001",
            aws_secret_access_key="root-secret-key-for-localcloud",
        )

        trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "sts:AssumeRole"}]}
        role = iam.create_role(RoleName="s3-only-role", AssumeRolePolicyDocument=json.dumps(trust))["Role"]
        iam.put_role_policy(
            RoleName="s3-only-role",
            PolicyName="allow-s3-deny-sqs",
            PolicyDocument=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {"Effect": "Allow", "Action": "s3:*", "Resource": "*"},
                        {"Effect": "Allow", "Action": "sts:GetCallerIdentity", "Resource": "*"},
                        {"Effect": "Deny", "Action": "sqs:*", "Resource": "*"},
                    ],
                }
            ),
        )

        creds = sts.assume_role(RoleArn=role["Arn"], RoleSessionName="demo-sess")["Credentials"]

        # Use temporary STS credentials in a fresh boto3 client
        s3_temp = boto3.client(
            "s3",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
        )
        s3_temp.create_bucket(Bucket="sts-allowed-bucket")
        assert "sts-allowed-bucket" in [b["Name"] for b in s3_temp.list_buckets()["Buckets"]]

        sts_temp = boto3.client(
            "sts",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
        )
        ident = sts_temp.get_caller_identity()
        assert ":assumed-role/s3-only-role/demo-sess" in ident["Arn"]

        # Unauthorized service (explicitly denied sqs:*) must fail with 403
        sqs_temp = boto3.client(
            "sqs",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
        )
        with pytest.raises(ClientError) as exc_sqs:
            sqs_temp.list_queues()
        assert exc_sqs.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403

        # Invalid session token must fail with 403
        s3_bad_tok = boto3.client(
            "s3",
            endpoint_url=ep,
            region_name="us-east-1",
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token="tampered-token",
        )
        with pytest.raises(ClientError) as exc_tok:
            s3_bad_tok.list_buckets()
        assert exc_tok.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403

        # Expired session must fail with 403
        with engine.db.transaction() as conn:
            conn.execute("UPDATE sts_sessions SET expires_at = ? WHERE access_key_id = ?", (time.time() - 60, creds["AccessKeyId"]))
        with pytest.raises(ClientError) as exc_exp:
            s3_temp.list_buckets()
        assert exc_exp.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403
    finally:
        engine.stop()

