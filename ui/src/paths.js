// Every job's path, and which one the map shows. The path is the list of stages
// that the API sends. Nothing here calls the API: choosing another job only picks
// a path that the page already has, so a late answer can't change the choice.
import { ARROWS, BOXES, CLICKED } from "./flowMap.js";

// The two boxes that each arrow joins: { "api-queue": ["api", "queue"] }
const ENDS = Object.fromEntries(
  ARROWS.map(({ id }) => {
    const from = BOXES.find((box) => BOXES.some((to) => id === `${box.id}-${to.id}`));
    return [id, [from.id, id.slice(from.id.length + 1)]];
  }),
);

const HOLD_TICKS = 8; // how long the last step of a followed job stays (about 5 seconds)

export const EMPTY = { jobs: {}, count: 0, selected: null, cleared: 0 };

// A job that just started from this page, before the API's first answer about it
export function addStarted(state, { id, message }) {
  if (state.jobs[id]) return state;
  const job = { id, message, trail: [CLICKED], shown: 0, active: true, error: null, hold: 0 };
  return addJob(state, job);
}

// "order" says which job is newer. It never changes, unlike a row's time.
function addJob(state, job) {
  const count = state.count + 1;
  return { ...state, count, jobs: { ...state.jobs, [job.id]: { ...job, order: count } } };
}

// Add news from the API: [{ job_id, message, trail, active, error }], oldest first
export function addNews(state, news) {
  return news.reduce((now, { job_id: id, message, trail, active, error }) => {
    const old = now.jobs[id];
    if (!old) {
      const job = { id, message, trail, shown: trail.length - 1, active, error, hold: 0 };
      return addJob(now, job);
    }
    // Answers can arrive in the wrong order. A path only grows, so skip older news.
    if (!old.active || (active && trail.length < old.trail.length)) return now;
    const job = {
      ...old,
      trail,
      active,
      error,
      shown: Math.min(old.shown, trail.length - 1),
      hold: active ? 0 : HOLD_TICKS,
    };
    return { ...now, jobs: { ...now.jobs, [id]: job } };
  }, state);
}

const isBehind = (job) => job.shown < job.trail.length - 1;
export const isMoving = (job) => job.active || isBehind(job);
export const needsTick = (state) =>
  Object.values(state.jobs).some((job) => isBehind(job) || job.hold > 0);

// Quick steps are shown one at a time, so that they can be seen.
export function tick(state) {
  const jobs = Object.values(state.jobs).map((job) => {
    if (isBehind(job)) return { ...job, shown: job.shown + 1 };
    return job.hold > 0 ? { ...job, hold: job.hold - 1 } : job;
  });
  return { ...state, jobs: Object.fromEntries(jobs.map((job) => [job.id, job])) };
}

export function select(state, id) {
  return { ...state, selected: id };
}

// Clear a chosen job to follow the newest one again. Clear a followed job to empty
// the map until a newer job starts.
export function clear(state) {
  return state.selected
    ? { ...state, selected: null }
    : { ...state, cleared: shownJob(state)?.order ?? state.cleared };
}

// The chosen job, or else the newest job that is running or has only just ended
export function shownJob(state) {
  if (state.selected) return state.jobs[state.selected] ?? null;
  return Object.values(state.jobs)
    .filter((job) => job.order > state.cleared && (isMoving(job) || job.hold > 0))
    .reduce((newest, job) => (newest?.order > job.order ? newest : job), null);
}

// The running jobs to ask about: the chosen one and the newest. The API takes ten.
export function idsToAsk(state) {
  const rank = (job) => (job.id === state.selected ? Infinity : job.order);
  return Object.values(state.jobs)
    .filter((job) => job.active)
    .sort((a, b) => rank(b) - rank(a))
    .slice(0, 10)
    .map((job) => job.id)
    .sort();
}

// What to light up: { boxes: { id: { text, state } }, arrows: { id: state } }.
// The state is "passed", "now" or "failed".
export function litParts(job) {
  const boxes = {};
  const arrows = {};
  if (!job) return { boxes, arrows };
  const path = job.trail.slice(0, job.shown + 1);
  path.forEach((stage, index) => {
    const last = index === path.length - 1;
    const failed =
      stage.box === "dlq" ||
      path[index + 1]?.box === "dlq" ||
      (last && !isMoving(job) && (Boolean(job.error) || stage.text !== "done"));
    const tries = stage.tries > 1 ? ` (${stage.tries} tries)` : "";
    const text = last || stage.box === "dlq" ? stage.text : failed ? "failed" : "✓";
    const state = failed ? "failed" : last ? "now" : "passed";
    boxes[stage.box] = { text: text + tries, state };
    stage.arrows.forEach((id) => {
      arrows[id] = stage.box === "dlq" ? "failed" : last ? "now" : "passed";
    });
  });
  // Some boxes have no stage of their own, such as CloudFront and the Pipe.
  Object.keys(arrows)
    .flatMap((id) => ENDS[id])
    .forEach((id) => (boxes[id] ??= { text: "✓", state: "passed" }));
  return { boxes, arrows };
}
