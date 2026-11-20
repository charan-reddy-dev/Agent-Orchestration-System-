import { Link, Navigate, useOutletContext } from "react-router";

import { useAdminSummary, useDocumentTitle, usePlatformOverview } from "../api/hooks";
import type { Me } from "../api/types";
import { formatDuration } from "../components/RunPipeline";
import { Badge, Card, ErrorBanner, Spinner, StateBadge } from "../components/ui";
import { formatDateTime, ROLE_LABELS } from "../format";
import type { RunState } from "../api/types";

/** Platform admins: who uses the deployment, its workspaces, runs, jobs and model calls.
 *  Metadata only; workspace content stays with members (ADR 0021, 0034). */
export function AdminConsolePage() {
  useDocumentTitle("Admin console");
  const me = useOutletContext<Me>();
  const overview = usePlatformOverview(me.is_platform_admin);
  const pending = useAdminSummary(me.is_platform_admin).data?.pending_requests ?? 0;
  if (!me.is_platform_admin) return <Navigate to="/" replace />;
  if (overview.isPending) return <Spinner label="Loading the platform overview…" />;
  if (overview.isError) return <ErrorBanner error={overview.error} title="Could not load the platform overview" />;
  const o = overview.data;
  const totalRuns = Object.values(o.run_states).reduce((a, b) => a + b, 0);

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1>Admin console</h1>
          <p className="muted">
            The whole deployment at a glance. Names, counts and timings only: briefs, reports and documents stay
            visible to each workspace's members.
          </p>
        </div>
        <Link className="btn btn-primary" to="/admin/access">
          Manage access{pending > 0 ? ` (${pending} waiting)` : ""}
        </Link>
      </div>

      <div className="stat-grid">
        <Stat label="People" value={o.users.length} />
        <Stat label="Workspaces" value={o.workspaces.length} />
        <Stat label="Runs" value={totalRuns} />
        <Stat label="Jobs queued or running" value={(o.job_states.QUEUED ?? 0) + (o.job_states.LEASED ?? 0)} />
        <Stat label="Waiting for a person" value={o.job_states.WAITING ?? 0} />
        <Stat label="Failed or needing attention" value={(o.run_states.FAILED ?? 0) + (o.run_states.NEEDS_ATTENTION ?? 0)} />
      </div>

      <div className="grid-2">
        <Card title={`Model calls (last ${o.model_window_days} days)`}>
          {o.models.length === 0 ? (
            <p className="muted small">No model calls recorded in this period.</p>
          ) : (
            <div className="table-wrap">
              <table className="table compact">
                <thead>
                  <tr>
                    <th scope="col">Model</th>
                    <th scope="col">Calls</th>
                    <th scope="col" className="hide-narrow">Errors</th>
                    <th scope="col" className="hide-narrow">Avg</th>
                    <th scope="col">p95</th>
                    <th scope="col" className="hide-narrow">Tokens</th>
                  </tr>
                </thead>
                <tbody>
                  {o.models.map((m) => (
                    <tr key={m.model}>
                      <td><code>{m.model}</code></td>
                      <td>{m.calls}</td>
                      <td className="hide-narrow">{m.errors}</td>
                      <td className="hide-narrow">{m.avg_latency_ms === null ? "-" : formatDuration(m.avg_latency_ms)}</td>
                      <td>{m.p95_latency_ms === null ? "-" : formatDuration(m.p95_latency_ms)}</td>
                      <td className="hide-narrow">{(m.input_tokens + m.output_tokens).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="small muted">Latency is measured around each call, including retries on other models.</p>
        </Card>
        <Card title="Runs by state">
          {totalRuns === 0 ? (
            <p className="muted small">No runs yet.</p>
          ) : (
            <ul className="state-counts">
              {Object.entries(o.run_states)
                .sort((a, b) => b[1] - a[1])
                .map(([state, count]) => (
                  <li key={state}>
                    <StateBadge state={state as RunState} /> <strong>{count}</strong>
                  </li>
                ))}
            </ul>
          )}
        </Card>
      </div>

      {o.failed_jobs.length > 0 && (
        <Card title="Recent runs that stopped">
          <div className="table-wrap">
            <table className="table compact">
              <thead>
                <tr>
                  <th scope="col">Workspace</th>
                  <th scope="col">State</th>
                  <th scope="col" className="hide-narrow">Attempts</th>
                  <th scope="col">Last error</th>
                  <th scope="col" className="hide-narrow">When</th>
                </tr>
              </thead>
              <tbody>
                {o.failed_jobs.map((job) => (
                  <tr key={job.run_id}>
                    <td>{job.workspace}</td>
                    <td><StateBadge state={job.state as RunState} /></td>
                    <td className="hide-narrow">{job.attempts}</td>
                    <td className="small">{job.last_error ?? "-"}</td>
                    <td className="nowrap hide-narrow">{formatDateTime(job.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="small muted">Members of the workspace can open the run and retry it from its last checkpoint.</p>
        </Card>
      )}

      <Card title={`Workspaces (${o.workspaces.length})`}>
        <div className="table-wrap">
          <table className="table compact">
            <thead>
              <tr>
                <th scope="col">Workspace</th>
                <th scope="col">Members and roles</th>
                <th scope="col">Runs</th>
                <th scope="col" className="hide-narrow">Last run</th>
              </tr>
            </thead>
            <tbody>
              {o.workspaces.map((w) => (
                <tr key={w.id}>
                  <td>
                    {me.memberships.some((m) => m.workspace_id === w.id) ? (
                      <Link to={`/w/${w.id}/runs`}>{w.name}</Link>
                    ) : (
                      w.name
                    )}
                  </td>
                  <td className="small">
                    {w.members.map((m) => `${m.display_name} (${ROLE_LABELS[m.role] ?? m.role})`).join(", ") || "-"}
                  </td>
                  <td>{w.runs}</td>
                  <td className="nowrap hide-narrow">{w.last_run_at ? formatDateTime(w.last_run_at) : "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="small muted">
          Roles are changed by each workspace's admins in its settings. To add someone to a workspace with a role,
          approve their access request into it or ask its admin to invite them.
        </p>
      </Card>

      <Card title={`People (${o.users.length})`}>
        <div className="table-wrap">
          <table className="table compact">
            <thead>
              <tr>
                <th scope="col">Name</th>
                <th scope="col" className="hide-narrow">Email</th>
                <th scope="col">Workspaces</th>
                <th scope="col" className="hide-narrow">Last sign-in</th>
              </tr>
            </thead>
            <tbody>
              {o.users.map((u) => (
                <tr key={u.id}>
                  <td>
                    {u.display_name} {u.platform_admin && <Badge tone="info">Platform admin</Badge>}
                  </td>
                  <td className="small hide-narrow">{u.email ?? "-"}</td>
                  <td>{u.workspaces}</td>
                  <td className="nowrap hide-narrow">{u.last_login_at ? formatDateTime(u.last_login_at) : "never"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="card stat">
      <span className="stat-value">{value}</span>
      <span className="small muted">{label}</span>
    </div>
  );
}
