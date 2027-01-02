import { act, renderHook, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { Outlet } from "react-router";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "./client";
import { keys, useRunEvents, useRuns, useSignOut } from "./hooks";
import { createQueryClient } from "./queryClient";
import { INLINE_MARKDOWN, plainInline, scanInlineMarkdown, toDocumentXml } from "../lib/exports";
import { diffLines } from "../lib/diff";
import type { Me, RunInspector as Inspector } from "./types";
import { RunInspector } from "../components/RunInspector";
import * as diffModule from "../lib/diff";
import { AdminAccessPage } from "../pages/AdminAccessPage";
import { mockFetch, renderRoutes } from "../test/utils";

class FakeEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static instances: FakeEventSource[] = [];
  readyState = FakeEventSource.CONNECTING;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>();
  closed = false;
  constructor(public url: string) {
    FakeEventSource.instances.push(this);
  }
  addEventListener(type: string, cb: (event: MessageEvent<string>) => void): void {
    const list = this.listeners.get(type) ?? [];
    list.push(cb);
    this.listeners.set(type, list);
  }
  close(): void {
    this.closed = true;
    this.readyState = FakeEventSource.CLOSED;
  }
  open(): void {
    this.readyState = FakeEventSource.OPEN;
    this.onopen?.();
  }
  emit(type: string, data: unknown): void {
    const msg = new MessageEvent(type, { data: typeof data === "string" ? data : JSON.stringify(data) });
    for (const cb of this.listeners.get(type) ?? []) cb(msg);
  }
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  FakeEventSource.instances = [];
});

describe("inline markdown scanner parity and ReDoS guard", () => {
  const cases = [
    "",
    "plain text",
    "**bold** and `code` and [link](https://example.org/a?b=1)",
    "****a**",
    "***b**",
    "**a*b**",
    "**a* **b**",
    "``a`",
    "[[a](https://example.org)",
    "[label](http://a b)[ok](https://c.example)",
    "[empty](https://) [empty2](http://)",
    "[bad](ftp://example.org) **multi\nline** `code\nline`",
    "nested [label **bold**](https://example.org) and **bold [in](https://x.io)**",
    "[a](https://example.org/path\u00a0tail)",
    "[label](https://x[a b](https://ok.example)",
    "[label](https://x[label](https://x foo",
    "[a](https://) [b](https://ok.example)",
  ];

  it("matches INLINE_MARKDOWN regex output identically on edge cases", () => {
    for (const sample of cases) {
      const expected = sample.replace(
        INLINE_MARKDOWN,
        (_m, bold?: string, code?: string, label?: string, url?: string) => bold ?? code ?? `${label} (${url})`,
      );
      expect(plainInline(sample)).toBe(expected);

      const expectedTokens: string[] = [];
      let last = 0;
      for (const m of sample.matchAll(INLINE_MARKDOWN)) {
        if (m.index > last) expectedTokens.push(`T:${m.index - last}:${last}:${sample.slice(last, m.index)}`);
        if (m[1] !== undefined) expectedTokens.push(`B:${m.index}:${m[1]}`);
        else if (m[2] !== undefined) expectedTokens.push(`C:${m.index}:${m[2]}`);
        else expectedTokens.push(`L:${m.index}:${m[3]}|${m[4]}`);
        last = m.index + m[0].length;
      }
      if (last < sample.length) expectedTokens.push(`T:${sample.length - last}:${last}:${sample.slice(last)}`);

      const actualTokens: string[] = [];
      scanInlineMarkdown(sample, {
        onText: (v, start) => actualTokens.push(`T:${v.length}:${start}:${v}`),
        onBold: (v, start) => actualTokens.push(`B:${start}:${v}`),
        onCode: (v, start) => actualTokens.push(`C:${start}:${v}`),
        onLink: (label, url, start) => actualTokens.push(`L:${start}:${label}|${url}`),
      });
      expect(actualTokens).toEqual(expectedTokens);
    }
  });

  it("handles 50k adversarial unclosed markdown inputs in linear time", () => {
    const inputs = [
      "[".repeat(25_000) + "a".repeat(25_000),
      "[label ".repeat(7_142),
      "[label](https://x".repeat(2_941),
      "[label](https://x ".repeat(2_777),
      "**".repeat(25_000),
      "`".repeat(50_000),
    ];
    for (const input of inputs) {
      const t0 = performance.now();
      expect(plainInline(input)).toBe(input);
      expect(performance.now() - t0).toBeLessThan(100);
    }
    const xml = toDocumentXml([
      { kind: "paragraph", prefix: "", text: "Hi **bold** `code` [x](https://e.test)", first_sentence: 0, sentence_count: 1 },
    ]);
    expect(xml).toContain("<w:b/>");
    expect(xml).toContain("Consolas");
    expect(xml).toContain("x (https://e.test)");
  });
});

