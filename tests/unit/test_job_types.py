"""The seven job types: the workflow's branches, the AWS parts and the job code."""

import io
import re
import shutil
from fnmatch import fnmatchcase

import pandas as pd
import pytest
from aws_cdk.assertions import Match, Template
from openpyxl import load_workbook

from aws_orchestrator_project.jobs import (
    INPUT_KEY,
    INPUT_KEY_PATTERN,
    JOB_TYPES,
    JOBS_DIR,
    ROOT,
)
from tests.unit.conftest import allowed_actions, only_id

ORDERS_FILE = ROOT / "sample_data" / "orders.xlsx"
MACRO_FILE = ROOT / "tests" / "files" / "macro.xlsm"
FIRST_STEPS = {
    "job:hello-one-zip": "Run hello-one-zip",
    "job:hello-two-zip": "Run hello-two-zip",
    "job:format-orders": "Run format-table-zip",
    "job:sales-chart": "Run Fargate task",
    "job:pivot-summary": "Send EC2 command",
    "job:run-macro": "Run run-macro-container",
    "job:stock-bot": "Run stock-bot-container",
}


def next_step(steps: dict, message: str) -> str:
    """Follow the Choice step's rules in order, as Step Functions does."""
    choice = steps["Choose job type"]
    for rule in choice["Choices"]:
        assert rule["Variable"] == "$.message"
        if message == rule.get("StringEquals"):
            return rule["Next"]
        if "StringMatches" in rule and fnmatchcase(message, rule["StringMatches"]):
            return rule["Next"]
    return choice["Default"]


# --- The workflow ---


def test_every_job_type_has_a_branch() -> None:
    assert list(FIRST_STEPS) == [f"job:{job_type}" for job_type in JOB_TYPES]


@pytest.mark.parametrize("message, step", FIRST_STEPS.items())
def test_job_type_chooses_the_branch(steps: dict, message: str, step: str) -> None:
    assert next_step(steps, message) == step


@pytest.mark.parametrize(
    "message, step",
    [("job:lambda-1", "Run hello-one-zip"), ("job:lambda-2", "Run hello-two-zip")],
)
def test_a_retry_of_a_job_from_before_v25_still_works(steps, message, step) -> None:
    assert next_step(steps, message) == step


@pytest.mark.parametrize("message", ["hello", "Scheduled job", "please fail"])
def test_plain_text_still_goes_to_the_first_worker(steps: dict, message: str) -> None:
    assert next_step(steps, message) == "Run worker"


@pytest.mark.parametrize("message", ["job:lambda-9", "job:", "job:hello-one-zip ", "job:lambda-1 "])
def test_unknown_type_goes_to_dead_letter_queue(steps: dict, message: str) -> None:
    assert next_step(steps, message) == "Unknown job type"
    unknown = steps["Unknown job type"]
    assert unknown["Result"] == {"Error": "UnknownJobType"}
    assert unknown["ResultPath"] == "$.failure"
    assert unknown["Next"] == "Send to DeadLetterQueue"


@pytest.mark.parametrize(
    "step",
    [*FIRST_STEPS.values(), "Check EC2 command", "Mark job as done"],
)
def test_failed_step_goes_to_dead_letter_queue(steps: dict, step: str) -> None:
    [catch] = steps[step]["Catch"]
    assert catch == {
        "ErrorEquals": ["States.ALL"],
        "ResultPath": "$.failure",
        "Next": "Send to DeadLetterQueue",
    }


@pytest.mark.parametrize(
    "step",
    [
        "Run hello-one-zip", "Run hello-two-zip", "Run format-table-zip",
        "Run Fargate task", "Run stock-bot-container",
    ],
)
def test_finished_job_is_marked_done(steps: dict, step: str) -> None:
    assert steps[step]["ResultPath"] is None  # keeps the job's details
    assert steps[step]["Next"] == "Mark job as done"


