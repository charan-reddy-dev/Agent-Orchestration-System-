import { screen, within } from "@testing-library/react";
import { Outlet } from "react-router";
import { describe, expect, it } from "vitest";

import type { Me, PlatformOverview } from "../api/types";
import { mockFetch, renderRoutes } from "../test/utils";
import { AdminConsolePage } from "./AdminConsolePage";

function me(isPlatformAdmin: boolean): Me {
  return {
    user_id: "u1", email: "boss@example.test", display_name: "Boss", csrf_token: "t",
    memberships: [{ workspace_id: "w1", workspace_name: "Team", role: "admin" }],
    deployment: { environment: "test", agent_mode: "fake" },
    is_platform_admin: isPlatformAdmin, can_create_workspace: true,
  };
}

const OVERVIEW: PlatformOverview = {
  users: [
    { id: "u1", display_name: "Boss", email: "boss@example.test", created_at: "2026-11-01T10:00:00Z",
      last_login_at: "2026-11-20T10:00:00Z", workspaces: 1, platform_admin: true },
    { id: "u2", display_name: "Erin", email: "erin@example.test", created_at: "2026-11-02T10:00:00Z",
      last_login_at: null, workspaces: 1, platform_admin: false },
  ],
  workspaces: [
    { id: "w1", name: "Team", created_at: "2026-11-01T10:00:00Z", runs: 3, last_run_at: "2026-11-20T09:00:00Z",
      members: [{ display_name: "Boss", email: "boss@example.test", role: "admin" }] },
    { id: "w2", name: "Erin's Research Workspace", created_at: "2026-11-02T10:00:00Z", runs: 2, last_run_at: null,
      members: [{ display_name: "Erin", email: "erin@example.test", role: "admin" }] },
  ],
  run_states: { SUCCEEDED: 2, AWAITING_PLAN_APPROVAL: 2, FAILED: 1 },
  job_states: { DONE: 3, WAITING: 2 },
  failed_jobs: [{ run_id: "r9", workspace: "Team", state: "FAILED", attempts: 5, last_error: "worker: timeout",
                  updated_at: "2026-11-20T08:00:00Z" }],
  models: [{ model: "gemini-4-hydrogen", calls: 12, errors: 1, avg_latency_ms: 4200, p95_latency_ms: 9100,
             input_tokens: 10000, output_tokens: 2000 }],
  model_window_days: 7,
};

function render(admin: boolean) {
  mockFetch([
    { path: "/api/v1/admin/overview", body: OVERVIEW },
    { path: "/api/v1/admin/summary", body: { pending_requests: 1 } },
  ]);
  renderRoutes(
    [{ element: <Outlet context={me(admin)} />, children: [
      { path: "admin", element: <AdminConsolePage /> },
      { index: true, element: <p>home</p> },
    ] }],
    "/admin",
  );
}

describe("AdminConsolePage", () => {
  it("shows people, workspaces, runs, stopped jobs and model latency", async () => {
    render(true);
    expect(await screen.findByRole("heading", { name: "Admin console" })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Manage access (1 waiting)" })).toHaveAttribute("href", "/admin/access");
    const models = screen.getByRole("heading", { name: "Model calls (last 7 days)" }).closest("section") as HTMLElement;
    expect(within(models).getByText("gemini-4-hydrogen")).toBeInTheDocument();
    expect(within(models).getByText("4.2 s")).toBeInTheDocument();
    expect(within(models).getByText("9.1 s")).toBeInTheDocument();
    expect(screen.getByText("worker: timeout")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Team" })).toHaveAttribute("href", "/w/w1/runs");
    expect(screen.queryByRole("link", { name: "Erin's Research Workspace" })).toBeNull();
    expect(screen.getByText("Platform admin")).toBeInTheDocument();
  });

  it("sends everyone else home", async () => {
    render(false);
    expect(await screen.findByText("home")).toBeInTheDocument();
  });
});
