# LocalCloud 2.0 Independence Report

## 1. Previous vs. Current Architecture
- **Previous (LocalCloud 1.x)**: Flask web console (`app/`) delegating all AWS SDK calls via `boto3` to an external `floci/floci:2.2.0` container (`FLOCI_ENDPOINT_URL`) with `/var/run/docker.sock` mounted.
- **Current (LocalCloud 2.0)**: Self-hosted, independently implemented AWS-compatible HTTP Edge Gateway (`localcloud/gateway/`), SQLite WAL persistence (`localcloud/persistence/database.py`), filesystem blob store (`localcloud/persistence/blobs.py`), SigV4 & IAM policy evaluation (`localcloud/auth/`), and 12 native service engines (`localcloud/services/`).

## 2. Native Service Inventory
- `sts`, `iam`, `s3`, `dynamodb`, `sqs`, `sns`, `logs`, `ec2`, `lambda`, `ssm`, `monitoring` (CloudWatch Metrics), `apigateway`.

## 3. Runtime & Docker Inventory
- **Default `compose.yaml`**: Runs `localcloud` (built from `Dockerfile`, `python:3.12-slim`) and `console` (`run.py` pointing to `LOCALCLOUD_ENDPOINT_URL=http://127.0.0.1:4566`).
- **No Floci, LocalStack, Moto, or MinIO** is present in `requirements.txt`, `pyproject.toml`, `Dockerfile`, or `compose.yaml`.

## 4. Verification
- Native Boto3 integration suite (`tests/native/`): **11 passed**.
- No upstream AWS emulator participates in request execution.

