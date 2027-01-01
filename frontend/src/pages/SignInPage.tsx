import { useEffect, useState, type FormEvent } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router";

import { ApiError } from "../api/client";
import { fetchHealth } from "../api/health";
import {
  useAuthConfig,
  useDocumentTitle,
  useMe,
  useNeonAuthConfig,
  useRequestAccess,
  useServiceStatus,
} from "../api/hooks";
import { signInPath } from "../api/session";
import type { SignupMode } from "../api/types";
import { AgentFlow } from "../components/AgentFlow";
import { NeonEmailAuthCard } from "../components/NeonEmailAuthCard";
import { Spinner } from "../components/ui";
import { ThemeToggle } from "../theme";

type Notice = { tone: "danger" | "warning" | "info" | "success"; text: string };

/** Every `error` the server can send back (app/api/auth.py) and every `status` the app uses. */
export function signInNotice(
  error: string | null,
  status: string | null,
  provider: string,
  mode: SignupMode | undefined,
): Notice | null {
  switch (error) {
    case null:
      break;
    case "provider_denied":
      return { tone: "warning", text: `Sign-in was cancelled at ${provider}. Try again when you're ready.` };
    case "provider_error":
      return { tone: "danger", text: `${provider} reported a problem with this sign-in. Try again in a moment.` };
    case "provider_unavailable":
      return { tone: "danger", text: `We couldn't reach ${provider}. Try again in a minute.` };
    case "login_expired":
      return {
        tone: "warning",
        text: "That sign-in attempt expired or was started in another tab or browser. Start again here.",
      };
    case "login_failed":
      return {
        tone: "danger",
        text: `We couldn't verify the response from ${provider}. Start again; if it keeps happening, tell your administrator.`,
      };
    case "email_unverified":
      return {
        tone: "danger",
        text: `${provider} did not confirm an email address for this account. Use an account with a verified email.`,
      };
    case "not_allowed":
      return mode === "request"
        ? { tone: "warning", text: "This account doesn't have access yet. Request access below and an administrator will review it." }
        : { tone: "warning", text: "This account isn't invited yet. Ask a workspace admin to invite your email address, then sign in again." };
    case "rate_limited":
      return { tone: "warning", text: "Too many sign-in attempts from your network. Wait a few minutes, then try again." };
    default:
      return { tone: "danger", text: "Sign-in didn't complete. Try again." };
  }
  switch (status) {
    case "signed_out":
      return { tone: "success", text: "You have signed out." };
    case "session_expired":
      return { tone: "info", text: "Your session ended. Sign in again to pick up where you left off." };
    case "access_requested":
      return {
        tone: "success",
        text: "Request received. An administrator reviews it; once approved, sign in with the same email address.",
      };
    default:
      return null;
  }
}

export function SignInPage() {
  useDocumentTitle("Sign in");
  const me = useMe();
  const config = useAuthConfig();
  const neonAuth = useNeonAuthConfig();
  const [params] = useSearchParams();
  const rawNext = params.get("next") ?? "/";
  const next = rawNext.startsWith("/") && !rawNext.startsWith("//") ? rawNext : "/";
  const error = params.get("error");
  const provider = config.data?.provider_label ?? "your organization";
  const mode = config.data?.signup_mode;
  const notice = signInNotice(error, params.get("status"), provider, mode);
  const degraded = useServiceStatus().data?.status === "degraded";

  if (me.isPending) return <Spinner label="Checking your session…" />;
  if (me.data) return <Navigate to={next} replace />;

  return (
    <div className="portal">
      <aside className="telemetry-rail" aria-hidden="true">
        <span className="rail-dot" />
        <span className="rail-line" />
        <span>SYS · ONLINE</span>
        <span className="rail-line" />
        <span>SSE · PUSH</span>
        <span className="rail-line" />
        <span className="rail-accent">01 / CONSOLE</span>
      </aside>
      <main className="portal-grid" id="main">
        <header className="portal-hero">
          <div className="portal-top">
            <p className="eyebrow">
              <span className="engine-dot" aria-hidden="true" /> 01 / VERIFICATION · HUMAN-GATED RESEARCH
            </p>
            <ThemeToggle />
          </div>
          <h1 className="portal-display">
            <span className="text-gradient">Agent Orchestration</span>
            <em className="text-cyan-gradient">System</em>
          </h1>
          <p className="lead">
            Multi-agent research with version-bound SHA-256 approvals, deterministic claim verification, and
            real-time Postgres-backed event streaming.
          </p>
        </header>

        <section className="signin-card crosshair" aria-labelledby="signin-title">
          <p className="card-coord" aria-hidden="true">
            ACCESS / 00
          </p>
          <h2 id="signin-title">Sign in</h2>
          <p className="muted small">Evidence-backed research reports, planned by agents and approved by people.</p>
          {notice && (
            <div
              className={`banner banner-${notice.tone}`}
              role={notice.tone === "danger" || notice.tone === "warning" ? "alert" : "status"}
              data-testid="signin-notice"
            >
              {notice.text}
            </div>
          )}
          {degraded ? (
            <>
              <button
                type="button"
                className="btn btn-primary btn-block btn-large"
                disabled
                aria-describedby="signin-degraded"
              >
                Continue with {provider}
              </button>
              <p id="signin-degraded" className="small muted" data-testid="signin-degraded">
                Sign-in is paused while the service's database is unavailable. This page enables it again on its own.
              </p>
            </>
          ) : neonAuth.data?.enabled && neonAuth.data.base_url ? (
            <>
              <NeonEmailAuthCard baseUrl={neonAuth.data.base_url} />
              <div className="auth-divider" role="separator">
                <span>or</span>
              </div>
              <a
                className="btn btn-secondary btn-block"
                href={`/api/v1/auth/login?next=${encodeURIComponent(next)}`}
              >
                Continue with {provider}
              </a>
            </>
          ) : (
            <a
              className="btn btn-primary btn-block btn-large"
              href={`/api/v1/auth/login?next=${encodeURIComponent(next)}`}
            >
              Continue with {provider}
            </a>
          )}
          {mode === "request" && params.get("status") !== "access_requested" && !degraded && (
            <RequestAccess open={error === "not_allowed"} />
          )}
          {mode === "invite" && (
            <p className="small muted">New here? Access is by invitation: ask a workspace admin to invite you.</p>
          )}
          <ApiStatus degraded={degraded} />
          <div className="signin-meta">
            <ul className="signin-pillars" aria-label="System guarantees">
              <li>Version-bound SHA-256 gates</li>
              <li>Neon Auth + Google OIDC</li>
              <li>ML originality guard</li>
            </ul>
          </div>
        </section>

        <section className="portal-more" aria-labelledby="portal-how">
          <h2 id="portal-how" className="visually-hidden">
            How it works
          </h2>
          <AgentFlow label="How a run works" />
          <ul className="capabilities">
            {CAPABILITIES.map(([coord, title, text]) => (
              <li key={title} className="card capability crosshair">
                <span className="card-coord" aria-hidden="true">
                  {coord}
                </span>
                <h3>{title}</h3>
                <p className="small muted">{text}</p>
              </li>
            ))}
          </ul>
        </section>
      </main>
    </div>
  );
}

