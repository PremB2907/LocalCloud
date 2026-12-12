# LocalCloud Repository Audit (Milestone 0)

## Overview
This audit documents the state of the LocalCloud repository prior to migrating from a Floci 2.2.0-backed Flask console to an independent, self-hosted AWS-compatible cloud emulation platform (`localcloud/`).

## Git & Branch State
- Original branch: `main` (preserved untouched)
- Migration branch: `feat/localcloud-2.0`
- Upstream Floci checkout present at `floci/` (excluded from first-party analysis; not inspected or reproduced for native engine implementation).

## First-Party Architecture
- **Entrypoint**: `run.py` launches the Flask app (`app/__init__.py`) on `127.0.0.1:5000`.
- **Configuration**: `app/config.py` reads `FLOCI_ENDPOINT_URL` (default `http://127.0.0.1:4566`), `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`.
- **Client Delegation**: `app/clients.py` instantiates `boto3.client(...)` pointing at `FLOCI_ENDPOINT_URL` for `s3`, `dynamodb`, `sqs`, `sns`, `lambda`, `ec2`, `ssm`, `cloudwatch`, `logs`, `apigateway`, `apigatewayv2`.
- **Console Routes**: `app/routes.py` exposes console-specific REST endpoints (`/api/...`) rather than AWS-compatible wire protocols.
- **Service Modules (`app/services/`)**:
  - `s3.py`, `dynamodb.py`, `sqs.py`, `sns.py`, `lambda_functions.py`, `ec2.py`, `ssm.py`, `cloudwatch.py`, `api_gateway.py`, `ec2_metrics_collector.py`, `smtp.py`, `common.py`.
- **Frontend**: `app/templates/index.html`, `app/static/app.js`, `app/static/app.css`.

## Known Architectural Gaps
1. `compose.yaml` runs `floci/floci:2.2.0` with `/var/run/docker.sock` mounted.
2. Process-local in-memory state is used for resource ownership, operation history, receipt handles, and email subscriptions.
3. EC2, Lambda, SSM, and CloudWatch EC2 telemetry depend on Floci container naming conventions and delegation.
4. No native AWS-compatible edge gateway, protocol parsers, SigV4 verification, or persistent control plane exist yet.