def test_done_job_records_where_its_output_is(steps: dict) -> None:
    mark = steps["Mark job as done"]
    assert mark["Parameters"]["Key"] == {"job_id": {"S.$": "$.job_id"}}
    values = mark["Parameters"]["ExpressionAttributeValues"]
    assert values[":done"] == {"S": "done"}
    assert values[":output"] == {"S.$": "States.Format('outputs/{}/', $.job_id)"}
    assert mark["Next"] == "Job done"


def test_workflow_waits_for_the_fargate_task(steps: dict) -> None:
    run = steps["Run Fargate task"]
    assert run["Resource"].endswith(":states:::ecs:runTask.sync")
    assert run["TimeoutSeconds"] == 600
    [container] = run["Parameters"]["Overrides"]["ContainerOverrides"]
    assert container["Environment"] == [
        {"Name": "JOB_ID", "Value.$": "$.job_id"},
        {"Name": "INPUT_KEY", "Value.$": "$.input_key"},
    ]


def test_workflow_waits_for_the_ec2_command(steps: dict) -> None:
    assert steps["Send EC2 command"]["ResultPath"] == "$.command"
    assert steps["Send EC2 command"]["Next"] == "Wait for EC2"
    assert steps["Wait for EC2"]["Next"] == "Check EC2 command"
    assert steps["Check EC2 command"]["Next"] == "EC2 command finished?"

    finished = steps["EC2 command finished?"]
    success, running = finished["Choices"]
    assert success["StringEquals"] == "Success"
    assert success["Next"] == "Mark job as done"
    assert {rule["StringEquals"] for rule in running["Or"]} == {
        "Pending",
        "InProgress",
        "Delayed",
    }
    assert running["Next"] == "Wait for EC2"
    # Anything else (Failed, TimedOut, Cancelled) is a failure.
    assert finished["Default"] == "EC2 command failed"
    assert steps["EC2 command failed"]["Next"] == "Send to DeadLetterQueue"


def test_failed_macro_goes_to_dead_letter_queue_with_its_own_error(steps: dict) -> None:
    run = steps["Run run-macro-container"]
    assert run["ResultSelector"] == {"Error.$": "$.Payload.error"}
    assert run["ResultPath"] == "$.failure"  # where the next steps look for an error
    assert run["Next"] == "Macro worked?"

    [no_error] = steps["Macro worked?"]["Choices"]
    assert no_error == {
        "Variable": "$.failure.Error", "StringEquals": "", "Next": "Mark job as done",
    }
    assert steps["Macro worked?"]["Default"] == "Send to DeadLetterQueue"


# --- The AWS parts ---


def test_every_bucket_is_private(template: Template) -> None:
    buckets = template.find_resources("AWS::S3::Bucket")
    assert len(buckets) == 2
    for bucket in buckets.values():
        assert set(
            bucket["Properties"]["PublicAccessBlockConfiguration"].values()
        ) == {True}


def test_jobs_can_only_read_input_and_write_outputs(template: Template) -> None:
    roles = [
        role_id
        for role_id in template.find_resources("AWS::IAM::Role")
        if role_id.startswith(
            (
                "JobTypesLambda1ServiceRole",
                "JobTypesLambda2ServiceRole",
                "JobTypesLambda3ServiceRole",
                "JobTypesChartTaskTaskRole",
                "JobTypesPivotInstanceInstanceRole",
            )
        )
    ]
    assert len(roles) == 5
    for role in roles:
        allowed = allowed_actions(template, role)
        assert "/input/*" in str(allowed["s3:GetObject*"])
        assert "/outputs/*" not in str(allowed["s3:GetObject*"])
        assert "/outputs/*" in str(allowed["s3:PutObject"])
        assert "/input/*" not in str(allowed["s3:PutObject"])
        assert not any(action.startswith("s3:Delete") for action in allowed)


