import { useCallback, useEffect, useRef, useState } from "react";
import { callApi } from "./api.js";
import { CLICKED, COLOURS } from "./flowMap.js";

const POLL_MS = 1500;
const STEP_MS = 600; // how long each stage stays on the map, so quick ones can be seen
const RECENT_MS = 20 * 60 * 1000;

const isMoving = (job) => job.active || job.shown < job.trail.length - 1;

// Give a new job a free colour. When all are used, the oldest finished job makes room.
// A retried job leaves the map, because its message has left the dead-letter queue.
function addJob(jobs, { id, message, clicked, replaces }) {
  let kept = jobs.filter((job) => job.id !== replaces);
  if (kept.some((job) => job.id === id)) return kept;
  if (kept.length >= COLOURS.length) {
    const leaving = kept.find((job) => !isMoving(job)) ?? (clicked ? kept[0] : null);
    if (!leaving) return kept;
    kept = kept.filter((job) => job !== leaving);
  }
  const slot = COLOURS.findIndex((_, index) => !kept.some((job) => job.slot === index));
  const start = clicked ? [CLICKED] : [];
  return [...kept, { id, message, slot, start, trail: start, shown: 0, active: true }];
}

export function useLiveFlow(pageKey, { onFinished, onKeyRefused }) {
  const [jobs, setJobs] = useState([]);
  const [error, setError] = useState("");
  const handlers = useRef({});
  handlers.current = { onFinished, onKeyRefused };

  const follow = useCallback((job) => setJobs((now) => addJob(now, { ...job, clicked: true })), []);

  // Also follow jobs that are already running, such as scheduled ones.
  const followRunning = useCallback((rows) => {
    const running = rows.filter(
      (row) =>
        row.status === "in progress" && Date.now() - new Date(row.updated_at) < RECENT_MS,
    );
    setJobs((now) =>
      running.reduce((all, row) => addJob(all, { id: row.job_id, message: row.message }), now),
    );
  }, []);

  const clearFinished = useCallback(() => setJobs((now) => now.filter(isMoving)), []);

  const activeIds = jobs.filter((job) => job.active).map((job) => job.id).join(",");
  useEffect(() => {
    if (!pageKey || !activeIds) return;
    let stopped = false;
    let timer;
    const poll = async () => {
      if (!document.hidden) {
        try {
          const answer = await callApi(pageKey, `flow?job_ids=${encodeURIComponent(activeIds)}`);
          if (stopped) return;
          setError("");
          setJobs((now) =>
            now.map((job) => {
              const news = answer.jobs.find((item) => item.job_id === job.id);
              if (!news) return job;
              const trail = [...job.start, ...news.trail];
              return {
                ...job,
                trail,
                shown: Math.min(job.shown, trail.length - 1),
                active: news.active,
                error: news.error,
              };
            }),
          );
          if (answer.jobs.some((job) => !job.active)) handlers.current.onFinished();
        } catch (problem) {
          if (stopped) return;
          if (problem.status === 403) return handlers.current.onKeyRefused(problem);
          setError(problem.message);
        }
      }
      // Wait for each answer before asking again, so slow answers can't pile up.
      timer = setTimeout(poll, POLL_MS);
    };
    poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [pageKey, activeIds]);

  const behind = jobs.some((job) => job.shown < job.trail.length - 1);
  useEffect(() => {
    if (!behind) return;
    const timer = setInterval(
      () =>
        setJobs((now) =>
          now.map((job) =>
            job.shown < job.trail.length - 1 ? { ...job, shown: job.shown + 1 } : job,
          ),
        ),
      STEP_MS,
    );
    return () => clearInterval(timer);
  }, [behind]);

  useEffect(() => {
    if (!pageKey) setJobs([]);
  }, [pageKey]);

  return { jobs, error, follow, followRunning, clearFinished, isMoving };
}
