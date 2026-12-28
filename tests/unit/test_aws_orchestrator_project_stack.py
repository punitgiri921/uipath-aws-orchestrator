import importlib.util
import logging
import sys
from unittest.mock import Mock

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from aws_orchestrator_project.aws_orchestrator_project_stack import (
    LAMBDA_DIR,
    AwsOrchestratorProjectStack,
)


@pytest.fixture(scope="module")
def template() -> Template:
    app = cdk.App()
    stack = AwsOrchestratorProjectStack(app, "TestStack")
    return Template.from_stack(stack)


def test_creates_two_queues(template: Template) -> None:
    template.resource_count_is("AWS::SQS::Queue", 2)


def test_dead_letter_queue_keeps_messages_for_14_days(template: Template) -> None:
    template.has_resource_properties(
        "AWS::SQS::Queue",
        {"MessageRetentionPeriod": 14 * 24 * 60 * 60},
    )


def test_work_queue_sends_failures_to_dead_letter_queue(template: Template) -> None:
    dead_letter_queues = template.find_resources(
        "AWS::SQS::Queue",
        {"Properties": {"MessageRetentionPeriod": 14 * 24 * 60 * 60}},
    )
    assert len(dead_letter_queues) == 1
    dead_letter_queue_id = next(iter(dead_letter_queues))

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


def test_work_queue_triggers_worker(template: Template) -> None:
    work_queues = template.find_resources(
        "AWS::SQS::Queue", {"Properties": {"VisibilityTimeout": 5 * 60}}
    )
    workers = template.find_resources(
        "AWS::Lambda::Function", {"Properties": {"Handler": "worker.handler"}}
    )
    assert len(work_queues) == 1
    assert len(workers) == 1

    template.resource_count_is("AWS::Lambda::EventSourceMapping", 1)
    template.has_resource_properties(
        "AWS::Lambda::EventSourceMapping",
        {
            "EventSourceArn": {"Fn::GetAtt": [next(iter(work_queues)), "Arn"]},
            "FunctionName": {"Ref": next(iter(workers))},
            "BatchSize": 1,
        },
    )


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
def worker(monkeypatch: pytest.MonkeyPatch):
    """Load worker.py with a fake boto3, so no test can reach AWS."""
    monkeypatch.setitem(sys.modules, "boto3", Mock())
    monkeypatch.setenv("JOBS_TABLE_NAME", "test-jobs")
    spec = importlib.util.spec_from_file_location("worker", LAMBDA_DIR / "worker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sqs_event(*bodies: str) -> dict:
    return {
        "Records": [
            {"messageId": str(number), "body": body}
            for number, body in enumerate(bodies, start=1)
        ]
    }


def saved_rows(worker) -> list[dict]:
    return [call.kwargs["Item"] for call in worker.jobs_table.put_item.call_args_list]


def test_worker_logs_every_message_body(
    worker, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        worker.handler(sqs_event("first job", "second job"), None)

    assert caplog.messages == ["Message 1: first job", "Message 2: second job"]


def test_worker_saves_finished_job_as_done(worker) -> None:
    worker.handler(sqs_event("hello"), None)

    [row] = saved_rows(worker)
    assert row.pop("updated_at")
    assert row == {"job_id": "1", "message": "hello", "status": "done"}


def test_worker_saves_failed_job_then_raises(worker) -> None:
    with pytest.raises(Exception, match="Failing on purpose"):
        worker.handler(sqs_event("please fail"), None)

    [row] = saved_rows(worker)
    assert row.pop("updated_at")
    assert row == {
        "job_id": "1",
        "message": "please fail",
        "status": "failed",
        "error": "Failing on purpose",
    }
