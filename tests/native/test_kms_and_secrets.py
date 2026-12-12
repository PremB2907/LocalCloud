from __future__ import annotations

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


def _kms(endpoint: str, account: str = "000000000000"):
    return boto3.client(
        "kms",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id=account,
        aws_secret_access_key="test",
    )


def test_kms_encrypt_decrypt_aad_tamper_and_disable(engine):
    kms = _kms(engine)
    kid = kms.create_key(Description="test-key")["KeyMetadata"]["KeyId"]

    enc1 = kms.encrypt(KeyId=kid, Plaintext=b"hello-kms", EncryptionContext={"env": "dev"})
    enc2 = kms.encrypt(KeyId=kid, Plaintext=b"hello-kms", EncryptionContext={"env": "dev"})
    assert enc1["CiphertextBlob"] != enc2["CiphertextBlob"]

    dec = kms.decrypt(CiphertextBlob=enc1["CiphertextBlob"], EncryptionContext={"env": "dev"})
    assert dec["Plaintext"] == b"hello-kms"

    # Wrong EncryptionContext must fail
    with pytest.raises(ClientError):
        kms.decrypt(CiphertextBlob=enc1["CiphertextBlob"], EncryptionContext={"env": "prod"})

    # Tampered ciphertext must fail
    tampered = bytearray(enc1["CiphertextBlob"])
    tampered[-1] ^= 0xFF
    with pytest.raises(ClientError):
        kms.decrypt(CiphertextBlob=bytes(tampered), EncryptionContext={"env": "dev"})

    # Disabled key must fail
    kms.disable_key(KeyId=kid)
    with pytest.raises(ClientError):
        kms.encrypt(KeyId=kid, Plaintext=b"x")
    kms.enable_key(KeyId=kid)

    # Cross-account isolation
    kms_other = _kms(engine, account="111122223333")
    with pytest.raises(ClientError):
        kms_other.decrypt(CiphertextBlob=enc1["CiphertextBlob"], EncryptionContext={"env": "dev"})


def test_secretsmanager_crud_version_and_restore(engine):
    sm = boto3.client(
        "secretsmanager",
        endpoint_url=engine,
        region_name="us-east-1",
        aws_access_key_id="000000000000",
        aws_secret_access_key="test",
    )
    created = sm.create_secret(Name="db/pass", SecretString="s3cr3t-v1")
    assert created["Name"] == "db/pass"
    assert sm.get_secret_value(SecretId="db/pass")["SecretString"] == "s3cr3t-v1"

    sm.put_secret_value(SecretId="db/pass", SecretString="s3cr3t-v2")
    assert sm.get_secret_value(SecretId="db/pass")["SecretString"] == "s3cr3t-v2"

    sm.delete_secret(SecretId="db/pass")
    with pytest.raises(ClientError):
        sm.get_secret_value(SecretId="db/pass")

    sm.restore_secret(SecretId="db/pass")
    assert sm.get_secret_value(SecretId="db/pass")["SecretString"] == "s3cr3t-v2"


def test_secretsmanager_does_not_store_plaintext(tmp_path):
    eng = LocalCloudEngine(data_dir=tmp_path / "sm_enc", host="127.0.0.1", port=0)
    port = eng.start(background=True)
    try:
        sm = boto3.client(
            "secretsmanager",
            endpoint_url=f"http://127.0.0.1:{port}",
            region_name="us-east-1",
            aws_access_key_id="000000000000",
            aws_secret_access_key="test",
        )
        sm.create_secret(Name="api/key", SecretString="super-secret-plaintext-value")
        with eng.db.transaction() as conn:
            rows = conn.execute("SELECT secret_string FROM sm_versions").fetchall()
        assert len(rows) == 1
        assert rows[0]["secret_string"].startswith("kms:")
        assert "super-secret-plaintext-value" not in rows[0]["secret_string"]
    finally:
        eng.stop()

