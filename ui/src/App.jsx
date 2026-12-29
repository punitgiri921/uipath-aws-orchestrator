import { useCallback, useEffect, useState } from "react";
import { callApi } from "./api.js";

const JOB_TYPES = [
  { id: "lambda-1", name: "Lambda 1", about: "Says hello from Lambda 1" },
  { id: "lambda-2", name: "Lambda 2", about: "Says hello from Lambda 2" },
  { id: "format-orders", name: "Lambda 3", about: "Formats the orders table in Excel" },
  { id: "sales-chart", name: "Fargate", about: "Draws the sales by product chart" },
  { id: "pivot-summary", name: "EC2", about: "Builds the pivot summary sheet" },
];
const REFRESH_MS = 5000;
const KEY_NAME = "orchestrator.pageKey";

function jobName(message) {
  const type = JOB_TYPES.find(({ id }) => message === `job:${id}`);
  return type ? `${type.name}: ${type.about}` : message;
}

function KeyForm({ onSave, error }) {
  const [value, setValue] = useState("");
  return (
    <main className="narrow">
      <h1>Job orchestrator</h1>
      <form
        className="card"
        onSubmit={(event) => {
          event.preventDefault();
          onSave(value.trim());
        }}
      >
        <label htmlFor="key">Page key</label>
        <p className="muted">
          Running jobs costs money, so the API only answers people who have the key.
          This browser remembers it.
        </p>
        <input
          id="key"
          type="password"
          autoComplete="off"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          required
        />
        {error && <p role="alert" className="error">{error}</p>}
        <button>Open</button>
      </form>
    </main>
  );
}

function RunForm({ onRun, busy }) {
  const [type, setType] = useState(JOB_TYPES[0].id);
  return (
    <form
      className="card"
      onSubmit={(event) => {
        event.preventDefault();
        onRun(type);
      }}
    >
      <h2>Run a job</h2>
      <fieldset>
        <legend className="muted">Choose a job type</legend>
        {JOB_TYPES.map(({ id, name, about }) => (
          <label key={id} className={type === id ? "choice chosen" : "choice"}>
            <input
              type="radio"
              name="type"
              checked={type === id}
              onChange={() => setType(id)}
            />
            <span>
              <strong>{name}</strong>
              <span className="muted">{about}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <button disabled={busy}>Run job</button>
    </form>
  );
}

function DeadLetters({ jobs, onRetry, busy }) {
  return (
    <section className="card">
      <h2>Dead-letter queue ({jobs.length})</h2>
      {jobs.length === 0 && <p className="muted">No failed jobs.</p>}
      <ul>
        {jobs.map((job) => (
          <li key={job.job_id}>
            <div>
              <strong>{jobName(job.message)}</strong>
              <span className="muted">
                {job.error} · {new Date(job.updated_at).toLocaleString()}
              </span>
            </div>
            <button className="secondary" disabled={busy} onClick={() => onRetry(job.job_id)}>
              Retry
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Downloads({ files }) {
  if (!files?.length) return "–";
  return (
    <div className="downloads">
      {files.map(({ name, url }) => (
        <a key={name} className="button secondary" href={url} download>
          Download {name}
        </a>
      ))}
    </div>
  );
}

function JobsList({ jobs }) {
  return (
    <section className="card wide">
      <h2>Jobs</h2>
      {jobs.length === 0 ? (
        <p className="muted">No jobs yet.</p>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Job</th>
                <th>Status</th>
                <th>Updated</th>
                <th>Output in S3</th>
                <th>Files</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={job.job_id}>
                  <td>{jobName(job.message)}</td>
                  <td>
                    <span className={`status ${job.status.replace(" ", "-")}`}>{job.status}</span>
                  </td>
                  <td className="nowrap">{new Date(job.updated_at).toLocaleString()}</td>
                  <td>{job.output ? <code>{job.output}</code> : "–"}</td>
                  <td><Downloads files={job.files} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export default function App() {
  const [pageKey, setPageKey] = useState(() => localStorage.getItem(KEY_NAME) || "");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const saveKey = (key) => {
    localStorage.setItem(KEY_NAME, key);
    setError("");
    setPageKey(key);
  };

  const forgetKey = useCallback((reason) => {
    localStorage.removeItem(KEY_NAME);
    setData(null);
    setNotice("");
    setError(reason);
    setPageKey("");
  }, []);

  const showError = useCallback(
    (problem) => {
      if (problem.status === 403) forgetKey(problem.message);
      else setError(problem.message);
    },
    [forgetKey],
  );

  const refresh = useCallback(async () => {
    try {
      setData(await callApi(pageKey, "jobs"));
      setError("");
    } catch (problem) {
      showError(problem);
    }
  }, [pageKey, showError]);

  useEffect(() => {
    if (!pageKey) return;
    refresh();
    // Don't keep asking while the tab is in the background.
    const timer = setInterval(() => document.hidden || refresh(), REFRESH_MS);
    // Download links stop working after a few minutes, so get new ones on return.
    const onReturn = () => document.hidden || refresh();
    document.addEventListener("visibilitychange", onReturn);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onReturn);
    };
  }, [pageKey, refresh]);

  const send = async (path, body, done) => {
    setBusy(true);
    setNotice("");
    try {
      await callApi(pageKey, path, body);
      setNotice(done);
      await refresh();
    } catch (problem) {
      if (problem.status === 403) forgetKey(problem.message);
      else setNotice(problem.message);
    } finally {
      setBusy(false);
    }
  };

  if (!pageKey) return <KeyForm onSave={saveKey} error={error} />;

  return (
    <main>
      <header>
        <h1>Job orchestrator</h1>
        <button className="secondary" onClick={() => forgetKey("")}>Forget key</button>
      </header>
      <p role="status" className="notice">{notice}</p>
      {error && <p role="alert" className="error">Couldn't refresh the jobs: {error}</p>}
      <div className="grid">
        <RunForm
          busy={busy}
          onRun={(type) => send("run", { job_type: type }, "Job added to the work queue.")}
        />
        {data ? (
          <DeadLetters
            jobs={data.dead_letters}
            busy={busy}
            onRetry={(id) => send("retry", { job_id: id }, "Job moved back to the work queue.")}
          />
        ) : (
          <p className="muted">Loading jobs…</p>
        )}
        {data && <JobsList jobs={data.jobs} />}
      </div>
    </main>
  );
}
