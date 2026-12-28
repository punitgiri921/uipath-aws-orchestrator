import logging
import os
from datetime import datetime, timezone

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

jobs_table = boto3.resource("dynamodb").Table(os.environ["JOBS_TABLE_NAME"])


def process(message):
    """Do the job's work. For now, fail on purpose if the message says so."""
    if "fail" in message:
        raise Exception("Failing on purpose")


def save_job(record, status, error=None):
    """Write the job's row, replacing the row from any earlier try."""
    item = {
        "job_id": record["messageId"],
        "message": record["body"],
        "status": status,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if error is not None:
        item["error"] = str(error)
    jobs_table.put_item(Item=item)


def handler(event, context):
    """Process each SQS message and record whether it worked."""
    for record in event["Records"]:
        logger.info("Message %s: %s", record["messageId"], record["body"])
        try:
            process(record["body"])
        except Exception as error:
            save_job(record, "failed", error)
            raise
        save_job(record, "done")
