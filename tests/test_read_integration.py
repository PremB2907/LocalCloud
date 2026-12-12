import pytest

from app import create_app
from app.config import AppConfig
from localcloud.engine import LocalCloudEngine


@pytest.fixture
def native_app(tmp_path):
    engine = LocalCloudEngine(data_dir=tmp_path / "data", host="127.0.0.1", port=0)
    port = engine.start(background=True)
    flask_app = create_app({"LOCALCLOUD_ENDPOINT_URL": f"http://127.0.0.1:{port}"})
    yield flask_app
    engine.stop()


@pytest.mark.integration
def test_live_read_routes(native_app):
    client = native_app.test_client()
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json["connected"] is True

    for service in ("s3", "dynamodb", "sqs", "sns", "lambda", "ec2", "cloudwatch", "api_gateway"):
        response = client.get(f"/api/services/{service}")
        assert response.status_code == 200, (service, response.json)
        assert response.json["ok"] is True
