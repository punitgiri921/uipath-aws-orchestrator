import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

from aws_orchestrator_project.aws_orchestrator_project_stack import (
    AwsOrchestratorProjectStack,
)

# Don't install Lambda packages while testing. `cdk synth` does that.
NO_BUNDLING = {"aws:cdk:bundling-stacks": []}


def only_id(template: Template, resource_type: str, properties: dict) -> str:
    """Return the ID of the one resource that has these properties."""
    [resource_id] = template.find_resources(resource_type, {"Properties": properties})
    return resource_id


def allowed_actions(template: Template, role_id: str) -> dict[str, list]:
    """Return {action: [resources]} from the policies attached to a role."""
    allowed: dict[str, list] = {}
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if {"Ref": role_id} not in policy["Properties"]["Roles"]:
            continue
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions, resources = statement["Action"], statement["Resource"]
            for action in [actions] if isinstance(actions, str) else actions:
                allowed.setdefault(action, []).extend(
                    resources if isinstance(resources, list) else [resources]
                )
    return allowed


@pytest.fixture(scope="session")
def template() -> Template:
    app = cdk.App(context=NO_BUNDLING)
    return Template.from_stack(AwsOrchestratorProjectStack(app, "TestStack"))


@pytest.fixture(scope="session")
def dead_letter_queue_id(template: Template) -> str:
    return only_id(
        template, "AWS::SQS::Queue", {"MessageRetentionPeriod": 14 * 24 * 60 * 60}
    )


@pytest.fixture(scope="session")
def work_queue_id(template: Template) -> str:
    return only_id(template, "AWS::SQS::Queue", {"VisibilityTimeout": 5 * 60})


@pytest.fixture(scope="session")
def steps(template: Template) -> dict:
    """Return the workflow's steps, with resource IDs in place of ARNs."""
    [workflow] = template.find_resources("AWS::StepFunctions::StateMachine").values()
    _, parts = workflow["Properties"]["DefinitionString"]["Fn::Join"]

    def as_text(part) -> str:
        if isinstance(part, str):
            return part
        return part["Ref"] if "Ref" in part else part["Fn::GetAtt"][0]

    definition = json.loads("".join(as_text(part) for part in parts))
    assert definition["StartAt"] == "Read job"
    return definition["States"]


@pytest.fixture
def load(monkeypatch: pytest.MonkeyPatch):
    """Load a Python file from the project with a fake boto3, so no test can reach AWS."""

    def load_file(path: Path, **environment: str):
        boto3 = Mock()
        conditions = ModuleType("boto3.dynamodb.conditions")
        conditions.Attr = lambda name: Mock(not_exists=lambda: f"{name} is new")
        config = ModuleType("botocore.config")
        config.Config = dict
        exceptions = ModuleType("botocore.exceptions")
        exceptions.ClientError = type("ClientError", (Exception,), {})
        for name, module in {
            "boto3": boto3,
            "boto3.dynamodb": ModuleType("boto3.dynamodb"),
            "boto3.dynamodb.conditions": conditions,
            "botocore": ModuleType("botocore"),
            "botocore.config": config,
            "botocore.exceptions": exceptions,
        }.items():
            monkeypatch.setitem(sys.modules, name, module)
        for name, value in environment.items():
            monkeypatch.setenv(name, value)
        # Lambda can import the files beside the handler, so do the same here.
        monkeypatch.syspath_prepend(path.parent)

        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    return load_file
