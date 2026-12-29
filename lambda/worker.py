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


def save_job(job, status, error=None):
    """Write the job's row, replacing the row from any earlier try."""
    item = {
        "job_id": job["job_id"],
        "message": job["message"],
        "status": status,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    # The workflow saved these on the row. Replacing the row must not lose them.
    for name in ("execution_id", "input_key"):
        if name in job:
            item[name] = job[name]
    if error is not None:
        item["error"] = str(error)
    jobs_table.put_item(Item=item)


def handler(job, context):
    """Process one job from the workflow and record whether it worked."""
    logger.info("Job %s: %s", job["job_id"], job["message"])
    try:
        process(job["message"])
    except Exception as error:
        save_job(job, "failed", error)
        raise
    save_job(job, "done")
