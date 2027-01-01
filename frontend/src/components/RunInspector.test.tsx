import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { RunInspector as Inspector } from "../api/types";
import * as diffModule from "../lib/diff";
import { mockFetch, renderRoutes } from "../test/utils";
import { RunInspector } from "./RunInspector";

const RUN = "11111111-1111-1111-1111-111111111111";

const INSPECTOR: Inspector = {
  run_id: RUN,
  state: "AWAITING_REPORT_APPROVAL",
  state_durations_ms: { PLANNING: 1200, RESEARCHING: 64000 },
  steps: [
    {
      step: "writer",
      kind: "llm",
      calls: 2,
      input_tokens: 900,
      output_tokens: 300,
      latency_ms: 2400,
      estimated_cost: "0.0021",
      actual_cost: "0.0019",
    },
  ],
  retries: [{ at: "2026-12-22T10:00:00Z", attempt: 1, delay_seconds: 2, reason: "writer unavailable (circuit open after 5 failures)", circuit_open: true }],
  failures: [],
  critic: [
    {
      report_version: 1,
      review_round: 1,
      outcome: "revise",
      next: "WRITING",
      at: "2026-12-22T10:01:00Z",
      reasons: [
        {
          severity: "blocker",
          category: "unsupported_claim",
          source: "deterministic",
          claim_ids: ["planted"],
          requested_action: "The figure(s) 37 in claim planted do not appear in its cited passages.",
        },
      ],
    },
    { report_version: 2, review_round: 2, outcome: "pass", next: "AWAITING_REPORT_APPROVAL", at: "2026-12-22T10:02:00Z", reasons: [] },
  ],
  versions: [
    {
      version: 1,
      claims: 2,
      citations: 2,
      citation_validity: 1,
      numeric_fidelity: 0.5,
      lexical_support: 1,
      uniformity_risk_pct: 61.5,
      source_overlap_pct: 14.2,
      findings: { blocker: 1 },
      review_outcome: "revise",
      score: 75,
      text: ["## Findings", "[planted] Backups ran 37 times (e1)", "[c2] Restores are tested (e2)"],
    },
    {
      version: 2,
      claims: 2,
      citations: 2,
      citation_validity: 1,
      numeric_fidelity: null,
      lexical_support: 1,
      findings: {},
      review_outcome: "pass",
      score: 100,
      text: ["## Findings", "[l2] Some figures could not be verified (e1)", "[c2] Restores are tested (e2)"],
    },
  ],
  diffs: [
    {
      from_version: 1,
      to_version: 2,
      preserved: 2,
      total_before: 3,
      preservation: 0.6667,
      removed: [{ kind: "number", value: "37", claim_ids: ["planted"], requested: true, requested_by: "review finding" }],
      added: [],
      unrequested_removals: 0,
    },
  ],
  budgets: [
    { name: "Automatic review rounds", used: 2, limit: 2, unit: "rounds" },
    { name: "Estimated spend", used: 0.0019, limit: 1, unit: "USD" },
  ],
};

function show(body: unknown = INSPECTOR, status = 200) {
  mockFetch([{ path: `/api/v1/runs/${RUN}/inspector`, status, body }]);
  return renderRoutes([{ path: "/", element: <RunInspector runId={RUN} /> }], "/");
}

describe("RunInspector", () => {
  it("scores each version and shows what the revision changed", async () => {
    show();
    expect(await screen.findByTestId("fidelity-v1")).toHaveTextContent("75/100");
    expect(screen.getByTestId("fidelity-v1")).toHaveTextContent("14.2%");
    expect(screen.getByTestId("fidelity-v1")).toHaveTextContent("61.5%");
    expect(screen.getByTestId("fidelity-v2")).toHaveTextContent("100/100");
    expect(screen.getByTestId("anchor-summary")).toHaveTextContent("Anchors preserved 2/3 (67%)");
    expect(screen.getByTestId("anchor-summary")).toHaveTextContent("every removal was asked for");
    const diff = screen.getByRole("table", { name: "Changes from version 1 to 2" });
    expect(within(diff).getByText("[planted] Backups ran 37 times (e1)").closest("tr")).toHaveClass("diff-changed");
  });

  it("warns about removals nobody asked for", async () => {
    show({
      ...INSPECTOR,
      diffs: [
        {
          ...INSPECTOR.diffs[0],
          removed: [{ kind: "number", value: "37", claim_ids: ["c1"], requested: false, requested_by: null }],
          unrequested_removals: 1,
        },
      ],
    });
    const summary = await screen.findByTestId("anchor-summary");
    expect(summary).toHaveClass("banner-warning");
    expect(summary).toHaveTextContent("1 removal(s) nobody asked for");
    expect(screen.getByText("not requested", { exact: false })).toBeInTheDocument();
  });

  it("shows the execution trace, the critic's reasons and the budgets", async () => {
    show();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Execution trace" }));
    expect(screen.getByText("circuit open")).toBeInTheDocument();
    expect(screen.getByText("$0.0019")).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Critic" }));
    expect(screen.getByText(/The figure\(s\) 37 in claim planted/)).toBeInTheDocument();
    expect(screen.getByText("No findings.")).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Budgets" }));
    expect(screen.getByRole("meter", { name: "Automatic review rounds" })).toHaveAttribute("aria-valuenow", "2");
    expect(screen.getByText(/2 of 2 rounds · limit reached/)).toBeInTheDocument();
  });

  it("has a clear empty state before the first draft", async () => {
    show({ ...INSPECTOR, versions: [], diffs: [], critic: [], retries: [], steps: [] });
    expect(await screen.findByText("No report yet")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("tab", { name: "Execution trace" }));
    expect(screen.getByTestId("no-retries")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Critic" }));
    expect(screen.getByText("No review yet")).toBeInTheDocument();
  });

  it("explains a failure to load", async () => {
    show({ error: { code: "not_found", message: "Run not found", request_id: "r9" } }, 404);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the inspector");
  });

  it("skips recomputing diffLines when inspector refetches with unchanged text arrays", async () => {
    const spy = vi.spyOn(diffModule, "diffLines");
    const first = structuredClone(INSPECTOR);
    const second = structuredClone(INSPECTOR);
    let current = first;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(current), { status: 200, headers: { "Content-Type": "application/json" } })),
    );
    const { QueryClientProvider } = await import("@tanstack/react-query");
    const { createQueryClient } = await import("../api/queryClient");
    const { render } = await import("@testing-library/react");
    const client = createQueryClient();
    client.setDefaultOptions({ queries: { retry: false } });
    render(
      <QueryClientProvider client={client}>
        <RunInspector runId={RUN} />
      </QueryClientProvider>,
    );
    await screen.findByTestId("fidelity-v1");
    expect(spy).toHaveBeenCalledTimes(1);

    // Refetch returns a brand-new Inspector object with identical before/after text lines.
    current = second;
    await client.refetchQueries({ queryKey: ["inspector", RUN] });
    expect(spy).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });
});
