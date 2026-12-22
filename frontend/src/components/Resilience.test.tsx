import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { parseRunEvent } from "../api/hooks";
import { createQueryClient } from "../api/queryClient";
import { mockFetch } from "../test/utils";
import { ErrorBoundary, ServiceBanner } from "./Resilience";

function Bomb({ explode }: { explode: boolean }) {
  if (explode) throw new Error("bad payload");
  return <p>All good</p>;
}

function Harness() {
  const [explode, setExplode] = useState(true);
  return (
    <>
      <button type="button" onClick={() => setExplode(false)}>
        fix
      </button>
      <ErrorBoundary>
        <Bomb explode={explode} />
      </ErrorBoundary>
    </>
  );
}

function withClient(node: React.ReactNode) {
  const client = createQueryClient();
  client.setDefaultOptions({ queries: { retry: false } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

afterEach(() => vi.restoreAllMocks());

describe("ErrorBoundary", () => {
  it("shows a recoverable page instead of a blank screen", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(console, "warn").mockImplementation(() => {});
    render(<Harness />);
    expect(screen.getByRole("alert")).toHaveTextContent("This page hit a problem");
    expect(screen.getByRole("link", { name: "Go to your workspace" })).toHaveAttribute("href", "/");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "fix" }));
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByText("All good")).toBeInTheDocument();
  });
});

describe("ServiceBanner", () => {
  it("names the reason while the database is unavailable", async () => {
    mockFetch([
      {
        path: "/api/v1/status",
        body: {
          status: "degraded",
          version: "1.0.0",
          commit: null,
          database: { ok: false, reason: "dns_unresolved", hint: "The database host name does not resolve." },
        },
      },
    ]);
    withClient(<ServiceBanner />);
    const banner = await screen.findByTestId("degraded-banner");
    expect(banner).toHaveTextContent("database is unavailable");
    expect(banner).toHaveTextContent("dns_unresolved");
    expect(banner).toHaveTextContent("does not resolve");
  });

  it("is silent while the service is healthy", async () => {
    const calls = mockFetch([
      { path: "/api/v1/status", body: { status: "ok", version: "1.0.0", commit: null, database: { ok: true, reason: null, hint: null } } },
    ]);
    withClient(<ServiceBanner />);
    await vi.waitFor(() => expect(calls.length).toBe(1));
    expect(screen.queryByTestId("degraded-banner")).toBeNull();
    expect(screen.queryByTestId("offline-banner")).toBeNull();
  });

  it("tells the user when the browser goes offline and clears when it returns", async () => {
    mockFetch([
      { path: "/api/v1/status", body: { status: "ok", version: "1.0.0", commit: null, database: { ok: true, reason: null, hint: null } } },
    ]);
    withClient(<ServiceBanner />);
    act(() => {
      window.dispatchEvent(new Event("offline"));
    });
    expect(await screen.findByTestId("offline-banner")).toHaveTextContent("You are offline");
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    expect(screen.queryByTestId("offline-banner")).toBeNull();
  });
});

describe("parseRunEvent", () => {
  it("accepts a well-formed event and drops anything else", () => {
    expect(parseRunEvent('{"id":3,"type":"plan_proposed","payload":{"version":1},"created_at":"2026-12-22T10:00:00Z"}')).toEqual({
      id: 3,
      type: "plan_proposed",
      payload: { version: 1 },
      created_at: "2026-12-22T10:00:00Z",
    });
    expect(parseRunEvent('{"id":3,"type":"x","created_at":"t"}')?.payload).toEqual({});
    for (const bad of ["", "<html>502</html>", "null", '{"id":"3"}', "[1,2]", '{"type":"x"'])
      expect(parseRunEvent(bad)).toBeNull();
  });
});
