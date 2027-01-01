import { memo, useMemo, useState } from "react";

import type { PlanBody, RunDetail, RunEvent, RunState, RunUsage } from "../api/types";
import { describeEvent, formatTime } from "../format";

export type NodeStatus = "pending" | "running" | "waiting" | "done" | "revised" | "failed";
type StageId = "planner" | "plan_gate" | "research" | "writer" | "reviewer" | "report_gate";

const STAGES: { id: StageId; state: RunState; title: string; role: string; human?: boolean; step?: string }[] = [
  { id: "planner", state: "PLANNING", title: "Planner", role: "Proposes research tasks and an outline", step: "planner" },
  { id: "plan_gate", state: "AWAITING_PLAN_APPROVAL", title: "Plan approval", role: "A person approves, edits or rejects", human: true },
  { id: "research", state: "RESEARCHING", title: "Researchers", role: "Parallel tasks collect quoted passages", step: "research" },
  { id: "writer", state: "WRITING", title: "Writer", role: "Drafts claims that cite passages", step: "writer" },
  { id: "reviewer", state: "REVIEWING", title: "Reviewer", role: "Checks citations, figures and support", step: "reviewer" },
  { id: "report_gate", state: "AWAITING_REPORT_APPROVAL", title: "Report approval", role: "A person approves, sends back or rejects", human: true },
];

const STATUS_LABELS: Record<NodeStatus, string> = {
  pending: "Pending",
  running: "Running",
  waiting: "Waiting for a person",
  done: "Done",
  revised: "Revised",
  failed: "Stopped",
};

const STAGE_OF_STATE = new Map<string, StageId>(STAGES.map((s) => [s.state, s.id]));
const STOPPED = new Set(["FAILED", "NEEDS_ATTENTION", "CANCELLED", "EXPIRED"]);

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${Math.round(seconds % 60)} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

type StageFacts = { status: NodeStatus; elapsedMs: number; events: RunEvent[] };

/** Status, wall-clock time and timeline events of each stage, from the run's own events:
 *  time spent in a state is the interval between the state changes that enter and leave it. */
export function pipelineFacts(run: RunDetail, events: RunEvent[], now = Date.now()): Record<StageId, StageFacts> {
  const facts = Object.fromEntries(
    STAGES.map((s) => [s.id, { status: "pending" as NodeStatus, elapsedMs: 0, events: [] as RunEvent[] }]),
  ) as Record<StageId, StageFacts>;
  let current: string = "QUEUED";
  let since: number | null = null;
  let stoppedIn: StageId | null = null;
  const visited = new Set<StageId>();
  for (const event of events) {
    const at = Date.parse(event.created_at);
    if (event.type === "state_changed") {
      const from = STAGE_OF_STATE.get(current);
      if (from && since !== null) facts[from].elapsedMs += Math.max(0, at - since);
      const to = String(event.payload.to ?? "");
      if (STOPPED.has(to) && from) stoppedIn = from;
      current = to;
      since = at;
      const entered = STAGE_OF_STATE.get(to);
      if (entered) {
        visited.add(entered);
        facts[entered].events.push(event);
      }
      continue;
    }
    const stage = STAGE_OF_STATE.get(current);
    if (stage) facts[stage].events.push(event);
  }
  const active = STAGE_OF_STATE.get(run.state);
  if (active && since !== null) facts[active].elapsedMs += Math.max(0, now - since);

  const drafts = events.filter((e) => e.type === "report_drafted").length;
  for (const stage of STAGES) {
    const f = facts[stage.id];
    if (stage.id === active) f.status = stage.human ? "waiting" : "running";
    else if (stoppedIn === stage.id && STOPPED.has(run.state)) f.status = "failed";
    else if (visited.has(stage.id)) f.status = "done";
  }
  if (facts.writer.status === "done" && drafts > 1) facts.writer.status = "revised";
  if (run.state === "SUCCEEDED") facts.report_gate.status = "done";
  return facts;
}

type TaskFacts = { id: string; question: string; status: NodeStatus; evidence: number | null };

function researchTasks(plan: PlanBody | undefined, facts: StageFacts): TaskFacts[] {
  const finished = new Map<string, RunEvent>();
  for (const event of facts.events) {
    if (event.type === "task_completed") finished.set(String(event.payload.task_id), event);
  }
  const ids = [...(plan?.tasks.map((t) => t.task_id) ?? []), ...[...finished.keys()].filter((id) => !plan?.tasks.some((t) => t.task_id === id))];
  return ids.map((id) => {
    const done = finished.get(id);
    const question = plan?.tasks.find((t) => t.task_id === id)?.question ?? "Follow-up requested by the reviewer";
    const status: NodeStatus = done
      ? done.payload.stopped
        ? "failed"
        : "done"
      : facts.status === "running"
        ? "running"
        : facts.status === "pending" || facts.status === "waiting"
          ? "pending"
          : facts.status;
    return { id, question, status, evidence: done ? Number(done.payload.evidence ?? 0) : null };
  });
}

