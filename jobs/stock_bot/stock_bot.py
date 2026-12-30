"""stock-bot-container: run my stock price bot in a browser without a screen.

The bot is https://github.com/punitgiri921/stock-price-bot: bot.py, page.py,
exceptions.py and config.json. Only these lines are different here:
  bot.py       OUTPUT_FOLDER says where to save, and each log is named after its run
  page.py      Chromium gets two more flags, for Lambda
  config.json  "headless" is true

The page can upload other settings with a job. Then the bot uses those, and not
config.json. "headless" is always true here, because Lambda has no screen.

To try it on your own computer, without AWS (needs Docker Desktop):
  docker build -t stock-bot jobs/stock_bot
  docker run --rm -v "${PWD}/outputs:/files" -e OUTPUT_FOLDER=/files --entrypoint python stock-bot bot.py config.json
"""

import json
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


def uploaded_config(job):
    """Return the settings that came with the job, as JSON text, or None."""
    # Without its own settings, a job has the name of the sample Excel file here.
    key = job.get("input_key", "")
    if not key.endswith(".json"):
        return None
    file = s3.get_object(Bucket=os.environ["DATA_BUCKET"], Key=key)
    return json.dumps(json.loads(file["Body"].read()) | {"headless": True})


def run_bot(folder, config=None):
    """Run the bot. If it stopped early, raise the bot's own error."""
    # As its own program, so that nothing is left over for the next try
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        config_file = "config.json"
        if config:
            config_file = Path(home, "config.json")
            config_file.write_text(config, "utf-8")
        try:
            exit_code = subprocess.run(
                [sys.executable, "bot.py", str(config_file)],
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
            run_bot(folder, uploaded_config(job))
        finally:  # Also when it failed: the log and the screenshot say why.
            for file in Path(folder).rglob("*"):
                if file.is_file():
                    key = f"outputs/{job['job_id']}/{file.name}"
                    s3.upload_file(str(file), os.environ["DATA_BUCKET"], key)
