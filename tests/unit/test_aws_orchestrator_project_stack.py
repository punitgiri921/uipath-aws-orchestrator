import logging

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from aws_orchestrator_project.aws_orchestrator_project_stack import (
    LAMBDA_DIR,
    AwsOrchestratorProjectStack,
)
from tests.unit.conftest import NO_BUNDLING, only_id


def test_creates_two_queues(template: Template) -> None:
    template.resource_count_is("AWS::SQS::Queue", 2)


def test_dead_letter_queue_keeps_messages_for_14_days(template: Template) -> None:
    template.has_resource_properties(
        "AWS::SQS::Queue",
        {"MessageRetentionPeriod": 14 * 24 * 60 * 60},
    )


def test_work_queue_keeps_messages_that_cannot_start_a_workflow(
    template: Template, dead_letter_queue_id: str
) -> None:
    template.has_resource_properties(
        "AWS::SQS::Queue",
        {
            "VisibilityTimeout": 5 * 60,
            "RedrivePolicy": Match.object_like(
                {
                    "maxReceiveCount": 3,
                    "deadLetterTargetArn": {
                        "Fn::GetAtt": [dead_letter_queue_id, "Arn"]
                    },
                }
            ),
        },
    )


def test_worker_runs_the_handler_in_worker_py(template: Template) -> None:
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {"Handler": "worker.handler", "Runtime": "python3.13", "Timeout": 30},
    )


def test_each_work_queue_message_starts_one_workflow(
    template: Template, work_queue_id: str
) -> None:
    workflow_id = only_id(template, "AWS::StepFunctions::StateMachine", {})

    template.resource_count_is("AWS::Pipes::Pipe", 1)
    template.has_resource_properties(
        "AWS::Pipes::Pipe",
        {
            "Source": {"Fn::GetAtt": [work_queue_id, "Arn"]},
            "SourceParameters": {"SqsQueueParameters": {"BatchSize": 1}},
            "Target": {"Ref": workflow_id},
        },
    )


def test_work_queue_no_longer_triggers_worker_directly(template: Template) -> None:
    template.resource_count_is("AWS::Lambda::EventSourceMapping", 0)


def test_schedule_sends_a_job_to_work_queue_every_hour(
    template: Template, work_queue_id: str
) -> None:
    template.resource_count_is("AWS::Scheduler::Schedule", 1)
    template.has_resource_properties(
        "AWS::Scheduler::Schedule",
        {
            "ScheduleExpression": "rate(1 hour)",
            "State": "ENABLED",
            "Target": {
                "Arn": {"Fn::GetAtt": [work_queue_id, "Arn"]},
                "Input": "Scheduled job",
            },
        },
    )


def test_schedule_can_run_faster_for_a_quick_test() -> None:
    app = cdk.App(context={**NO_BUNDLING, "schedule_minutes": "1"})
    stack = AwsOrchestratorProjectStack(app, "QuickTestStack")

    Template.from_stack(stack).has_resource_properties(
        "AWS::Scheduler::Schedule", {"ScheduleExpression": "rate(1 minute)"}
    )


def test_workflow_passes_the_job_to_the_worker(template: Template, steps: dict) -> None:
    worker_id = only_id(
        template, "AWS::Lambda::Function", {"Handler": "worker.handler"}
    )

    assert steps["Read job"]["Parameters"] == {
        "job_id.$": "$[0].messageId",
        "message.$": "$[0].body",
        "record.$": "$[0]",
    }
    assert steps["Read job"]["Next"] == "Input file chosen?"
    assert steps["Run worker"]["Parameters"] == {
        "FunctionName": worker_id,
        "Payload.$": "$",
    }
    assert steps["Run worker"]["Next"] == "Job done"
    assert steps["Job done"]["Type"] == "Succeed"


def test_workflow_tries_the_worker_three_times(steps: dict) -> None:
    [retry] = steps["Run worker"]["Retry"]
    assert retry["ErrorEquals"] == ["States.ALL"]
    assert retry["MaxAttempts"] == 2  # retries after the first try


def test_failed_job_goes_to_dead_letter_queue_and_is_marked_failed(
    steps: dict, dead_letter_queue_id: str
) -> None:
    [catch] = steps["Run worker"]["Catch"]
    assert catch["ErrorEquals"] == ["States.ALL"]
    assert catch["Next"] == "Send to DeadLetterQueue"

    send = steps["Send to DeadLetterQueue"]
    assert send["Resource"].endswith(":states:::sqs:sendMessage")
    assert send["Parameters"] == {
        "QueueUrl": dead_letter_queue_id,
        "MessageBody.$": "$.message",
        "MessageAttributes": {
            "job_id": {"DataType": "String", "StringValue.$": "$.job_id"},
            "input_key": {"DataType": "String", "StringValue.$": "$.input_key"},
        },
    }
    assert send["ResultPath"] == "$.dead_letter"  # keeps the job's details
    assert send["Next"] == "Mark job as failed"

    mark = steps["Mark job as failed"]
    assert mark["Resource"].endswith(":states:::dynamodb:updateItem")
    assert mark["Parameters"]["Key"] == {"job_id": {"S.$": "$.job_id"}}
    assert mark["Parameters"]["ExpressionAttributeValues"][":failed"] == {"S": "failed"}
    assert mark["Next"] == "Job failed"
    assert steps["Job failed"]["Type"] == "Fail"


