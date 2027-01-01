import { act, render, renderHook, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { keys, useRunEvents } from "./hooks";
import { ServiceBanner } from "../components/Resilience";
import { createQueryClient } from "./queryClient";
import { mockFetch } from "../test/utils";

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

  constructor(public url: string, public init?: EventSourceInit) {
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

  failClosed(): void {
    this.readyState = FakeEventSource.CLOSED;
    this.onerror?.();
  }
}

const RUN = "22222222-2222-2222-2222-222222222222";

function makeEvent(id: number, type = "source_collected", payload: Record<string, unknown> = {}) {
  return { id, type, payload, created_at: "2026-12-22T10:00:00Z" };
}

function makeWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("useRunEvents resilience and batching", () => {
  it("reconnects with exponential backoff and ?after=<lastId> when EventSource closes unexpectedly", () => {
    const client = createQueryClient();
    const { result } = renderHook(() => useRunEvents(RUN), { wrapper: makeWrapper(client) });

    expect(FakeEventSource.instances).toHaveLength(1);
    const first = FakeEventSource.instances[0]!;
    expect(first.url).toBe(`/api/v1/runs/${RUN}/events`);

    act(() => {
      first.open();
      first.emit("run_event", makeEvent(42, "plan_proposed"));
      vi.advanceTimersByTime(20);
    });
    expect(result.current.status).toBe("live");
    expect(result.current.events.map((e) => e.id)).toEqual([42]);

    // Server 502/503 closes EventSource without `event: end` -> must NOT stay dead in "ended".
    act(() => {
      first.failClosed();
    });
    expect(result.current.status).toBe("reconnecting");

    // 1st retry after 1000ms using ?after=42.
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(FakeEventSource.instances).toHaveLength(2);
    const second = FakeEventSource.instances[1]!;
    expect(second.url).toBe(`/api/v1/runs/${RUN}/events?after=42`);

    // If the 2nd attempt fails too, backoff doubles to 2000ms.
    act(() => {
      second.failClosed();
      vi.advanceTimersByTime(1500);
    });
    expect(FakeEventSource.instances).toHaveLength(2);
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(FakeEventSource.instances).toHaveLength(3);

    const third = FakeEventSource.instances[2]!;
    act(() => {
      third.open();
      third.emit("run_event", makeEvent(43, "state_changed", { from: "RESEARCHING", to: "SUCCEEDED" }));
      third.emit("end", { reason: "terminal" });
    });
    expect(result.current.status).toBe("ended");
    expect(result.current.events.map((e) => e.id)).toEqual([42, 43]);
  });

  it("reconnects immediately on browser online and ServiceBanner aos:service-recovered events", async () => {
    vi.useRealTimers();
    const client = createQueryClient();
    client.setDefaultOptions({ queries: { retry: false } });
    let degraded = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            status: degraded ? "degraded" : "ok",
            version: "1.0.0",
            commit: null,
            database: degraded
              ? { ok: false, reason: "timeout", hint: "DB down" }
              : { ok: true, reason: null, hint: null },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    render(
      <QueryClientProvider client={client}>
        <ServiceBanner />
      </QueryClientProvider>,
    );
    const { result } = renderHook(() => useRunEvents(RUN), { wrapper: makeWrapper(client) });

    // Ensure ServiceBanner observes degraded status first, then drop SSE closed.
    await screen.findByTestId("degraded-banner");
    act(() => {
      FakeEventSource.instances[0]!.open();
      FakeEventSource.instances[0]!.emit("run_event", makeEvent(7, "plan_proposed"));
      FakeEventSource.instances[0]!.failClosed();
    });
    expect(result.current.status).toBe("reconnecting");

    // ServiceBanner recovers -> dispatches aos:service-recovered -> immediate reconnect without waiting 1000ms.
    degraded = false;
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["service-status"] });
    });
    await vi.waitFor(() => {
      expect(screen.queryByTestId("degraded-banner")).toBeNull();
      expect(FakeEventSource.instances).toHaveLength(2);
    });
    expect(FakeEventSource.instances[1]!.url).toBe(`/api/v1/runs/${RUN}/events?after=7`);

    // Drop again and recover via window `online` event.
    act(() => {
      FakeEventSource.instances[1]!.failClosed();
      window.dispatchEvent(new Event("online"));
    });
    expect(FakeEventSource.instances).toHaveLength(3);
  });

  it("batches a 50-event SSE burst into one React commit and skips terminal invalidation storms", () => {
    const client = createQueryClient();
    const invalidateSpy = vi.spyOn(client, "invalidateQueries");
    let renders = 0;

    const { result } = renderHook(
      () => {
        renders += 1;
        return useRunEvents(RUN, 0, true);
      },
      { wrapper: makeWrapper(client) },
    );
    const rendersBeforeBurst = renders;
    const es = FakeEventSource.instances[0]!;

    act(() => {
      es.open();
      for (let i = 1; i <= 50; i++) {
        es.emit("run_event", makeEvent(i, "source_collected", { task_id: "t1", passages: 1 }));
      }
      vi.advanceTimersByTime(20);
    });
    expect(result.current.events).toHaveLength(50);
    // 1 render for status="live", 1 batched render for all 50 events (not 50 renders!).
    expect(renders - rendersBeforeBurst).toBeLessThanOrEqual(2);

    act(() => {
      es.emit("end", { reason: "terminal" });
      vi.advanceTimersByTime(500);
    });
    expect(result.current.status).toBe("ended");
    expect(invalidateSpy).not.toHaveBeenCalled();

    // Non-terminal live run DOES coalesce invalidation and refreshes on end.
    const liveClient = createQueryClient();
    liveClient.setQueryData(keys.run(RUN), { id: RUN, state: "RESEARCHING" });
    const liveSpy = vi.spyOn(liveClient, "invalidateQueries");
    renderHook(() => useRunEvents(RUN, 0, false), { wrapper: makeWrapper(liveClient) });
    const liveEs = FakeEventSource.instances[1]!;
    act(() => {
      liveEs.open();
      liveEs.emit("run_event", makeEvent(10, "plan_proposed"));
      liveEs.emit("run_event", makeEvent(11, "state_changed", { from: "PLANNING", to: "RESEARCHING" }));
      vi.advanceTimersByTime(300);
    });
    expect(liveSpy).toHaveBeenCalledTimes(4);
    expect(mockFetch([])).toEqual([]);
  });
});
