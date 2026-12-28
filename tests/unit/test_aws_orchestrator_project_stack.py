import importlib.util
import logging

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
        },
    )


def test_worker_logs_are_kept_for_one_week(template: Template) -> None:
    template.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 7})


def test_worker_logs_every_message_body(caplog: pytest.LogCaptureFixture) -> None:
    spec = importlib.util.spec_from_file_location("worker", LAMBDA_DIR / "worker.py")
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    event = {
        "Records": [
            {"messageId": "1", "body": "first job"},
            {"messageId": "2", "body": "second job"},
        ]
    }

    with caplog.at_level(logging.INFO):
        worker.handler(event, None)

    assert caplog.messages == ["Message 1: first job", "Message 2: second job"]