@pytest.mark.parametrize(
    "role_name, allowed",
    [
        # An uploaded macro can do anything that run-macro-container can do.
        ("JobTypesLambda4ServiceRole", {"s3:GetObject": "input", "s3:PutObject": "outputs"}),
        (
            "JobTypesLambda5ServiceRole",
            {"s3:GetObject": "input/stock-bot", "s3:PutObject": "outputs"},
        ),
    ],
)
def test_container_lambdas_can_do_nothing_else(
    template: Template, role_name: str, allowed: dict
) -> None:
    [role] = [
        role_id
        for role_id in template.find_resources("AWS::IAM::Role")
        if role_id.startswith(role_name)
    ]
    bucket = only_id(
        template, "AWS::S3::Bucket", {"CorsConfiguration": Match.any_value()}
    )

    def files_in(folder: str) -> list:
        return [{"Fn::Join": ["", [{"Fn::GetAtt": [bucket, "Arn"]}, f"/{folder}/*"]]}]

    assert allowed_actions(template, role) == {
        action: files_in(folder) for action, folder in allowed.items()
    }


def test_container_lambdas_have_enough_time_and_memory(template: Template) -> None:
    template.resource_properties_count_is(
        "AWS::Lambda::Function",
        {
            "PackageType": "Image",
            "Timeout": 15 * 60,
            "MemorySize": 2048,
            "VpcConfig": Match.absent(),  # the VPC has no way out for a Lambda
        },
        2,
    )


def test_the_five_lambdas_have_their_own_names(template: Template) -> None:
    names = {
        name: function["Properties"].get("PackageType", "Zip")
        for function in template.find_resources("AWS::Lambda::Function").values()
        if (name := function["Properties"].get("FunctionName"))
    }
    assert names == {
        "hello-one-zip": "Zip",
        "hello-two-zip": "Zip",
        "format-table-zip": "Zip",
        "run-macro-container": "Image",
        "stock-bot-container": "Image",
    }


def test_nothing_can_connect_to_the_network(template: Template) -> None:
    for group in template.find_resources("AWS::EC2::SecurityGroup").values():
        assert "SecurityGroupIngress" not in group["Properties"]
    template.resource_count_is("AWS::EC2::SecurityGroupIngress", 0)


def test_no_nat_gateway_is_created(template: Template) -> None:
    template.resource_count_is("AWS::EC2::NatGateway", 0)


def test_there_is_one_small_ec2_instance(template: Template) -> None:
    template.resource_count_is("AWS::EC2::Instance", 1)
    template.has_resource_properties("AWS::EC2::Instance", {"InstanceType": "t3.micro"})


def test_workflow_can_only_run_the_pivot_command(template: Template) -> None:
    document = only_id(template, "AWS::SSM::Document", {})
    instance = only_id(template, "AWS::EC2::Instance", {})
    [role] = [
        role_id
        for role_id in template.find_resources("AWS::IAM::Role")
        if role_id.startswith("JobWorkflowRole")
    ]
    resources = allowed_actions(template, role)["ssm:sendCommand"]
    assert len(resources) == 2
    assert document in str(resources) and instance in str(resources)


def test_pivot_command_saves_to_the_jobs_own_folder(template: Template) -> None:
    document = template.find_resources("AWS::SSM::Document").popitem()[1]
    content = document["Properties"]["Content"]
    assert content["parameters"]["JobId"]["allowedPattern"] == "^[A-Za-z0-9-]+$"
    commands = content["mainSteps"][0]["inputs"]["runCommand"]
    assert commands[0] == "set -eu"  # stop at the first command that fails
    assert "/outputs/{{ JobId }}/pivot-summary.xlsx" in str(commands[-1])


def test_pivot_command_reads_the_chosen_file(template: Template, steps: dict) -> None:
    assert steps["Send EC2 command"]["Parameters"]["Parameters"] == {
        "JobId.$": "States.Array($.job_id)",
        "InputKey.$": "States.Array($.input_key)",
    }
    document = template.find_resources("AWS::SSM::Document").popitem()[1]
    content = document["Properties"]["Content"]
    assert content["parameters"]["InputKey"] == {
        "type": "String",
        "default": INPUT_KEY,
        "allowedPattern": INPUT_KEY_PATTERN,
    }
    commands = str(content["mainSteps"][0]["inputs"]["runCommand"])
    assert '/{{ InputKey }}" "$work/orders.xlsx"' in commands


