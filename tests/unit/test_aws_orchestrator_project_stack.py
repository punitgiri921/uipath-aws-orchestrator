import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from aws_orchestrator_project.aws_orchestrator_project_stack import (
    AwsOrchestratorProjectStack,
)


@pytest.fixture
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
