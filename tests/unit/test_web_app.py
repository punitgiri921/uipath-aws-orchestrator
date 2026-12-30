"""The web page and its API: the AWS parts, and the API code with fake queues."""

import importlib.util
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from aws_cdk.assertions import Match, Template

from aws_orchestrator_project.aws_orchestrator_project_stack import SCHEDULED_MESSAGE
from aws_orchestrator_project.jobs import (
    CONFIG_FOLDER,
    INPUT_KEY_PATTERN,
    JOB_TYPES,
    OLD_JOB_TYPES,
    ROOT,
)
from tests.unit.conftest import allowed_actions

# --- The AWS parts ---


def data_bucket_id(template: Template) -> str:
    [bucket] = [
        bucket_id
        for bucket_id in template.find_resources("AWS::S3::Bucket")
        if bucket_id.startswith("JobTypesDataBucket")
    ]
    return bucket


def test_every_api_route_needs_the_key(template: Template) -> None:
    paths = {
        resource_id: resource["Properties"]["PathPart"]
        for resource_id, resource in template.find_resources(
            "AWS::ApiGateway::Resource"
        ).items()
    }
    methods = [
        method["Properties"]
        for method in template.find_resources("AWS::ApiGateway::Method").values()
    ]
    assert sorted(
        (method["HttpMethod"], paths[method["ResourceId"]["Ref"]]) for method in methods
    ) == [
        ("GET", "flow"),
        ("GET", "inputs"),
        ("GET", "jobs"),
        ("POST", "inputs"),
        ("POST", "retry"),
        ("POST", "run"),
    ]
    assert all(method["ApiKeyRequired"] for method in methods)


def test_page_key_is_made_by_aws_and_not_written_in_the_code(template: Template) -> None:
    [key] = template.find_resources("AWS::ApiGateway::ApiKey").values()
    assert "Value" not in key["Properties"]
    template.resource_count_is("AWS::ApiGateway::UsagePlanKey", 1)


def test_cloudfront_sends_api_calls_to_api_gateway(template: Template) -> None:
    template.has_resource_properties("AWS::ApiGateway::Stage", {"StageName": "api"})
    template.has_resource_properties(
        "AWS::CloudFront::Distribution",
        {
            "DistributionConfig": Match.object_like(
                {
                    "DefaultRootObject": "index.html",
                    "DefaultCacheBehavior": Match.object_like(
                        {"ViewerProtocolPolicy": "redirect-to-https"}
                    ),
                    "CacheBehaviors": [
                        Match.object_like(
                            {
                                "PathPattern": "/api/*",
                                "ViewerProtocolPolicy": "https-only",
                                # AWS's "caching disabled" policy
                                "CachePolicyId": "4135ea2d-6df8-44a3-9df3-4b5a84be39ad",
                            }
                        )
                    ],
                }
            )
        },
    )


def test_api_can_use_only_these_services(template: Template) -> None:
    [role] = [
        role_id
        for role_id in template.find_resources("AWS::IAM::Role")
        if role_id.startswith("WebAppApiFunction")
    ]
    allowed = allowed_actions(template, role)
    assert {action for action in allowed if action.startswith("dynamodb:")} == {
        "dynamodb:Scan",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
    }
    assert {action.split(":")[0] for action in allowed} == {
        "dynamodb", "sqs", "s3", "states",
    }


def test_api_can_only_read_histories_of_this_workflow(template: Template) -> None:
    [role] = [
        role_id
        for role_id in template.find_resources("AWS::IAM::Role")
        if role_id.startswith("WebAppApiFunction")
    ]
    allowed = allowed_actions(template, role)
    assert [a for a in allowed if a.startswith("states:")] == ["states:GetExecutionHistory"]
    [resource] = allowed["states:GetExecutionHistory"]
    text = json.dumps(resource)
    [workflow] = template.find_resources("AWS::StepFunctions::StateMachine")
    assert ":execution:" in text and workflow in text and text.endswith('":*"]]}')


def test_api_can_only_read_outputs_and_add_inputs_and_settings(template: Template) -> None:
    bucket = data_bucket_id(template)
    statements = [
        statement
        for policy_id, policy in template.find_resources("AWS::IAM::Policy").items()
        if policy_id.startswith("WebAppApiFunction")
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        if "s3:" in json.dumps(statement["Action"])
    ]
    bucket_arn = {"Fn::GetAtt": [bucket, "Arn"]}
    assert statements == [
        {
            "Action": "s3:ListBucket",
            "Condition": {"StringLike": {"s3:prefix": ["outputs/*", "input/*"]}},
            "Effect": "Allow",
            "Resource": bucket_arn,
        },
        {
            "Action": "s3:GetObject",
            "Effect": "Allow",
            "Resource": {"Fn::Join": ["", [bucket_arn, "/outputs/*"]]},
        },
        {
            "Action": "s3:PutObject",
            "Effect": "Allow",
            "Resource": [
                {"Fn::Join": ["", [bucket_arn, "/input/*.xlsx"]]},
                {"Fn::Join": ["", [bucket_arn, "/input/*.xlsm"]]},
                {"Fn::Join": ["", [bucket_arn, "/input/stock-bot/*.json"]]},
            ],
        },
    ]