@pytest.mark.parametrize(
    "key, allowed",
    [
        (INPUT_KEY, True),
        ("input/My orders (2)_v1.xlsx", True),
        ("input/My report.xlsm", True),
        ("input/old.xls", False),
        ("input/$(reboot).xlsx", False),
        ("input/`id`.xlsx", False),
        ('input/a";id;".xlsx', False),
        ("input/a\\b.xlsx", False),
        ("input/../outputs/a.xlsx", False),
        ("outputs/a.xlsx", False),
        ("input/a.csv", False),
    ],
)
def test_ec2_only_accepts_file_names_that_are_safe_in_a_shell(key, allowed) -> None:
    assert bool(re.search(INPUT_KEY_PATTERN, key)) == allowed


def test_a_deploy_keeps_the_uploaded_files(template: Template) -> None:
    template.has_resource_properties(
        "Custom::CDKBucketDeployment",
        {"DestinationBucketKeyPrefix": "input", "Prune": False},
    )


def test_fargate_task_is_small(template: Template) -> None:
    template.has_resource_properties(
        "AWS::ECS::TaskDefinition",
        {"Cpu": "256", "Memory": "1024", "RequiresCompatibilities": ["FARGATE"]},
    )


@pytest.mark.parametrize("name", ["hello-one-zip", "hello-two-zip"])
def test_hello_functions_share_code_but_have_their_own_name(
    template: Template, name: str
) -> None:
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Handler": "hello.handler",
            "Environment": {
                "Variables": Match.object_like(
                    {"LAMBDA_NAME": name, "INPUT_KEY": INPUT_KEY}
                )
            },
        },
    )


# --- The job code ---


@pytest.fixture(scope="module")
def orders() -> bytes:
    return ORDERS_FILE.read_bytes()


def lambda_module(load, path: str, orders: bytes, name: str = "format-table-zip"):
    module = load(
        JOBS_DIR / path, DATA_BUCKET="data", INPUT_KEY=INPUT_KEY, LAMBDA_NAME=name
    )
    module.s3.get_object.return_value = {"Body": io.BytesIO(orders)}
    return module


def test_sample_orders_have_the_agreed_columns_and_statuses() -> None:
    frame = pd.read_excel(ORDERS_FILE)
    assert list(frame.columns) == ["Order ID", "Product", "Status", "Value"]
    assert set(frame["Status"]) == {"purchased", "shipped", "delivered"}
    assert frame["Order ID"].is_unique


@pytest.mark.parametrize("name", ["hello-one-zip", "hello-two-zip"])
def test_hello_reads_the_orders_and_saves_a_greeting(load, orders, name) -> None:
    hello = lambda_module(load, "hello/hello.py", orders, name)
    hello.handler({"job_id": "abc", "message": "job:x"}, None)

    hello.s3.get_object.assert_called_once_with(Bucket="data", Key=INPUT_KEY)
    saved = hello.s3.put_object.call_args.kwargs
    assert saved["Key"] == "outputs/abc/hello.txt"
    assert saved["Body"].decode().startswith(f"Hello from {name}. ")


@pytest.mark.parametrize("path", ["hello/hello.py", "format_orders/format_orders.py"])
def test_lambdas_read_the_chosen_file(load, orders, path) -> None:
    module = lambda_module(load, path, orders)
    job = {"job_id": "abc", "message": "job:x", "input_key": "input/mine.xlsx"}
    module.handler(job, None)
    module.s3.get_object.assert_called_once_with(Bucket="data", Key="input/mine.xlsx")


