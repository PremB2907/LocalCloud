# LocalCloud 2.0

An independent, self-hosted, AWS-compatible local cloud emulation platform and management console built in Python.

LocalCloud 2.0 implements its own AWS-compatible HTTP Edge Gateway (`127.0.0.1:4566`), SQLite WAL persistence, filesystem-backed object storage, AES-256-GCM KMS, SigV4 + IAM authorization, container-isolated Lambda execution, and an AWS Cloudscape-inspired web console (`127.0.0.1:5000`) — with **zero dependency on Floci, LocalStack, Moto, or MinIO**.

## Architecture

```mermaid
flowchart TD
    SDK["AWS CLI / Boto3 / Console (Flask)"] --> GW["LocalCloud Edge Gateway (127.0.0.1:4566)"]
    GW --> AUTH["SigV4 & IAM Policy Enforcement"]
    AUTH --> REG["Native Service Registry"]
    REG --> SVC["Independent Service Engines (S3, DynamoDB, SQS, SNS, STS, IAM, EC2/VPC/EBS, Lambda, SSM, CloudWatch, API Gateway v1/v2, KMS, Secrets Manager, EventBridge)"]
    SVC --> DB["SQLite WAL Persistence & Filesystem Blob Store"]
    SVC --> BUS["Transactional Outbox & EventDeliveryWorker"]
    SVC --> RT["Restricted Docker Runtime (Lambda / EC2)"]
```

## Native Service Matrix

| Service | Protocol | Key Implemented Operations |
|---|---|---|
| **STS** | AWS Query | `GetCallerIdentity`, `AssumeRole`, `GetSessionToken` (persistent sessions) |
| **IAM** | AWS Query | `CreateUser`, `GetUser`, `ListUsers`, `DeleteUser`, `CreateRole`, `GetRole`, `ListRoles`, `DeleteRole`, `CreateAccessKey`, `DeleteAccessKey`, `PutUserPolicy`, `GetUserPolicy`, `PutRolePolicy`, `GetRolePolicy` |
| **S3** | REST-XML | `ListBuckets`, `CreateBucket`, `HeadBucket`, `DeleteBucket`, `ListObjectsV2`, `PutObject`, `GetObject`, `HeadObject`, `DeleteObject` |
| **DynamoDB** | AWS JSON 1.0 | `CreateTable`, `DeleteTable`, `DescribeTable`, `ListTables`, `PutItem`, `GetItem`, `DeleteItem`, `Scan` |
| **SQS** | AWS JSON 1.0 | `CreateQueue`, `DeleteQueue`, `ListQueues`, `GetQueueUrl`, `GetQueueAttributes`, `SendMessage`, `ReceiveMessage`, `DeleteMessage`, `PurgeQueue` |
| **SNS** | AWS Query | `CreateTopic`, `DeleteTopic`, `ListTopics`, `Subscribe`, `Unsubscribe`, `ListSubscriptions`, `ListSubscriptionsByTopic`, `Publish` (durable fan-out to SQS) |
| **Lambda** | REST-JSON | `CreateFunction`, `GetFunction`, `GetFunctionConfiguration`, `ListFunctions`, `UpdateFunctionCode`, `UpdateFunctionConfiguration`, `Invoke`, `DeleteFunction`, `AddPermission`, `GetPolicy`, `RemovePermission` |
| **EC2 / VPC / EBS** | EC2 Query | Instances, KeyPairs, Tags, `CreateVpc`/`DescribeVpcs`/`DeleteVpc`, `CreateSubnet`/`DescribeSubnets`/`DeleteSubnet`, `CreateSecurityGroup`/`DescribeSecurityGroups`/`DeleteSecurityGroup`, `CreateVolume`/`DescribeVolumes`/`DeleteVolume`/`AttachVolume`/`DetachVolume`, `CreateSnapshot`/`DescribeSnapshots`/`DeleteSnapshot` |
| **SSM** | AWS JSON 1.1 | `PutParameter`, `GetParameter`, `GetParameters`, `GetParametersByPath`, `DeleteParameter`, `DescribeParameters`, `SendCommand`, `GetCommandInvocation`, `ListCommands` |
| **CloudWatch Metrics & Logs** | JSON 1.0 / Query / JSON 1.1 | `PutMetricData`, `ListMetrics`, `GetMetricStatistics`, `PutMetricAlarm`, `DescribeAlarms`, `DeleteAlarms`, `CreateLogGroup`, `DeleteLogGroup`, `DescribeLogGroups`, `CreateLogStream`, `DescribeLogStreams`, `PutLogEvents`, `GetLogEvents` |
| **API Gateway (v1 & v2)** | REST-JSON | REST APIs, Resources, Methods, Integrations, Deployments; HTTP APIs, Routes, Integrations, Stages, local `/execute-api/{apiId}/$default/{path}` invocation |
| **KMS** | AWS JSON 1.1 | `CreateKey`, `DescribeKey`, `ListKeys`, `EnableKey`, `DisableKey`, `Encrypt`, `Decrypt`, `GenerateDataKey` (AES-256-GCM + `kms_master.key` wrapping) |
| **Secrets Manager** | AWS JSON 1.1 | `CreateSecret`, `DescribeSecret`, `ListSecrets`, `GetSecretValue`, `PutSecretValue`, `DeleteSecret`, `RestoreSecret` (KMS-encrypted) |
| **EventBridge** | AWS JSON 1.1 | `CreateEventBus`, `DescribeEventBus`, `ListEventBuses`, `DeleteEventBus`, `PutRule`, `DescribeRule`, `ListRules`, `DeleteRule`, `PutTargets`, `RemoveTargets`, `ListTargetsByRule`, `EnableRule`, `DisableRule`, `TestEventPattern`, `PutEvents` |