/** The run as a graph of agents and human gates, with each node's live status, time,
 *  model usage and its part of the timeline. */
export const RunPipeline = memo(function RunPipeline({
  run,
  events,
  usage,
}: {
  run: RunDetail;
  events: RunEvent[];
  usage?: RunUsage;
}) {
  const facts = useMemo(() => pipelineFacts(run, events), [run, events]);
  const [open, setOpen] = useState<StageId | null>(null);
  const tasks = useMemo(() => researchTasks(run.plan?.body, facts.research), [run.plan?.body, facts.research]);
  const lineFor = (step?: string) => usage?.lines.filter((l) => l.step === step) ?? [];
  const revisions = run.decisions.filter((d) => d.decision === "revise").length;

  return (
    <section className="card pipeline-card" aria-labelledby="pipeline-title">
      <header className="card-header">
        <h2 id="pipeline-title">Agent pipeline</h2>
        <span className="small muted">Select a step to see its part of the timeline</span>
      </header>
      <ol className="pipeline">
        {STAGES.map((stage) => {
          const f = facts[stage.id];
          const lines = lineFor(stage.step);
          const llm = lines.find((l) => l.kind === "llm");
          const search = lines.find((l) => l.kind === "search");
          const tokens = llm ? llm.input_tokens + llm.output_tokens : 0;
          const cost = lines.reduce((sum, l) => sum + Number(l.actual ?? l.estimated ?? 0), 0);
          return (
            <li key={stage.id} className={`pipe-node pipe-${f.status}${stage.human ? " pipe-human" : ""}`}>
              <button
                type="button"
                className="pipe-button"
                aria-expanded={open === stage.id}
                aria-controls="pipeline-detail"
                onClick={() => setOpen(open === stage.id ? null : stage.id)}
              >
                <span className="pipe-head">
                  <span className="pipe-dot" aria-hidden="true" />
                  <strong>{stage.title}</strong>
                </span>
                <span className="pipe-status">{STATUS_LABELS[f.status]}</span>
                <span className="pipe-role small muted">{stage.role}</span>
                <span className="pipe-metrics small">
                  {f.elapsedMs > 0 && <span>{stage.human ? "waited " : ""}{formatDuration(f.elapsedMs)}</span>}
                  {llm && <span>{llm.calls} model call{llm.calls === 1 ? "" : "s"}</span>}
                  {tokens > 0 && <span>{tokens.toLocaleString()} tokens</span>}
                  {llm?.latency_ms ? <span>model {formatDuration(llm.latency_ms)}</span> : null}
                  {search && <span>{search.calls} search{search.calls === 1 ? "" : "es"}</span>}
                  {cost > 0 && <span title="Estimated until reconciled with the provider">${cost.toFixed(4)}</span>}
                  {stage.id === "report_gate" && revisions > 0 && (
                    <span>{revisions} revision request{revisions === 1 ? "" : "s"}</span>
                  )}
                </span>
              </button>
              {stage.id === "research" && tasks.length > 0 && (
                <ul className="pipe-tasks" aria-label="Research tasks">
                  {tasks.map((task) => (
                    <li key={task.id} className={`pipe-task pipe-${task.status}`} title={task.question}>
                      <code>{task.id}</code> {STATUS_LABELS[task.status]}
                      {task.evidence !== null && <span className="muted"> · {task.evidence} passages</span>}
                    </li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
      </ol>
      {open && (
        <div id="pipeline-detail" className="pipe-detail" role="region" aria-label={`${STAGES.find((s) => s.id === open)?.title} log`}>
          {facts[open].events.length === 0 ? (
            <p className="small muted">Nothing recorded for this step yet.</p>
          ) : (
            <ol className="timeline">
              {facts[open].events.map((event) => (
                <li key={event.id} className={`event event-${event.type}`}>
                  <time dateTime={event.created_at}>{formatTime(event.created_at)}</time>
                  <span>{describeEvent(event)}</span>
                </li>
              ))}
            </ol>
          )}
          <p className="small muted">
            Steps record what they did, not the model's private reasoning: prompts and raw outputs are not stored.
          </p>
        </div>
      )}
    </section>
  );
});
