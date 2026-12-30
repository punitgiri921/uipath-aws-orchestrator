"""run-macro-container for real: its container, LibreOffice and a macro. Needs Docker.

tests/files/macro.xlsm was made with Excel. Cell F1 tells its macro what to do. The
same code is in macro.bas beside it, so you can read it without Excel. The tests need
the file as it is, so only change a copy of it.
"""

import json
import os
import shutil
import subprocess
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from aws_orchestrator_project.jobs import JOBS_DIR, ROOT

MACRO_FILE = ROOT / "tests" / "files" / "macro.xlsm"
IMAGE = "orchestrator-run-macro-test"

# Runs in the container: the real handler, with a folder in place of S3.
RUN_JOBS = """
import json, shutil, sys
from pathlib import Path
import run_macro

class Folder:
    def download_file(self, bucket, key, target):
        shutil.copy(f"/files/{key}", target)
    def upload_file(self, source, bucket, key):
        Path("/files", key).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, f"/files/{key}")

run_macro.s3 = Folder()
errors, addresses, soffice = {}, [], run_macro.soffice

def start(home, *options):
    if options[0].startswith("--accept="):  # not when it only converts a file
        addresses.append(options[0])
    return soffice(home, *options)

run_macro.soffice = start
for key in sys.argv[1:]:
    job = Path(key).stem
    run_macro.LIMIT_SECONDS = 10 if job == "never-ends" else 100
    errors[job] = run_macro.handler({"job_id": job, "input_key": key}, None)["error"]
print(json.dumps({"errors": errors, "addresses": addresses}))
"""


def docker(*command: str) -> str:
    done = subprocess.run(
        ["docker", *command], capture_output=True, text=True, encoding="utf-8"
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return done.stdout


@pytest.fixture(scope="module")
def jobs(tmp_path_factory) -> SimpleNamespace:
    """Run every job once, in one container, and return the errors and the outputs."""
    if not shutil.which("docker") or subprocess.run(
        ["docker", "version"], capture_output=True
    ).returncode:
        pytest.skip("Docker isn't running")

    folder = tmp_path_factory.mktemp("bucket")
    inputs = folder / "input"
    inputs.mkdir()
    shutil.copy(MACRO_FILE, inputs / "works.xlsm")
    for name, text in {
        "fails": "fail", "never-ends": "never end", "closes": "close", "quits": "quit",
    }.items():
        book = load_workbook(MACRO_FILE, keep_vba=True)
        book["Orders"]["F1"] = text
        book.save(inputs / f"{name}.xlsm")
    sample = ROOT / "sample_data" / "orders.xlsx"
    shutil.copy(sample, inputs / "no-macro.xlsm")
    shutil.copy(sample, inputs / "orders.xlsx")
    (inputs / "not-excel.xlsm").write_text("This is not a workbook.")

    docker(
        "build", "--quiet", "--platform", "linux/amd64", "--tag", IMAGE,
        str(JOBS_DIR / "run_macro"),
    )
    output = docker(
        "run", "--rm", "--network", "none",
        # As in Lambda: only /tmp can be changed, and the user has no name or home.
        "--read-only", "--tmpfs", "/tmp",
        "--user", str(os.getuid() if hasattr(os, "getuid") else 1000),
        "--env", "DATA_BUCKET=data", "--env", "AWS_DEFAULT_REGION=us-east-1",
        "--volume", f"{folder}:/files", "--entrypoint", "python3",
        IMAGE, "-c", RUN_JOBS, *(f"input/{file.name}" for file in inputs.iterdir()),
    )
    return SimpleNamespace(
        **json.loads(output.splitlines()[-1]), outputs=folder / "outputs"
    )


def test_macro_changes_the_file_and_makes_new_ones(jobs) -> None:
    assert jobs.errors["works"] == ""
    folder = jobs.outputs / "works"
    assert {file.name for file in folder.iterdir()} == {
        "works.xlsm", "copy.xlsx", "notes.txt",
    }
    book = load_workbook(folder / "works.xlsm")
    assert book.sheetnames == ["Orders", "Report"]
    assert book["Orders"]["G1"].value == 2365  # the macro's sum
    assert book["Orders"]["H1"].value is None  # Workbook_Open didn't run
    assert load_workbook(folder / "copy.xlsx")["Orders"]["G1"].value == 2365
    assert (folder / "notes.txt").read_text().strip() == "made by the macro"


def test_excel_can_still_run_the_code_in_the_result(jobs) -> None:
    code = "xl/vbaProject.bin"
    with ZipFile(MACRO_FILE) as before, ZipFile(jobs.outputs / "works/works.xlsm") as after:
        assert after.read(code) == before.read(code)
        # These names link the workbook and its sheets to their code.
        assert b'codeName="ThisWorkbook"' in after.read("xl/workbook.xml")
        assert b'codeName="Sheet1"' in after.read("xl/worksheets/sheet1.xml")
        assert b"codeName" not in after.read("xl/worksheets/sheet2.xml")  # a new sheet


def test_macro_can_save_and_close_the_file_itself(jobs) -> None:
    assert jobs.errors["closes"] == ""
    book = load_workbook(jobs.outputs / "closes" / "closes.xlsm")
    assert book["Orders"]["G1"].value == "ran"


@pytest.mark.parametrize(
    "job, error",
    [
        (
            "fails",
            "btn_run_macro stopped at line 9 of Module1 "
            '(orders.Range("A1:D7").RemoveDuplicates Columns:=2, Header:=xlYes): '
            "Property or method not found: RemoveDuplicates.",
        ),
        ("never-ends", "btn_run_macro didn't finish in 0 minutes."),
        ("quits", "btn_run_macro closed the file without saving it."),
        ("no-macro", "There is no macro named btn_run_macro in this file."),
        (
            "not-excel",
            "LibreOffice can't open this file. It must be an Excel file without a password.",
        ),
        ("orders", "Choose an .xlsm file. Other files can't have a macro."),
    ],
)
def test_failed_job_says_why_and_saves_nothing(jobs, job: str, error: str) -> None:
    assert jobs.errors[job] == error
    assert not (jobs.outputs / job).exists()


def test_a_job_cannot_reach_the_libreoffice_of_another_job(jobs) -> None:
    # The one before takes a moment to close. A job that reached it would fail.
    assert len(jobs.addresses) == 7  # every job except orders.xlsx, which is refused
    assert len(set(jobs.addresses)) == 7
