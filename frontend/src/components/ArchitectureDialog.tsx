import { Dialog } from "./Dialog";

const FLOW: { state: string; label: string; who: "agent" | "person" | "system" }[] = [
  { state: "QUEUED", label: "Queued", who: "system" },
  { state: "PLANNING", label: "Planner", who: "agent" },
  { state: "AWAITING_PLAN_APPROVAL", label: "Plan approval", who: "person" },
  { state: "RESEARCHING", label: "Researchers (parallel)", who: "agent" },
  { state: "WRITING", label: "Writer", who: "agent" },
  { state: "REVIEWING", label: "Reviewer", who: "agent" },
  { state: "AWAITING_REPORT_APPROVAL", label: "Report approval", who: "person" },
  { state: "SUCCEEDED", label: "Approved", who: "system" },
];

const LOOPS = [
  ["Plan rejected", "back to the planner with the person's comment; a new plan version"],
  ["Review: revise", "back to the writer with the findings (at most 2 review rounds)"],
  ["Review: insufficient evidence", "follow-up research tasks, then the writer again"],
  ["Report: revision requested", "back to the writer with the person's instructions (at most 2 per run)"],
  ["Report rejected, or review rounds exhausted", "Needs attention; never exportable as approved"],
  ["A step fails", "Failed; Retry resumes from the last checkpoint, finished research tasks are kept"],
] as const;

const ROLES: { action: string; admin: boolean; analyst: boolean; reviewer: boolean }[] = [
  { action: "Read runs, reports and evidence", admin: true, analyst: true, reviewer: true },
  { action: "Write briefs, upload documents", admin: true, analyst: true, reviewer: false },
  { action: "Approve or reject plans", admin: true, analyst: true, reviewer: false },
  { action: "Approve, send back or reject reports", admin: true, analyst: false, reviewer: true },
  { action: "Cancel and retry runs, see usage", admin: true, analyst: true, reviewer: false },
  { action: "Members, invitations, AI engine, activity log, deletion", admin: true, analyst: false, reviewer: false },
];

const GUARANTEES = [
  ["Durable progress", "Workflow state is checkpointed in PostgreSQL (LangGraph). A restarted worker or a page refresh resumes from the last checkpoint; the timeline replays over server-sent events."],
  ["Exactly one worker per run", "Jobs are leased with a fencing token; a worker whose lease expired cannot commit."],
  ["Idempotent steps", "Versions, evidence and reviews use deterministic keys, so a re-executed step never duplicates or re-bills."],
  ["Decisions bind to content", "An approval names the exact version and its SHA-256 digest; an edited or newer artifact needs a new decision."],
  ["Citations checked in code", "Every cited passage must belong to the run; figures in claims are compared with the cited text."],
  ["Bounded cost", "Each model and search call reserves budget before it runs; a run stops at its budget."],
  ["Model resilience", "Rate limits, overload and timeouts rotate to the next Gemini model; a step falls back to the built-in agent, labelled, rather than failing the run."],
  ["Workspace isolation", "Every query is scoped to a workspace the caller belongs to; anything else answers 404. The activity log is append-only."],
] as const;

const tick = (yes: boolean) => (yes ? "✓" : "-");

/** How the system works, for reviewers and examiners: the workflow, roles and guarantees. */
export function ArchitectureDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Architecture" onClose={onClose} wide>
      <div className="stack architecture">
        <section>
          <h3>Controlled research workflow</h3>
          <p className="small muted">
            A LangGraph state machine in a background worker. Agents propose; people decide at the two gates.
          </p>
          <ol className="arch-flow">
            {FLOW.map((node) => (
              <li key={node.state} className={`arch-node arch-${node.who}`}>
                <strong>{node.label}</strong>
                <code className="small">{node.state}</code>
              </li>
            ))}
          </ol>
          <ul className="arch-loops small">
            {LOOPS.map(([when, then]) => (
              <li key={when}>
                <strong>{when}:</strong> {then}
              </li>
            ))}
          </ul>
        </section>
        <section>
          <h3>Roles in a workspace</h3>
          <div className="table-wrap">
            <table className="table compact">
              <thead>
                <tr>
                  <th scope="col">Action</th>
                  <th scope="col">Admin</th>
                  <th scope="col">Analyst</th>
                  <th scope="col">Reviewer</th>
                </tr>
              </thead>
              <tbody>
                {ROLES.map((row) => (
                  <tr key={row.action}>
                    <td>{row.action}</td>
                    <td>{tick(row.admin)}</td>
                    <td>{tick(row.analyst)}</td>
                    <td>{tick(row.reviewer)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="small muted">
            Platform admins (configured by email) manage who may sign in and see deployment-wide metadata, but a
            workspace's content only where they are members. Everyone gets a personal workspace at first sign-in.
          </p>
        </section>
        <section>
          <h3>Reliability guarantees</h3>
          <dl className="arch-guarantees">
            {GUARANTEES.map(([title, text]) => (
              <div key={title}>
                <dt>{title}</dt>
                <dd className="small">{text}</dd>
              </div>
            ))}
          </dl>
          <p className="small muted">
            Design decisions are recorded as ADRs in <code>docs/decisions</code>.
          </p>
        </section>
      </div>
    </Dialog>
  );
}
