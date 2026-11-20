import { describe, expect, it } from "vitest";

import type { RunDetail, RunEvent } from "../api/types";
import { formatDuration, pipelineFacts } from "./RunPipeline";

let id = 0;
const event = (type: string, at: string, payload: Record<string, unknown> = {}): RunEvent => ({
  id: ++id,
  type,
  payload,
  created_at: `2026-11-20T10:${at}Z`,
});
const changed = (from: string, to: string, at: string) => event("state_changed", at, { from, to });

function detail(state: RunDetail["state"]): RunDetail {
  return { state, decisions: [] } as unknown as RunDetail;
}

describe("pipelineFacts", () => {
  const events = [
    event("run_created", "00:00"),
    changed("QUEUED", "PLANNING", "00:00"),
    event("plan_proposed", "00:04", { version: 1, tasks: 2 }),
    changed("PLANNING", "AWAITING_PLAN_APPROVAL", "00:05"),
    event("decision_recorded", "01:05", { kind: "plan", decision: "approve" }),
    changed("AWAITING_PLAN_APPROVAL", "RESEARCHING", "01:05"),
    event("task_completed", "01:20", { task_id: "t1", status: "succeeded", evidence: 4 }),
  ];

  it("times each stage from the state changes and assigns its events", () => {
    const facts = pipelineFacts(detail("RESEARCHING"), events, Date.parse("2026-11-20T10:01:35Z"));
    expect(facts.planner).toMatchObject({ status: "done", elapsedMs: 5000 });
    expect(facts.plan_gate).toMatchObject({ status: "done", elapsedMs: 60000 });
    expect(facts.research).toMatchObject({ status: "running", elapsedMs: 30000 });
    expect(facts.writer.status).toBe("pending");
    expect(facts.planner.events.map((e) => e.type)).toEqual(["state_changed", "plan_proposed"]);
    expect(facts.research.events.map((e) => e.type)).toEqual(["state_changed", "task_completed"]);
  });

  it("marks where a run stopped and a revised writer", () => {
    const failed = [...events, changed("RESEARCHING", "FAILED", "02:00")];
    expect(pipelineFacts(detail("FAILED"), failed).research.status).toBe("failed");
    const revised = [
      ...events,
      changed("RESEARCHING", "WRITING", "02:00"),
      event("report_drafted", "02:10", { version: 1 }),
      changed("WRITING", "REVIEWING", "02:11"),
      changed("REVIEWING", "WRITING", "02:20"),
      event("report_drafted", "02:30", { version: 2 }),
      changed("WRITING", "REVIEWING", "02:31"),
      changed("REVIEWING", "AWAITING_REPORT_APPROVAL", "02:40"),
    ];
    const facts = pipelineFacts(detail("AWAITING_REPORT_APPROVAL"), revised);
    expect(facts.writer.status).toBe("revised");
    expect(facts.report_gate.status).toBe("waiting");
  });

  it("formats durations", () => {
    expect(formatDuration(820)).toBe("820 ms");
    expect(formatDuration(12_400)).toBe("12.4 s");
    expect(formatDuration(185_000)).toBe("3 min 5 s");
  });
});
