# AWS Orchestrator

A job orchestrator on AWS, similar in idea to UiPath Orchestrator. You start jobs from a web page and watch them move through AWS. Each job waits in a queue, runs on Lambda, Fargate or EC2, and saves its files in S3. Jobs that fail are set aside, so you can retry them.

It's a personal learning project. The AWS setup is written in Python with the [AWS CDK](https://docs.aws.amazon.com/cdk/v2/guide/home.html), and the web page in React.

## The web page

- **Run a job:** choose a job type and the Excel file that it reads. The stock bot reads a web page instead, and you can upload your own `config.json` for it.
- **Upload a file:** `.xlsx` or `.xlsm`, up to 5 MB. A sample file, `orders.xlsx`, is already there.
- **Live flow:** a map of the AWS services that shows one job's whole path, about 2 seconds behind. Each arrow says what one step passes to the next. The map follows the newest running job. Click a job in the list to see that one instead.
- **Jobs list:** the status and input file of every job, with buttons to download what it made. You can show 5, 10, 20 or 50 jobs at a time and page through the rest.
- **Dead-letter queue:** the jobs that failed, each with its error and a Retry button.

## How it works

```mermaid
flowchart TD
    page["Web page<br/>(CloudFront and S3)"] --> api["API<br/>(API Gateway and Lambda)"]
    api -->|adds a job| queue["WorkQueue<br/>(SQS)"]
    schedule["Hourly schedule<br/>(EventBridge Scheduler)"] --> queue
    queue -->|EventBridge Pipe| workflow["Workflow<br/>(Step Functions)"]
    workflow -->|result| table["Jobs table<br/>(DynamoDB)"]
    workflow -->|runs| worker["The job's worker<br/>(Lambda, Fargate or EC2)"]
    workflow -->|failed job| dlq["DeadLetterQueue<br/>(SQS)"]
    worker -->|files| bucket["Data bucket<br/>(S3)"]
    dlq -.->|Retry| queue
```

1. The page calls the API. It puts a message for the job on `WorkQueue`, together with the name of the input file or config.
2. An EventBridge Pipe takes each message and starts a Step Functions workflow.
3. The workflow chooses the job type, runs its worker and waits for it. A worker that fails is tried up to three times. There are two exceptions: a macro or an EC2 command that stops with an error isn't tried again.
4. Workers read from `input/` in the data bucket and save their files in `outputs/<job id>/`.
5. The result goes in the `Jobs` table. A job that failed also goes to `DeadLetterQueue`, which keeps it for 14 days. Retry on the page moves it back to `WorkQueue`.

## Job types

The first column has each job's name on the page and, below it, the job's type. For the five jobs on Lambda, the name is also the name of the Lambda function. The message for a job is `job:` and its type, such as `job:sales-chart`.

