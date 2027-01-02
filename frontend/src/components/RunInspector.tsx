import { memo, useMemo, useRef, useState } from "react";

import { useRunInspector } from "../api/hooks";
import type { AnchorChange, RunInspector as Inspector } from "../api/types";
import { REVIEW_OUTCOMES, SEVERITY_TONES, STATE_LABELS, formatTime } from "../format";
import { diffLines } from "../lib/diff";
import { formatDuration } from "./RunPipeline";
import { Badge, EmptyState, ErrorBanner } from "./ui";

type View = "fidelity" | "trace" | "critic" | "budgets";

const VIEWS: { id: View; label: string }[] = [
  { id: "fidelity", label: "Fidelity" },
  { id: "trace", label: "Execution trace" },
  { id: "critic", label: "Critic" },
  { id: "budgets", label: "Budgets" },
];

const percent = (value: number | null) => (value === null ? "n/a" : `${Math.round(value * 100)}%`);
const money = (value: string | null) => (value === null ? "-" : `$${Number(value).toFixed(4)}`);
const scoreTone = (score: number) => (score >= 85 ? "success" : score >= 60 ? "warning" : "danger");

/** How the run got where it is (ADR 0035): fidelity of each report version and what changed
 *  between them, the execution trace, the critic's reasons and every bounded loop's budget. */
export const RunInspector = memo(function RunInspector({ runId }: { runId: string }) {
  const inspector = useRunInspector(runId);
  const [view, setView] = useState<View>("fidelity");
  const [selectedPair, setSelectedPair] = useState<number | null>(null);

  const data = inspector.data;
  const pair =
    data && data.diffs.length > 0
      ? selectedPair !== null && selectedPair >= 0 && selectedPair < data.diffs.length
        ? selectedPair
        : data.diffs.length - 1
      : 0;
  const diff = data?.diffs[pair];
  const before = data?.versions.find((v) => v.version === diff?.from_version);
  const after = data?.versions.find((v) => v.version === diff?.to_version);
  const beforeText = useStableLines(before?.text);
  const afterText = useStableLines(after?.text);
  // Hoisted above the tab conditional so switching away from Fidelity and back never recomputes large diffs.
  const rows = useMemo(
    () => (beforeText && afterText ? diffLines(beforeText, afterText) : []),
    [beforeText, afterText],
  );

  if (inspector.isPending) return <InspectorSkeleton />;
  if (inspector.isError) return <ErrorBanner error={inspector.error} title="Could not load the inspector" />;
  const resolved = inspector.data;

  return (
    <section className="card inspector" aria-labelledby="inspector-title" data-testid="run-inspector">
      <header className="card-header">
        <h2 id="inspector-title">Run inspector</h2>
        <div className="seg" role="tablist" aria-label="Inspector views">
          {VIEWS.map((v) => (
            <button
              key={v.id}
              type="button"
              role="tab"
              aria-selected={view === v.id}
              className={view === v.id ? "seg-btn active" : "seg-btn"}
              onClick={() => setView(v.id)}
            >
              {v.label}
            </button>
          ))}
        </div>
      </header>
      {view === "fidelity" && (
        <FidelityView
          data={resolved}
          pair={pair}
          onSelectPair={setSelectedPair}
          diff={diff}
          before={before}
          after={after}
          rows={rows}
        />
      )}
      {view === "trace" && <TraceView data={resolved} />}
      {view === "critic" && <CriticView data={resolved} />}
      {view === "budgets" && <BudgetsView data={resolved} />}
    </section>
  );
});

function InspectorSkeleton() {
  return (
    <section className="card inspector" aria-busy="true" aria-label="Loading the run inspector">
      <div className="skeleton skeleton-title" />
      <div className="skeleton skeleton-line" />
      <div className="skeleton skeleton-line short" />
      <div className="skeleton skeleton-block" />
    </section>
  );
}

function useStableLines(lines: string[] | undefined): string[] | undefined {
  const ref = useRef<string[] | undefined>(undefined);
  if (!lines) return undefined;
  const prev = ref.current;
  if (prev && prev.length === lines.length && prev.every((line, i) => line === lines[i])) {
    return prev;
  }
  ref.current = lines;
  return lines;
}

