from __future__ import annotations

from pathlib import Path

from localcloud.core.event_worker import EventDeliveryWorker
from localcloud.core.outbox import TransactionalOutbox
from localcloud.core.registry import ServiceRegistry
from localcloud.gateway.server import LocalCloudGateway
from localcloud.persistence.blobs import BlobStore
from localcloud.persistence.database import Database
from localcloud.services.apigateway.service import APIGATEWAY_OPERATIONS, APIGatewayService
from localcloud.services.apigatewayv2.service import APIGATEWAYV2_OPERATIONS, APIGatewayV2Service
from localcloud.services.cloudwatch.service import CLOUDWATCH_OPERATIONS, CloudWatchService
from localcloud.services.dynamodb.service import DYNAMODB_OPERATIONS, DynamoDBService
from localcloud.services.ec2.service import EC2_OPERATIONS, EC2Service
from localcloud.services.events.service import EVENTS_OPERATIONS, EventBridgeService
from localcloud.services.iam.service import IAM_OPERATIONS, IAMService
from localcloud.services.kms.service import KMS_OPERATIONS, KMSService
from localcloud.services.lambda_service.service import LAMBDA_OPERATIONS, LambdaService
from localcloud.services.logs.service import LOGS_OPERATIONS, CloudWatchLogsService
from localcloud.services.s3.service import S3_OPERATIONS, S3Service
from localcloud.services.secretsmanager.service import SECRETSMANAGER_OPERATIONS, SecretsManagerService
from localcloud.services.sns.service import SNS_OPERATIONS, SNSService
from localcloud.services.sqs.service import SQS_OPERATIONS, SQSService
from localcloud.services.ssm.service import SSM_OPERATIONS, SSMService
from localcloud.services.sts.service import STS_OPERATIONS, STSService


class LocalCloudEngine:
    """Self-contained LocalCloud 2.0 native emulation engine."""

    def __init__(
        self,
        data_dir: str | Path = ".localcloud-data",
        host: str = "127.0.0.1",
        port: int = 4566,
        auth_mode: str = "permissive",
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = Database(self.data_dir / "localcloud.db")
        self.blobs = BlobStore(self.data_dir / "blobs")
        self.registry = ServiceRegistry()
        sts = STSService(self.db)
        iam = IAMService(self.db)
        self.gateway = LocalCloudGateway(
            self.registry, host=host, port=port, auth_mode=auth_mode, iam_service=iam, sts_service=sts
        )
        s3 = S3Service(self.db, self.blobs)
        dynamodb = DynamoDBService(self.db)
        sqs = SQSService(self.db, endpoint_base=f"http://{host}:{port}")
        sns = SNSService(self.db, sqs)
        logs = CloudWatchLogsService(self.db)
        ec2 = EC2Service(self.db)
        lambda_svc = LambdaService(self.db, logs=logs)
        ssm = SSMService(self.db)
        cloudwatch = CloudWatchService(self.db)
        apigw = APIGatewayService(self.db, lambda_svc)
        apigwv2 = APIGatewayV2Service(self.db, lambda_svc=lambda_svc)
        kms = KMSService(self.db)
        sm = SecretsManagerService(self.db, kms=kms)
        self.outbox = TransactionalOutbox(self.db)
        events = EventBridgeService(self.db, self.outbox)
        self.event_worker = EventDeliveryWorker(self.db, self.outbox, sqs_service=sqs, lambda_service=lambda_svc)

        self.registry.register_service("sts", sts.handle, STS_OPERATIONS)
        self.registry.register_service("iam", iam.handle, IAM_OPERATIONS)
        self.registry.register_service("s3", s3.handle, S3_OPERATIONS)
        self.registry.register_service("dynamodb", dynamodb.handle, DYNAMODB_OPERATIONS)
        self.registry.register_service("sqs", sqs.handle, SQS_OPERATIONS)
        self.registry.register_service("sns", sns.handle, SNS_OPERATIONS)
        self.registry.register_service("logs", logs.handle, LOGS_OPERATIONS)
        self.registry.register_service("ec2", ec2.handle, EC2_OPERATIONS)
        self.registry.register_service("lambda", lambda_svc.handle, LAMBDA_OPERATIONS)
        self.registry.register_service("ssm", ssm.handle, SSM_OPERATIONS)
        self.registry.register_service("monitoring", cloudwatch.handle, CLOUDWATCH_OPERATIONS)
        self.registry.register_service("apigateway", apigw.handle, APIGATEWAY_OPERATIONS)
        self.registry.register_service("apigatewayv2", apigwv2.handle, APIGATEWAYV2_OPERATIONS)
        self.registry.register_service("kms", kms.handle, KMS_OPERATIONS)
        self.registry.register_service("secretsmanager", sm.handle, SECRETSMANAGER_OPERATIONS)
        self.registry.register_service("events", events.handle, EVENTS_OPERATIONS)
        self._sqs = sqs

    def start(self, background: bool = True) -> int:
        self.event_worker.start()
        port = self.gateway.start(background=background)
        self._sqs.endpoint_base = f"http://{self.gateway.host}:{port}"
        return port

    def stop(self) -> None:
        self.event_worker.stop()
        self.gateway.stop()
        self.db.close()