| Job | Runs on | What it does | Files it saves |
|---|---|---|---|
| **hello-one-zip** and **hello-two-zip**<br>`hello-one-zip`, `hello-two-zip` | Lambda | Reads the input file and says hello | `hello.txt` |
| **format-table-zip**<br>`format-orders` | Lambda | Formats the orders table | `orders-formatted.xlsx` |
| **Fargate**<br>`sales-chart` | Container on Fargate | Draws a chart of sales by product | `sales-by-product.png` |
| **EC2**<br>`pivot-summary` | EC2 instance, through SSM Run Command | Adds a pivot summary to the orders | `pivot-summary.xlsx` |
| **run-macro-container**<br>`run-macro` | Container on Lambda, with LibreOffice | Runs the macro `btn_run_macro` in an uploaded `.xlsm` file | The workbook, and any files the macro saved beside it |
| **stock-bot-container**<br>`stock-bot` | Container on Lambda, with Playwright and Chromium | Reads prices from a [practice stock page](https://rpachallenge.com/assets/rpaStockMarket/index.html) | `results.xlsx` and a log, plus a screenshot if the page didn't work |

format-table-zip, Fargate and EC2 need the same columns as the sample file: `Order ID`, `Product`, `Status` and `Value`.

The stock bot is a copy of [stock-price-bot](https://github.com/punitgiri921/stock-price-bot). It doesn't read the input file. Its price alerts go in its log, not in an email.

Its built-in settings are in [`jobs/stock_bot/config.json`](jobs/stock_bot/config.json). To use other settings, change a copy of that file and upload it when you run the job. Keep every setting in it, because the bot then uses only your file. It must be valid JSON and at most 20 KB.

Text that doesn't start with `job:`, such as the message from the hourly schedule, goes to a small extra Lambda. It only marks the job as done, or as failed if the text contains `fail`.

### The Excel macro job

The file needs a macro named `btn_run_macro`, which is the only macro the job starts. It runs in LibreOffice, not in Excel, because [your own Office licence isn't allowed](https://aws.amazon.com/windows/faq/) on a normal EC2 instance. LibreOffice understands much of VBA, but not all of it.

- **Worked in small tests:** formulas, `Range.Sort`, AutoFilter, formatting, adding and deleting sheets, a simple chart, and saving files beside the workbook.
- **Didn't work:** pivot tables, Excel tables, conditional formatting, `RemoveDuplicates`, recorded sorts and charts, `CreateObject`, calls to Windows, and newer names such as `xlOpenXMLWorkbook` (use its number, `51`).
- **Don't wait for an answer:** message boxes and forms.

So try a new file on your own computer first. This needs Docker, but not AWS. Make a folder named `outputs`, which Git ignores, and save the file in it as `my.xlsm`. Then run:

```powershell
docker build -t run-macro jobs/run_macro
docker run --rm -v "${PWD}/outputs:/files" --entrypoint python3 run-macro run_macro.py /files/my.xlsm /files/results
```

The results are in `outputs/results`. If the macro stopped, the last line says where and why. Check the results too, because a macro that hides its own errors still counts as done.

## Set up and test

You need Python, Node.js and the AWS CDK (`npm install -g aws-cdk`). GitHub uses Python 3.13 and Node.js 22. Python 3.11 and Node.js 24 work too. The commands are for PowerShell, in the project's folder.

1. Install the Python packages. On macOS or Linux, the second line is `source .venv/bin/activate`.

   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt -r requirements-dev.txt
   ```

2. Build the web page. The next step doesn't work without it.

   ```powershell
   cd ui
   npm ci
   npm run build
   cd ..
   ```

3. Run the tests, then check that CDK can make the AWS template.

   ```powershell
   pytest
   cdk synth --quiet
   ```

None of this needs an AWS account. Some tests run the real containers of the macro job and the stock bot. They're skipped if Docker isn't running.

## Deploy

Every push to `master` starts [GitHub Actions](.github/workflows/deploy.yml). It builds the page and runs the tests. If they pass, it deploys to Sydney (`ap-southeast-2`). Let one run finish before you push again, because two deploys at the same time can fail. For a change that doesn't need a deploy, such as one to this file, put `[skip ci]` in the commit message.

Get the page's address:

```powershell
aws cloudformation describe-stacks --stack-name AwsOrchestratorProjectStack --region ap-southeast-2 --query "Stacks[0].Outputs[?OutputKey=='PageUrl'].OutputValue" --output text
```

The page asks for a key. This copies the key to the clipboard:

```powershell
$keyId = aws cloudformation describe-stacks --stack-name AwsOrchestratorProjectStack --region ap-southeast-2 --query "Stacks[0].Outputs[?OutputKey=='PageKeyId'].OutputValue" --output text
aws apigateway get-api-key --api-key $keyId --include-value --region ap-southeast-2 --query value --output text | Set-Clipboard
```

### In your own AWS account

1. Prepare the account once with [`cdk bootstrap`](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping-env.html), in the region `ap-southeast-2`.
2. [Let GitHub sign in to AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws) with a role that only the `master` branch of your repo can use. The role must be allowed to switch to the roles that `cdk bootstrap` made.
3. Save the role's ARN as the GitHub secret `AWS_ROLE_ARN`. No AWS keys are stored on GitHub.
4. Push to `master`.

## Cost and security

- **The EC2 instance costs money while it runs, even without jobs.** It's the only part that runs all the time. Stop it when you don't need it:

  ```powershell
  $instanceId = aws cloudformation describe-stacks --stack-name AwsOrchestratorProjectStack --region ap-southeast-2 --query "Stacks[0].Outputs[?OutputKey=='PivotInstanceId'].OutputValue" --output text
  aws ec2 stop-instances --instance-ids $instanceId --region ap-southeast-2
  ```

  To start it again, use `start-instances` in the second line. While it's stopped, EC2 jobs fail and everything else works. A deploy can replace it with a new instance that is running, so check it after each deploy.
- **The page is public, but every API route needs the page key.** AWS makes the key, and it isn't in the code.
- **Only give the key to people you trust.** Anyone who has it can upload and run a macro, and send the stock bot to any web page. In the data bucket, the macro's Lambda can only read files in `input/` and add files to `outputs/`.
- **The buckets are private.** Upload and download links stop working after 5 minutes.
- **To remove the project from AWS,** delete the stack `AwsOrchestratorProjectStack` in CloudFormation. This also deletes the jobs list and every file in the buckets.

## Folders

| Folder | What's in it |
|---|---|
| `aws_orchestrator_project/` | The AWS setup. The queues, table, workflow and schedule are in `aws_orchestrator_project_stack.py`, the job types in `jobs.py`, and the page and API in `web.py`. |
| `api/` | The API's code. `flow.py` turns a job's history into steps on the live flow map. |
| `jobs/` | The code of each job type |
| `lambda/` | The small extra Lambda, for text that doesn't start with `job:` |
| `ui/` | The web page, made with React and Vite. `ui/tests/` checks which job the map shows, and `pytest` runs it too. |
| `sample_data/` | The sample input file |
| `tests/` | The tests |
| `.github/workflows/` | The tests and deploy on GitHub Actions |

## Versions

| Version | What it added |
|---|---|
| 1 | The queues, workflow, first worker, `Jobs` table, hourly schedule and GitHub Actions deploy |
| 2 | The web page, its API and five job types |
| 2.1 | Buttons to download the files that a job made |
| 2.2 | The live flow map, file uploads, and a jobs list that opens and closes |
| 2.3 | The Excel macro job, and pages in the jobs list. A later fix stops a macro job from failing when it starts right after another one. |
| 2.4 | The stock bot |
| 2.5 | Clearer names for the five Lambdas, your own config for the stock bot, and a map that shows one job's whole path and what each step passes on |