function FidelityView({
  data,
  pair,
  onSelectPair,
  diff,
  before,
  after,
  rows,
}: {
  data: Inspector;
  pair: number;
  onSelectPair: (pair: number) => void;
  diff: Inspector["diffs"][number] | undefined;
  before: Inspector["versions"][number] | undefined;
  after: Inspector["versions"][number] | undefined;
  rows: ReturnType<typeof diffLines>;
}) {
  const versions = data.versions;

  if (versions.length === 0) {
    return (
      <EmptyState title="No report yet">
        <p className="muted small">Fidelity is measured on each report version once the writer has drafted one.</p>
      </EmptyState>
    );
  }
  return (
    <div className="stack">
      <div className="score-row" aria-label="Report versions">
        {versions.map((v) => (
          <div key={v.version} className="score-card" data-testid={`fidelity-v${v.version}`}>
            <div className="row between">
              <strong>Version {v.version}</strong>
              <Badge tone={scoreTone(v.score)}>{v.score}/100</Badge>
            </div>
            <dl className="facts small">
              <dt>Citations resolve</dt>
              <dd>{percent(v.citation_validity)}</dd>
              <dt>Figures in cited passages</dt>
              <dd>{percent(v.numeric_fidelity)}</dd>
              <dt>Lexical support</dt>
              <dd>{percent(v.lexical_support)}</dd>
              {v.source_overlap_pct != null && (
                <>
                  <dt>Extractive overlap</dt>
                  <dd>{v.source_overlap_pct.toFixed(1)}%</dd>
                </>
              )}
              {v.uniformity_risk_pct != null && (
                <>
                  <dt>Uniformity risk</dt>
                  <dd>{v.uniformity_risk_pct.toFixed(1)}%</dd>
                </>
              )}
              <dt>Findings</dt>
              <dd>
                {Object.keys(v.findings).length === 0
                  ? "none"
                  : Object.entries(v.findings)
                      .map(([severity, n]) => `${n} ${severity}`)
                      .join(", ")}
              </dd>
              <dt>Review</dt>
              <dd>{v.review_outcome ? (REVIEW_OUTCOMES[v.review_outcome] ?? v.review_outcome) : "not reviewed"}</dd>
            </dl>
          </div>
        ))}
      </div>
      <p className="small muted">
        Scores come from deterministic checks only (citations resolve, every stated figure appears in a cited passage,
        claims share words with their passages) less 10 per blocker and 5 per major finding. They measure support, not
        truth.
      </p>

      {diff && before && after ? (
        <div className="stack">
          <div className="row wrap between">
            <h3>
              Version {diff.from_version} → {diff.to_version}
            </h3>
            {data.diffs.length > 1 && (
              <label className="small">
                Compare{" "}
                <select value={pair} onChange={(event) => onSelectPair(Number(event.target.value))}>
                  {data.diffs.map((d, i) => (
                    <option key={`${d.from_version}-${d.to_version}`} value={i}>
                      v{d.from_version} → v{d.to_version}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
          <div
            className={`banner ${diff.unrequested_removals > 0 ? "banner-warning" : "banner-success"}`}
            role="status"
            data-testid="anchor-summary"
          >
            <strong>
              Anchors preserved {diff.preserved}/{diff.total_before} ({percent(diff.preservation)}).
            </strong>{" "}
            {diff.removed.length} removed, {diff.added.length} added
            {diff.unrequested_removals > 0
              ? `; ${diff.unrequested_removals} removal(s) nobody asked for: check them before approving.`
              : diff.removed.length > 0
                ? "; every removal was asked for by a review finding or a revision request."
                : "."}
          </div>
          {(diff.removed.length > 0 || diff.added.length > 0) && (
            <div className="anchor-lists">
              <AnchorList title="Removed" items={diff.removed} removed />
              <AnchorList title="Added" items={diff.added} />
            </div>
          )}
          <div
            className="diff-scroll"
            tabIndex={0}
            role="region"
            aria-label={`Side-by-side changes, version ${diff.from_version} to ${diff.to_version}`}
          >
            <table className="diff" aria-label={`Changes from version ${diff.from_version} to ${diff.to_version}`}>
              <thead>
                <tr>
                  <th scope="col">Version {diff.from_version}</th>
                  <th scope="col">Version {diff.to_version}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row, i) => (
                  <tr key={i} className={`diff-${row.kind}`}>
                    <td>{row.left ?? ""}</td>
                    <td>{row.right ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <p className="small muted">One version so far: a comparison appears when the writer revises the report.</p>
      )}
    </div>
  );
}

function AnchorList({ title, items, removed = false }: { title: string; items: AnchorChange[]; removed?: boolean }) {
  if (items.length === 0) return null;
  return (
    <div>
      <h4 className="small">{title}</h4>
      <ul className="chips">
        {items.map((a) => (
          <li
            key={`${a.kind}-${a.value}`}
            className={`chip ${removed ? (a.requested ? "chip-ok" : "chip-warn") : ""}`}
            title={`${a.kind} in ${a.claim_ids.join(", ")}`}
          >
            <span className="muted">{a.kind}</span> {a.value}
            {removed && <span className="muted"> · {a.requested_by ?? "not requested"}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

function TraceView({ data }: { data: Inspector }) {
  const states = Object.entries(data.state_durations_ms);
  return (
    <div className="stack">
      <div>
        <h3>Time in each state</h3>
        {states.length === 0 ? (
          <p className="small muted">The run has not started yet.</p>
        ) : (
          <table className="table compact">
            <tbody>
              {states.map(([state, ms]) => (
                <tr key={state}>
                  <th scope="row">{STATE_LABELS[state as keyof typeof STATE_LABELS] ?? state}</th>
                  <td>{formatDuration(ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <div>
        <h3>Model and search calls</h3>
        {data.steps.length === 0 ? (
          <p className="small muted">No metered calls: the deterministic demo agents call no model.</p>
        ) : (
          <table className="table compact">
            <thead>
              <tr>
                <th scope="col">Step</th>
                <th scope="col">Calls</th>
                <th scope="col">Tokens</th>
                <th scope="col">Latency</th>
                <th scope="col">Cost</th>
              </tr>
            </thead>
            <tbody>
              {data.steps.map((s) => (
                <tr key={`${s.step}-${s.kind}`}>
                  <td>
                    {s.step} <span className="muted small">{s.kind}</span>
                  </td>
                  <td>{s.calls}</td>
                  <td>{s.input_tokens + s.output_tokens || "-"}</td>
                  <td>{s.latency_ms ? formatDuration(s.latency_ms) : "-"}</td>
                  <td>{money(s.actual_cost ?? s.estimated_cost)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <div>
        <h3>Retries and failures</h3>
        {data.retries.length === 0 && data.failures.length === 0 ? (
          <p className="small muted" data-testid="no-retries">
            No retries or failures: every step succeeded on its first attempt.
          </p>
        ) : (
          <ol className="timeline">
            {data.retries.map((r) => (
              <li key={`retry-${r.at}`} className="event">
                <time dateTime={r.at}>{formatTime(r.at)}</time>
                <span>
                  Attempt {r.attempt} failed, retried after {r.delay_seconds} s
                  {r.circuit_open && (
                    <>
                      {" "}
                      <Badge tone="warning">circuit open</Badge>
                    </>
                  )}
                  : <span className="muted">{r.reason}</span>
                </span>
              </li>
            ))}
            {data.failures.map((f) => (
              <li key={`fail-${f.at}`} className="event">
                <time dateTime={f.at}>{formatTime(f.at)}</time>
                <span>
                  <Badge tone="danger">{f.step} failed</Badge> {f.reason}
                </span>
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  );
}

function CriticView({ data }: { data: Inspector }) {
  if (data.critic.length === 0) {
    return (
      <EmptyState title="No review yet">
        <p className="muted small">The reviewer checks each draft for unsupported claims, figures and gaps.</p>
      </EmptyState>
    );
  }
  return (
    <ol className="stack critic">
      {data.critic.map((round) => (
        <li key={round.report_version} className="critic-round">
          <div className="row wrap between">
            <strong>
              Round {round.review_round} · version {round.report_version}
            </strong>
            <Badge tone={round.outcome === "pass" ? "success" : "warning"}>
              {REVIEW_OUTCOMES[round.outcome] ?? round.outcome}
            </Badge>
          </div>
          {round.reasons.length === 0 ? (
            <p className="small muted">No findings.</p>
          ) : (
            <ul className="findings">
              {round.reasons.map((reason, i) => (
                <li key={i}>
                  <Badge tone={SEVERITY_TONES[reason.severity]}>{reason.severity}</Badge>{" "}
                  <span className="muted small">
                    {reason.source} · {reason.category.replace("_", " ")}
                    {reason.claim_ids.length > 0 && ` · ${reason.claim_ids.join(", ")}`}
                  </span>
                  <p className="small">{reason.requested_action}</p>
                </li>
              ))}
            </ul>
          )}
        </li>
      ))}
    </ol>
  );
}

function BudgetsView({ data }: { data: Inspector }) {
  return (
    <div className="stack">
      <p className="small muted">
        Every loop in the workflow is bounded; when one runs out the run stops visibly instead of looping.
      </p>
      {data.budgets.map((b) => {
        const share = b.limit > 0 ? Math.min(100, (b.used / b.limit) * 100) : 0;
        const spent = b.used >= b.limit;
        const value = b.unit === "USD" ? `$${b.used.toFixed(4)} of $${b.limit.toFixed(2)}` : `${b.used} of ${b.limit} ${b.unit}`;
        return (
          <div key={b.name} className="budget" data-testid="budget">
            <div className="row between small">
              <span>{b.name}</span>
              <span className={spent ? "text-warning" : "muted"}>
                {value}
                {spent && " · limit reached"}
              </span>
            </div>
            <div
              className={`meter${spent ? " meter-full" : ""}`}
              role="meter"
              aria-label={b.name}
              aria-valuemin={0}
              aria-valuemax={b.limit}
              aria-valuenow={b.used}
            >
              <span style={{ width: `${share}%` }} />
            </div>
          </div>
        );
      })}
    </div>
  );
}
