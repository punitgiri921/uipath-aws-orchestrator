"""stock-bot-container for real: its container, a browser and the stock price bot.

This needs Docker. The bot opens tests/files/stock_page.html here, so this test doesn't
use the internet.
"""

import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from aws_orchestrator_project.jobs import JOBS_DIR, ROOT

IMAGE = "orchestrator-stock-bot-test"
PAGE = "file:///files/stock_page.html"

# What to change in the bot's config.json for each job
JOBS = {
    "works": {},
    "no-page": {"url": "file:///files/missing.html"},
    "no-companies": {"url": f"{PAGE}#no-companies"},
    "bad-settings": {"threshold": "high"},
    "cannot-save": {"results_file": "/app/results.xlsx"},
    "never-ends": {"reading_interval_seconds": 600},
    "works-again": {},
    "own-config": {},
}

# Runs in the container: the real handler, with a folder in place of S3.
RUN_JOBS = """
import json, os, shutil, sys
from pathlib import Path

shutil.copytree("/app", "/tmp/app")  # a copy, so that its settings can be changed
sys.path.insert(0, "/tmp/app")
import stock_bot

class Folder:
    def get_object(self, Bucket, Key):
        return {"Body": open(f"/files/{Key}", "rb")}

    def upload_file(self, source, bucket, key):
        Path("/files", key).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, f"/files/{key}")

stock_bot.s3 = Folder()
settings, errors = json.loads(Path("/app/config.json").read_text()), {}
for job, changes in json.loads(sys.argv[1]).items():
    Path("/tmp/app/config.json").write_text(json.dumps(settings | changes))
    event = {"job_id": job, "input_key": "input/orders.xlsx"}
    if job == "own-config":
        # The built-in settings are broken here, so only the uploaded ones can work.
        Path("/tmp/app/config.json").write_text("{}")
        event["input_key"] = "input/stock-bot/config-1.json"
    stock_bot.LIMIT_SECONDS = 10 if job == "never-ends" else 100
    try:
        stock_bot.handler(event, None)
    except Exception as error:
        errors[job] = [type(error).__name__, str(error)]
mine = ("1", str(os.getpid()))  # the container's first process, and this one
print(json.dumps({
    "errors": errors,
    "files left": os.listdir("/tmp"),
    "programs left": [
        file.read_text().strip()
        for file in Path("/proc").glob("[0-9]*/comm")
        if file.parent.name not in mine
    ],
}))
"""


def docker(*command: str) -> str:
    done = subprocess.run(
        ["docker", *command], capture_output=True, text=True, encoding="utf-8"
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return done.stdout


@pytest.fixture(scope="module")
def jobs(tmp_path_factory) -> SimpleNamespace:
    """Run every job once, one after another in one container, as a warm Lambda does."""
    if not shutil.which("docker") or subprocess.run(
        ["docker", "version"], capture_output=True
    ).returncode:
        pytest.skip("Docker isn't running")

    folder = tmp_path_factory.mktemp("bucket")
    shutil.copy(ROOT / "tests" / "files" / "stock_page.html", folder)
    quick = {"url": PAGE, "reading_interval_seconds": 0.5, "retries": 0}
    built_in = json.loads((JOBS_DIR / "stock_bot" / "config.json").read_text("utf-8"))
    own = built_in | quick | {"threshold": "10", "headless": False}
    (folder / "input" / "stock-bot").mkdir(parents=True)
    (folder / "input" / "stock-bot" / "config-1.json").write_text(json.dumps(own))
    docker(
        "build", "--quiet", "--platform", "linux/amd64", "--tag", IMAGE,
        str(JOBS_DIR / "stock_bot"),
    )
    output = docker(
        "run", "--rm", "--init", "--network", "none",
        # As in Lambda: only /tmp can be changed, there is no shared memory, and the
        # user has no name, home or extra rights.
        "--read-only", "--tmpfs", "/tmp", "--ipc", "none", "--cap-drop", "ALL",
        "--user", str(os.getuid() if hasattr(os, "getuid") else 1000),
        "--env", "DATA_BUCKET=data", "--env", "AWS_DEFAULT_REGION=us-east-1",
        "--volume", f"{folder}:/files", "--entrypoint", "python",
        IMAGE, "-c", RUN_JOBS,
        json.dumps({job: quick | changes for job, changes in JOBS.items()}),
    )
    return SimpleNamespace(
        result=json.loads(output.splitlines()[-1]), outputs=folder / "outputs"
    )


def saved_files(jobs, job: str) -> list[str]:
    """The kinds of file in a job's folder. Logs and screenshots start with the run ID."""
    return sorted(
        file.name if file.suffix == ".xlsx" else file.name.removeprefix(file.stem[:19])
        for file in (jobs.outputs / job).iterdir()
    )


@pytest.mark.parametrize("job", ["works", "works-again"])
def test_bot_reads_the_prices_and_saves_them(jobs, job: str) -> None:
    assert job not in jobs.result["errors"]
    assert saved_files(jobs, job) == [".log", "results.xlsx"]
    header, *rows = load_workbook(jobs.outputs / job / "results.xlsx").active.values
    rows = [dict(zip(header, row)) for row in rows]
    assert [(row["Company"], row["ReadingNo"], row["Status"]) for row in rows] == [
        (company, reading, "OK")
        for company in ("Exenon UI  Pharma.", "WEX Academy Inc.")
        for reading in (1, 2, 3)
    ]
    assert [row["Decision"] for row in rows] == [None, None, "BUY", None, None, "SELL"]
    assert rows[0]["AlertSent"] == "Yes"  # $69 is below the threshold of $70


def test_bot_uses_the_uploaded_settings_and_never_needs_a_screen(jobs) -> None:
    assert "own-config" not in jobs.result["errors"]
    file = jobs.outputs / "own-config" / "results.xlsx"
    header, first, *_ = load_workbook(file).active.values
    row = dict(zip(header, first))
    # $69 is above this threshold of $10. The built-in one is $70.
    assert (row["BelowThreshold"], row["AlertSent"]) == ("No", "No")


@pytest.mark.parametrize(
    "job, error, files",
    [
        ("no-page", ["PageNotWorking", "EX-01 Page not working"], [".log", "_EX-01.png"]),
        (
            "no-companies",
            ["DropdownMissing", "EX-02 Dropdown missing or no companies"],
            [".log", "_EX-02.png"],
        ),
        # The bot checks its settings before it opens the browser.
        ("bad-settings", ["ConfigInvalid", "EX-07 Config file missing or invalid"], [".log"]),
        ("cannot-save", ["BotError", "EX-09 Unexpected error"], [".log", "_EX-09.png"]),
        # The first reading is saved before the bot is stopped.
        (
            "never-ends",
            ["BotError", "The bot didn't finish in 0 minutes."],
            [".log", "results.xlsx"],
        ),
    ],
)
def test_failed_job_raises_the_bots_error_and_keeps_its_files(
    jobs, job: str, error: list[str], files: list[str]
) -> None:
    assert jobs.result["errors"][job] == error
    assert saved_files(jobs, job) == files


def test_nothing_is_left_over_for_the_next_job(jobs) -> None:
    assert jobs.result["files left"] == ["app"]  # the test's own copy
    assert jobs.result["programs left"] == []
