import { ARROWS, BOXES, MAP } from "./flowMap.js";
import { isMoving, litParts } from "./paths.js";

function Box({ box, lit }) {
  const middle = box.x + box.w / 2;
  return (
    <g>
      <rect
        className={`flow-box ${lit?.state ?? ""}`}
        x={box.x}
        y={box.y}
        width={box.w}
        height={MAP.boxHeight}
        rx="8"
      />
      <text className="flow-name" x={middle} y={box.y + 20}>{box.name}</text>
      <text className="flow-role" x={middle} y={box.y + 36}>{box.role}</text>
      {lit && <text className="flow-status" x={middle} y={box.y + 54}>{lit.text}</text>}
    </g>
  );
}

function shorten(text) {
  return text.length > 24 ? `${text.slice(0, 23)}…` : text;
}

function Arrow({ arrow, lit, message }) {
  const { d, label, x, y, middle, end } = arrow;
  const between = middle ? 23 : 15; // these labels have the arrow between their lines
  return (
    <g className={`flow-arrow ${lit ?? ""}`}>
      <path d={d} markerEnd={`url(#flow-head-${lit ?? "plain"})`} />
      {label.map((line, index) => (
        <text
          key={line}
          x={x}
          y={y + index * between}
          textAnchor={middle ? "middle" : end ? "end" : "start"}
        >
          {lit && line === "job:<type>" ? shorten(message) : line}
        </text>
      ))}
    </g>
  );
}

export default function LiveFlow({ flow, jobName, headingRef }) {
  const { job, selected } = flow;
  const lit = litParts(job);
  const stage = job?.trail[job.shown];
  return (
    <section className="card wide" id="live-flow" aria-labelledby="live-flow-title">
      <div className="card-head">
        <h2 id="live-flow-title" ref={headingRef} tabIndex={-1}>Live flow</h2>
        {(job || selected) && (
          <button className="secondary small" onClick={flow.clear}>
            {selected ? "Clear selection" : "Clear map"}
          </button>
        )}
      </div>
      <p className="muted">
        The map shows one job's path and what each step passes to the next. It follows the newest
        running job. Click a job in the list below to see that job instead. It runs about 2 seconds
        behind AWS.
      </p>
      {flow.error && <p role="alert" className="error">Couldn't follow the jobs: {flow.error}</p>}
      {job ? (
        <div className="flow-job">
          <strong>{jobName(job.message)}</strong>
          <span>
            {stage.text}
            {stage.tries > 1 && ` (${stage.tries} tries)`}
            {!isMoving(job) && job.error && <span className="error"> · {job.error}</span>}
          </span>
          <span className="muted">
            {selected ? "You chose this job, so the map stays on it." : "Following the newest running job."}{" "}
            Job ID: {job.id}
          </span>
        </div>
      ) : (
        <p>
          {selected
            ? "Waiting for this job's path from AWS."
            : "No job to follow. Run one, or click a job in the list below to see its path."}
        </p>
      )}
      <div className="scroll">
        <svg
          className="flow-map"
          viewBox={`0 0 ${MAP.width} ${MAP.height}`}
          role="img"
          aria-label="Map of the AWS services a job moves through. The text above says where the job is."
        >
          <defs>
            {["plain", "passed", "now", "failed"].map((state) => (
              <marker
                key={state}
                id={`flow-head-${state}`}
                className={state}
                viewBox="0 0 10 10"
                refX="9"
                refY="5"
                markerWidth="8"
                markerHeight="8"
                markerUnits="userSpaceOnUse"
                orient="auto"
              >
                <path d="M0 0 L10 5 L0 10 z" />
              </marker>
            ))}
          </defs>
          {ARROWS.map((arrow) => (
            <Arrow key={arrow.id} arrow={arrow} lit={lit.arrows[arrow.id]} message={job?.message} />
          ))}
          {BOXES.map((box) => <Box key={box.id} box={box} lit={lit.boxes[box.id]} />)}
        </svg>
      </div>
    </section>
  );
}