def test_only_the_upload_form_can_be_sent_from_another_site(template: Template) -> None:
    bucket = template.find_resources("AWS::S3::Bucket")[data_bucket_id(template)]
    [rule] = bucket["Properties"]["CorsConfiguration"]["CorsRules"]
    assert rule["AllowedMethods"] == ["POST"]
    assert rule["AllowedOrigins"] == ["https://*.cloudfront.net"]


def test_data_bucket_stays_private(template: Template) -> None:
    bucket = template.find_resources("AWS::S3::Bucket")[data_bucket_id(template)]
    assert bucket["Properties"]["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }


def test_page_offers_every_job_type() -> None:
    page = (ROOT / "ui" / "src" / "App.jsx").read_text(encoding="utf-8")
    for job_type in JOB_TYPES:
        assert f'id: "{job_type}"' in page


# --- The API code ---


class FakeSqs:
    """Two queues that hide messages after a read, as SQS does."""

    def __init__(self) -> None:
        self.queues = {"work": [], "dead": []}
        self.sent = 0

    def add(self, queue: str, body: str, job_id=None, input_key=None) -> None:
        self.sent += 1
        message = {"Body": body, "ReceiptHandle": f"r{self.sent}", "hidden": False}
        if job_id:
            message["MessageAttributes"] = {"job_id": {"StringValue": job_id}}
        if input_key:
            message.setdefault("MessageAttributes", {})["input_key"] = {
                "StringValue": input_key
            }
        self.queues[queue].append(message)

    def send_message(self, QueueUrl, MessageBody, MessageAttributes=None):
        label = (MessageAttributes or {}).get("input_key", {})
        assert not label or label["DataType"] == "String"  # SQS insists on a type
        self.add(QueueUrl, MessageBody, input_key=label.get("StringValue"))
        return {"MessageId": f"new-{self.sent}"}

    def receive_message(self, QueueUrl, MaxNumberOfMessages, **options):
        assert options["MessageAttributeNames"] == ["job_id", "input_key"]
        visible = [m for m in self.queues[QueueUrl] if not m["hidden"]]
        batch = visible[:MaxNumberOfMessages]
        for message in batch:
            message["hidden"] = True
        return {"Messages": batch} if batch else {}

    def change_message_visibility(self, QueueUrl, ReceiptHandle, VisibilityTimeout):
        assert VisibilityTimeout == 0
        for message in self.queues[QueueUrl]:
            if message["ReceiptHandle"] == ReceiptHandle:
                message["hidden"] = False

    def delete_message(self, QueueUrl, ReceiptHandle):
        self.queues[QueueUrl] = [
            m for m in self.queues[QueueUrl] if m["ReceiptHandle"] != ReceiptHandle
        ]


class FakeTable:
    page_size = 2

    def __init__(self, client_error) -> None:
        self.rows = {}
        self.client_error = client_error

    def put_item(self, Item, ConditionExpression):
        assert ConditionExpression == "job_id is new"
        if Item["job_id"] in self.rows:
            error = self.client_error()
            error.response = {"Error": {"Code": "ConditionalCheckFailedException"}}
            raise error
        self.rows[Item["job_id"]] = Item

    def get_item(self, Key, ConsistentRead=False):
        row = self.rows.get(Key["job_id"])
        return {"Item": row} if row else {}

    def update_item(self, Key, ExpressionAttributeValues, **_):
        self.rows[Key["job_id"]].update(
            status=ExpressionAttributeValues[":retried"],
            retried_as=ExpressionAttributeValues[":new_job_id"],
        )

    def scan(self, ExclusiveStartKey=0):
        rows = [dict(row) for row in self.rows.values()]
        end = ExclusiveStartKey + self.page_size
        page = {"Items": rows[ExclusiveStartKey:end]}
        if end < len(rows):
            page["LastEvaluatedKey"] = end
        return page


class FakeS3:
    """A bucket that lists two files per page and makes pretend links."""

    def __init__(self) -> None:
        self.keys = ["input/orders.xlsx"]
        self.forms = []
        self.lookups = []
        self.links = []
        self.saved = {}

    def put_object(self, Bucket, Key, Body, ContentType):
        assert Bucket == "data" and ContentType == "application/json"
        self.saved[Key] = Body

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return SimpleNamespace(paginate=self.paginate)

    def paginate(self, Bucket, Prefix):
        assert Bucket == "data"
        self.lookups.append(Prefix)
        found = [{"Key": key} for key in self.keys if key.startswith(Prefix)]
        if not found:
            return [{}]  # S3 leaves "Contents" out when there is nothing
        return [{"Contents": found[i : i + 2]} for i in range(0, len(found), 2)]

    def generate_presigned_url(self, action, Params, ExpiresIn):
        assert action == "get_object" and Params["Bucket"] == "data"
        self.links.append({**Params, "ExpiresIn": ExpiresIn})
        return f"https://link/{Params['Key']}?number={len(self.links)}"

    def generate_presigned_post(self, **form):
        self.forms.append(form)
        return {"url": "https://bucket", "fields": {"key": form["Key"]}}


class FakeStepFunctions:
    """Execution histories, two events per page."""

    def __init__(self, client_error) -> None:
        self.histories = {}
        self.client_error = client_error

    def get_paginator(self, name):
        assert name == "get_execution_history"
        return SimpleNamespace(paginate=self.paginate)

    def paginate(self, executionArn, includeExecutionData, PaginationConfig):
        assert includeExecutionData is False  # the page doesn't need job data
        if executionArn not in self.histories:
            error = self.client_error()
            error.response = {"Error": {"Code": "ExecutionDoesNotExist"}}
            raise error
        events = self.histories[executionArn]
        for start in range(0, len(events), 2):
            yield {"events": events[start : start + 2]}


@pytest.fixture
def api(load):
    module = load(
        ROOT / "api" / "api.py",
        JOBS_TABLE_NAME="jobs",
        WORK_QUEUE_URL="work",
        DEAD_LETTER_QUEUE_URL="dead",
        JOB_TYPES=",".join(JOB_TYPES),
        DATA_BUCKET="data",
        AWS_REGION="ap-southeast-2",
    )
    s3_options = module.boto3.client.call_args.kwargs
    module.s3 = FakeS3()
    module.sqs = FakeSqs()
    module.stepfunctions = FakeStepFunctions(module.ClientError)
    module.jobs_table = FakeTable(module.ClientError)

    def call(method: str, path: str, body=None, query=None):
        event = {
            "httpMethod": method,
            "resource": path,
            "queryStringParameters": query,
            "body": body if isinstance(body, str) else body and json.dumps(body),
        }
        answer = module.handler(event, None)
        return answer["statusCode"], json.loads(answer["body"])

    def add_row(
        job_id: str, status: str, message="job:sales-chart", days_ago=0.0, files=None
    ):
        updated = datetime.now(timezone.utc) - timedelta(days=days_ago)
        module.jobs_table.rows[job_id] = {
            "job_id": job_id,
            "message": message,
            "status": status,
            "updated_at": updated.isoformat(),
        }
        if files is not None:
            folder = f"outputs/{job_id}/"
            module.jobs_table.rows[job_id]["output"] = folder
            module.s3.keys += [folder + name for name in files]

    return SimpleNamespace(
        module=module,
        call=call,
        add_row=add_row,
        sqs=module.sqs,
        s3=module.s3,
        s3_options=s3_options,
        rows=module.jobs_table.rows,
        histories=module.stepfunctions.histories,
    )


@pytest.mark.parametrize("job_type", JOB_TYPES)
def test_run_puts_the_job_on_the_work_queue(api, job_type: str) -> None:
    api.s3.keys.append("input/mine.xlsm")
    status, body = api.call(
        "POST", "/run", {"job_type": job_type, "input_file": "mine.xlsm"}
    )

    assert status == 202
    assert [m["Body"] for m in api.sqs.queues["work"]] == [f"job:{job_type}"]
    assert api.rows[body["job_id"]]["status"] == "in progress"


@pytest.mark.parametrize(
    "body", [None, "not json", "[]", {}, {"job_type": "lambda-1"}, {"job_type": ["x"]}]
)
def test_run_refuses_an_unknown_type(api, body) -> None:
    status, answer = api.call("POST", "/run", body)
    assert status == 400 and answer["error"]
    assert api.sqs.queues["work"] == []


@pytest.mark.parametrize("chosen", [{}, {"input_file": "orders.xlsx"}])
def test_macro_job_needs_a_file_that_can_have_a_macro(api, chosen) -> None:
    status, answer = api.call("POST", "/run", {"job_type": "run-macro", **chosen})
    assert status == 400 and ".xlsm" in answer["error"]
    assert api.sqs.queues["work"] == []


def test_run_does_not_overwrite_a_job_that_already_finished(api) -> None:
    api.add_row("new-1", "done")
    status, _ = api.call("POST", "/run", {"job_type": "hello-one-zip"})
    assert status == 202
    assert api.rows["new-1"]["status"] == "done"


def test_jobs_lists_every_page_newest_first(api) -> None:
    for number in range(5):
        api.add_row(f"job-{number}", "done", days_ago=5 - number)
    status, body = api.call("GET", "/jobs")
    assert status == 200
    assert [job["job_id"] for job in body["jobs"]] == [
        "job-4", "job-3", "job-2", "job-1", "job-0",
    ]


def jobs_page(api, page: int, size: int) -> tuple[list[str], dict]:
    status, body = api.call(
        "GET", "/jobs", query={"page": str(page), "page_size": str(size)}
    )
    assert status == 200
    return [job["job_id"] for job in body["jobs"]], body


def test_jobs_can_be_read_one_page_at_a_time(api) -> None:
    for number in range(12):
        api.add_row(f"job-{number}", "done", days_ago=12 - number, files=["a.txt"])

    first, body = jobs_page(api, 1, 5)
    assert first == ["job-11", "job-10", "job-9", "job-8", "job-7"]
    assert (body["total"], body["page"], body["page_size"]) == (12, 1, 5)
    assert len(api.s3.links) == 5  # none for the jobs on other pages

    assert jobs_page(api, 2, 5)[0] == ["job-6", "job-5", "job-4", "job-3", "job-2"]
    assert jobs_page(api, 3, 5)[0] == ["job-1", "job-0"]
    assert len(jobs_page(api, 1, 20)[0]) == 12


def test_a_page_past_the_end_shows_the_last_page(api) -> None:
    empty, body = jobs_page(api, 4, 10)
    assert empty == [] and (body["total"], body["page"]) == (0, 1)

    for number in range(11):
        api.add_row(f"job-{number}", "done", days_ago=11 - number)
    last, body = jobs_page(api, 4, 10)
    assert last == ["job-0"] and body["page"] == 2


@pytest.mark.parametrize(
    "query",
    [{"page": "0"}, {"page": "-1"}, {"page": "two"}, {"page_size": "7"}, {"page_size": ""}],
)
def test_jobs_refuses_a_page_that_cannot_exist(api, query) -> None:
    status, body = api.call("GET", "/jobs", query=query)
    assert status == 400 and body["error"]


def test_failed_jobs_and_running_paths_are_sent_whatever_the_page(api) -> None:
    api.add_row("running", "in progress", days_ago=3)
    api.add_row("bad", "failed", days_ago=2)
    for number in range(6):
        api.add_row(f"job-{number}", "done")
    shown, body = jobs_page(api, 1, 5)
    assert not {"running", "bad"} & set(shown)
    assert "running" in [path["job_id"] for path in body["paths"]]
    assert [job["job_id"] for job in body["dead_letters"]] == ["bad"]


def test_page_offers_the_sizes_that_the_api_accepts(api) -> None:
    page = (ROOT / "ui" / "src" / "App.jsx").read_text(encoding="utf-8")
    [sizes] = re.findall(r"const PAGE_SIZES = (\[[0-9, ]+\]);", page)
    assert json.loads(sizes) == list(api.module.PAGE_SIZES) == [5, 10, 20, 50]


def test_finished_job_has_one_link_per_file(api) -> None:
    api.add_row("three", "done", files=["a.xlsx", "b.png", "more/c.txt"])
    api.add_row("one", "done", files=["hello.txt"])
    _, body = api.call("GET", "/jobs")

    files = {job["job_id"]: job["files"] for job in body["jobs"]}
    assert [file["name"] for file in files["three"]] == ["a.xlsx", "b.png", "more/c.txt"]
    assert [file["name"] for file in files["one"]] == ["hello.txt"]
    for job_id, job_files in files.items():
        for file in job_files:
            key = f"outputs/{job_id}/{file['name']}"
            assert file["url"].startswith(f"https://link/{key}?")


def test_only_finished_jobs_with_a_folder_have_files(api) -> None:
    api.add_row("running", "in progress")
    api.add_row("broken", "failed", files=["half-written.xlsx"])
    api.add_row("from-v1", "done")
    api.add_row("running-bot", "in progress", message="job:stock-bot")
    _, body = api.call("GET", "/jobs")
    assert not any("files" in job for job in body["jobs"])
    assert api.s3.lookups == []


@pytest.mark.parametrize("status", ["failed", "retried"])
def test_failed_stock_bot_has_links_to_what_says_why(api, status) -> None:
    api.add_row("bot", status, message="job:stock-bot")
    api.s3.keys += ["outputs/bot/RUN-1.log", "outputs/bot/RUN-1_EX-01.png"]
    _, body = api.call("GET", "/jobs")
    [job] = body["jobs"]
    assert job["output"] == "outputs/bot/"
    assert [file["name"] for file in job["files"]] == ["RUN-1.log", "RUN-1_EX-01.png"]


def test_an_empty_folder_gives_no_links(api) -> None:
    api.add_row("empty", "done", files=[""])  # only the folder itself
    _, body = api.call("GET", "/jobs")
    assert body["jobs"][0]["files"] == []


def test_links_are_short_lived_and_download_the_file(api) -> None:
    api.add_row("job", "done", files=["more/my café.txt"])
    api.call("GET", "/jobs")
    assert api.s3.links == [
        {
            "Bucket": "data",
            "Key": "outputs/job/more/my café.txt",
            "ResponseContentDisposition": "attachment; filename*=UTF-8''my%20caf%C3%A9.txt",
            "ExpiresIn": 300,
        }
    ]


def test_links_are_signed_for_the_buckets_region(api) -> None:
    assert api.s3_options == {
        "endpoint_url": "https://s3.ap-southeast-2.amazonaws.com",
        "config": {"signature_version": "s3v4"},
    }


def test_refresh_makes_new_links_without_listing_the_folder_again(api) -> None:
    api.add_row("job", "done", files=["hello.txt"])
    first, second = (
        api.call("GET", "/jobs")[1]["jobs"][0]["files"][0]["url"] for _ in range(2)
    )
    assert first != second
    assert api.s3.lookups == ["outputs/job/"]


def test_dead_letters_are_failed_jobs_the_queue_still_has(api) -> None:
    api.add_row("good", "done")
    api.add_row("bad", "failed")
    api.add_row("moved", "retried")
    api.add_row("too-old", "failed", days_ago=15)
    _, body = api.call("GET", "/jobs")
    assert [job["job_id"] for job in body["dead_letters"]] == ["bad"]


def test_retry_moves_only_the_chosen_job(api) -> None:
    for number in range(25):
        api.add_row(f"job-{number}", "failed")
        api.sqs.add("dead", "job:sales-chart", job_id=f"job-{number}")

    status, body = api.call("POST", "/retry", {"job_id": "job-17"})

    assert status == 202
    assert [m["Body"] for m in api.sqs.queues["work"]] == ["job:sales-chart"]
    left = api.sqs.queues["dead"]
    assert len(left) == 24
    assert not any(message["hidden"] for message in left)
    assert "job-17" not in [m["MessageAttributes"]["job_id"]["StringValue"] for m in left]
    assert api.rows["job-17"]["status"] == "retried"
    assert api.rows["job-17"]["retried_as"] == body["job_id"]
    assert api.rows[body["job_id"]]["status"] == "in progress"


def test_retry_finds_jobs_that_failed_before_v2_by_their_text(api) -> None:
    api.add_row("old", "failed", message="please fail")
    api.sqs.add("dead", "something else")
    api.sqs.add("dead", "please fail")
    assert api.call("POST", "/retry", {"job_id": "old"})[0] == 202
    assert [m["Body"] for m in api.sqs.queues["dead"]] == ["something else"]


def test_retry_keeps_the_job_if_it_cannot_be_sent(api) -> None:
    api.add_row("bad", "failed")
    api.sqs.add("dead", "job:sales-chart", job_id="bad")

    def broken(**_):
        raise RuntimeError("SQS is down")

    api.sqs.send_message = broken
    assert api.call("POST", "/retry", {"job_id": "bad"})[0] == 500
    assert len(api.sqs.queues["dead"]) == 1
    assert api.rows["bad"]["status"] == "failed"


@pytest.mark.parametrize(
    "job_id, expected", [("missing", 404), ("done", 409), ("not-queued", 404), (None, 400)]
)
def test_retry_explains_why_it_cannot(api, job_id, expected) -> None:
    api.add_row("done", "done")
    api.add_row("not-queued", "failed")
    status, body = api.call("POST", "/retry", {"job_id": job_id})
    assert status == expected and body["error"]
    assert api.sqs.queues["work"] == []


def test_unknown_route_is_not_found(api) -> None:
    assert api.call("GET", "/run")[0] == 404


# --- Input files ---


def test_inputs_lists_the_files_a_job_can_use(api) -> None:
    api.s3.keys += [
        "input/", "input/mine.xlsx", "input/notes.txt", "input/old/a.xlsx", "outputs/x.xlsx",
    ]
    assert api.call("GET", "/inputs") == (
        200,
        {"files": ["orders.xlsx", "mine.xlsx"], "default": "orders.xlsx"},
    )


@pytest.mark.parametrize(
    "name, content_type",
    [
        (
            "May (1).xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        ("May (1).xlsm", "application/vnd.ms-excel.sheet.macroEnabled.12"),
    ],
)
def test_upload_link_is_short_lived_and_for_one_small_file(api, name, content_type) -> None:
    status, body = api.call("POST", "/inputs", {"name": name})
    assert status == 200
    assert body == {
        "url": "https://bucket", "fields": {"key": f"input/{name}"}, "name": name,
    }
    [form] = api.s3.forms
    assert form["Bucket"] == "data" and form["Key"] == f"input/{name}"
    assert form["ExpiresIn"] == 300
    assert ["content-length-range", 1, 5 * 1024 * 1024] in form["Conditions"]
    assert form["Fields"] == {"Content-Type": content_type}
    assert {"Content-Type": content_type} in form["Conditions"]


BAD_NAMES = [
    None, 5, "", ".xlsx", ".xlsm", "a.csv", "a.xls", "a.xlsb", "a.xlsm.exe",
    "a.xlsx.exe", "a.xlsx\n", "../a.xlsx", "b/a.xlsx",
    "$(id).xlsx", 'a".xlsx', "caf\u00e9.xlsx", "a" * 101 + ".xlsx",
]


@pytest.mark.parametrize("name", [*BAD_NAMES, "orders.xlsx", "Orders.xlsx"])
def test_upload_refuses_other_names_and_the_sample(api, name) -> None:
    status, body = api.call("POST", "/inputs", {"name": name})
    assert status == 400 and body["error"]
    assert api.s3.forms == []


def test_api_and_ec2_accept_the_same_names(api) -> None:
    assert INPUT_KEY_PATTERN == f"^input/{api.module.INPUT_NAME.pattern}$"


def test_run_sends_the_chosen_file_with_the_job(api) -> None:
    api.s3.keys.append("input/mine.xlsx")
    status, body = api.call(
        "POST", "/run", {"job_type": "sales-chart", "input_file": "mine.xlsx"}
    )
    assert status == 202
    [message] = api.sqs.queues["work"]
    assert message["Body"] == "job:sales-chart"
    assert message["MessageAttributes"]["input_key"]["StringValue"] == "input/mine.xlsx"
    assert api.rows[body["job_id"]]["input_key"] == "input/mine.xlsx"


def test_run_uses_the_sample_when_no_file_is_chosen(api) -> None:
    api.call("POST", "/run", {"job_type": "hello-one-zip"})
    [message] = api.sqs.queues["work"]
    assert message["MessageAttributes"]["input_key"]["StringValue"] == "input/orders.xlsx"


@pytest.mark.parametrize(
    "name, expected", [*((name, 400) for name in BAD_NAMES), ("missing.xlsx", 404)]
)
def test_run_refuses_a_bad_or_missing_file(api, name, expected) -> None:
    status, _ = api.call("POST", "/run", {"job_type": "hello-one-zip", "input_file": name})
    assert status == expected
    assert api.sqs.queues["work"] == []


def test_retry_uses_the_same_file(api) -> None:
    api.add_row("bad", "failed")
    api.sqs.add("dead", "job:sales-chart", job_id="bad", input_key="input/mine.xlsx")
    api.call("POST", "/retry", {"job_id": "bad"})
    [message] = api.sqs.queues["work"]
    assert message["MessageAttributes"]["input_key"]["StringValue"] == "input/mine.xlsx"


# --- Stock bot settings ---

CONFIG = json.dumps({"url": "https://example.com", "threshold": "70"})


def test_config_is_saved_for_its_own_job(api) -> None:
    jobs = [
        api.call("POST", "/run", {"job_type": "stock-bot", "config": CONFIG})
        for _ in range(2)
    ]
    assert [status for status, _ in jobs] == [202, 202]
    sent = [
        message["MessageAttributes"]["input_key"]["StringValue"]
        for message in api.sqs.queues["work"]
    ]
    assert len(set(sent)) == 2  # a later upload can't change a waiting job
    assert api.s3.saved == {key: CONFIG.encode() for key in sent}
    for key, (_, body) in zip(sent, jobs):
        assert re.fullmatch(CONFIG_FOLDER + r"/config-\d{8}-\d{6}-[0-9a-f]{8}\.json", key)
        assert api.rows[body["job_id"]]["input_key"] == key


def test_stock_bot_without_a_config_uses_the_built_in_one(api) -> None:
    status, _ = api.call("POST", "/run", {"job_type": "stock-bot"})
    assert status == 202 and api.s3.saved == {}
    [message] = api.sqs.queues["work"]
    assert "MessageAttributes" not in message


@pytest.mark.parametrize(
    "config",
    [
        None, {"url": "https://example.com"}, "", "{", "[]", "5", "null", '{"url": "\ud800',
        "{}", '{"url": 5}', '{"url": "file:///proc/1/environ"}', "[" * 20000,
        CONFIG + " " * 20 * 1024,
    ],
)
def test_run_refuses_a_bad_config(api, config) -> None:
    status, body = api.call("POST", "/run", {"job_type": "stock-bot", "config": config})
    assert status == 400 and body["error"]
    assert api.sqs.queues["work"] == [] and api.s3.saved == {}


def test_page_and_api_have_the_same_config_limit(api) -> None:
    page = (ROOT / "ui" / "src" / "ConfigFile.jsx").read_text(encoding="utf-8")
    [limit] = re.findall(r"const MAX_KB = (\d+);", page)
    assert int(limit) * 1024 == api.module.MAX_CONFIG_BYTES


# --- Live flow ---


def entered(*names: str) -> list[dict]:
    return [
        {"type": "PassStateEntered", "stateEnteredEventDetails": {"name": name}}
        for name in names
    ]


START = entered("Read job", "Input file chosen?", "Use chosen file", "Save execution ID")


def follow(api, *job_ids: str) -> list[dict]:
    status, body = api.call("GET", "/flow", query={"job_ids": ",".join(job_ids)})
    assert status == 200
    return body["jobs"]


def texts(job: dict) -> list[str]:
    return [stage["text"] for stage in job["trail"]]


def add_execution(api, job_id: str, events: list[dict], status="in progress", **options):
    api.add_row(job_id, status, **options)
    api.rows[job_id]["execution_id"] = f"arn:{job_id}"
    api.histories[f"arn:{job_id}"] = events


def test_flow_shows_the_queue_before_there_is_an_execution(api) -> None:
    api.add_row("new", "in progress")
    [job] = follow(api, "new")
    assert texts(job) == ["added the job", "in WorkQueue"] and job["active"]


@pytest.mark.parametrize(
    "message, arrows", [(SCHEDULED_MESSAGE, ["schedule-queue"]), ("sent by hand", [])]
)
def test_flow_shows_who_really_added_the_job(api, message, arrows) -> None:
    api.add_row("new", "in progress", message=message)
    [job] = follow(api, "new")
    assert [stage["box"] for stage in job["trail"]] == ["queue"]
    assert job["trail"][0]["arrows"] == arrows


def test_flow_follows_a_job_to_the_end(api) -> None:
    events = [
        {"type": "ExecutionStarted"},
        *START,
        *entered("Choose job type", "Run Fargate task"),
        {"type": "TaskScheduled"},
    ]
    add_execution(api, "chart", events)
    [job] = follow(api, "chart")
    assert texts(job) == [
        "added the job", "in WorkQueue", "Step Functions started", "Choice: sales-chart",
        "Fargate task running",
    ]
    assert job["active"] and job["trail"][-1]["box"] == "fargate"

    events += [*entered("Mark job as done", "Job done"), {"type": "ExecutionSucceeded"}]
    [job] = follow(api, "chart")
    assert texts(job)[-2:] == ["writing outputs", "done"]
    assert job["trail"][-2]["arrows"] == ["fargate-bucket"]
    assert not job["active"]


def test_flow_shows_tries_and_the_dead_letter_queue(api) -> None:
    events = [*START, *entered("Choose job type", "Run hello-one-zip")]
    for _ in range(3):
        events += [{"type": "TaskScheduled"}, {"type": "TaskFailed"}]
    events += [
        *entered("Send to DeadLetterQueue", "Mark job as failed", "Job failed"),
        {"type": "ExecutionFailed"},
    ]
    add_execution(api, "bad", events, status="failed", message="job:hello-one-zip")
    api.rows["bad"]["error"] = "Oh no"
    [job] = follow(api, "bad")
    assert texts(job)[-4:] == [
        "Lambda running", "failed, sending to DLQ", "failed, sent to DLQ",
        "marked as failed",
    ]
    assert job["trail"][-4]["tries"] == 3
    assert job["error"] == "Oh no" and not job["active"]


@pytest.mark.parametrize(
    "job_type, its_steps, box, text",
    [
        (
            "run-macro", ["Run run-macro-container", "Macro worked?"],
            "run-macro-container", "LibreOffice: macro",
        ),
        (
            "stock-bot", ["Run stock-bot-container"],
            "stock-bot-container", "Browser: reading prices",
        ),
    ],
)
def test_flow_shows_the_container_lambdas(api, job_type, its_steps, box, text) -> None:
    events = [
        *START, *entered("Choose job type", *its_steps, "Mark job as done", "Job done"),
        {"type": "ExecutionSucceeded"},
    ]
    add_execution(api, "job", events, status="done", message=f"job:{job_type}")
    [job] = follow(api, "job")
    assert texts(job)[-4:] == [f"Choice: {job_type}", text, "writing outputs", "done"]
    assert job["trail"][-3]["box"] == box
    assert job["trail"][-2]["arrows"] == [f"{box}-bucket"]


def test_flow_shows_the_ec2_loop_as_one_step(api) -> None:
    loop = entered("Wait for EC2", "Check EC2 command", "EC2 command finished?") * 5
    add_execution(
        api, "pivot", [*START, *entered("Choose job type", "Send EC2 command"), *loop]
    )
    [job] = follow(api, "pivot")
    assert texts(job)[-2:] == ["sending SSM command", "EC2 SSM command running"]


def test_plain_text_job_is_recorded_by_its_worker(api) -> None:
    events = [*START, *entered("Choose job type", "Run worker", "Job done")]
    add_execution(api, "text", events, message="hello")
    [job] = follow(api, "text")
    assert job["trail"][-1]["arrows"] == ["first-worker-table"]


def test_flow_understands_jobs_from_before_v25(api) -> None:
    module = flow_module()
    assert module.OLD_JOB_TYPES == OLD_JOB_TYPES
    for old, new in module.OLD_STEPS.items():
        events = [*START, *entered("Choose job type", old, "Mark job as done")]
        add_execution(api, old, events, message="job:lambda-1")
        [job] = follow(api, old)
        box = new.removeprefix("Run ")
        assert job["trail"][-2]["box"] == box
        assert job["trail"][-1]["arrows"] == [f"{box}-bucket"]
        assert "Choice: hello-one-zip" in texts(job)


@pytest.mark.parametrize(
    "end, text",
    [
        ("ExecutionFailed", "failed, not sent to DLQ"),
        ("ExecutionTimedOut", "timed out"),
        ("ExecutionAborted", "stopped by hand"),
    ],
)
def test_flow_is_honest_when_the_workflow_itself_stops(api, end, text) -> None:
    add_execution(api, "odd", [*START, *entered("Send to DeadLetterQueue"), {"type": end}])
    [job] = follow(api, "odd")
    assert texts(job)[-1] == text and not job["active"]


def test_flow_stops_waiting_for_a_job_that_never_starts(api) -> None:
    api.add_row("stuck", "in progress", days_ago=0.05)
    [job] = follow(api, "stuck")
    assert texts(job)[-1] == "never started" and not job["active"]


@pytest.mark.parametrize("status, text", [("done", "done"), ("failed", "marked as failed")])
def test_flow_uses_the_row_when_the_history_is_gone(api, status, text) -> None:
    api.add_row("old", status)
    api.rows["old"]["execution_id"] = "arn:deleted"
    [job] = follow(api, "old")
    assert texts(job)[-1] == text and not job["active"]


def test_flow_follows_several_jobs_and_skips_unknown_ones(api) -> None:
    api.add_row("a", "in progress")
    api.add_row("b", "in progress")
    assert [job["job_id"] for job in follow(api, "a", "missing", "b", "a")] == ["a", "b"]


@pytest.mark.parametrize("query", [None, {}, {"job_ids": ","}, {"job_ids": "1,2,3,4,5,6,7,8,9,10,11"}])
def test_flow_needs_one_to_ten_jobs(api, query) -> None:
    assert api.call("GET", "/flow", query=query)[0] == 400


def flow_module():
    spec = importlib.util.spec_from_file_location("flow_map", ROOT / "api" / "flow.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_workflow_step_has_a_stage(steps: dict) -> None:
    assert set(flow_module().STAGES) == set(steps)


def test_page_map_has_every_box_and_arrow_the_api_names() -> None:
    page = (ROOT / "ui" / "src" / "flowMap.js").read_text(encoding="utf-8")
    ids = set(re.findall(r'id: "([^"]+)"', page))
    flow = flow_module()
    for box, arrows, _ in [flow.FROM_PAGE, flow.QUEUED, *flow.STAGES.values()]:
        assert box in ids
        for arrow in arrows:
            workers = flow.WORKERS - {"first-worker"} if "{worker}" in arrow else [""]
            senders = ["api", "schedule"] if "{sender}" in arrow else [""]
            for worker in workers:
                for sender in senders:
                    assert arrow.format(worker=worker, sender=sender) in ids
    assert {"first-worker-table", "api-table"} <= ids


def test_schedule_text_is_the_same_everywhere() -> None:
    assert flow_module().SCHEDULED_MESSAGE == SCHEDULED_MESSAGE


def test_every_arrow_on_the_map_has_a_label() -> None:
    page = (ROOT / "ui" / "src" / "flowMap.js").read_text(encoding="utf-8")
    arrows = [line for line in page.splitlines() if ' d: "M' in line]
    assert len(arrows) == 27
    assert all(re.search(r'label: \["[^"]+"', line) for line in arrows)


def test_page_chooses_the_right_job_for_the_map() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js isn't installed")
    done = subprocess.run(
        [node, "--test", str(ROOT / "ui" / "tests" / "paths.test.js")],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-2000:]


def test_jobs_sends_the_path_of_every_job_it_shows(api) -> None:
    done = [
        *START, *entered("Choose job type", "Run Fargate task", "Mark job as done", "Job done"),
        {"type": "ExecutionSucceeded"},
    ]
    add_execution(api, "running", START, days_ago=3)
    for number in range(6):
        add_execution(api, f"job-{number}", done, status="done", days_ago=1 - number / 10)
    _, body = jobs_page(api, 1, 5)
    # Oldest first, and the running job although it is on another page of the list
    assert [path["job_id"] for path in body["paths"]] == [
        "running", "job-1", "job-2", "job-3", "job-4", "job-5",
    ]
    assert [path["active"] for path in body["paths"]] == [True] + [False] * 5
    assert body["paths"][-1] == follow(api, "job-5")[0]


def test_a_finished_path_is_only_read_once(api) -> None:
    add_execution(api, "job", [*START, {"type": "ExecutionSucceeded"}], status="done")
    first = api.call("GET", "/jobs")[1]["paths"]
    api.histories.clear()
    assert api.call("GET", "/jobs")[1]["paths"] == first


def test_jobs_list_still_works_when_aws_refuses_a_history(api) -> None:
    add_execution(api, "busy", START)
    api.add_row("fine", "done")

    def refuse(**_):
        error = api.module.ClientError()
        error.response = {"Error": {"Code": "ThrottlingException"}}
        raise error

    api.module.stepfunctions.paginate = refuse
    status, body = api.call("GET", "/jobs")
    assert status == 200 and len(body["jobs"]) == 2
    assert [path["job_id"] for path in body["paths"]] == ["fine"]


def test_jobs_does_not_send_execution_ids_to_the_page(api) -> None:
    add_execution(api, "running", START)
    add_execution(api, "bad", START, status="failed")
    _, body = api.call("GET", "/jobs")
    assert len(body["jobs"]) == 2 and len(body["dead_letters"]) == 1
    assert "arn:" not in json.dumps(body)