## Quick Start (Ubuntu LTS / Linux / macOS / Windows WSL2)

### Option 1: Native Python Virtual Environment (Recommended for Development)

```bash
git clone https://github.com/PremB2907/LocalCloud.git
cd LocalCloud
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Start the native gateway (`http://127.0.0.1:4566`):
```bash
localcloud start
```

In a second terminal, start the web console (`http://127.0.0.1:5000`):
```bash
source .venv/bin/activate
python run.py
```

### Option 2: Docker Compose

```bash
git clone https://github.com/PremB2907/LocalCloud.git
cd LocalCloud
docker compose up --build -d
docker compose ps
```

- **AWS-compatible Edge Gateway**: `http://127.0.0.1:4566` (`/_localcloud/health`, `/_localcloud/compatibility`)
- **Management Console**: `http://127.0.0.1:5000`

## Configuration

Copy `.env.example` to `.env` if you want to customize defaults:

| Variable | Default | Description |
|---|---|---|
| `LOCALCLOUD_HOST` | `127.0.0.1` | Gateway bind address |
| `LOCALCLOUD_PORT` | `4566` | Gateway listen port |
| `LOCALCLOUD_ENDPOINT_URL` | `http://127.0.0.1:4566` | Console & SDK target endpoint |
| `LOCALCLOUD_DATA_DIR` | `.localcloud-data` | SQLite DB, blob store, and KMS master key directory |
| `LOCALCLOUD_AUTH_MODE` | `permissive` | `permissive` (local dev) or `strict` (SigV4 + IAM enforcement) |
| `LOCALCLOUD_LAMBDA_RUNTIME` | `docker` | `docker` (restricted non-root container) or `trusted-subprocess` |
| `PORT` | `5000` | Flask console listen port |

## SDK & AWS CLI Usage

```python
import boto3

s3 = boto3.client(
    "s3",
    endpoint_url="http://127.0.0.1:4566",
    region_name="us-east-1",
    aws_access_key_id="test",
    aws_secret_access_key="test",
)
s3.create_bucket(Bucket="my-local-bucket")
s3.put_object(Bucket="my-local-bucket", Key="hello.txt", Body=b"hello LocalCloud")
print(s3.get_object(Bucket="my-local-bucket", Key="hello.txt")["Body"].read())
```

```bash
AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1 \
  aws --endpoint-url http://127.0.0.1:4566 s3 ls
```

## Testing & Verification

```bash
# Run full test suite (unit, native SDK, security, and console integration tests)
.venv/bin/pytest -ra --tb=short

# Run the executable end-to-end demonstration
PYTHONPATH=. .venv/bin/python examples/native_cloud_demo.py
```

## Security & Known Limitations

- LocalCloud is a **local development and testing platform**, not a production cloud provider.
- Both gateway and console bind to `127.0.0.1` by default.
- Container-backed EC2 instances and restricted Docker Lambda containers are local simulations rather than AWS Nitro VMs or Firecracker microVMs.
- See [SECURITY.md](SECURITY.md), [docs/INDEPENDENCE_REPORT.md](docs/INDEPENDENCE_REPORT.md), and [docs/audit/SOURCE_AUDIT_REMEDIATION.md](docs/audit/SOURCE_AUDIT_REMEDIATION.md).

## Historical Attribution

LocalCloud 1.x originally operated as a Flask management console for Floci 2.2.0. LocalCloud 2.0 replaced that dependency with an independently implemented native engine while preserving Git history.