def test_worker_logs_are_kept_for_one_week(template: Template) -> None:
    template.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 7})


def test_jobs_table_has_one_row_per_job_id(template: Template) -> None:
    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [{"AttributeName": "job_id", "KeyType": "HASH"}],
            "BillingMode": "PAY_PER_REQUEST",
        },
    )


def test_worker_can_only_write_rows_to_jobs_table(template: Template) -> None:
    tables = template.find_resources("AWS::DynamoDB::Table")
    assert len(tables) == 1
    jobs_table_id = next(iter(tables))

    template.has_resource_properties(
        "AWS::Lambda::Function",
        {"Environment": {"Variables": {"JOBS_TABLE_NAME": {"Ref": jobs_table_id}}}},
    )
    template.has_resource_properties(
        "AWS::IAM::Policy",
        {
            "PolicyDocument": {
                "Statement": Match.array_with(
                    [
                        {
                            "Action": "dynamodb:PutItem",
                            "Effect": "Allow",
                            "Resource": [{"Fn::GetAtt": [jobs_table_id, "Arn"]}],
                        }
                    ]
                )
            }
        },
    )


@pytest.fixture
def worker(load):
    return load(LAMBDA_DIR / "worker.py", JOBS_TABLE_NAME="test-jobs")


def saved_rows(worker) -> list[dict]:
    return [call.kwargs["Item"] for call in worker.jobs_table.put_item.call_args_list]


def test_worker_logs_the_job(worker, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        worker.handler({"job_id": "1", "message": "hello"}, None)

    assert caplog.messages == ["Job 1: hello"]


def test_worker_saves_finished_job_as_done(worker) -> None:
    worker.handler({"job_id": "1", "message": "hello"}, None)

    [row] = saved_rows(worker)
    assert row.pop("updated_at")
    assert row == {"job_id": "1", "message": "hello", "status": "done"}


def test_worker_saves_failed_job_then_raises(worker) -> None:
    with pytest.raises(Exception, match="Failing on purpose"):
        worker.handler({"job_id": "1", "message": "please fail"}, None)

    [row] = saved_rows(worker)
    assert row.pop("updated_at")
    assert row == {
        "job_id": "1",
        "message": "please fail",
        "status": "failed",
        "error": "Failing on purpose",
    }


def test_worker_keeps_what_the_workflow_saved_on_the_row(worker) -> None:
    job = {"job_id": "1", "message": "hello", "execution_id": "arn", "input_key": "k"}
    worker.handler(job, None)

    [row] = saved_rows(worker)
    assert row["execution_id"] == "arn" and row["input_key"] == "k"


def test_workflow_saves_its_execution_id_before_the_job_runs(steps: dict) -> None:
    save = steps["Save execution ID"]
    assert save["Parameters"]["Key"] == {"job_id": {"S.$": "$.job_id"}}
    values = save["Parameters"]["ExpressionAttributeValues"]
    # This can be the row's first write, so it needs all the jobs list shows.
    assert values == {
        ":message": {"S.$": "$.message"},
        ":in_progress": {"S": "in progress"},
        ":now": {"S.$": "$$.State.EnteredTime"},
        ":input_key": {"S.$": "$.input_key"},
        ":execution_id": {"S.$": "$.execution_id"},
    }
    assert save["ResultPath"] is None  # keeps the job's details
    assert save["Next"] == "Choose job type"


def test_job_still_runs_if_its_execution_id_cannot_be_saved(steps: dict) -> None:
    [catch] = steps["Save execution ID"]["Catch"]
    assert catch["ErrorEquals"] == ["States.ALL"]
    assert catch["ResultPath"] is None
    assert catch["Next"] == "Choose job type"


def test_workflow_uses_the_chosen_file_or_the_sample(steps: dict) -> None:
    label = "$.record.messageAttributes.input_key.stringValue"
    choice = steps["Input file chosen?"]
    assert choice["Choices"] == [
        {"Variable": label, "IsPresent": True, "Next": "Use chosen file"}
    ]
    assert choice["Default"] == "Use default file"
    for step, key in (
        ("Use chosen file", {"input_key.$": label}),
        ("Use default file", {"input_key": "input/orders.xlsx"}),
    ):
        assert steps[step]["Parameters"] == {
            "job_id.$": "$.job_id",
            "message.$": "$.message",
            "execution_id.$": "$$.Execution.Id",
            **key,
        }
        assert steps[step]["Next"] == "Save execution ID"
