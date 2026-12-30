"""Turn a job's Jobs row and its Step Functions history into stages on the page's map.

Each stage names one box and the arrows into it, as drawn in ui/src/flowMap.js.
"""

from datetime import datetime, timedelta, timezone

# The pipe tries a message three times, five minutes apart, then gives up.
GIVE_UP = timedelta(minutes=20)

SCHEDULED_MESSAGE = "Scheduled job"  # what the hourly schedule sends

FROM_PAGE = ("api", ["you-cloudfront", "cloudfront-gateway", "gateway-api"], "added the job")
QUEUED = ("queue", ["{sender}-queue"], "in WorkQueue")
STARTED = ("workflow", ["queue-pipe", "pipe-workflow"], "Step Functions started")
EC2_RUNNING = ("ec2", ["workflow-ec2"], "EC2 SSM command running")
MACRO_RUNNING = (
    "run-macro-container", ["workflow-run-macro-container"], "LibreOffice: macro",
)
SENT_TO_DLQ = ("dlq", ["workflow-dlq"], "failed, sent to DLQ")
MARKED_FAILED = ("table", ["workflow-table"], "marked as failed")
DONE = ("table", ["workflow-table"], "done")

# Every step in the workflow, by its name in Step Functions
STAGES = {
    "Read job": STARTED,
    "Input file chosen?": STARTED,
    "Use chosen file": STARTED,
    "Use default file": STARTED,
    "Save execution ID": STARTED,
    "Choose job type": ("workflow", [], "Choice: {type}"),
    "Unknown job type": ("workflow", [], "unknown job type"),
    "Run hello-one-zip": ("hello-one-zip", ["workflow-hello-one-zip"], "Lambda running"),
    "Run hello-two-zip": ("hello-two-zip", ["workflow-hello-two-zip"], "Lambda running"),
    "Run format-table-zip": (
        "format-table-zip", ["workflow-format-table-zip"], "Lambda running",
    ),
    "Run Fargate task": ("fargate", ["workflow-fargate"], "Fargate task running"),
    "Send EC2 command": ("ec2", ["workflow-ec2"], "sending SSM command"),
    "Wait for EC2": EC2_RUNNING,
    "Check EC2 command": EC2_RUNNING,
    "EC2 command finished?": EC2_RUNNING,
    "EC2 command failed": ("ec2", [], "EC2 SSM command failed"),
    "Run run-macro-container": MACRO_RUNNING,
    "Macro worked?": MACRO_RUNNING,
    "Run stock-bot-container": (
        "stock-bot-container", ["workflow-stock-bot-container"], "Browser: reading prices",
    ),
    "Run worker": ("first-worker", ["workflow-first-worker"], "first worker running"),
    # The files are saved by the end of the worker's own step.
    "Mark job as done": ("bucket", ["{worker}-bucket"], "writing outputs"),
    "Job done": DONE,
    "Send to DeadLetterQueue": ("dlq", ["workflow-dlq"], "failed, sending to DLQ"),
    "Mark job as failed": SENT_TO_DLQ,
    "Job failed": MARKED_FAILED,
}
WORKERS = {
    "hello-one-zip", "hello-two-zip", "format-table-zip", "fargate", "ec2",
    "run-macro-container", "stock-bot-container", "first-worker",
}
# The names that older jobs have in their histories, from before V2.5
OLD_STEPS = {
    "Run Lambda 1": "Run hello-one-zip",
    "Run Lambda 2": "Run hello-two-zip",
    "Run Lambda 3": "Run format-table-zip",
    "Run Lambda 4": "Run run-macro-container",
    "Run Lambda 5": "Run stock-bot-container",
}
OLD_JOB_TYPES = {"lambda-1": "hello-one-zip", "lambda-2": "hello-two-zip"}

# How an execution can end without reaching one of the workflow's own end steps
BAD_ENDS = {
    "ExecutionFailed": "failed, not sent to DLQ",
    "ExecutionTimedOut": "timed out",
    "ExecutionAborted": "stopped by hand",
}


def add_stage(trail, stage):
    """Add a stage, unless the job is already there (EC2 is checked in a loop)."""
    box, arrows, text = stage
    if not trail or (trail[-1]["box"], trail[-1]["text"]) != (box, text):
        trail.append({"box": box, "arrows": arrows, "text": text, "tries": 1})


def add_start(trail, job):
    """Add how the job got to WorkQueue."""
    box, arrows, text = QUEUED
    if job["message"].startswith("job:"):
        add_stage(trail, FROM_PAGE)
        # The API also adds the job's row, so that the list shows it straight away.
        arrows = [*(arrow.format(sender="api") for arrow in arrows), "api-table"]
    elif job["message"] == SCHEDULED_MESSAGE:
        arrows = [arrow.format(sender="schedule") for arrow in arrows]
    else:  # Someone sent this text to the queue by hand.
        arrows = []
    add_stage(trail, (box, arrows, text))


def flow_from_row(job):
    """What the Jobs row alone can say, before there is an execution to read."""
    trail = []
    add_start(trail, job)
    if job["status"] == "done":
        add_stage(trail, DONE)
    elif job["status"] in ("failed", "retried"):
        add_stage(trail, SENT_TO_DLQ)
        add_stage(trail, MARKED_FAILED)
    elif job.get("execution_id"):
        add_stage(trail, STARTED)
        return trail, True
    elif datetime.fromisoformat(job["updated_at"]) < datetime.now(timezone.utc) - GIVE_UP:
        add_stage(trail, ("queue", [], "never started"))
    else:
        return trail, True
    return trail, False


def flow_from_history(job, events):
    """Every stage the execution has been through, oldest first."""
    trail, worker, step, scheduled = [], None, None, 0
    add_start(trail, job)
    add_stage(trail, STARTED)
    for event in events:
        kind = event["type"]
        if kind.endswith("StateEntered"):
            step, scheduled = event["stateEnteredEventDetails"]["name"], 0
            step = OLD_STEPS.get(step, step)
            box, arrows, text = STAGES.get(step, ("workflow", [], step))
            if box in WORKERS:
                worker = box
            job_type = job["message"].removeprefix("job:")
            if job_type == job["message"]:
                job_type = "first worker"  # plain text, as in V1
            job_type = OLD_JOB_TYPES.get(job_type, job_type)
            if step == "Job done" and worker == "first-worker":
                arrows = ["first-worker-table"]  # it saves its own result
            add_stage(
                trail,
                (
                    box,
                    [arrow.format(worker=worker) for arrow in arrows],
                    text.format(type=job_type) if step in STAGES else text,
                ),
            )
        elif kind == "TaskScheduled":
            # A retry schedules the task again without entering the step again.
            scheduled += 1
            trail[-1]["tries"] = max(trail[-1]["tries"], scheduled)
        elif kind == "ExecutionSucceeded":
            return trail, False
        elif kind in BAD_ENDS:
            if step != "Job failed":
                add_stage(trail, ("workflow", [], BAD_ENDS[kind]))
            return trail, False
    return trail, True
