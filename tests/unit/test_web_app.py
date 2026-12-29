"""The web page and its API: the AWS parts, and the API code with fake queues."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from aws_cdk.assertions import Match, Template

from aws_orchestrator_project.jobs import JOB_TYPES, ROOT
from tests.unit.conftest import allowed_actions

# --- The AWS parts ---


def data_bucket_id(template: Template) -> str:
    [bucket] = [
        bucket_id
        for bucket_id in template.find_resources("AWS::S3::Bucket")
        if bucket_id.startswith("JobTypesDataBucket")
    ]
    return bucket


def test_api_has_three_routes_that_all_need_the_key(template: Template) -> None:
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
    ) == [("GET", "jobs"), ("POST", "retry"), ("POST", "run")]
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


def test_api_can_use_only_the_queues_the_table_and_job_outputs(template: Template) -> None:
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
    assert {action.split(":")[0] for action in allowed} == {"dynamodb", "sqs", "s3"}


def test_api_can_only_list_and_read_job_outputs(template: Template) -> None:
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
            "Condition": {"StringLike": {"s3:prefix": "outputs/*"}},
            "Effect": "Allow",
            "Resource": bucket_arn,
        },
        {
            "Action": "s3:GetObject",
            "Effect": "Allow",
            "Resource": {"Fn::Join": ["", [bucket_arn, "/outputs/*"]]},
        },
    ]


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

    def add(self, queue: str, body: str, job_id: str | None = None) -> None:
        self.sent += 1
        message = {"Body": body, "ReceiptHandle": f"r{self.sent}", "hidden": False}
        if job_id:
            message["MessageAttributes"] = {"job_id": {"StringValue": job_id}}
        self.queues[queue].append(message)

    def send_message(self, QueueUrl, MessageBody):
        self.add(QueueUrl, MessageBody)
        return {"MessageId": f"new-{self.sent}"}

    def receive_message(self, QueueUrl, MaxNumberOfMessages, **options):
        assert options["MessageAttributeNames"] == ["job_id"]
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

    def get_item(self, Key):
        row = self.rows.get(Key["job_id"])
        return {"Item": row} if row else {}

    def update_item(self, Key, ExpressionAttributeValues, **_):
        self.rows[Key["job_id"]].update(
            status=ExpressionAttributeValues[":retried"],
            retried_as=ExpressionAttributeValues[":new_job_id"],
        )

    def scan(self, ExclusiveStartKey=0):
        rows = list(self.rows.values())
        end = ExclusiveStartKey + self.page_size
        page = {"Items": rows[ExclusiveStartKey:end]}
        if end < len(rows):
            page["LastEvaluatedKey"] = end
        return page


class FakeS3:
    """A bucket that lists two files per page and makes pretend links."""

    def __init__(self) -> None:
        self.keys = []
        self.lookups = []
        self.links = []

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
    module.jobs_table = FakeTable(module.ClientError)

    def call(method: str, path: str, body=None):
        event = {
            "httpMethod": method,
            "resource": path,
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
    )


@pytest.mark.parametrize("job_type", JOB_TYPES)
def test_run_puts_the_job_on_the_work_queue(api, job_type: str) -> None:
    status, body = api.call("POST", "/run", {"job_type": job_type})

    assert status == 202
    assert [m["Body"] for m in api.sqs.queues["work"]] == [f"job:{job_type}"]
    assert api.rows[body["job_id"]]["status"] == "in progress"


@pytest.mark.parametrize(
    "body", [None, "not json", "[]", {}, {"job_type": "lambda-9"}, {"job_type": ["x"]}]
)
def test_run_refuses_an_unknown_type(api, body) -> None:
    status, answer = api.call("POST", "/run", body)
    assert status == 400 and answer["error"]
    assert api.sqs.queues["work"] == []


def test_run_does_not_overwrite_a_job_that_already_finished(api) -> None:
    api.add_row("new-1", "done")
    status, _ = api.call("POST", "/run", {"job_type": "lambda-1"})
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
    _, body = api.call("GET", "/jobs")
    assert not any("files" in job for job in body["jobs"])
    assert api.s3.lookups == []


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
