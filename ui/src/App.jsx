import { useCallback, useEffect, useRef, useState } from "react";
import { callApi, uploadInput } from "./api.js";
import ConfigFile from "./ConfigFile.jsx";
import InputFile from "./InputFile.jsx";
import LiveFlow from "./LiveFlow.jsx";
import { useLiveFlow } from "./useLiveFlow.js";

const JOB_TYPES = [
  { id: "hello-one-zip", name: "hello-one-zip", about: "Says hello" },
  { id: "hello-two-zip", name: "hello-two-zip", about: "Says hello too" },
  { id: "format-orders", name: "format-table-zip", about: "Formats the orders table in Excel" },
  { id: "sales-chart", name: "Fargate", about: "Draws the sales by product chart" },
  { id: "pivot-summary", name: "EC2", about: "Builds the pivot summary sheet" },
  { id: "stock-bot", name: "stock-bot-container", about: "Reads prices from a stock practice page" },
];
const STOCK_BOT = "stock-bot"; // the one job type that reads settings, not the input file
const MACRO_JOB = {
  id: "run-macro",
  name: "run-macro-container",
  about: "Runs the Excel macro btn_run_macro",
};
// Jobs from before V2.5 have these types.
const OLD_TYPES = { "job:lambda-1": "job:hello-one-zip", "job:lambda-2": "job:hello-two-zip" };
const PAGE_SIZES = [5, 10, 20, 50]; // the API accepts these sizes only
const REFRESH_MS = 5000;
const KEY_NAME = "orchestrator.pageKey";
const SAMPLE_ONLY = { files: ["orders.xlsx"], default: "orders.xlsx" };

function jobName(message) {
  const now = OLD_TYPES[message] ?? message;
  const type = [...JOB_TYPES, MACRO_JOB].find(({ id }) => now === `job:${id}`);
  return type ? `${type.name}: ${type.about}` : message;
}

