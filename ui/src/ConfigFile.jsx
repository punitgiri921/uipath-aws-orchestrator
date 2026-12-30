import { useRef, useState } from "react";

const MAX_KB = 20; // the API refuses bigger ones too

// Return what is wrong with the settings, or nothing. The API checks them again.
function problemWith(text) {
  let config;
  try {
    config = JSON.parse(text);
  } catch (problem) {
    return `This isn't valid JSON: ${problem.message}.`;
  }
  if (config === null || typeof config !== "object" || Array.isArray(config))
    return "The file must have one JSON object: { ... }.";
  if (!/^https?:\/\//i.test(config.url))
    return 'The file needs a "url" that starts with https:// or http://.';
}

export default function ConfigFile({ value, onChange }) {
  const picker = useRef(null);
  const [error, setError] = useState("");

  const choose = async (file) => {
    if (!file) return;
    if (!/\.json$/i.test(file.name)) return setError("Choose a .json file.");
    if (file.size > MAX_KB * 1024) return setError(`The file is over ${MAX_KB} KB.`);
    const text = await file.text();
    const problem = problemWith(text);
    setError(problem ?? "");
    if (!problem) onChange({ name: file.name, text });
  };

  return (
    <div className="config-file">
      <strong>Stock bot settings</strong>
      <p className="muted">
        {value
          ? `Uses your ${value.name}. It's uploaded when you run the job.`
          : "Uses the built-in config.json. You can upload your own, with all the same settings."}{" "}
        This job doesn't use the input file above.
      </p>
      {error && (
        <p role="alert" className="error">
          {error} {value ? `The job still uses ${value.name}.` : "The job still uses the built-in one."}
        </p>
      )}
      <div className="input-row">
        <button type="button" className="secondary small" onClick={() => picker.current.click()}>
          Upload config.json
        </button>
        {value && (
          <button
            type="button"
            className="secondary small"
            onClick={() => {
              setError("");
              onChange(null);
            }}
          >
            Use the built-in one
          </button>
        )}
      </div>
      <input
        ref={picker}
        type="file"
        accept=".json"
        hidden
        aria-label="Stock bot config file"
        onChange={(event) => {
          choose(event.target.files[0]);
          event.target.value = ""; // so the same file can be chosen again
        }}
      />
    </div>
  );
}
