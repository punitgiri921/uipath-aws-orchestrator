// The map in the Live flow section, based on the "Everything built so far, with
// roles" diagram in the tracker. api/flow.py uses the same box and arrow IDs.
export const MAP = { width: 1200, height: 592, boxHeight: 64 };

export const BOXES = [
  { id: "you", name: "You", role: "Web browser", x: 10, y: 10, w: 150 },
  { id: "cloudfront", name: "CloudFront", role: "Page and API address", x: 267, y: 10, w: 150 },
  { id: "gateway", name: "API Gateway", role: "Page key check", x: 524, y: 10, w: 150 },
  { id: "api", name: "API Lambda", role: "Adds the job", x: 781, y: 10, w: 150 },
  { id: "dlq", name: "DeadLetterQueue", role: "Failed jobs", x: 1038, y: 10, w: 150 },
  { id: "table", name: "Jobs table", role: "DynamoDB", x: 10, y: 144, w: 150 },
  { id: "first-worker", name: "First worker", role: "Plain text jobs", x: 267, y: 144, w: 150 },
  { id: "pipe", name: "EventBridge Pipe", role: "Starts the workflow", x: 524, y: 144, w: 150 },
  { id: "queue", name: "WorkQueue", role: "SQS", x: 781, y: 144, w: 150 },
  { id: "schedule", name: "Schedule", role: "EventBridge, hourly", x: 1038, y: 144, w: 115 },
  { id: "workflow", name: "Step Functions", role: "Chooses the job type, retries, records the result", x: 10, y: 270, w: 1180 },
  { id: "hello-one-zip", name: "hello-one-zip", role: "Lambda: hello", x: 10, y: 398, w: 160 },
  { id: "hello-two-zip", name: "hello-two-zip", role: "Lambda: hello", x: 180, y: 398, w: 160 },
  { id: "format-table-zip", name: "format-table-zip", role: "Lambda: formats orders", x: 350, y: 398, w: 160 },
  { id: "fargate", name: "Fargate", role: "Sales chart", x: 520, y: 398, w: 160 },
  { id: "ec2", name: "EC2 + SSM", role: "Pivot summary", x: 690, y: 398, w: 160 },
  { id: "run-macro-container", name: "run-macro-container", role: "Lambda: Excel macro", x: 860, y: 398, w: 160 },
  { id: "stock-bot-container", name: "stock-bot-container", role: "Lambda: stock bot", x: 1030, y: 398, w: 160 },
  { id: "bucket", name: "Data bucket (S3)", role: "input/ files in, outputs/job ID/ out", x: 10, y: 518, w: 1180 },
];

// The label says what the arrow passes on. It has one or two lines, and starts at
// x and y. On a lit path, "job:<type>" becomes the job's own message.
export const ARROWS = [
  { id: "you-cloudfront", d: "M160 42 H265", label: ["job type and", "file or config"], x: 213, y: 34, middle: true },
  { id: "cloudfront-gateway", d: "M417 42 H522", label: ["POST /api/run", "and page key"], x: 470, y: 34, middle: true },
  { id: "gateway-api", d: "M674 42 H779", label: ["the request", "as JSON"], x: 727, y: 34, middle: true },
  { id: "api-dlq", d: "M931 42 H1036", label: ["Retry: takes", "the job back"], x: 984, y: 34, middle: true },
  { id: "api-queue", d: "M856 74 V142", label: ["job:<type>", "+ input_key (file or config)"], x: 864, y: 104 },
  { id: "api-table", d: "M800 74 V114 H85 V142", label: ["new row: job_id, message, in progress, input_key"], x: 300, y: 107 },
  { id: "schedule-queue", d: "M1038 176 H933", label: ["Scheduled job"], x: 984, y: 168, middle: true },
  { id: "queue-pipe", d: "M781 176 H676", label: ["messageId, body", "and input_key"], x: 727, y: 168, middle: true },
  { id: "first-worker-table", d: "M267 176 H162", label: ["row: done", "or failed"], x: 213, y: 168, middle: true },
  { id: "pipe-workflow", d: "M599 208 V268", label: ["starts one run with", "that one message"], x: 607, y: 235 },
  { id: "workflow-table", d: "M85 270 V210", label: ["status, time and", "output folder or error"], x: 93, y: 235 },
  { id: "workflow-dlq", d: "M1170 270 V76", label: ["message, job_id", "and input_key"], x: 1162, y: 235, end: true },
  { id: "workflow-first-worker", d: "M342 270 V210", label: ["job_id, message", "and input_key"], x: 350, y: 235 },
  { id: "workflow-hello-one-zip", d: "M34 334 V396", label: ["job_id and", "input_key"], x: 42, y: 362 },
  { id: "workflow-hello-two-zip", d: "M204 334 V396", label: ["job_id and", "input_key"], x: 212, y: 362 },
  { id: "workflow-format-table-zip", d: "M374 334 V396", label: ["job_id and", "input_key"], x: 382, y: 362 },
  { id: "workflow-fargate", d: "M544 334 V396", label: ["JOB_ID and", "INPUT_KEY"], x: 552, y: 362 },
  { id: "workflow-ec2", d: "M714 334 V396", label: ["SSM command with", "JobId and InputKey"], x: 722, y: 362 },
  { id: "workflow-run-macro-container", d: "M884 334 V396", label: ["job_id and", "input_key (.xlsm)"], x: 892, y: 362 },
  { id: "workflow-stock-bot-container", d: "M1054 334 V396", label: ["job_id and config,", "if one was uploaded"], x: 1062, y: 362 },
  { id: "hello-one-zip-bucket", d: "M34 462 V516", label: ["hello.txt"], x: 42, y: 492 },
  { id: "hello-two-zip-bucket", d: "M204 462 V516", label: ["hello.txt"], x: 212, y: 492 },
  { id: "format-table-zip-bucket", d: "M374 462 V516", label: ["orders-formatted.xlsx"], x: 382, y: 492 },
  { id: "fargate-bucket", d: "M544 462 V516", label: ["sales-by-product.png"], x: 552, y: 492 },
  { id: "ec2-bucket", d: "M714 462 V516", label: ["pivot-summary.xlsx"], x: 722, y: 492 },
  { id: "run-macro-container-bucket", d: "M884 462 V516", label: ["the workbook and", "files it saved"], x: 892, y: 486 },
  { id: "stock-bot-container-bucket", d: "M1054 462 V516", label: ["results.xlsx", "and the log"], x: 1062, y: 486 },
];

// Shown from the click on Run until the API's first answer
export const CLICKED = {
  box: "api",
  arrows: ["you-cloudfront", "cloudfront-gateway", "gateway-api"],
  text: "added the job",
  tries: 1,
};
