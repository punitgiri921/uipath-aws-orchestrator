"""Turn a job's Jobs row and its Step Functions history into stages on the page's map.

Each stage names one box and the arrows into it, as drawn in ui/src/flowMap.js.
"""

from datetime import datetime, timedelta, timezone

# The pipe tries a message three times, five minutes apart, then gives up.
GIVE_UP = timedelta(minutes=20)

QUEUED = ("queue", ["api-queue"], "in WorkQueue")
STARTED = ("workflow", ["queue-pipe", "pipe-workflow"], "Step Functions started")
EC2_RUNNING = ("ec2", ["workflow-ec2"], "EC2 SSM command running")
MACRO_RUNNING = ("lambda-4", ["workflow-lambda-4"], "LibreOffice: running macro")
SENT_TO_DLQ = ("dlq", ["workflow-dlq"], "failed, sent to DLQ")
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
    "Run Lambda 1": ("lambda-1", ["workflow-lambda-1"], "Lambda 1 running"),
    "Run Lambda 2": ("lambda-2", ["workflow-lambda-2"], "Lambda 2 running"),
    "Run Lambda 3": ("lambda-3", ["workflow-lambda-3"], "Lambda 3 running"),
    "Run Fargate task": ("fargate", ["workflow-fargate"], "Fargate task running"),
    "Send EC2 command": ("ec2", ["workflow-ec2"], "sending SSM command"),
    "Wait for EC2": EC2_RUNNING,
    "Check EC2 command": EC2_RUNNING,
    "EC2 command finished?": EC2_RUNNING,
    "EC2 command failed": ("ec2", [], "EC2 SSM command failed"),
    "Run Lambda 4": MACRO_RUNNING,
    "Macro worked?": MACRO_RUNNING,
    "Run Lambda 5": ("lambda-5", ["workflow-lambda-5"], "Browser: reading prices"),
    "Run worker": ("first-worker", ["workflow-first-worker"], "first worker running"),
    # The files are saved by the end of the worker's own step.
    "Mark job as done": ("bucket", ["{worker}-bucket"], "writing outputs"),
    "Job done": DONE,
    "Send to DeadLetterQueue": ("dlq", ["workflow-dlq"], "failed, sending to DLQ"),
    "Mark job as failed": SENT_TO_DLQ,
    "Job failed": SENT_TO_DLQ,
}
WORKERS = {
    "lambda-1", "lambda-2", "lambda-3", "fargate", "ec2", "lambda-4", "lambda-5", "first-worker",
}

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


def flow_from_row(job):
    """What the Jobs row alone can say, before there is an execution to read."""
    trail = []
    add_stage(trail, QUEUED)
    if job["status"] == "done":
        add_stage(trail, DONE)
    elif job["status"] in ("failed", "retried"):
        add_stage(trail, SENT_TO_DLQ)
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
    add_stage(trail, QUEUED)
    add_stage(trail, STARTED)
    for event in events:
        kind = event["type"]
        if kind.endswith("StateEntered"):
            step, scheduled = event["stateEnteredEventDetails"]["name"], 0
            box, arrows, text = STAGES.get(step, ("workflow", [], step))
            if box in WORKERS:
                worker = box
            job_type = job["message"].removeprefix("job:")
            if job_type == job["message"]:
                job_type = "first worker"  # plain text, as in V1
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
