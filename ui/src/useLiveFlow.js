import { useCallback, useEffect, useRef, useState } from "react";
import { callApi } from "./api.js";
import * as paths from "./paths.js";

const POLL_MS = 1500;
const STEP_MS = 600; // how long each stage stays on the map, so quick ones can be seen

export function useLiveFlow(pageKey, { onFinished, onKeyRefused }) {
  const [state, setState] = useState(paths.EMPTY);
  const [error, setError] = useState("");
  const handlers = useRef({});
  handlers.current = { onFinished, onKeyRefused };

  const addStarted = useCallback((job) => setState((now) => paths.addStarted(now, job)), []);
  const addNews = useCallback((news) => setState((now) => paths.addNews(now, news)), []);
  const select = useCallback((id) => setState((now) => paths.select(now, id)), []);
  const clear = useCallback(() => setState(paths.clear), []);

  // Running jobs move every few seconds, so ask about them more often than the list.
  const activeIds = paths.idsToAsk(state).join(",");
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
          addNews(answer.jobs);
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
  }, [pageKey, activeIds, addNews]);

  const ticking = paths.needsTick(state);
  useEffect(() => {
    if (!ticking) return;
    const timer = setInterval(() => setState(paths.tick), STEP_MS);
    return () => clearInterval(timer);
  }, [ticking]);

  useEffect(() => {
    if (!pageKey) setState(paths.EMPTY);
  }, [pageKey]);

  return {
    job: paths.shownJob(state),
    selected: state.selected,
    error,
    addStarted,
    addNews,
    select,
    clear,
  };
}
