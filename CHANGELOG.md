# Changelog

## 2.0.0 (feat/localcloud-2.0)

### Added
- Independent native AWS-compatible Edge Gateway (`localcloud/gateway/`) on `127.0.0.1:4566` with `/_localcloud/health` and `/_localcloud/compatibility`.
- SQLite WAL persistence with nested savepoint transaction semantics (`localcloud/persistence/database.py`) and atomic filesystem blob storage (`localcloud/persistence/blobs.py`).
- Native services: `sts`, `iam`, `s3`, `dynamodb`, `sqs`, `sns`, `logs`, `ec2` (including VPC & EBS), `lambda`, `ssm`, `monitoring` (CloudWatch Metrics), `apigateway`, `apigatewayv2`, `kms` (AES-256-GCM + `kms_master.key`), `secretsmanager`, and `events` (EventBridge).
- Restricted Docker-backed Lambda execution (`--user 65534:65534`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--network=none`, bounded streaming output, timeout container cleanup) and persistent `lambda_policies` enforcement.
- Durable `TransactionalOutbox` and `EventDeliveryWorker` with worker leases, exponential backoff, deduplication, and dead-lettering.
- `localcloud` CLI (`pyproject.toml` entry point) and executable `examples/native_cloud_demo.py`.
- AWS Cloudscape-inspired Console UI/UX redesign.

### Changed
- Removed Floci runtime dependency from `compose.yaml`, `app/config.py`, `app/routes.py`, `app/catalog.py`, `app/services/ec2.py`, `app/services/ec2_metrics_collector.py`, and `.env.example`.
- Migrated all 15 legacy integration tests in `tests/test_read_integration.py` and `tests/test_write_integration.py` to run against `LocalCloudEngine`.

