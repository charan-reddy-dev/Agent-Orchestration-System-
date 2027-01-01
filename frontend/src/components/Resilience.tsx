import { Component, useEffect, useRef, useState, type ErrorInfo, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { isRouteErrorResponse, useRouteError } from "react-router";

import { useServiceStatus } from "../api/hooks";

type BoundaryState = { error: Error | null };

/** Last line of defence: a render error shows a recoverable page instead of a blank screen. */
export class ErrorBoundary extends Component<{ children: ReactNode }, BoundaryState> {
  state: BoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): BoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    // Kept for the browser console; nothing is sent anywhere.
    console.warn("Render error caught by the error boundary", error.name, info.componentStack?.split("\n")[1]?.trim());
  }

  render() {
    if (this.state.error) return <CrashPage onRetry={() => this.setState({ error: null })} />;
    return this.props.children;
  }
}

/** The router's error element: the same recoverable page for errors thrown while routing. */
export function RouteError() {
  const error = useRouteError();
  if (isRouteErrorResponse(error) && error.status === 404) {
    return (
      <main className="content error-page" id="main">
        <h1>Page not found</h1>
        <a href="/">Go to your workspace</a>
      </main>
    );
  }
  return <CrashPage onRetry={() => window.location.reload()} />;
}

function CrashPage({ onRetry }: { onRetry: () => void }) {
  return (
    <main className="content error-page" id="main">
      <div className="card stack" role="alert">
        <h1>This page hit a problem</h1>
        <p>
          Something on this page could not be shown. Your work is saved on the server: runs, plans and reports are not
          affected.
        </p>
        <div className="row wrap">
          <button type="button" className="btn btn-primary" onClick={onRetry}>
            Try again
          </button>
          <a className="btn btn-secondary" href="/">
            Go to your workspace
          </a>
        </div>
      </div>
    </main>
  );
}

function useOnline(): boolean {
  const [online, setOnline] = useState(() => (typeof navigator === "undefined" ? true : navigator.onLine));
  useEffect(() => {
    const up = () => setOnline(true);
    const down = () => setOnline(false);
    window.addEventListener("online", up);
    window.addEventListener("offline", down);
    return () => {
      window.removeEventListener("online", up);
      window.removeEventListener("offline", down);
    };
  }, []);
  return online;
}

/** Offline and degraded-service notices (ADR 0035). When the connection or the database comes
 *  back, every query refetches, so pages recover without a reload. */
export function ServiceBanner() {
  const online = useOnline();
  const status = useServiceStatus();
  const client = useQueryClient();
  const degraded = status.data?.status === "degraded";
  const healthy = online && !degraded && !status.isError;
  const wasHealthy = useRef(true);

  useEffect(() => {
    if (healthy && !wasHealthy.current) {
      void client.invalidateQueries();
      window.dispatchEvent(new CustomEvent("aos:service-recovered"));
    }
    wasHealthy.current = healthy;
  }, [healthy, client]);

  if (!online) {
    return (
      <div className="banner banner-warning service-banner" role="status" data-testid="offline-banner">
        <strong>You are offline.</strong> Changes cannot be saved until the connection returns; this page will refresh
        on its own.
      </div>
    );
  }
  if (degraded) {
    return (
      <div className="banner banner-danger service-banner" role="alert" data-testid="degraded-banner">
        <strong>The service is degraded: its database is unavailable</strong>
        {status.data?.database.reason && <span className="muted small"> ({status.data.database.reason})</span>}.{" "}
        {status.data?.database.hint} Pages recover on their own once it is back.
      </div>
    );
  }
  return null;
}
