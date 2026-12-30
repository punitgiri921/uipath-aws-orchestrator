"""The seven job types: what runs each one, and its steps in the workflow."""

import shutil
import subprocess
import sys
from pathlib import Path

import jsii
from aws_cdk import Aws, BundlingOptions, Duration, ILocalBundling, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_s3_deployment as s3_deployment
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from constructs import Construct

ROOT = Path(__file__).resolve().parent.parent
JOBS_DIR = ROOT / "jobs"
INPUT_KEY = "input/orders.xlsx"  # what a job reads if no other file was chosen
# The names that api.py accepts. They are safe inside double quotes in a shell.
INPUT_KEY_PATTERN = r"^input/[A-Za-z0-9][A-Za-z0-9 ._()-]{0,99}\.xls[xm]$"
CONFIG_FOLDER = "input/stock-bot"  # the stock bot settings that the page uploads

# A message "job:<type>" on WorkQueue runs that type of job.
JOB_PREFIX = "job:"
JOB_TYPES = [
    "hello-one-zip", "hello-two-zip", "format-orders", "sales-chart", "pivot-summary",
    "run-macro", "stock-bot",
]
# Before V2.5, two types had other names. Failed jobs in DeadLetterQueue still use
# them, so the workflow accepts both.
OLD_JOB_TYPES = {"lambda-1": "hello-one-zip", "lambda-2": "hello-two-zip"}

# Files that Windows, Google Drive and Python add, which AWS doesn't need
JUNK = ["desktop.ini", "**/desktop.ini", "__pycache__"]


@jsii.implements(ILocalBundling)
class PipBundling:
    """Copy a Lambda's code and install its packages beside it, without Docker."""

    def __init__(self, source: Path) -> None:
        self.source = source

    def try_bundle(self, output_dir: str, *args, **kwargs) -> bool:
        subprocess.run(
            [
                sys.executable, "-m", "pip", "install",
                "--quiet", "--disable-pip-version-check", "--no-compile",
                "--only-binary=:all:",
                "--requirement", str(self.source / "requirements.txt"),
                "--target", output_dir,
            ],
            check=True,
            stdout=sys.stderr,
        )
        for file in self.source.glob("*.py"):
            shutil.copy(file, output_dir)
        return True


def one_week_logs(scope: Construct, construct_id: str) -> logs.LogGroup:
    return logs.LogGroup(
        scope,
        construct_id,
        retention=logs.RetentionDays.ONE_WEEK,
        removal_policy=RemovalPolicy.DESTROY,
    )


def try_three_times(task) -> None:
    task.add_retry(
        errors=["States.ALL"],
        max_attempts=2,
        interval=Duration.seconds(10),
        backoff_rate=2,
    )


