// The map in the Live flow section, based on the "Everything built so far, with
// roles" diagram in the tracker. api/flow.py uses the same box and arrow IDs.
export const MAP = { width: 1000, height: 654, boxHeight: 84 };

export const BOXES = [
  { id: "you", name: "You", role: "Web browser", x: 10, y: 10, w: 150 },
  { id: "cloudfront", name: "CloudFront", role: "Page and API address", x: 220, y: 10, w: 150 },
  { id: "gateway", name: "API Gateway", role: "Page key check", x: 430, y: 10, w: 150 },
  { id: "api", name: "API Lambda", role: "Adds the job", x: 640, y: 10, w: 150 },
  { id: "dlq", name: "DeadLetterQueue", role: "Failed jobs", x: 840, y: 10, w: 150 },
  { id: "table", name: "Jobs table", role: "DynamoDB", x: 10, y: 140, w: 150 },
  { id: "first-worker", name: "First worker", role: "Plain text jobs", x: 220, y: 140, w: 150 },
  { id: "pipe", name: "EventBridge Pipe", role: "Starts the workflow", x: 430, y: 140, w: 150 },
  { id: "queue", name: "WorkQueue", role: "SQS", x: 640, y: 140, w: 150 },
  { id: "schedule", name: "Schedule", role: "Every hour", x: 840, y: 140, w: 100 },
  { id: "workflow", name: "Step Functions", role: "Chooses the job type, retries, records the result", x: 10, y: 284, w: 980 },
  { id: "lambda-1", name: "Lambda 1", role: "Hello", x: 10, y: 424, w: 134 },
  { id: "lambda-2", name: "Lambda 2", role: "Hello", x: 153, y: 424, w: 134 },
  { id: "lambda-3", name: "Lambda 3", role: "Formats orders", x: 296, y: 424, w: 134 },
  { id: "fargate", name: "Fargate", role: "Sales chart", x: 439, y: 424, w: 156 },
  { id: "ec2", name: "EC2 + SSM", role: "Pivot summary", x: 604, y: 424, w: 186 },
  { id: "lambda-4", name: "Lambda 4", role: "Excel macro", x: 799, y: 424, w: 191 },
  { id: "bucket", name: "Data bucket (S3)", role: "input/ files in, outputs/job ID/ out", x: 10, y: 560, w: 980 },
];

export const ARROWS = [
  { id: "you-cloudfront", d: "M160 52 H218" },
  { id: "cloudfront-gateway", d: "M370 52 H428" },
  { id: "gateway-api", d: "M580 52 H638" },
  { id: "api-queue", d: "M715 94 V138" },
  { id: "api-table", d: "M680 94 V117 H85 V138" },
  { id: "api-dlq", d: "M790 52 H838" },
  { id: "schedule-queue", d: "M840 182 H792" },
  { id: "queue-pipe", d: "M640 182 H582" },
  { id: "pipe-workflow", d: "M505 224 V282" },
  { id: "workflow-table", d: "M85 284 V226" },
  { id: "workflow-dlq", d: "M965 284 V96" },
  { id: "workflow-first-worker", d: "M295 284 V226" },
  { id: "workflow-lambda-1", d: "M77 368 V422" },
  { id: "workflow-lambda-2", d: "M220 368 V422" },
  { id: "workflow-lambda-3", d: "M363 368 V422" },
  { id: "workflow-fargate", d: "M517 368 V422" },
  { id: "workflow-ec2", d: "M697 368 V422" },
  { id: "workflow-lambda-4", d: "M894 368 V422" },
  { id: "lambda-1-bucket", d: "M77 508 V558" },
  { id: "lambda-2-bucket", d: "M220 508 V558" },
  { id: "lambda-3-bucket", d: "M363 508 V558" },
  { id: "fargate-bucket", d: "M517 508 V558" },
  { id: "ec2-bucket", d: "M697 508 V558" },
  { id: "lambda-4-bucket", d: "M894 508 V558" },
];

export const LABELS = [
  { text: "add job", x: 721, y: 121 },
  { text: "job rows", x: 350, y: 111 },
  { text: "retry", x: 800, y: 44 },
  { text: "starts", x: 511, y: 258 },
  { text: "result", x: 91, y: 258 },
  { text: "plain text", x: 301, y: 258 },
  { text: "failed job", x: 908, y: 258 },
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
