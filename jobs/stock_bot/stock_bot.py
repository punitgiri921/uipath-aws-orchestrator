"""Lambda 5: run my stock price bot in a browser without a screen, and save its files.

The bot is https://github.com/punitgiri921/stock-price-bot: bot.py, page.py,
exceptions.py and config.json. Only these lines are different here:
  bot.py       OUTPUT_FOLDER says where to save, and each log is named after its run
  page.py      Chromium gets two more flags, for Lambda
  config.json  "headless" is true

To try it on your own computer, without AWS (needs Docker Desktop):
  docker build -t stock-bot jobs/stock_bot
  docker run --rm -v "${PWD}/outputs:/files" -e OUTPUT_FOLDER=/files --entrypoint python stock-bot bot.py config.json
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import boto3

from exceptions import BotError, ConfigInvalid, DropdownMissing, PageNotWorking

s3 = boto3.client("s3")

LIMIT_SECONDS = 14 * 60  # Lambda itself stops after 15 minutes
ERRORS = {error.code: error for error in (PageNotWorking, DropdownMissing, ConfigInvalid)}


def run_bot(folder):
    """Run the bot. If it stopped early, raise the bot's own error."""
    # As its own program, so that nothing is left over for the next try
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        try:
            exit_code = subprocess.run(
                [sys.executable, "bot.py", "config.json"],
                cwd=Path(__file__).parent,
                # Only what it needs, so the browser isn't handed the Lambda's AWS keys
                env={
                    "OUTPUT_FOLDER": folder,
                    "HOME": home,
                    "TMPDIR": home,
                    "PATH": os.environ["PATH"],
                    "PLAYWRIGHT_BROWSERS_PATH": os.environ["PLAYWRIGHT_BROWSERS_PATH"],
                },
                timeout=LIMIT_SECONDS,
            ).returncode
        except subprocess.TimeoutExpired:  # The browser closes when the bot is gone.
            minutes = LIMIT_SECONDS // 60
            raise BotError(f"The bot didn't finish in {minutes} minutes.") from None
    if exit_code == 0:
        return
    log = "".join(file.read_text("utf-8") for file in Path(folder).glob("logs/*.log"))
    stopped = re.search(r"Run stopped by (EX-\d\d) \((.+)\)", log)
    if not stopped:
        raise BotError(f"The bot ended with exit code {exit_code}.")
    code, title = stopped.groups()
    raise ERRORS.get(code, BotError)(f"{code} {title}")


def handler(job, context):
    with tempfile.TemporaryDirectory() as folder:
        try:
            run_bot(folder)
        finally:  # Also when it failed: the log and the screenshot say why.
            for file in Path(folder).rglob("*"):
                if file.is_file():
                    key = f"outputs/{job['job_id']}/{file.name}"
                    s3.upload_file(str(file), os.environ["DATA_BUCKET"], key)
