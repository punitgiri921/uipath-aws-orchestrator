import logging

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def handler(event, context):
    """Log the body of each SQS message that Lambda delivers."""
    for record in event["Records"]:
        logger.info("Message %s: %s", record["messageId"], record["body"])
        if "fail" in record["body"]:
            raise Exception("Failing on purpose")
        