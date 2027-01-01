import { useState, type FormEvent } from "react";
import { Link, NavLink, Navigate, Outlet, useLocation, useNavigate, useOutletContext, useParams } from "react-router";

import { useAdminSummary, useAiEngine, useBuild, useCreateWorkspace, useMe, useSignOut } from "../api/hooks";
import type { Me } from "../api/types";
import { OnboardingPage } from "../pages/OnboardingPage";
import { ThemeToggle } from "../theme";
import { ArchitectureDialog } from "./ArchitectureDialog";
import { Dialog } from "./Dialog";
import { ErrorBanner, Spinner } from "./ui";

/** Gate for signed-in pages. Unauthenticated users go to /signin and come back afterwards. */
export function RequireAuth() {
  const me = useMe();
  const location = useLocation();
  if (me.isPending) return <Spinner label="Checking your session…" />;
  if (me.isError) return <ErrorBanner error={me.error} title="Could not load your session" />;
  if (!me.data) {
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/signin?next=${next}`} replace />;
  }
  return <AppShell me={me.data} />;
}

function AppShell({ me }: { me: Me }) {
  const { workspaceId } = useParams();
  const signOut = useSignOut();
  const current = me.memberships.find((m) => m.workspace_id === workspaceId) ?? me.memberships[0];

  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="topbar">
        <Link to="/" className="brand" aria-label="Agent Orchestration System home">
          <span className="brand-mark" aria-hidden="true">◆</span>
          <span className="brand-name">Agent Orchestration</span>
        </Link>
        {current && (
          <nav className="topnav" aria-label="Workspace">
            <NavLink to={`/w/${current.workspace_id}/runs`} end>
              Runs
            </NavLink>
            {current.role !== "reviewer" && <NavLink to={`/w/${current.workspace_id}/new`}>New brief</NavLink>}
            <NavLink to={`/w/${current.workspace_id}/documents`}>Documents</NavLink>
            <NavLink to={`/w/${current.workspace_id}/style`}>Style studio</NavLink>
            <NavLink to={`/w/${current.workspace_id}/agents`}>Agents</NavLink>
            {current.role !== "reviewer" && <NavLink to={`/w/${current.workspace_id}/usage`}>Usage</NavLink>}
            {current.role === "admin" && <NavLink to={`/w/${current.workspace_id}/activity`}>Activity</NavLink>}
            {current.role === "admin" && <NavLink to={`/w/${current.workspace_id}/settings`}>Settings</NavLink>}
          </nav>
        )}
        <div className="topbar-right">
          <EnginePill me={me} workspaceId={current?.workspace_id} isAdmin={current?.role === "admin"} />
          {me.is_platform_admin && <AdminLink />}
          {current && <WorkspaceSwitcher me={me} currentId={current.workspace_id} />}
          <span className="user" title={me.email ?? undefined}>
            {me.display_name}
            {current && <span className="muted small"> · {current.role}</span>}
          </span>
          <ThemeToggle />
          <button type="button" className="btn btn-ghost" onClick={() => signOut.mutate()}>
            Sign out
          </button>
        </div>
      </header>
      <main className="content" id="main" tabIndex={-1}>
        <Outlet context={me} />
      </main>
      <BuildFooter />
    </div>
  );
}

/** Which engine writes this workspace's reports: a language model (its name) or the
 *  deterministic demo agents. Admins go straight to the engine settings; others to the
 *  agents page, which explains the difference. */
function EnginePill({ me, workspaceId, isAdmin }: { me: Me; workspaceId?: string; isAdmin: boolean }) {
  const engine = useAiEngine(workspaceId).data;
  const live = engine ? engine.live : me.deployment?.agent_mode === "llm";
  const model = engine ? engine.model : me.deployment?.llm_model;
  const text = live ? `⚡ Live${model ? ` · ${model}` : ""}` : "Demo agents";
  const title = live
    ? `Reports are written by a language model (${engine?.label ?? model ?? "configured model"}), with citations checked in code.`
    : "This deployment uses deterministic demo agents, not a language model. Reports show the workflow, not model quality.";
  const body = (
    <>
      <span className="engine-dot" aria-hidden="true" />
      <span className="engine-label">{text}</span>
    </>
  );
  const className = `engine-pill ${live ? "engine-live" : "engine-demo"}`;
  if (!workspaceId) {
    return (
      <span className={className} title={title}>
        {body}
      </span>
    );
  }
  const to = isAdmin ? `/w/${workspaceId}/settings#ai-engine` : `/w/${workspaceId}/agents`;
  return (
    <Link to={to} className={className} title={title}>
      {body}
    </Link>
  );
}

/** The running release and commit, so a demo shows exactly which build is live. */
function BuildFooter() {
  const build = useBuild().data;
  const [open, setOpen] = useState(false);
  return (
    <footer className="build-footer small muted">
      <button type="button" className="link-button" onClick={() => setOpen(true)}>
        Architecture
      </button>
      {build && (
        <span>{build.commit ? `v${build.version} · ${build.commit.slice(0, 7)}` : `v${build.version}`}</span>
      )}
      {open && <ArchitectureDialog onClose={() => setOpen(false)} />}
    </footer>
  );
}

/** Platform admins: the admin console, with the number of access requests waiting. */
function AdminLink() {
  const summary = useAdminSummary(true);
  const pending = summary.data?.pending_requests ?? 0;
  const label = pending > 0 ? `Admin, ${pending} pending ${pending === 1 ? "request" : "requests"}` : undefined;
  return (
    <NavLink to="/admin" className="access-link" aria-label={label}>
      Admin
      {pending > 0 && (
        <span className="badge badge-waiting" aria-hidden="true">
          {pending}
        </span>
      )}
    </NavLink>
  );
}

const NEW_WORKSPACE = "__new__";

/** Every workspace the person belongs to, and (where allowed) a new one. */
function WorkspaceSwitcher({ me, currentId }: { me: Me; currentId: string }) {
  const [creating, setCreating] = useState(false);
  return (
    <>
      <select
        aria-label="Workspace"
        className="workspace-switcher"
        value={currentId}
        onChange={(event) => {
          if (event.target.value === NEW_WORKSPACE) setCreating(true);
          else window.location.assign(`/w/${event.target.value}/runs`);
        }}
      >
        {me.memberships.map((m) => (
          <option key={m.workspace_id} value={m.workspace_id}>
            {m.workspace_name}
          </option>
        ))}
        {me.can_create_workspace && <option value={NEW_WORKSPACE}>+ New workspace…</option>}
      </select>
      {creating && <NewWorkspaceDialog onClose={() => setCreating(false)} />}
    </>
  );
}

export function NewWorkspaceDialog({ onClose }: { onClose: () => void }) {
  const create = useCreateWorkspace();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    create.mutate(name.trim(), {
      onSuccess: (workspace) => {
        onClose();
        navigate(`/w/${workspace.id}/runs`);
      },
    });
  };
  return (
    <Dialog title="New workspace" onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <p className="muted small">
          A workspace keeps its own briefs, runs, documents and AI engine. You'll be its admin and can invite people
          from its settings.
        </p>
        <label className="field">
          <span>Workspace name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} required autoFocus />
        </label>
        {create.isError && <ErrorBanner error={create.error} title="The workspace was not created" />}
        <div className="row end">
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={!name.trim() || create.isPending}>
            {create.isPending ? "Creating…" : "Create workspace"}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

/** `/`: the first workspace's runs, or onboarding for people without a workspace yet. */
export function HomeRedirect() {
  const me = useOutletContext<Me>();
  const first = me.memberships[0];
  if (!first) return <OnboardingPage me={me} />;
  return <Navigate to={`/w/${first.workspace_id}/runs`} replace />;
}