function inputText(job) {
  if (job.message !== `job:${STOCK_BOT}`)
    return job.input_key && `Input: ${job.input_key.replace("input/", "")}`;
  const own = job.input_key?.endsWith(".json");
  return `Config: ${own ? job.input_key.split("/").pop() : "built-in"}`;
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

function RunForm({ onRun, busy, inputs, onUpload }) {
  const [type, setType] = useState(JOB_TYPES[0].id);
  const [file, setFile] = useState(inputs.default);
  const [config, setConfig] = useState(null); // the stock bot's own settings
  const canHaveMacro = file.endsWith(".xlsm");
  return (
    <form
      className="card"
      onSubmit={(event) => {
        event.preventDefault();
        onRun(
          type === STOCK_BOT
            ? { job_type: type, ...(config && { config: config.text }) }
            : { job_type: type, input_file: file },
        );
      }}
    >
      <h2>Run a job</h2>
      <InputFile
        inputs={inputs}
        value={file}
        onChange={setFile}
        onUpload={async (chosen, name) => setFile(await onUpload(chosen, name))}
      />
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
      {type === STOCK_BOT && <ConfigFile value={config} onChange={setConfig} />}
      <button disabled={busy}>Run job</button>
      <section className="macro">
        <h3>Excel macro</h3>
        <p className="muted">
          {canHaveMacro
            ? `Runs the macro btn_run_macro in ${file} with LibreOffice, not Excel.`
            : "Upload or choose an .xlsm file above. This runs its macro btn_run_macro."}
        </p>
        <button
          type="button"
          disabled={busy || !canHaveMacro}
          onClick={() => onRun({ job_type: MACRO_JOB.id, input_file: file })}
        >
          Run macro
        </button>
      </section>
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
            <button className="secondary" disabled={busy} onClick={() => onRetry(job)}>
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

function Paging({ data, view, onView }) {
  const pages = Math.max(1, Math.ceil(data.total / view.size));
  const page = Math.min(view.page, pages); // jobs can't be on a page past the end
  const first = (data.page - 1) * data.page_size + 1;
  return (
    <div className="paging">
      <label>
        Jobs per page{" "}
        <select
          value={view.size}
          onChange={(event) => onView({ page: 1, size: Number(event.target.value) })}
        >
          {PAGE_SIZES.map((size) => <option key={size}>{size}</option>)}
        </select>
      </label>
      <span className="muted">
        Showing {first}–{first + data.jobs.length - 1} of {data.total}
      </span>
      <div className="paging-buttons">
        <button
          className="secondary small"
          disabled={page === 1}
          onClick={() => onView({ ...view, page: page - 1 })}
        >
          Previous
        </button>
        <span className="muted">Page {page} of {pages}</span>
        <button
          className="secondary small"
          disabled={page === pages}
          onClick={() => onView({ ...view, page: page + 1 })}
        >
          Next
        </button>
      </div>
    </div>
  );
}

function JobsList({ data, view, onView, onMap, onSelect }) {
  const [open, setOpen] = useState(true);
  const { jobs, total } = data;
  return (
    <details
      className="card wide"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary><h2>Jobs ({total})</h2></summary>
      {total === 0 ? (
        <p className="muted">No jobs yet.</p>
      ) : (
        <>
          <Paging data={data} view={view} onView={onView} />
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
                  <tr
                    key={job.job_id}
                    className={job.job_id === onMap ? "job-row on-map" : "job-row"}
                    onClick={(event) => event.target.closest("a") || onSelect(job.job_id)}
                  >
                    <td>
                      <button className="link" aria-label={`Show on the map: ${jobName(job.message)}`}>
                        {jobName(job.message)}
                      </button>
                      <div className="muted">{inputText(job)}</div>
                    </td>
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
        </>
      )}
    </details>
  );
}

export default function App() {
  const [pageKey, setPageKey] = useState(() => localStorage.getItem(KEY_NAME) || "");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [inputs, setInputs] = useState(SAMPLE_ONLY);
  const [view, setView] = useState({ page: 1, size: 10 }); // the part of the jobs list to show
  const latestView = useRef(view);
  latestView.current = view;
  const flowHeading = useRef(null);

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

  const refreshRef = useRef(() => {});
  const flow = useLiveFlow(pageKey, {
    onFinished: () => refreshRef.current(),
    onKeyRefused: showError,
  });
  const { addNews } = flow;

  const refresh = useCallback(async () => {
    try {
      const answer = await callApi(pageKey, `jobs?page=${view.page}&page_size=${view.size}`);
      if (latestView.current !== view) return; // another page was chosen in the meantime
      setData(answer);
      addNews(answer.paths);
      setError("");
    } catch (problem) {
      showError(problem);
    }
  }, [pageKey, view, showError, addNews]);
  refreshRef.current = refresh;

  const loadInputs = useCallback(async () => {
    try {
      setInputs(await callApi(pageKey, "inputs"));
    } catch (problem) {
      if (problem.status === 403) showError(problem);
      else setNotice(`Couldn't list the input files: ${problem.message}`);
    }
  }, [pageKey, showError]);

  useEffect(() => {
    if (pageKey) loadInputs();
  }, [pageKey, loadInputs]);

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

  const upload = async (file, name) => {
    await uploadInput(pageKey, file, name);
    await loadInputs();
    return name;
  };

  const send = async (path, body, message, done) => {
    setBusy(true);
    setNotice("");
    try {
      const { job_id: id } = await callApi(pageKey, path, body);
      setNotice(flow.selected ? `${done} The map stays on the job you chose.` : done);
      flow.addStarted({ id, message });
      if (!flow.selected) {
        const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
        flowHeading.current?.focus({ preventScroll: true });
        flowHeading.current?.scrollIntoView({ behavior: calm ? "auto" : "smooth" });
      }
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
          inputs={inputs}
          onUpload={upload}
          onRun={(body) =>
            send("run", body, `job:${body.job_type}`, "Job added to the work queue.")
          }
        />
        {data ? (
          <DeadLetters
            jobs={data.dead_letters}
            busy={busy}
            onRetry={(job) =>
              send(
                "retry",
                { job_id: job.job_id },
                job.message,
                "Job moved back to the work queue.",
              )
            }
          />
        ) : (
          <p className="muted">Loading jobs…</p>
        )}
        <LiveFlow flow={flow} jobName={jobName} headingRef={flowHeading} />
        {data && (
          <JobsList
            data={data}
            view={view}
            onView={setView}
            onMap={flow.job?.id}
            onSelect={flow.select}
          />
        )}
      </div>
    </main>
  );
}
