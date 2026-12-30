import { ARROWS, BOXES, COLOURS, LABELS, MAP } from "./flowMap.js";

const LINES = 3; // how many jobs fit in one box

function Box({ box, jobs }) {
  const lit = jobs.length > 0;
  const middle = box.x + box.w / 2;
  const lines = jobs.length > LINES ? jobs.slice(0, LINES - 1) : jobs;
  return (
    <g>
      <rect
        className={lit ? "flow-box lit" : "flow-box"}
        x={box.x}
        y={box.y}
        width={box.w}
        height={MAP.boxHeight}
        rx="8"
        style={lit ? { stroke: jobs[0].colour, fill: jobs[0].colour } : undefined}
      />
      <text className="flow-name" x={middle} y={box.y + 19}>{box.name}</text>
      <text className="flow-role" x={middle} y={box.y + 34}>{box.role}</text>
      {lines.map((job, index) => {
        const y = box.y + 50 + index * 13;
        return (
          <g key={job.id}>
            <rect x={box.x + 6} y={y - 8} width="8" height="8" rx="2" fill={job.colour} />
            <text className="flow-status" x={box.x + 18} y={y}>{job.number} {job.stage.text}</text>
          </g>
        );
      })}
      {jobs.length > LINES && (
        <text className="flow-status" x={box.x + 18} y={box.y + 50 + (LINES - 1) * 13}>
          and {jobs.length - lines.length} more
        </text>
      )}
    </g>
  );
}

// Jobs that share an arrow take turns along it, as dashes in each job's colour.
function LitArrow({ arrow, jobs }) {
  return jobs.map((job, index) => (
    <path
      key={job.id}
      className="flow-lit-arrow"
      d={arrow.d}
      stroke={job.colour}
      strokeDasharray={`8 ${jobs.length * 12 - 8}`}
      strokeDashoffset={-index * 12}
    />
  ));
}

export default function LiveFlow({ flow, jobName, headingRef }) {
  const jobs = flow.jobs.map((job) => ({
    ...job,
    colour: COLOURS[job.slot],
    number: `#${job.slot + 1}`,
    moving: flow.isMoving(job),
    stage: job.trail[job.shown] ?? { box: null, arrows: [], text: "finding the job", tries: 1 },
  }));
  const inBox = (id) => jobs.filter((job) => job.stage.box === id);
  const onArrow = (id) => jobs.filter((job) => job.moving && job.stage.arrows.includes(id));

  return (
    <section className="card wide" id="live-flow" aria-labelledby="live-flow-title">
      <div className="card-head">
        <h2 id="live-flow-title" ref={headingRef} tabIndex={-1}>Live flow</h2>
        {jobs.some((job) => !job.moving) && (
          <button className="secondary small" onClick={flow.clearFinished}>Clear finished</button>
        )}
      </div>
      <p className="muted">
        This comes from AWS: the Jobs table first, then the job's Step Functions history. It runs
        about 2 seconds behind, and quick steps stay lit a little longer so you can see them.
        Fargate, EC2, the macro and the stock bot show as one long step, and their files are
        saved during it.
      </p>
      {flow.error && <p role="alert" className="error">Couldn't follow the jobs: {flow.error}</p>}
      {jobs.length === 0 ? (
        <p>No jobs to follow yet. Run a job to watch it move through the map.</p>
      ) : (
        <ul className="flow-jobs">
          {jobs.map((job) => (
            <li key={job.id} style={{ borderLeftColor: job.colour }}>
              <strong>{job.number} {jobName(job.message)}</strong>
              <span>
                {job.stage.text}
                {job.stage.tries > 1 && ` (try ${job.stage.tries})`}
                {!job.moving && job.error && <span className="error"> · {job.error}</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="scroll">
        <svg
          className="flow-map"
          viewBox={`0 0 ${MAP.width} ${MAP.height}`}
          role="img"
          aria-label="Map of the AWS services a job moves through. The list above says where each job is."
        >
          <defs>
            <marker id="flow-head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M0 0 L10 5 L0 10 z" />
            </marker>
          </defs>
          {ARROWS.map((arrow) => (
            <g key={arrow.id}>
              <path className="flow-arrow" d={arrow.d} markerEnd="url(#flow-head)" />
              <LitArrow arrow={arrow} jobs={onArrow(arrow.id)} />
            </g>
          ))}
          {LABELS.map(({ text, x, y }) => (
            <text key={text} className="flow-label" x={x} y={y}>{text}</text>
          ))}
          {BOXES.map((box) => <Box key={box.id} box={box} jobs={inBox(box.id)} />)}
        </svg>
      </div>
    </section>
  );
}
