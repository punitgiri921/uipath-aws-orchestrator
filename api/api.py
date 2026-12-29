"""The web page's API: run a job, list the jobs, retry a failed job."""

import json
import logging
import os
from datetime import datetime, timedelta, timezone

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sqs = boto3.client("sqs")
jobs_table = boto3.resource("dynamodb").Table(os.environ["JOBS_TABLE_NAME"])

WORK_QUEUE_URL = os.environ["WORK_QUEUE_URL"]
DEAD_LETTER_QUEUE_URL = os.environ["DEAD_LETTER_QUEUE_URL"]
JOB_TYPES = os.environ["JOB_TYPES"].split(",")

NEWEST_JOBS = 50
DEAD_LETTER_DAYS = 14  # DeadLetterQueue deletes messages after this long
HOLD_SECONDS = 60  # how long messages stay hidden while retry looks through them
MAX_LOOKS = 15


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

    oldest = (now() - timedelta(days=DEAD_LETTER_DAYS)).isoformat()
    return 200, {
        "jobs": rows[:NEWEST_JOBS],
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
