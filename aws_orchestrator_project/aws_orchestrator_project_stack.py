from pathlib import Path

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_pipes as pipes
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_scheduler_targets as scheduler_targets
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from constructs import Construct

LAMBDA_DIR = Path(__file__).resolve().parent.parent / "lambda"

SCHEDULE_MINUTES = 60
SCHEDULED_MESSAGE = "Scheduled job"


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

        read_job = sfn.Pass(
            self,
            "Read job",
            parameters={
                "job_id": sfn.JsonPath.string_at("$[0].messageId"),
                "message": sfn.JsonPath.string_at("$[0].body"),
            },
        )

        run_worker = tasks.LambdaInvoke(
            self,
            "Run worker",
            lambda_function=self.worker,
            retry_on_service_exceptions=False,
        )
        run_worker.add_retry(
            errors=["States.ALL"],
            max_attempts=2,
            interval=Duration.seconds(10),
            backoff_rate=2,
        )

        keep_failed_job = tasks.SqsSendMessage(
            self,
            "Send to DeadLetterQueue",
            queue=dead_letter_queue,
            message_body=sfn.TaskInput.from_json_path_at("$.message"),
            result_path=sfn.JsonPath.DISCARD,
        )
        keep_failed_job.add_retry()

        mark_failed = tasks.DynamoUpdateItem(
            self,
            "Mark job as failed",
            table=self.jobs_table,
            key={
                "job_id": tasks.DynamoAttributeValue.from_string(
                    sfn.JsonPath.string_at("$.job_id")
                )
            },
            update_expression=(
                "SET #message = :message, #status = :failed, "
                "#updated_at = :now, #error = if_not_exists(#error, :error)"
            ),
            expression_attribute_names={
                "#message": "message",
                "#status": "status",
                "#updated_at": "updated_at",
                "#error": "error",
            },
            expression_attribute_values={
                ":message": tasks.DynamoAttributeValue.from_string(
                    sfn.JsonPath.string_at("$.message")
                ),
                ":failed": tasks.DynamoAttributeValue.from_string("failed"),
                ":now": tasks.DynamoAttributeValue.from_string(
                    sfn.JsonPath.string_at("$$.State.EnteredTime")
                ),
                ":error": tasks.DynamoAttributeValue.from_string(
                    sfn.JsonPath.string_at("$.failure.Error")
                ),
            },
            result_path=sfn.JsonPath.DISCARD,
        )
        mark_failed.add_retry()

        job_done = sfn.Succeed(self, "Job done")
        job_failed = sfn.Fail(
            self,
            "Job failed",
            error="JobFailed",
            cause="The worker failed 3 times. The job is in DeadLetterQueue.",
        )

        run_worker.add_catch(
            keep_failed_job.next(mark_failed).next(job_failed),
            result_path="$.failure",
        )

        self.workflow = sfn.StateMachine(
            self,
            "JobWorkflow",
            definition_body=sfn.DefinitionBody.from_chainable(
                read_job.next(run_worker).next(job_done)
            ),
        )

        pipe_role = iam.Role(
            self,
            "PipeRole",
            assumed_by=iam.ServicePrincipal("pipes.amazonaws.com"),
        )
        self.work_queue.grant_consume_messages(pipe_role)
        self.workflow.grant_start_execution(pipe_role)

        pipe = pipes.CfnPipe(
            self,
            "WorkQueueToWorkflow",
            role_arn=pipe_role.role_arn,
            source=self.work_queue.queue_arn,
            source_parameters=pipes.CfnPipe.PipeSourceParametersProperty(
                sqs_queue_parameters=pipes.CfnPipe.PipeSourceSqsQueueParametersProperty(
                    batch_size=1,
                ),
            ),
            target=self.workflow.state_machine_arn,
            target_parameters=pipes.CfnPipe.PipeTargetParametersProperty(
                step_function_state_machine_parameters=pipes.CfnPipe.PipeTargetStateMachineParametersProperty(
                    invocation_type="FIRE_AND_FORGET",
                ),
            ),
        )
        pipe.node.add_dependency(pipe_role)

        # For a quick test: cdk deploy -c schedule_minutes=1
        schedule_minutes = int(
            self.node.try_get_context("schedule_minutes") or SCHEDULE_MINUTES
        )
        scheduler.Schedule(
            self,
            "JobSchedule",
            description="Sends a job to WorkQueue on a timer",
            schedule=scheduler.ScheduleExpression.rate(
                Duration.minutes(schedule_minutes)
            ),
            target=scheduler_targets.SqsSendMessage(
                self.work_queue,
                input=scheduler.ScheduleTargetInput.from_text(SCHEDULED_MESSAGE),
            ),
        )

        CfnOutput(self, "WorkQueueUrl", value=self.work_queue.queue_url)
        CfnOutput(self, "WorkerLogGroupName", value=worker_logs.log_group_name)
        CfnOutput(self, "JobsTableName", value=self.jobs_table.table_name)
        CfnOutput(self, "DeadLetterQueueUrl", value=dead_letter_queue.queue_url)
        CfnOutput(self, "JobWorkflowArn", value=self.workflow.state_machine_arn)