def test_the_other_jobs_can_read_a_file_with_macros(load, tmp_path) -> None:
    module = lambda_module(load, "format_orders/format_orders.py", MACRO_FILE.read_bytes())
    module.handler({"job_id": "abc", "message": "job:x"}, None)
    saved = module.s3.put_object.call_args.kwargs["Body"]
    assert load_workbook(io.BytesIO(saved)).active["B2"].value == "Mug"

    chart = load(JOBS_DIR / "sales_chart" / "sales_chart.py")
    assert dict(chart.sales_by_product(MACRO_FILE.read_bytes()))["Laptop"] == 1850

    # The EC2 job saves every input file under this name.
    copy = shutil.copy(MACRO_FILE, tmp_path / "orders.xlsx")
    pivot = load(JOBS_DIR / "pivot_summary" / "pivot_summary.py")
    pivot.main(copy, tmp_path / "result.xlsx")
    summary = pd.read_excel(tmp_path / "result.xlsx", sheet_name="Summary", index_col=0)
    assert summary.loc["Total", "Total"] == 2365


def test_format_orders_keeps_the_data_and_adds_the_format(load, orders) -> None:
    module = lambda_module(load, "format_orders/format_orders.py", orders)
    module.handler({"job_id": "abc", "message": "job:x"}, None)

    saved = module.s3.put_object.call_args.kwargs
    assert saved["Key"] == "outputs/abc/orders-formatted.xlsx"
    before = load_workbook(io.BytesIO(orders)).active
    after = load_workbook(io.BytesIO(saved["Body"])).active
    assert list(after.values) == list(before.values)
    assert after["A1"].font.bold
    assert after.freeze_panes == "A2"
    assert after.auto_filter.ref == after.dimensions
    assert after["D2"].number_format == "$#,##0.00"
    assert after["C2"].fill.fgColor.rgb != "00000000"


def test_sales_chart_adds_up_each_product_and_draws_a_png(load, orders) -> None:
    chart = load(JOBS_DIR / "sales_chart" / "sales_chart.py")
    sales = chart.sales_by_product(orders)

    expected = pd.read_excel(ORDERS_FILE).groupby("Product")["Value"].sum()
    assert dict(sales) == expected.to_dict()
    assert sales == sorted(sales, key=lambda pair: -pair[1])
    assert chart.draw_chart(sales).startswith(b"\x89PNG")


def test_pivot_summary_adds_up_products_and_statuses(load, tmp_path) -> None:
    pivot = load(JOBS_DIR / "pivot_summary" / "pivot_summary.py")
    target = tmp_path / "result.xlsx"
    pivot.main(ORDERS_FILE, target)

    orders = pd.read_excel(ORDERS_FILE)
    summary = pd.read_excel(target, sheet_name="Summary", index_col=0)
    assert list(summary.columns) == ["purchased", "shipped", "delivered", "Total"]
    assert summary.loc["Total", "Total"] == orders["Value"].sum()
    laptops = orders[(orders["Product"] == "Laptop") & (orders["Status"] == "shipped")]
    assert summary.loc["Laptop", "shipped"] == laptops["Value"].sum()
    pd.testing.assert_frame_equal(pd.read_excel(target, sheet_name="Orders"), orders)


def test_pivot_summary_copes_with_a_missing_status(load) -> None:
    pivot = load(JOBS_DIR / "pivot_summary" / "pivot_summary.py")
    orders = pd.DataFrame({"Product": ["Mug"], "Status": ["shipped"], "Value": [5]})
    assert pivot.summarise(orders).loc["Mug"].to_dict() == {
        "purchased": 0,
        "shipped": 5,
        "delivered": 0,
        "Total": 5,
    }


def test_ec2_installs_the_versions_that_were_tested(template: Template) -> None:
    dev = (ROOT / "requirements-dev.txt").read_text().split()
    document = str(template.find_resources("AWS::SSM::Document"))
    for name in ("pandas==", "openpyxl=="):
        [pin] = [line for line in dev if line.startswith(name)]
        assert pin in document