describe("diffLines Patience anchors", () => {
  it("aligns all 3,333 unchanged lines on 100 leading insertions + 33% edits across 5,000 lines", () => {
    const before = Array.from({ length: 5000 }, (_, i) => `shared-${i}`);
    const after = [
      ...Array.from({ length: 100 }, (_, i) => `ins-${i}`),
      ...before.map((line, i) => (i % 3 === 0 ? `edit-${i}` : line)),
    ];
    const rows = diffLines(before, after);
    expect(rows.filter((r) => r.kind === "same")).toHaveLength(3333);
  });

  it("aligns all 4,480 unchanged lines on a 100-line shift + 520 trailing edits", () => {
    const before = Array.from({ length: 5000 }, (_, i) => `body-${i}`);
    const after = [
      ...Array.from({ length: 100 }, (_, i) => `header-ins-${i}`),
      ...before.slice(0, 4480),
      ...Array.from({ length: 520 }, (_, i) => `tail-edit-${i}`),
    ];
    const rows = diffLines(before, after);
    expect(rows.filter((r) => r.kind === "same")).toHaveLength(4480);
  });

  it("falls back linearly when all 5,000 lines are completely rewritten", () => {
    const before = Array.from({ length: 5000 }, (_, i) => `old-${i}`);
    const after = Array.from({ length: 5000 }, (_, i) => `new-${i}`);
    const rows = diffLines(before, after);
    expect(rows).toHaveLength(5000);
    expect(rows.every((r) => r.kind === "changed")).toBe(true);
  });
});