class JobTypes(Construct):
    """Creates the job types and connects them to the workflow's Choice."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        choice: sfn.Choice,
        on_done: sfn.IChainable,
        on_failed: sfn.IChainable,
    ) -> None:
        super().__init__(scope, construct_id)
        self.on_done = on_done
        self.on_failed = on_failed

        self.bucket = s3.Bucket(
            self,
            "DataBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            # Lets the page send a file with an upload link. The link is what gives
            # permission. The page's exact address can't be used here, because the
            # page is made after this bucket.
            cors=[
                s3.CorsRule(
                    allowed_methods=[s3.HttpMethods.POST],
                    allowed_origins=["https://*.cloudfront.net"],
                    allowed_headers=["*"],
                )
            ],
        )
        s3_deployment.BucketDeployment(
            self,
            "SampleOrders",
            sources=[
                s3_deployment.Source.asset(str(ROOT / "sample_data"), exclude=JUNK)
            ],
            destination_bucket=self.bucket,
            destination_key_prefix="input",
            prune=False,  # a deploy must not delete the uploaded files
        )

        # Public subnets only: a NAT gateway would cost more than everything else.
        self.vpc = ec2.Vpc(
            self,
            "Vpc",
            max_azs=2,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="Public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24
                )
            ],
        )

        starts = {
            # The first name is only used inside CDK. A new one there would also
            # replace the Lambda's role and logs, so these keep their old names.
            "hello-one-zip": self.lambda_job("Lambda1", "hello-one-zip", "hello"),
            "hello-two-zip": self.lambda_job("Lambda2", "hello-two-zip", "hello"),
            "format-orders": self.lambda_job(
                "Lambda3", "format-table-zip", "format_orders"
            ),
            "sales-chart": self.fargate_job(),
            "pivot-summary": self.ec2_job(),
            "run-macro": self.macro_job(),
            "stock-bot": self.stock_bot_job(),
        }
        assert list(starts) == JOB_TYPES
        for job_type, start in starts.items():
            choice.when(
                sfn.Condition.string_equals("$.message", JOB_PREFIX + job_type), start
            )
        for old_type, job_type in OLD_JOB_TYPES.items():
            choice.when(
                sfn.Condition.string_equals("$.message", JOB_PREFIX + old_type),
                starts[job_type],
            )

    def allow_job_files(self, role: iam.IGrantable) -> None:
        """Let a job read the input files and write output files, nothing more."""
        self.bucket.grant_read(role, "input/*")
        self.bucket.grant_put(role, "outputs/*")

    def lambda_job(
        self, construct_id: str, name: str, module: str
    ) -> sfn.IChainable:
        source = JOBS_DIR / module
        if (source / "requirements.txt").exists():
            runtime = lambda_.Runtime.PYTHON_3_13
            code = lambda_.Code.from_asset(
                str(source),
                exclude=JUNK,
                bundling=BundlingOptions(
                    image=runtime.bundling_image, local=PipBundling(source)
                ),
            )
        else:
            code = lambda_.Code.from_asset(str(source), exclude=JUNK)

        function = lambda_.Function(
            self,
            construct_id,
            function_name=name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler=f"{module}.handler",
            code=code,
            timeout=Duration.seconds(30),
            memory_size=256,
            log_group=one_week_logs(self, f"{construct_id}Logs"),
            environment={
                "LAMBDA_NAME": name,
                "DATA_BUCKET": self.bucket.bucket_name,
                "INPUT_KEY": INPUT_KEY,
            },
        )
        self.allow_job_files(function)
        return self.run_lambda(name, function)

    def container_lambda(
        self, construct_id: str, name: str, module: str, allowed: dict[str, str]
    ) -> lambda_.Function:
        """A Lambda for a program that is too big for an ordinary one.

        allowed has the only things it can do in the bucket: {action: folder}.
        """
        function = lambda_.DockerImageFunction(
            self,
            construct_id,
            function_name=name,
            code=lambda_.DockerImageCode.from_image_asset(
                str(JOBS_DIR / module),
                exclude=JUNK,
                platform=ecr_assets.Platform.LINUX_AMD64,
            ),
            timeout=Duration.minutes(15),
            memory_size=2048,  # more memory also means a faster processor
            log_group=one_week_logs(self, f"{construct_id}Logs"),
            environment={"DATA_BUCKET": self.bucket.bucket_name},
        )
        for action, folder in allowed.items():
            function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=[action],
                    resources=[self.bucket.arn_for_objects(f"{folder}/*")],
                )
            )
        return function

    def run_lambda(self, name: str, function: lambda_.IFunction) -> sfn.IChainable:
        run = tasks.LambdaInvoke(
            self,
            f"Run {name}",
            lambda_function=function,
            retry_on_service_exceptions=False,
            result_path=sfn.JsonPath.DISCARD,
        )
        try_three_times(run)
        run.add_catch(self.on_failed, result_path="$.failure")
        return run.next(self.on_done)

    def fargate_job(self) -> sfn.IChainable:
        cluster = ecs.Cluster(self, "Cluster", vpc=self.vpc)
        task_definition = ecs.FargateTaskDefinition(
            self,
            "ChartTask",
            cpu=256,
            memory_limit_mib=1024,
            runtime_platform=ecs.RuntimePlatform(
                cpu_architecture=ecs.CpuArchitecture.X86_64,
                operating_system_family=ecs.OperatingSystemFamily.LINUX,
            ),
        )
        container = task_definition.add_container(
            "Chart",
            image=ecs.ContainerImage.from_asset(
                str(JOBS_DIR / "sales_chart"),
                exclude=JUNK,
                platform=ecr_assets.Platform.LINUX_AMD64,
            ),
            logging=ecs.LogDrivers.aws_logs(
                stream_prefix="chart", log_group=one_week_logs(self, "ChartLogs")
            ),
            environment={
                "DATA_BUCKET": self.bucket.bucket_name,
                "INPUT_KEY": INPUT_KEY,
            },
        )
        self.allow_job_files(task_definition.task_role)

        run = tasks.EcsRunTask(
            self,
            "Run Fargate task",
            integration_pattern=sfn.IntegrationPattern.RUN_JOB,  # wait for it
            cluster=cluster,
            task_definition=task_definition,
            launch_target=tasks.EcsFargateLaunchTarget(
                platform_version=ecs.FargatePlatformVersion.LATEST
            ),
            assign_public_ip=True,
            subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            container_overrides=[
                tasks.ContainerOverride(
                    container_definition=container,
                    environment=[
                        tasks.TaskEnvironmentVariable(
                            name="JOB_ID", value=sfn.JsonPath.string_at("$.job_id")
                        ),
                        tasks.TaskEnvironmentVariable(
                            name="INPUT_KEY",
                            value=sfn.JsonPath.string_at("$.input_key"),
                        ),
                    ],
                )
            ],
            task_timeout=sfn.Timeout.duration(Duration.minutes(10)),
            result_path=sfn.JsonPath.DISCARD,
        )
        try_three_times(run)
        run.add_catch(self.on_failed, result_path="$.failure")
        return run.next(self.on_done)

    def ec2_job(self) -> sfn.IChainable:
        self.instance = ec2.Instance(
            self,
            "PivotInstance",
            vpc=self.vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            instance_type=ec2.InstanceType("t3.micro"),
            machine_image=ec2.MachineImage.latest_amazon_linux2023(),
            security_group=ec2.SecurityGroup(
                self,
                "PivotSecurityGroup",
                vpc=self.vpc,
                description="Nothing can connect in. SSM works through outbound calls.",
            ),
            require_imdsv2=True,
        )
        self.instance.role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore")
        )
        self.allow_job_files(self.instance)

        script = s3_assets.Asset(
            self, "PivotScript", path=str(JOBS_DIR / "pivot_summary" / "pivot_summary.py")
        )
        script.grant_read(self.instance)

        bucket_url = f"s3://{self.bucket.bucket_name}"
        document = ssm.CfnDocument(
            self,
            "PivotDocument",
            document_type="Command",
            content={
                "schemaVersion": "2.2",
                "description": "Build the pivot summary sheet for one job",
                "parameters": {
                    "JobId": {"type": "String", "allowedPattern": "^[A-Za-z0-9-]+$"},
                    "InputKey": {
                        "type": "String",
                        "default": INPUT_KEY,
                        "allowedPattern": INPUT_KEY_PATTERN,
                    },
                },
                "mainSteps": [
                    {
                        "name": "BuildPivotSummary",
                        "action": "aws:runShellScript",
                        "inputs": {
                            "timeoutSeconds": "900",
                            "runCommand": [
                                "set -eu",
                                f"export AWS_DEFAULT_REGION={Aws.REGION}",
                                "# First job only: install pandas. The lock makes other jobs wait.",
                                "exec 9>/var/lock/pivot-setup.lock",
                                "flock 9",
                                "if [ ! -f /opt/pivot/ready ]; then",
                                "  python3 -m venv /opt/pivot",
                                "  /opt/pivot/bin/pip install --quiet pandas==2.3.3 openpyxl==3.1.5",
                                "  touch /opt/pivot/ready",
                                "fi",
                                "exec 9>&-",
                                "work=$(mktemp -d)",
                                "trap 'rm -rf \"$work\"' EXIT",
                                f'aws s3 cp {script.s3_object_url} "$work/pivot_summary.py"',
                                f'aws s3 cp "{bucket_url}/{{{{ InputKey }}}}" "$work/orders.xlsx"',
                                '/opt/pivot/bin/python "$work/pivot_summary.py" "$work/orders.xlsx" "$work/result.xlsx"',
                                f'aws s3 cp "$work/result.xlsx" "{bucket_url}/outputs/{{{{ JobId }}}}/pivot-summary.xlsx"',
                            ],
                        },
                    }
                ],
            },
        )

        stack = Stack.of(self)
        send = tasks.CallAwsService(
            self,
            "Send EC2 command",
            service="ssm",
            action="sendCommand",
            parameters={
                "DocumentName": document.ref,
                "InstanceIds": [self.instance.instance_id],
                "Parameters": {
                    "JobId": sfn.JsonPath.array(sfn.JsonPath.string_at("$.job_id")),
                    "InputKey": sfn.JsonPath.array(
                        sfn.JsonPath.string_at("$.input_key")
                    ),
                },
                "TimeoutSeconds": 60,  # give up if the instance doesn't answer
            },
            iam_resources=[
                stack.format_arn(
                    service="ssm", resource="document", resource_name=document.ref
                ),
                stack.format_arn(
                    service="ec2",
                    resource="instance",
                    resource_name=self.instance.instance_id,
                ),
            ],
            result_selector={"id": sfn.JsonPath.string_at("$.Command.CommandId")},
            result_path="$.command",
        )
        try_three_times(send)
        send.add_catch(self.on_failed, result_path="$.failure")

        wait = sfn.Wait(
            self,
            "Wait for EC2",
            time=sfn.WaitTime.duration(Duration.seconds(10)),
        )
        check = tasks.CallAwsService(
            self,
            "Check EC2 command",
            service="ssm",
            action="getCommandInvocation",
            parameters={
                "CommandId": sfn.JsonPath.string_at("$.command.id"),
                "InstanceId": self.instance.instance_id,
            },
            iam_resources=["*"],  # AWS has no narrower choice for this action
            result_selector={"status": sfn.JsonPath.string_at("$.Status")},
            result_path="$.result",
        )
        try_three_times(check)
        check.add_catch(self.on_failed, result_path="$.failure")

        command_failed = sfn.Pass(
            self,
            "EC2 command failed",
            result=sfn.Result.from_object({"Error": "Ec2CommandFailed"}),
            result_path="$.failure",
        )
        status = "$.result.status"
        finished = (
            sfn.Choice(self, "EC2 command finished?")
            .when(sfn.Condition.string_equals(status, "Success"), self.on_done)
            .when(
                sfn.Condition.or_(
                    *[
                        sfn.Condition.string_equals(status, value)
                        for value in ("Pending", "InProgress", "Delayed")
                    ]
                ),
                wait,
            )
            .otherwise(command_failed.next(self.on_failed))
        )
        return send.next(wait).next(check).next(finished)

    def macro_job(self) -> sfn.IChainable:
        # A macro can do anything that this Lambda can do. So its role is narrower
        # than the other jobs' roles: it can't list or delete any files.
        function = self.container_lambda(
            "Lambda4",
            "run-macro-container",
            "run_macro",
            {"s3:GetObject": "input", "s3:PutObject": "outputs"},
        )

        run = tasks.LambdaInvoke(
            self,
            "Run run-macro-container",
            lambda_function=function,
            retry_on_service_exceptions=False,
            # The Lambda returns an error text, which is empty if the macro worked.
            result_selector={"Error": sfn.JsonPath.string_at("$.Payload.error")},
            result_path="$.failure",
        )
        try_three_times(run)
        run.add_catch(self.on_failed, result_path="$.failure")

        # A macro that fails would only fail again, so it isn't tried three times.
        worked = (
            sfn.Choice(self, "Macro worked?")
            .when(sfn.Condition.string_equals("$.failure.Error", ""), self.on_done)
            .otherwise(self.on_failed)
        )
        return run.next(worked)

    def stock_bot_job(self) -> sfn.IChainable:
        # The bot reads a web page, and its settings if the page uploaded some. It isn't
        # in the VPC, so it can reach the internet. If it stops early, it raises its
        # own error.
        name = "stock-bot-container"
        function = self.container_lambda(
            "Lambda5",
            name,
            "stock_bot",
            {"s3:GetObject": CONFIG_FOLDER, "s3:PutObject": "outputs"},
        )
        return self.run_lambda(name, function)