const CAPABILITIES = [
  [
    "A1 / VERIFY",
    "Citation-checked research",
    "Every claim cites a passage from the run's own evidence; deterministic checks flag unsupported figures before review.",
  ],
  [
    "A2 / GOVERN",
    "Two human approval gates",
    "Approvals bind to SHA-256 digests of an exact plan and report version, logged to an append-only audit trail.",
  ],
  [
    "A3 / ORIGINALITY",
    "Style studio + L2 ML",
    "Measure burstiness, 5-gram unquoted source overlap, and L2 Logistic Regression uniformity risk with a strict quote fact lock.",
  ],
] as const;

function RequestAccess({ open }: { open: boolean }) {
  const request = useRequestAccess();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [message, setMessage] = useState("");
  const [shown, setShown] = useState(open);

  if (!shown) {
    return (
      <p className="small muted">
        No access yet?{" "}
        <button type="button" className="link-button" onClick={() => setShown(true)}>
          Request access
        </button>
      </p>
    );
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    request.mutate(
      { email: email.trim(), name: name.trim(), message: message.trim() || undefined },
      { onSuccess: () => navigate(signInPath("access_requested"), { replace: true }) },
    );
  };
  const problem =
    request.error instanceof ApiError && request.error.status === 429
      ? "Too many requests from your network. Try again later."
      : request.error instanceof ApiError && request.error.status === 422
        ? "Check the email address and name, then try again."
        : request.error
          ? request.error.message
          : null;

  return (
    <form className="request-access" onSubmit={submit} aria-labelledby="request-access-title">
      <h3 id="request-access-title">Request access</h3>
      <p className="small muted">
        Use the email address you sign in with. An administrator reviews each request; you'll be able to sign
        in once it's approved.
      </p>
      <label className="field">
        <span>Work email</span>
        <input
          type="email"
          autoComplete="email"
          required
          maxLength={320}
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />
      </label>
      <label className="field">
        <span>Your name</span>
        <input autoComplete="name" required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <label className="field">
        <span>
          Why do you need access? <span className="muted">(optional)</span>
        </span>
        <textarea rows={3} maxLength={1000} value={message} onChange={(e) => setMessage(e.target.value)} />
      </label>
      {problem && (
        <p className="validation" role="alert">
          {problem}
        </p>
      )}
      <button type="submit" className="btn btn-secondary btn-block" disabled={request.isPending}>
        {request.isPending ? "Sending…" : "Send request"}
      </button>
    </form>
  );
}

function ApiStatus({ degraded = false }: { degraded?: boolean }) {
  const [status, setStatus] = useState<"checking" | "ok" | "down">("checking");
  useEffect(() => {
    const controller = new AbortController();
    fetchHealth(controller.signal)
      .then(() => setStatus("ok"))
      .catch(() => {
        if (!controller.signal.aborted) setStatus("down");
      });
    return () => controller.abort();
  }, []);
  const shown = status === "ok" && degraded ? "degraded" : status;
  return (
    <p className="small muted api-status" data-testid="api-status">
      <span className={`dot dot-${shown === "degraded" ? "checking" : shown}`} aria-hidden="true" />
      {shown === "checking"
        ? "Checking API…"
        : shown === "ok"
          ? "API available"
          : shown === "degraded"
            ? "API available, database unavailable"
            : "API unavailable"}
    </p>
  );
}