describe("targeted query invalidation, terminal polling, timeout retry, and tab hoisting", () => {
  it("stops retrying client timeouts while keeping retries for transient 503/network errors", () => {
    const client = createQueryClient();
    const retry = client.getDefaultOptions().queries?.retry;
    expect(typeof retry).toBe("function");
    if (typeof retry !== "function") return;

    expect(retry(0, new ApiError(0, "timeout", "timed out", null))).toBe(false);
    expect(retry(0, new ApiError(503, "server_unavailable", "down", null))).toBe(true);
    expect(retry(1, new ApiError(502, "server_unavailable", "down", null))).toBe(true);
    expect(retry(2, new ApiError(503, "server_unavailable", "down", null))).toBe(false);
    expect(retry(0, new ApiError(0, "network_error", "offline", null))).toBe(true);
    expect(retry(0, new ApiError(404, "not_found", "missing", null))).toBe(false);
  });

  it("invalidates only the keys each SSE event type affects and pauses useRuns when all runs are terminal", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
    const RUN = "22222222-2222-2222-2222-222222222222";
    const client = createQueryClient();
    client.setQueryData(keys.run(RUN), { id: RUN, state: "RESEARCHING" });
    const spy = vi.spyOn(client, "invalidateQueries").mockResolvedValue(undefined);
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    renderHook(() => useRunEvents(RUN, 0, false), { wrapper });
    const es = FakeEventSource.instances[0]!;
    act(() => {
      es.open();
      es.emit("run_event", { id: 1, type: "source_collected", payload: {}, created_at: "2026-10-15T10:00:00Z" });
      vi.advanceTimersByTime(300);
    });
    expect(spy.mock.calls.map((c) => c[0]?.queryKey)).toEqual([keys.evidence(RUN), ["sources", RUN]]);

    spy.mockClear();
    act(() => {
      es.emit("run_event", { id: 2, type: "source_failed", payload: {}, created_at: "2026-10-15T10:00:01Z" });
      vi.advanceTimersByTime(300);
    });
    expect(spy.mock.calls.map((c) => c[0]?.queryKey)).toEqual([["sources", RUN]]);

    spy.mockClear();
    act(() => {
      es.emit("run_event", { id: 3, type: "plan_proposed", payload: {}, created_at: "2026-10-15T10:00:02Z" });
      vi.advanceTimersByTime(300);
    });
    expect(spy.mock.calls.map((c) => c[0]?.queryKey)).toEqual([keys.run(RUN)]);

    spy.mockClear();
    act(() => {
      es.emit("run_event", { id: 4, type: "review_completed", payload: {}, created_at: "2026-10-15T10:00:03Z" });
      vi.advanceTimersByTime(300);
    });
    expect(spy.mock.calls.map((c) => c[0]?.queryKey)).toEqual([keys.run(RUN), ["reviews", RUN], ["inspector", RUN]]);

    // Pause 10s polling when all loaded runs are terminal.
    let fetches = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        fetches += 1;
        return new Response(
          JSON.stringify([
            { id: "r1", workspace_id: "w1", state: "SUCCEEDED", topic: "A", created_by: "u", created_at: "2026-10-15T10:00:00Z", updated_at: "2026-10-15T10:00:00Z" },
            { id: "r2", workspace_id: "w1", state: "FAILED", topic: "B", created_by: "u", created_at: "2026-10-15T10:00:00Z", updated_at: "2026-10-15T10:00:00Z" },
          ]),
          { status: 200 },
        );
      }),
    );
    const pollClient = createQueryClient();
    pollClient.setDefaultOptions({ queries: { retry: false } });
    renderHook(() => useRuns("w1"), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={pollClient}>{children}</QueryClientProvider>
      ),
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(45_000);
    });
    expect(fetches).toBe(1);
  });

  it("does not skip or break logout when neon-auth-config base_url is empty", async () => {
    const client = createQueryClient();
    client.setQueryData(["neon-auth-config"], { enabled: false, base_url: "" });
    const fetchMock = vi.fn(async () => new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useSignOut(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync().catch(() => {});
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/auth/logout", expect.objectContaining({ method: "POST" }));
  });

  it("does not recompute diffLines when switching RunInspector tabs", async () => {
    const spy = vi.spyOn(diffModule, "diffLines");
    const inspector: Inspector = {
      run_id: "run-1",
      state: "SUCCEEDED",
      state_durations_ms: { PLANNING: 100 },
      steps: [],
      retries: [],
      failures: [],
      critic: [],
      versions: [
        { version: 1, claims: 1, citations: 0, citation_validity: 1, numeric_fidelity: null, lexical_support: 1, findings: {}, review_outcome: "pass", score: 100, text: ["a", "b"] },
        { version: 2, claims: 1, citations: 0, citation_validity: 1, numeric_fidelity: null, lexical_support: 1, findings: {}, review_outcome: "pass", score: 100, text: ["a", "c"] },
      ],
      diffs: [{ from_version: 1, to_version: 2, preserved: 1, total_before: 1, preservation: 1, removed: [], added: [], unrequested_removals: 0 }],
      budgets: [],
    };
    mockFetch([{ path: "/api/v1/runs/run-1/inspector", body: inspector }]);
    renderRoutes([{ path: "/", element: <RunInspector runId="run-1" /> }], "/");
    await screen.findByTestId("fidelity-v1");
    expect(spy).toHaveBeenCalledTimes(1);
    const user = userEvent.setup();
    await user.click(screen.getByRole("tab", { name: "Execution trace" }));
    await user.click(screen.getByRole("tab", { name: "Fidelity" }));
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("keeps workspace selection usable across multiple rows while avoiding R x W option explosion", async () => {
    const me: Me = {
      user_id: "u1", email: "admin@e.test", display_name: "Admin", csrf_token: "t",
      memberships: [], deployment: { environment: "test", agent_mode: "fake" },
      is_platform_admin: true, can_create_workspace: true,
    };
    const requests = Array.from({ length: 10 }, (_, i) => ({
      id: `r${i}`, email: `u${i}@e.test`, name: `U${i}`, message: null,
      status: "pending", created_at: "2026-11-05T10:00:00Z", decided_at: null, decided_by: null,
    }));
    const workspaces = Array.from({ length: 50 }, (_, i) => ({ id: `w${i}`, name: `WS ${i}`, members: 1 }));
    mockFetch([
      { path: "/api/v1/admin/access-requests?status=pending", body: requests },
      { path: "/api/v1/admin/access-requests?status=decided", body: [] },
      { path: "/api/v1/admin/workspaces", body: workspaces },
      { path: "/api/v1/admin/access-list", body: [] },
    ]);
    const view = renderRoutes(
      [{ element: <Outlet context={me} />, children: [{ path: "admin/access", element: <AdminAccessPage /> }] }],
      "/admin/access",
    );
    const list = await screen.findByRole("list", { name: "Pending access requests" });
    // Only the active row renders all 50 workspace options (10 rows would be 500 + 10 = 510).
    const workspaceSelects = within(list).getAllByLabelText("Add to workspace");
    expect(workspaceSelects[0]?.querySelectorAll("option")).toHaveLength(51);
    expect(workspaceSelects[5]?.querySelectorAll("option")).toHaveLength(1);
    expect(view.container.querySelectorAll("select option").length).toBeLessThan(120);

    const user = userEvent.setup();
    await user.click(workspaceSelects[5]!);
    expect(workspaceSelects[5]?.querySelectorAll("option")).toHaveLength(51);
    await user.selectOptions(workspaceSelects[5]!, "w12");
    expect(workspaceSelects[5]).toHaveValue("w12");
    await user.click(workspaceSelects[0]!);
    expect(workspaceSelects[5]).toHaveValue("w12");
    expect(within(workspaceSelects[5] as HTMLElement).getByRole("option", { name: "WS 12" })).toBeInTheDocument();
  });
});
