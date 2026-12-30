// The map in the Live flow section, based on the "Everything built so far, with
// roles" diagram in the tracker. api/flow.py uses the same box and arrow IDs.
export const MAP = { width: 1120, height: 654, boxHeight: 84 };

export const BOXES = [
  { id: "you", name: "You", role: "Web browser", x: 10, y: 10, w: 150 },
  { id: "cloudfront", name: "CloudFront", role: "Page and API address", x: 248, y: 10, w: 150 },
  { id: "gateway", name: "API Gateway", role: "Page key check", x: 485, y: 10, w: 150 },
  { id: "api", name: "API Lambda", role: "Adds the job", x: 722, y: 10, w: 150 },
  { id: "dlq", name: "DeadLetterQueue", role: "Failed jobs", x: 960, y: 10, w: 150 },
  { id: "table", name: "Jobs table", role: "DynamoDB", x: 10, y: 140, w: 150 },
  { id: "first-worker", name: "First worker", role: "Plain text jobs", x: 248, y: 140, w: 150 },
  { id: "pipe", name: "EventBridge Pipe", role: "Starts the workflow", x: 485, y: 140, w: 150 },
  { id: "queue", name: "WorkQueue", role: "SQS", x: 722, y: 140, w: 150 },
  { id: "schedule", name: "Schedule", role: "Every hour", x: 960, y: 140, w: 100 },
  { id: "workflow", name: "Step Functions", role: "Chooses the job type, retries, records the result", x: 10, y: 284, w: 1100 },
  { id: "lambda-1", name: "Lambda 1", role: "Hello", x: 10, y: 424, w: 132 },
  { id: "lambda-2", name: "Lambda 2", role: "Hello", x: 150, y: 424, w: 132 },
  { id: "lambda-3", name: "Lambda 3", role: "Formats orders", x: 290, y: 424, w: 132 },
  { id: "fargate", name: "Fargate", role: "Sales chart", x: 430, y: 424, w: 144 },
  { id: "ec2", name: "EC2 + SSM", role: "Pivot summary", x: 582, y: 424, w: 180 },
  { id: "lambda-4", name: "Lambda 4", role: "Excel macro", x: 770, y: 424, w: 175 },
  { id: "lambda-5", name: "Lambda 5", role: "Stock bot", x: 953, y: 424, w: 157 },
  { id: "bucket", name: "Data bucket (S3)", role: "input/ files in, outputs/job ID/ out", x: 10, y: 560, w: 1100 },
];

export const ARROWS = [
  { id: "you-cloudfront", d: "M160 52 H246" },
  { id: "cloudfront-gateway", d: "M398 52 H483" },
  { id: "gateway-api", d: "M635 52 H720" },
  { id: "api-queue", d: "M797 94 V138" },
  { id: "api-table", d: "M762 94 V117 H85 V138" },
  { id: "api-dlq", d: "M872 52 H958" },
  { id: "schedule-queue", d: "M960 182 H874" },
  { id: "queue-pipe", d: "M722 182 H637" },
  { id: "pipe-workflow", d: "M560 224 V282" },
  { id: "workflow-table", d: "M85 284 V226" },
  { id: "workflow-dlq", d: "M1085 284 V96" },
  { id: "workflow-first-worker", d: "M323 284 V226" },
  { id: "workflow-lambda-1", d: "M76 368 V422" },
  { id: "workflow-lambda-2", d: "M216 368 V422" },
  { id: "workflow-lambda-3", d: "M356 368 V422" },
  { id: "workflow-fargate", d: "M502 368 V422" },
  { id: "workflow-ec2", d: "M672 368 V422" },
  { id: "workflow-lambda-4", d: "M857 368 V422" },
  { id: "workflow-lambda-5", d: "M1031 368 V422" },
  { id: "lambda-1-bucket", d: "M76 508 V558" },
  { id: "lambda-2-bucket", d: "M216 508 V558" },
  { id: "lambda-3-bucket", d: "M356 508 V558" },
  { id: "fargate-bucket", d: "M502 508 V558" },
  { id: "ec2-bucket", d: "M672 508 V558" },
  { id: "lambda-4-bucket", d: "M857 508 V558" },
  { id: "lambda-5-bucket", d: "M1031 508 V558" },
];

export const LABELS = [
  { text: "add job", x: 803, y: 121 },
  { text: "job rows", x: 400, y: 111 },
  { text: "retry", x: 901, y: 44 },
  { text: "starts", x: 566, y: 258 },
  { text: "result", x: 91, y: 258 },
  { text: "plain text", x: 329, y: 258 },
  { text: "failed job", x: 1028, y: 258 },
];

export const COLOURS = [
  "#3b82f6", "#e8710a", "#1a9e5c", "#d6409f", "#8b5cf6", "#0d9bab", "#b8860b", "#dc3f3f",
];

// Shown from the click on Run until the API's first answer
export const CLICKED = {
  box: "api",
  arrows: ["you-cloudfront", "cloudfront-gateway", "gateway-api"],
  text: "queued",
  tries: 1,
};
