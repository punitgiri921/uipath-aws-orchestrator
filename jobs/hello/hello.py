"""hello-one-zip and hello-two-zip: say hello, and show that the input file can be read.

Both functions run this same file. LAMBDA_NAME tells each one who it is.
"""

import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")


def handler(job, context):
    bucket = os.environ["DATA_BUCKET"]
    key = job.get("input_key") or os.environ["INPUT_KEY"]
    orders = s3.get_object(Bucket=bucket, Key=key)["Body"].read()

    greeting = (
        f"Hello from {os.environ['LAMBDA_NAME']}. "
        f"I read {key} ({len(orders)} bytes)."
    )
    logger.info("Job %s: %s", job["job_id"], greeting)

    s3.put_object(
        Bucket=bucket,
        Key=f"outputs/{job['job_id']}/hello.txt",
        Body=greeting.encode(),
        ContentType="text/plain",
    )
