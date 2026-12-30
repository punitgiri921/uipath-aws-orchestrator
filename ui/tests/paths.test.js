// Which job the map shows, and what it lights up. pytest runs this file too.
import assert from "node:assert/strict";
import test from "node:test";
import * as paths from "../src/paths.js";

const stage = (box, text = box, arrows = [], tries = 1) => ({ box, text, arrows, tries });
const START = [stage("api"), stage("queue"), stage("workflow")];
const news = (id, active = true, trail = START, error = null) => ({
  job_id: id, message: `job:${id}`, trail, active, error,
});
const shown = (state) => paths.shownJob(state)?.id;
const ticks = (state, count) => {
  for (let i = 0; i < count; i += 1) state = paths.tick(state);
  return state;
};

test("the map follows the newest running job", () => {
  let state = paths.addNews(paths.EMPTY, [news("a"), news("b"), news("done", false)]);
  assert.equal(shown(state), "b");
  state = paths.addStarted(state, { id: "c", message: "job:c" });
  assert.equal(shown(state), "c");
  // An answer in another order doesn't change which job is newest.
  state = paths.addNews(state, [news("c"), news("a"), news("b")]);
  assert.equal(shown(state), "c");
});

test("a job that ends stays for a moment, then the next running job is shown", () => {
  let state = paths.addNews(paths.EMPTY, [news("a"), news("b")]);
  state = paths.addNews(state, [news("b", false, [...START, stage("table", "done")])]);
  assert.equal(shown(state), "b");
  state = ticks(state, 2);
  assert.equal(shown(state), "b");
  assert.equal(paths.shownJob(state).shown, 3);
  state = ticks(state, 20);
  assert.equal(shown(state), "a");
  assert.equal(paths.needsTick(state), false);
});

test("the last click wins, and late answers don't move the map", () => {
  let state = paths.addNews(paths.EMPTY, [news("a", false), news("b", false), news("c")]);
  state = paths.select(paths.select(paths.select(state, "a"), "c"), "b");
  assert.equal(shown(state), "b");
  // Answers for the earlier clicks, and a new job, arrive after the last click.
  state = paths.addNews(state, [news("a", false), news("c", false), news("new")]);
  state = paths.addStarted(state, { id: "newer", message: "job:newer" });
  assert.equal(shown(ticks(state, 30)), "b");
});

test("a click shows the whole path at once", () => {
  const state = paths.select(paths.addNews(paths.EMPTY, [news("a", false)]), "a");
  assert.equal(paths.shownJob(state).shown, START.length - 1);
  assert.deepEqual(Object.keys(paths.litParts(paths.shownJob(state)).boxes), [
    "api", "queue", "workflow",
  ]);
});

test("clearing a chosen job follows the newest running job again", () => {
  let state = paths.addNews(paths.EMPTY, [news("a"), news("b")]);
  state = paths.clear(paths.select(state, "a"));
  assert.equal(shown(state), "b");
});

test("clearing a followed job empties the map until a newer job starts", () => {
  let state = paths.clear(paths.addNews(paths.EMPTY, [news("a"), news("b")]));
  assert.equal(shown(state), undefined);
  state = paths.addNews(state, [news("a"), news("b")]);
  assert.equal(shown(state), undefined);
  assert.equal(shown(paths.addNews(state, [news("c")])), "c");
});

test("a job without a path yet is shown when its path arrives", () => {
  let state = paths.select(paths.addNews(paths.EMPTY, [news("a")]), "slow");
  assert.equal(shown(state), undefined);
  state = paths.addNews(state, [news("slow", false)]);
  assert.equal(shown(state), "slow");
});

test("older news about a job doesn't undo newer news", () => {
  const longer = [...START, stage("fargate")];
  let state = paths.addNews(paths.EMPTY, [news("a", true, longer)]);
  state = paths.addNews(state, [news("a")]);
  assert.equal(state.jobs.a.trail, longer);
  state = paths.addNews(state, [news("a", false, [...longer, stage("table", "done")])]);
  state = paths.addNews(state, [news("a", true, longer)]);
  assert.equal(state.jobs.a.active, false);
});

test("every step that a job passed stays lit, and the current one stands out", () => {
  const trail = [
    stage("queue", "in WorkQueue", ["api-queue"]),
    stage("workflow", "started", ["pipe-workflow"]),
    stage("fargate", "running", ["workflow-fargate"], 2),
  ];
  const state = paths.addNews(paths.EMPTY, [news("a", true, trail)]);
  const lit = paths.litParts(paths.shownJob(state));
  assert.deepEqual(lit.boxes, {
    api: { text: "✓", state: "passed" }, // from its arrow
    pipe: { text: "✓", state: "passed" },
    queue: { text: "✓", state: "passed" },
    workflow: { text: "✓", state: "passed" },
    fargate: { text: "running (2 tries)", state: "now" },
  });
  assert.deepEqual(Object.keys(lit.arrows), ["api-queue", "pipe-workflow", "workflow-fargate"]);
});

test("a failed job shows where it failed", () => {
  const trail = [
    stage("workflow"),
    stage("ec2", "running", ["workflow-ec2"], 3),
    stage("dlq", "failed, sent to DLQ", ["workflow-dlq"]),
    stage("table", "marked as failed"),
  ];
  const state = paths.select(paths.addNews(paths.EMPTY, [news("a", false, trail, "Oh no")]), "a");
  const { boxes, arrows } = paths.litParts(paths.shownJob(state));
  assert.deepEqual(boxes.ec2, { text: "failed (3 tries)", state: "failed" });
  assert.equal(boxes.dlq.text, "failed, sent to DLQ");
  assert.equal(boxes.table.state, "failed");
  assert.equal(boxes.workflow.state, "passed");
  assert.equal(arrows["workflow-dlq"], "failed");
});

test("the API is asked about ten running jobs at most, in a steady order", () => {
  const many = Array.from({ length: 12 }, (_, i) => news(`job-${String(i).padStart(2, "0")}`));
  const state = paths.addNews(paths.EMPTY, many);
  const ids = paths.idsToAsk(state);
  assert.equal(ids.length, 10);
  assert.ok(!ids.includes("job-00") && !ids.includes("job-01"));
  assert.deepEqual(paths.idsToAsk(paths.select(state, "job-05")), ids);
  // The chosen job is always one of them, even if it is the oldest.
  assert.ok(paths.idsToAsk(paths.select(state, "job-00")).includes("job-00"));
});
