import { useRef, useState } from "react";

const MAX_MB = 5; // the upload link refuses bigger files too

export default function InputFile({ inputs, value, onChange, onUpload }) {
  const picker = useRef(null);
  const [state, setState] = useState({ text: "", bad: false });
  const [uploading, setUploading] = useState(false);

  const upload = async (file) => {
    if (!file) return;
    if (!/\.xls[xm]$/i.test(file.name))
      return setState({ text: "Choose an .xlsx or .xlsm file.", bad: true });
    if (file.size > MAX_MB * 1024 * 1024)
      return setState({ text: `The file is over ${MAX_MB} MB.`, bad: true });
    const name = file.name.replace(/\.xls[xm]$/i, (ending) => ending.toLowerCase());
    if (name.toLowerCase() === inputs.default)
      return setState({
        text: `${inputs.default} is the sample file. Rename your file, then upload it.`,
        bad: true,
      });
    if (inputs.files.includes(name) && !window.confirm(`${name} is already there. Replace it?`))
      return;
    setUploading(true);
    setState({ text: `Uploading ${name}…`, bad: false });
    try {
      await onUpload(file, name);
      setState({ text: `${name} is uploaded and selected.`, bad: false });
    } catch (problem) {
      setState({ text: problem.message, bad: true });
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="input-file">
      <label htmlFor="input-file">Input file</label>
      <div className="input-row">
        <select id="input-file" value={value} onChange={(event) => onChange(event.target.value)}>
          {inputs.files.map((name) => (
            <option key={name} value={name}>
              {name === inputs.default ? `${name} (sample)` : name}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="secondary"
          disabled={uploading}
          onClick={() => picker.current.click()}
        >
          Upload
        </button>
        <input
          ref={picker}
          type="file"
          accept=".xlsx,.xlsm"
          hidden
          onChange={(event) => {
            upload(event.target.files[0]);
            event.target.value = ""; // so the same file can be chosen again
          }}
        />
      </div>
      <p role="status" className={state.bad ? "error" : "muted"}>
        {state.text ||
          "Excel (.xlsx or .xlsm). format-table-zip, Fargate and EC2 need the columns Order ID, " +
            "Product, Status and Value."}
      </p>
    </div>
  );
}
