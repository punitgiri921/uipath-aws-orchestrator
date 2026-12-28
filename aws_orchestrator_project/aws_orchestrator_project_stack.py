from pathlib import Path

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as event_sources
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sqs as sqs
from constructs import Construct

LAMBDA_DIR = Path(__file__).resolve().parent.parent / "lambda"


class AwsOrchestratorProjectStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        dead_letter_queue = sqs.Queue(
            self,
            "DeadLetterQueue",
            retention_period=Duration.days(14),
        )

        self.work_queue = sqs.Queue(
            self,
            "WorkQueue",
            visibility_timeout=Duration.minutes(5),
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=3,
                queue=dead_letter_queue,
            ),
        )

        self.jobs_table = dynamodb.Table(
            self,
            "Jobs",
            partition_key=dynamodb.Attribute(
                name="job_id",
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
        )

        worker_logs = logs.LogGroup(
            self,
            "WorkerLogs",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )

        self.worker = lambda_.Function(
            self,
            "Worker",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="worker.handler",
            code=lambda_.Code.from_asset(
                str(LAMBDA_DIR),
                exclude=["desktop.ini", "__pycache__"],
            ),
            timeout=Duration.seconds(30),
            log_group=worker_logs,
            environment={"JOBS_TABLE_NAME": self.jobs_table.table_name},
        )

        self.jobs_table.grant(self.worker, "dynamodb:PutItem")

        self.worker.add_event_source(
            event_sources.SqsEventSource(self.work_queue, batch_size=1)
        )

        CfnOutput(self, "WorkQueueUrl", value=self.work_queue.queue_url)
        CfnOutput(self, "WorkerLogGroupName", value=worker_logs.log_group_name)
        CfnOutput(self, "JobsTableName", value=self.jobs_table.table_name)
