"""The web page's API: run and retry jobs, list them, follow them, and take input files."""

import json
import logging
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import quote
from uuid import uuid4

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.config import Config
from botocore.exceptions import ClientError

from flow import flow_from_history, flow_from_row

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sqs = boto3.client("sqs")
stepfunctions = boto3.client("stepfunctions")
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

PAGE_SIZES = (5, 10, 20, 50)  # how many jobs the page can show at a time
DEAD_LETTER_DAYS = 14  # DeadLetterQueue deletes messages after this long
HOLD_SECONDS = 60  # how long messages stay hidden while retry looks through them
MAX_LOOKS = 15
LINK_SECONDS = 5 * 60  # how long a download or upload link works
MAX_FLOWS = 10  # jobs that one /flow request can follow

INPUT_FOLDER = "input/"
DEFAULT_INPUT = "orders.xlsx"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
# These names are safe in the EC2 job's shell command. PivotDocument in jobs.py
# checks the same pattern.
INPUT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,99}\.xls[xm]")
CONFIG_FOLDER = "input/stock-bot/"  # the same folder as in jobs.py
MAX_CONFIG_BYTES = 20 * 1024  # the built-in one is under 1 KB
CONTENT_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
}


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


def start_job(message, input_key=None):
    """Put a job on WorkQueue and show it in the jobs list straight away."""
    # The file goes beside the message as a label, so the text stays "job:<type>".
    label = {
        "MessageAttributes": {
            "input_key": {"DataType": "String", "StringValue": input_key}
        }
    }
    job_id = sqs.send_message(
        QueueUrl=WORK_QUEUE_URL, MessageBody=message, **(label if input_key else {})
    )["MessageId"]
    try:
        jobs_table.put_item(
            Item={
                "job_id": job_id,
                "message": message,
                "status": "in progress",
                "updated_at": now().isoformat(timespec="seconds"),
                **({"input_key": input_key} if input_key else {}),
            },
            # The workflow may have saved this row already. Don't overwrite it.
            ConditionExpression=Attr("job_id").not_exists(),
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    return job_id


def check_input_name(name):
    if not isinstance(name, str) or not INPUT_NAME.fullmatch(name):
        raise ApiError(
            400,
            "The input must be an .xlsx or .xlsm file. Its name can use English "
            "letters, numbers, spaces and . _ - ( ), up to 100 characters plus the ending.",
        )
    return name


def save_config(text):
    """Check the stock bot settings and save them for one job. Return their S3 key.

    The bot checks each setting itself, and its log says what is wrong.
    """
    if not isinstance(text, str) or len(text) > MAX_CONFIG_BYTES:
        raise ApiError(400, f"The config must be under {MAX_CONFIG_BYTES // 1024} KB.")
    try:
        config, content = json.loads(text), text.encode()
    except (ValueError, RecursionError):
        raise ApiError(400, "The config isn't valid JSON.") from None
    if not isinstance(config, dict):
        raise ApiError(400, "The config must be a JSON object: { ... }.")
    # A file:// address would let the browser open files inside the Lambda.
    if not re.match(r"https?://", str(config.get("url")), re.IGNORECASE):
        raise ApiError(400, 'The config needs a "url" that starts with https:// or http://.')
    # Each job gets its own file, so a later upload can't change a waiting job.
    key = f"{CONFIG_FOLDER}config-{now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.json"
    s3.put_object(
        Bucket=DATA_BUCKET, Key=key, Body=content, ContentType="application/json"
    )
    return key


def run(event):
    body = read_body(event)
    job_type = body.get("job_type")
    if job_type not in JOB_TYPES:
        raise ApiError(400, f"job_type must be one of: {', '.join(JOB_TYPES)}")
    if job_type == "stock-bot":  # It has settings, not an input file.
        key = save_config(body["config"]) if "config" in body else None
        return 202, {"job_id": start_job(f"job:{job_type}", key)}
    name = check_input_name(body.get("input_file", DEFAULT_INPUT))
    if job_type == "run-macro" and not name.endswith(".xlsm"):
        raise ApiError(400, "Choose an .xlsm file. Other files can't have a macro.")
    key = INPUT_FOLDER + name
    if key not in list_keys(key):
        raise ApiError(404, "That input file isn't in the input folder.")
    return 202, {"job_id": start_job(f"job:{job_type}", key)}


def list_keys(prefix):
    pages = s3.get_paginator("list_objects_v2").paginate(
        Bucket=DATA_BUCKET, Prefix=prefix
    )
    return [
        item["Key"]
        for page in pages
        for item in page.get("Contents", [])
        if not item["Key"].endswith("/")  # a folder made in the S3 console
    ]


def list_inputs(event):
    """List the files a job can read: the ones check_input_name accepts."""
    names = [key.removeprefix(INPUT_FOLDER) for key in list_keys(INPUT_FOLDER)]
    return 200, {
        "files": [name for name in names if INPUT_NAME.fullmatch(name)],
        "default": DEFAULT_INPUT,
    }


def upload_link(event):
    """Return a short-lived form that can upload one Excel file, under one name."""
    name = check_input_name(read_body(event).get("name"))
    if name.lower() == DEFAULT_INPUT:
        raise ApiError(
            400, f"{DEFAULT_INPUT} is the sample file. Rename your file, then upload it."
        )
    content_type = CONTENT_TYPES[name.rsplit(".", 1)[-1]]
    form = s3.generate_presigned_post(
        Bucket=DATA_BUCKET,
        Key=INPUT_FOLDER + name,
        Fields={"Content-Type": content_type},
        Conditions=[
            {"Content-Type": content_type},
            ["content-length-range", 1, MAX_UPLOAD_BYTES],
        ],
        ExpiresIn=LINK_SECONDS,
    )
    return 200, {"url": form["url"], "fields": form["fields"], "name": name}


@lru_cache(maxsize=500)
def output_keys(folder):
    """Return the S3 keys in a finished job's folder.

    The page asks every few seconds, and a finished job's files don't change,
    so each folder is only looked up once while this Lambda stays warm.
    """
    return list_keys(folder)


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


def output_folder(job):
    """Return the S3 folder with the files that a job made, or None."""
    if job["message"] == "job:stock-bot" and job["status"] in ("failed", "retried"):
        # Its row has no folder, because it failed. But the bot has saved its log
        # there, and usually a screenshot, which say why it stopped.
        return f"outputs/{job['job_id']}/"
    return job.get("output") if job["status"] == "done" else None


def add_files(jobs):
    """Give each finished job that has an output folder a list of its files."""
    finished = [(job, folder) for job in jobs if (folder := output_folder(job))]
    with ThreadPoolExecutor(max_workers=10) as pool:
        found = list(pool.map(output_keys, [folder for _, folder in finished]))
    for (job, folder), keys in zip(finished, found):
        job["output"] = folder
        job["files"] = [
            {"name": key.removeprefix(folder), "url": download_link(key)} for key in keys
        ]


def read_paging(event):
    asked = event.get("queryStringParameters") or {}
    try:
        page, size = int(asked.get("page", 1)), int(asked.get("page_size", 50))
    except ValueError:
        page = size = 0
    if page < 1 or size not in PAGE_SIZES:
        raise ApiError(400, "page must be 1 or more, and page_size 5, 10, 20 or 50.")
    return page, size


def list_jobs(event):
    """One page of the jobs, newest first, their paths, and every failed job."""
    page, size = read_paging(event)
    rows, answer = [], {}
    while True:
        answer = jobs_table.scan(
            **({"ExclusiveStartKey": answer["LastEvaluatedKey"]} if answer else {})
        )
        rows += answer["Items"]
        if "LastEvaluatedKey" not in answer:
            break
    rows.sort(key=lambda row: (row["updated_at"], row["job_id"]), reverse=True)

    last_page = max(1, math.ceil(len(rows) / size))
    page = min(page, last_page)
    shown = rows[(page - 1) * size : page * size]
    running = [row for row in rows if row["status"] == "in progress"]
    add_files(shown)
    paths = job_paths(shown + running[:MAX_FLOWS])
    # The page has no use for execution IDs, and they contain the AWS account ID.
    for row in rows:
        row.pop("execution_id", None)

    oldest = (now() - timedelta(days=DEAD_LETTER_DAYS)).isoformat()
    return 200, {
        "jobs": shown,
        "total": len(rows),
        "page": page,
        "page_size": size,
        "paths": paths,
        "dead_letters": [
            row
            for row in rows
            if row["status"] == "failed" and row["updated_at"] > oldest
        ],
    }


finished_paths = {}  # a finished job's path doesn't change, so read it only once


def job_path(job):
    """Return a job's path, or None if AWS can't give its history right now."""
    job_id = job["job_id"]
    if path := finished_paths.get(job_id):
        return path
    try:
        path = job_flow(job)
    except ClientError:  # The list still works without it, and asks again soon.
        logger.exception("Couldn't read the path of job %s", job_id)
        return None
    if not path["active"] and job["status"] != "in progress":
        if len(finished_paths) >= 1000:
            finished_paths.clear()
        finished_paths[job_id] = path
    return path


def job_paths(jobs):
    """Return the path of each job, oldest first. The page keeps them for the map."""
    jobs = {job["job_id"]: job for job in jobs}.values()
    jobs = sorted(jobs, key=lambda job: (job["updated_at"], job["job_id"]))
    with ThreadPoolExecutor(max_workers=10) as pool:
        return list(filter(None, pool.map(job_path, jobs)))


def job_flow(job):
    """Return the stages one job has been through, and whether it's still moving."""
    trail, active = flow_from_row(job)
    if job.get("execution_id"):
        pages = stepfunctions.get_paginator("get_execution_history").paginate(
            executionArn=job["execution_id"],
            includeExecutionData=False,
            PaginationConfig={"PageSize": 1000},
        )
        try:
            events = [event for page in pages for event in page["events"]]
            trail, active = flow_from_history(job, events)
        except ClientError as error:
            # AWS deletes histories after 90 days. The row still has the result.
            if error.response["Error"]["Code"] != "ExecutionDoesNotExist":
                raise
    return {
        "job_id": job["job_id"],
        "message": job["message"],
        "trail": trail,
        "active": active,
        "error": None if active else job.get("error"),
    }


def flow(event):
    """Follow several jobs with one request. Job IDs only: never an execution ID."""
    asked = (event.get("queryStringParameters") or {}).get("job_ids") or ""
    job_ids = list(dict.fromkeys(filter(None, asked.split(","))))
    if not 1 <= len(job_ids) <= MAX_FLOWS:
        raise ApiError(400, f"job_ids must have 1 to {MAX_FLOWS} job IDs.")
    rows = [
        jobs_table.get_item(Key={"job_id": job_id}, ConsistentRead=True).get("Item")
        for job_id in job_ids
    ]
    with ThreadPoolExecutor(max_workers=MAX_FLOWS) as pool:
        return 200, {"jobs": list(pool.map(job_flow, filter(None, rows)))}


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
                MessageAttributeNames=["job_id", "input_key"],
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
    input_key = message.get("MessageAttributes", {}).get("input_key", {})
    new_job_id = start_job(message["Body"], input_key.get("StringValue"))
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
    ("GET", "/flow"): flow,
    ("GET", "/inputs"): list_inputs,
    ("POST", "/inputs"): upload_link,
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
