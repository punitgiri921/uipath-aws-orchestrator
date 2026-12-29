"""The web page's API: run a job, list the jobs and their files, retry a failed job."""

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import quote

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sqs = boto3.client("sqs")
jobs_table = boto3.resource("dynamodb").Table(os.environ["JOBS_TABLE_NAME"])
# A download link only works at the address it was signed for. S3's default
# address can redirect to the bucket's region, so use the region's own address.
s3 = boto3.client(
    "s3",
    endpoint_url=f"https://s3.{os.environ['AWS_REGION']}.amazonaws.com",
    config=Config(signature_version="s3v4"),
)

WORK_QUEUE_URL = os.environ["WORK_QUEUE_URL"]
DEAD_LETTER_QUEUE_URL = os.environ["DEAD_LETTER_QUEUE_URL"]
JOB_TYPES = os.environ["JOB_TYPES"].split(",")
DATA_BUCKET = os.environ["DATA_BUCKET"]

NEWEST_JOBS = 50
DEAD_LETTER_DAYS = 14  # DeadLetterQueue deletes messages after this long
HOLD_SECONDS = 60  # how long messages stay hidden while retry looks through them
MAX_LOOKS = 15
LINK_SECONDS = 5 * 60  # how long a download link works


class ApiError(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status = status


def now():
    return datetime.now(timezone.utc)


def read_body(event):
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        body = None
    if not isinstance(body, dict):
        raise ApiError(400, "The request body must be a JSON object.")
    return body


def start_job(message):
    """Put a job on WorkQueue and show it in the jobs list straight away."""
    job_id = sqs.send_message(QueueUrl=WORK_QUEUE_URL, MessageBody=message)["MessageId"]
    try:
        jobs_table.put_item(
            Item={
                "job_id": job_id,
                "message": message,
                "status": "in progress",
                "updated_at": now().isoformat(timespec="seconds"),
            },
            # A quick job may have saved its result already. Don't overwrite it.
            ConditionExpression=Attr("job_id").not_exists(),
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    return job_id


def run(event):
    job_type = read_body(event).get("job_type")
    if job_type not in JOB_TYPES:
        raise ApiError(400, f"job_type must be one of: {', '.join(JOB_TYPES)}")
    return 202, {"job_id": start_job(f"job:{job_type}")}


@lru_cache(maxsize=500)
def output_keys(folder):
    """Return the S3 keys in a finished job's folder.

    The page asks every few seconds, and a finished job's files don't change,
    so each folder is only looked up once while this Lambda stays warm.
    """
    pages = s3.get_paginator("list_objects_v2").paginate(
        Bucket=DATA_BUCKET, Prefix=folder
    )
    return [
        item["Key"]
        for page in pages
        for item in page.get("Contents", [])
        if not item["Key"].endswith("/")  # a folder made in the S3 console
    ]


def download_link(key):
    """Return a link that downloads one private file and soon stops working."""
    name = quote(key.rsplit("/", 1)[-1], safe="")
    return s3.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": DATA_BUCKET,
            "Key": key,
            # Save the file instead of opening it in the tab.
            "ResponseContentDisposition": f"attachment; filename*=UTF-8''{name}",
        },
        ExpiresIn=LINK_SECONDS,
    )


def add_files(jobs):
    """Give each finished job that has an output folder a list of its files."""
    finished = [job for job in jobs if job["status"] == "done" and job.get("output")]
    with ThreadPoolExecutor(max_workers=10) as pool:
        folders = list(pool.map(output_keys, [job["output"] for job in finished]))
    for job, keys in zip(finished, folders):
        job["files"] = [
            {"name": key.removeprefix(job["output"]), "url": download_link(key)}
            for key in keys
        ]


def list_jobs(event):
    rows, page = [], {}
    while True:
        page = jobs_table.scan(
            **({"ExclusiveStartKey": page["LastEvaluatedKey"]} if page else {})
        )
        rows += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
    rows.sort(key=lambda row: row["updated_at"], reverse=True)

    newest = rows[:NEWEST_JOBS]
    add_files(newest)

    oldest = (now() - timedelta(days=DEAD_LETTER_DAYS)).isoformat()
    return 200, {
        "jobs": newest,
        "dead_letters": [
            row
            for row in rows
            if row["status"] == "failed" and row["updated_at"] > oldest
        ],
    }


def is_for_job(message, job):
    label = message.get("MessageAttributes", {}).get("job_id")
    if label:
        return label["StringValue"] == job["job_id"]
    # Jobs that failed before V2 have no label, so compare the text.
    return message["Body"] == job["message"]


def take_dead_letter(job):
    """Find the job's message in DeadLetterQueue, or return None.

    SQS can't search. This reads messages in batches, which hides them for a
    short time, then makes the ones that belong to other jobs visible again.
    """
    others, found = [], None
    try:
        for _ in range(MAX_LOOKS):
            messages = sqs.receive_message(
                QueueUrl=DEAD_LETTER_QUEUE_URL,
                MaxNumberOfMessages=10,
                VisibilityTimeout=HOLD_SECONDS,
                WaitTimeSeconds=1,
                MessageAttributeNames=["job_id"],
            ).get("Messages", [])
            if not messages:
                break
            for message in messages:
                if found is None and is_for_job(message, job):
                    found = message
                else:
                    others.append(message)
            if found:
                break
    finally:
        for message in others:
            sqs.change_message_visibility(
                QueueUrl=DEAD_LETTER_QUEUE_URL,
                ReceiptHandle=message["ReceiptHandle"],
                VisibilityTimeout=0,
            )
    return found


def retry(event):
    job_id = read_body(event).get("job_id")
    if not isinstance(job_id, str) or not job_id:
        raise ApiError(400, "job_id is missing.")

    job = jobs_table.get_item(Key={"job_id": job_id}).get("Item")
    if job is None:
        raise ApiError(404, "There is no job with that ID.")
    if job["status"] != "failed":
        raise ApiError(409, f"This job is {job['status']}, so it can't be retried.")

    message = take_dead_letter(job)
    if message is None:
        raise ApiError(
            404,
            "This job isn't in the dead-letter queue right now. "
            "It may still be on its automatic tries, so try again in a minute.",
        )

    # Send first, then delete: if this stops halfway, the job is never lost.
    new_job_id = start_job(message["Body"])
    sqs.delete_message(
        QueueUrl=DEAD_LETTER_QUEUE_URL, ReceiptHandle=message["ReceiptHandle"]
    )
    jobs_table.update_item(
        Key={"job_id": job_id},
        UpdateExpression="SET #status = :retried, retried_as = :new_job_id",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":retried": "retried", ":new_job_id": new_job_id},
    )
    return 202, {"job_id": new_job_id}


ROUTES = {
    ("POST", "/run"): run,
    ("GET", "/jobs"): list_jobs,
    ("POST", "/retry"): retry,
}


def handler(event, context):
    route = ROUTES.get((event["httpMethod"], event["resource"]))
    try:
        if route is None:
            raise ApiError(404, "There is no such route.")
        status, body = route(event)
    except ApiError as error:
        status, body = error.status, {"error": str(error)}
    except Exception:
        logger.exception("Request failed")
        status, body = 500, {"error": "Something went wrong. The API's log has the details."}
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(body, default=str),
    }
