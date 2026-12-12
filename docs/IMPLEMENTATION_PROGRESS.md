# LocalCloud 2.0 Implementation Progress

## Completed Milestones
- **Milestone 0: Audit and Preparation**
  - Audited repository, dependencies, security posture, and baseline tests (`82 passed, 15 skipped`).
  - Created `feat/localcloud-2.0` branch (preserving `main`).
  - Created `docs/audit/REPOSITORY_AUDIT.md`, `docs/audit/DEPENDENCY_AUDIT.md`, `docs/audit/SECURITY_AUDIT.md`, `docs/audit/BASELINE_TEST_RESULTS.md`, and `docs/MIGRATION_PLAN.md`.
- **Milestone 1: Independent Engine Foundation**
  - Implemented `localcloud/gateway/server.py`, `router.py`, `errors.py` (loopback-only `127.0.0.1:4566`, `/_localcloud/health`, `/_localcloud/compatibility`).
  - Implemented `localcloud/core/context.py` and `registry.py`.
  - Implemented `localcloud/persistence/database.py` (SQLite WAL mode) and `blobs.py` (atomic filesystem blob store with path-traversal protection).
  - Implemented native `sts` (`GetCallerIdentity`, `AssumeRole`, `GetSessionToken`).
- **Milestone 2: Native Storage and Messaging**
  - Implemented native `s3` (`ListBuckets`, `CreateBucket`, `HeadBucket`, `DeleteBucket`, `ListObjectsV2`, `PutObject`, `GetObject`, `HeadObject`, `DeleteObject`).
  - Implemented native `dynamodb` (`CreateTable`, `DeleteTable`, `DescribeTable`, `ListTables`, `PutItem`, `GetItem`, `DeleteItem`, `Scan`).
  - Implemented native `sqs` (`CreateQueue`, `DeleteQueue`, `ListQueues`, `GetQueueUrl`, `GetQueueAttributes`, `SendMessage`, `ReceiveMessage`, `DeleteMessage`, `PurgeQueue`).
  - Implemented native `sns` (`CreateTopic`, `DeleteTopic`, `ListTopics`, `Subscribe`, `Unsubscribe`, `ListSubscriptions`, `ListSubscriptionsByTopic`, `Publish` with durable fan-out to native SQS).
  - Implemented native `logs` (`CreateLogGroup`, `DeleteLogGroup`, `DescribeLogGroups`, `CreateLogStream`, `DescribeLogStreams`, `PutLogEvents`, `GetLogEvents`).

## Verified Operations & Test Results
- `.venv/bin/pytest -ra --tb=short`: **113 passed, 0 failed, 0 skipped in 30.80s**.
- Closed all remaining regressions in `tests/test_write_integration.py` (14/14 passing) and `tests/test_read_integration.py` (1/1 passing).
- Implemented `APIGatewayV2Service._invoke_http` (`/execute-api/{apiId}/{stage}/{path}` -> native Lambda).
- Updated `app/services/ec2.py` to use `localcloud.owned=true` / `localcloud.instance_id` labels instead of `io.floci.*`.
- Fixed `SSMService` `CommandId` to 36-char UUID format.

## Remaining Work
- **Milestone 3**: Native Compute & API Execution (EC2, Lambda, SSM, API Gateway, CloudWatch Metrics, isolated runtime workers).
- **Milestone 4**: Connect `app/` console to native engine, remove Floci from `compose.yaml`, and add `localcloud` CLI.
