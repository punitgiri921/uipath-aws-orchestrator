"""The web page (S3 + CloudFront) and its API (API Gateway + one Lambda)."""

from aws_cdk import Aws, Duration, RemovalPolicy
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3_deployment
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_stepfunctions as sfn
from constructs import Construct

from aws_orchestrator_project.jobs import (
    CONFIG_FOLDER,
    JOB_TYPES,
    JUNK,
    ROOT,
    one_week_logs,
)

UI_BUILD_DIR = ROOT / "ui" / "dist"
API_STAGE = "api"


class WebApp(Construct):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        work_queue: sqs.IQueue,
        dead_letter_queue: sqs.IQueue,
        jobs_table: dynamodb.ITable,
        data_bucket: s3.IBucket,
        workflow: sfn.StateMachine,
    ) -> None:
        super().__init__(scope, construct_id)

        function = lambda_.Function(
            self,
            "ApiFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="api.handler",
            code=lambda_.Code.from_asset(str(ROOT / "api"), exclude=JUNK),
            timeout=Duration.seconds(29),  # API Gateway stops waiting at 29
            memory_size=256,
            log_group=one_week_logs(self, "ApiLogs"),
            environment={
                "WORK_QUEUE_URL": work_queue.queue_url,
                "DEAD_LETTER_QUEUE_URL": dead_letter_queue.queue_url,
                "JOBS_TABLE_NAME": jobs_table.table_name,
                "JOB_TYPES": ",".join(JOB_TYPES),
                "DATA_BUCKET": data_bucket.bucket_name,
            },
        )
        work_queue.grant_send_messages(function)
        dead_letter_queue.grant_consume_messages(function)
        jobs_table.grant(
            function,
            "dynamodb:Scan",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
        )
        # Lets the page follow a job. This covers this workflow's executions only.
        workflow.grant_execution(function, "states:GetExecutionHistory")
        # A link can only do what this function can do. So the function can list and
        # read job outputs, list and add Excel input files, add stock bot settings, and
        # nothing else.
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[data_bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": ["outputs/*", "input/*"]}},
            )
        )
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[data_bucket.arn_for_objects("outputs/*")],
            )
        )
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject"],
                resources=[
                    data_bucket.arn_for_objects("input/*.xlsx"),
                    data_bucket.arn_for_objects("input/*.xlsm"),
                    data_bucket.arn_for_objects(f"{CONFIG_FOLDER}/*.json"),
                ],
            )
        )

        # The page is public, and each job costs a little. So every route needs
        # a key, which AWS makes. It is never in the code or in the page.
        api = apigateway.RestApi(
            self,
            "Api",
            description="Run, list, follow and retry orchestrator jobs",
            endpoint_types=[apigateway.EndpointType.REGIONAL],
            cloud_watch_role=False,
            deploy_options=apigateway.StageOptions(stage_name=API_STAGE),
            default_integration=apigateway.LambdaIntegration(function),
            default_method_options=apigateway.MethodOptions(api_key_required=True),
        )
        for path, methods in {
            "run": ["POST"],
            "jobs": ["GET"],
            "retry": ["POST"],
            "flow": ["GET"],
            "inputs": ["GET", "POST"],
        }.items():
            resource = api.root.add_resource(path)
            for method in methods:
                resource.add_method(method)

        page_key = api.add_api_key("PageKey")
        plan = api.add_usage_plan(
            "UsagePlan",
            throttle=apigateway.ThrottleSettings(rate_limit=10, burst_limit=20),
        )
        plan.add_api_key(page_key)
        plan.add_api_stage(stage=api.deployment_stage)

        site_bucket = s3.Bucket(
            self,
            "SiteBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )
        # One address for both: /api/* goes to API Gateway, the rest to S3.
        distribution = cloudfront.Distribution(
            self,
            "Distribution",
            comment="Job orchestrator page",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(site_bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                response_headers_policy=cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,
            ),
            additional_behaviors={
                f"/{API_STAGE}/*": cloudfront.BehaviorOptions(
                    origin=origins.HttpOrigin(
                        f"{api.rest_api_id}.execute-api.{Aws.REGION}.{Aws.URL_SUFFIX}"
                    ),
                    allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                    cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                    origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
                )
            },
        )
        s3_deployment.BucketDeployment(
            self,
            "SiteFiles",
            sources=[s3_deployment.Source.asset(str(UI_BUILD_DIR), exclude=JUNK)],
            destination_bucket=site_bucket,
            distribution=distribution,
        )

        self.url = f"https://{distribution.distribution_domain_name}"
        self.page_key_id = page_key.key_id
