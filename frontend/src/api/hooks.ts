import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError, download, saveBlob, setCsrfToken, SLOW_TIMEOUT_MS } from "./client";
import { beginSignOut, signInPath } from "./session";
import type {
  AccessEntry,
  AccessRequest,
  AdminWorkspace,
  AiEngine,
  AiEngineTest,
  AiProviderId,
  ThinkingLevel,
  Artifact,
  AuditEvent,
  AuthConfig,
  Build,
  BriefInput,
  Decision,
  DocumentAnalysis,
  Evidence,
  ExportRecord,
  Invitation,
  InviteResult,
  Me,
  Member,
  PlanBody,
  PlatformOverview,
  ReportBody,
  ReviewRound,
  RunInspector,
  ServiceStatus,
  Role,
  RunDetail,
  RunEvent,
  RunSummary,
  RunUsage,
  Source,
  StylePersona,
  StyleRewrite,
  StyleSourceInput,
  UploadInfo,
  UploadSearchHit,
  WorkspaceInfo,
  WorkspaceUsage,
} from "./types";
import { TERMINAL_STATES } from "./types";

export const keys = {
  me: ["me"] as const,
  runs: (workspaceId: string) => ["runs", workspaceId] as const,
  run: (runId: string) => ["run", runId] as const,
  evidence: (runId: string) => ["evidence", runId] as const,
  workspace: (workspaceId: string) => ["workspace", workspaceId] as const,
  admin: ["admin"] as const,
};

export function useMe() {
  return useQuery({
    queryKey: keys.me,
    queryFn: async () => {
      try {
        const me = await api<Me>("/api/v1/auth/me");
        setCsrfToken(me.csrf_token);
        return me;
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) {
          setCsrfToken(null);
          return null;
        }
        throw error;
      }
    },
    staleTime: 60_000,
    retry: false,
  });
}

export function useBuild() {
  return useQuery({
    queryKey: ["build"],
    queryFn: () => api<Build>("/healthz"),
    staleTime: Infinity,
    retry: false,
  });
}

export function useSignOut() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const neonCfg = client.getQueryData<{ base_url?: string | null }>(["neon-auth-config"]);
      const baseUrl = (neonCfg?.base_url ?? import.meta.env.VITE_NEON_AUTH_URL ?? "").trim() || null;
      const logout = api<void>("/api/v1/auth/logout", { method: "POST" });
      if (baseUrl) {
        const { signOutNeonAuth } = await import("../lib/neonAuth");
        await Promise.all([logout, signOutNeonAuth(baseUrl)]);
      } else {
        await logout;
      }
    },
    onMutate: () => beginSignOut(),
    onSettled: () => {
      setCsrfToken(null);
      client.clear();
      window.location.assign(signInPath("signed_out"));
    },
  });
}

/** Public: the sign-in button label and whether access requests are taken. */
export function useAuthConfig() {
  return useQuery({
    queryKey: ["auth-config"],
    queryFn: () => api<AuthConfig>("/api/v1/auth/config"),
    staleTime: Infinity,
    retry: 1,
  });
}

/** Public: Managed Neon Auth configuration for email/password sign-up and sign-in.
 *  Fetched directly so the 159 KB @neon/auth SDK chunk is never downloaded unless enabled. */
export function useNeonAuthConfig() {
  return useQuery({
    queryKey: ["neon-auth-config"],
    queryFn: async (): Promise<{ enabled: boolean; base_url: string | null }> => {
      try {
        const res = await fetch("/api/v1/auth/neon/config", { credentials: "same-origin" });
        if (!res.ok) return { enabled: false, base_url: null };
        return (await res.json()) as { enabled: boolean; base_url: string | null };
      } catch {
        return { enabled: false, base_url: null };
      }
    },
    staleTime: Infinity,
    retry: false,
  });
}

/** Authenticate with Managed Neon Auth (sign-up or sign-in) and exchange JWT for AOS session. */
export function useNeonEmailAuth() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (params: {
      baseUrl: string;
      mode: "signup" | "signin";
      email: string;
      password: string;
      name?: string;
    }) => {
      const { authenticateWithNeonEmail } = await import("../lib/neonAuth");
      return authenticateWithNeonEmail(params);
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["me"] });
      await client.refetchQueries({ queryKey: ["me"] });
    },
  });
}

export type AccessRequestInput = { email: string; name: string; message?: string };

export function useRequestAccess() {
  return useMutation({
    mutationFn: (body: AccessRequestInput) =>
      api<{ status: "received"; message: string }>("/api/v1/access-requests", { method: "POST", body }),
  });
}

export function useCreateWorkspace() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (name: string) => api<WorkspaceInfo>("/api/v1/workspaces", { method: "POST", body: { name } }),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.me }),
    meta: { success: "Workspace created" },
  });
}

export function useWorkspace(workspaceId: string, enabled = true) {
  return useQuery({
    queryKey: keys.workspace(workspaceId),
    queryFn: () => api<WorkspaceInfo>(`/api/v1/workspaces/${workspaceId}`),
    enabled,
  });
}

export function useRenameWorkspace(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (name: string) =>
      api<WorkspaceInfo>(`/api/v1/workspaces/${workspaceId}`, { method: "PATCH", body: { name } }),
    onSuccess: (workspace) => {
      client.setQueryData(keys.workspace(workspaceId), workspace);
      void client.invalidateQueries({ queryKey: keys.me });
    },
    meta: { success: "Workspace renamed", error: "Could not rename the workspace" },
  });
}

export function useMembers(workspaceId: string, enabled = true) {
  return useQuery({
    queryKey: [...keys.workspace(workspaceId), "members"],
    queryFn: () => api<Member[]>(`/api/v1/workspaces/${workspaceId}/members`),
    enabled,
  });
}

export function useChangeRole(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ userId, role }: { userId: string; role: Role }) =>
      api<Member>(`/api/v1/workspaces/${workspaceId}/members/${userId}`, { method: "PATCH", body: { role } }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.workspace(workspaceId) });
      void client.invalidateQueries({ queryKey: keys.me });
    },
    meta: { success: "Role updated", error: "Could not change the role" },
  });
}

export function useRemoveMember(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (userId: string) =>
      api<void>(`/api/v1/workspaces/${workspaceId}/members/${userId}`, { method: "DELETE" }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.workspace(workspaceId) });
      void client.invalidateQueries({ queryKey: keys.me });
    },
    meta: { success: "Member removed", error: "Could not remove the member" },
  });
}

export function useInvitations(workspaceId: string, enabled = true) {
  return useQuery({
    queryKey: [...keys.workspace(workspaceId), "invitations"],
    queryFn: () => api<Invitation[]>(`/api/v1/workspaces/${workspaceId}/invitations`),
    enabled,
  });
}

export function useInvite(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; role: Role }) =>
      api<InviteResult>(`/api/v1/workspaces/${workspaceId}/invitations`, { method: "POST", body }),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.workspace(workspaceId) }),
  });
}

export function useRevokeInvitation(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (invitationId: string) =>
      api<void>(`/api/v1/workspaces/${workspaceId}/invitations/${invitationId}`, { method: "DELETE" }),
    onSettled: () => client.invalidateQueries({ queryKey: keys.workspace(workspaceId) }),
    meta: { success: "Invitation revoked", error: "Could not revoke the invitation" },
  });
}

export function useAdminSummary(enabled: boolean) {
  return useQuery({
    queryKey: [...keys.admin, "summary"],
    queryFn: () => api<{ pending_requests: number }>("/api/v1/admin/summary"),
    enabled,
    refetchInterval: 60_000,
  });
}

export function useAccessRequests(status: "pending" | "decided", enabled = true) {
  return useQuery({
    queryKey: [...keys.admin, "requests", status],
    queryFn: () => api<AccessRequest[]>(`/api/v1/admin/access-requests?status=${status}`),
    enabled,
  });
}

export type RequestDecision =
  | { id: string; decision: "approve"; workspaceId: string | null; role: Role }
  | { id: string; decision: "deny" };

type ApproveResult = { status: "approved"; workspace: "invited" | "added" | null };

export function useDecideRequest() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (input: RequestDecision): Promise<ApproveResult | null> => {
      if (input.decision === "approve") {
        return api<ApproveResult>(`/api/v1/admin/access-requests/${input.id}/approve`, {
          method: "POST",
          body: { workspace_id: input.workspaceId, role: input.role },
        });
      }
      await api<void>(`/api/v1/admin/access-requests/${input.id}/deny`, { method: "POST" });
      return null;
    },
    onSettled: () => client.invalidateQueries({ queryKey: keys.admin }),
    meta: { error: "Could not record the decision" },
  });
}

export function useAccessList(enabled = true) {
  return useQuery({
    queryKey: [...keys.admin, "access-list"],
    queryFn: () => api<AccessEntry[]>("/api/v1/admin/access-list"),
    enabled,
  });
}

export function useAddAccess() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; note?: string }) =>
      api<AccessEntry>("/api/v1/admin/access-list", { method: "POST", body }),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.admin }),
    meta: { success: "Added to the access list" },
  });
}

export function useRemoveAccess() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (entryId: string) => api<void>(`/api/v1/admin/access-list/${entryId}`, { method: "DELETE" }),
    onSettled: () => client.invalidateQueries({ queryKey: keys.admin }),
    meta: {
      success: "Access removed; that person was signed out everywhere",
      error: "Could not remove access",
    },
  });
}

export function usePlatformOverview(enabled = true) {
  return useQuery({
    queryKey: [...keys.admin, "overview"],
    queryFn: () => api<PlatformOverview>("/api/v1/admin/overview"),
    enabled,
    refetchInterval: 30_000,
  });
}

export function useAdminWorkspaces(enabled = true) {
  return useQuery({
    queryKey: [...keys.admin, "workspaces"],
    queryFn: () => api<AdminWorkspace[]>("/api/v1/admin/workspaces"),
    enabled,
  });
}

export function useRuns(workspaceId: string) {
  return useQuery({
    queryKey: keys.runs(workspaceId),
    queryFn: () => api<RunSummary[]>(`/api/v1/runs?workspace_id=${encodeURIComponent(workspaceId)}`),
    refetchInterval: (query) => {
      const runs = query.state.data;
      if (runs && runs.length > 0 && runs.every((r) => isTerminal(r.state))) return false;
      return 10_000;
    },
  });
}

export function useRun(runId: string) {
  return useQuery({
    queryKey: keys.run(runId),
    queryFn: () => api<RunDetail>(`/api/v1/runs/${runId}`),
  });
}

export function useEvidence(runId: string, enabled: boolean) {
  return useQuery({
    queryKey: keys.evidence(runId),
    queryFn: () => api<Evidence[]>(`/api/v1/runs/${runId}/evidence`),
    enabled,
  });
}

export function useSources(runId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["sources", runId],
    queryFn: () => api<Source[]>(`/api/v1/runs/${runId}/sources`),
    enabled,
  });
}

export function useUploads(workspaceId: string) {
  return useQuery({
    queryKey: ["uploads", workspaceId],
    queryFn: () => api<UploadInfo[]>(`/api/v1/workspaces/${workspaceId}/uploads`),
  });
}

export function useDocumentAnalysis(workspaceId: string, uploadId: string | null) {
  return useQuery({
    queryKey: ["upload-analysis", workspaceId, uploadId],
    queryFn: () => api<DocumentAnalysis>(`/api/v1/workspaces/${workspaceId}/uploads/${uploadId}/analysis`),
    enabled: Boolean(workspaceId && uploadId),
  });
}

export function useUploadSearch(workspaceId: string, query: string) {
  return useQuery({
    queryKey: ["upload-search", workspaceId, query],
    queryFn: () =>
      api<UploadSearchHit[]>(`/api/v1/workspaces/${workspaceId}/uploads/search?q=${encodeURIComponent(query)}`),
    enabled: query.trim().length >= 2,
  });
}

export function useAiEngine(workspaceId: string | undefined) {
  return useQuery({
    queryKey: ["ai-engine", workspaceId],
    queryFn: ({ signal }) => api<AiEngine>(`/api/v1/workspaces/${workspaceId}/ai-config`, { signal }),
    enabled: Boolean(workspaceId),
  });
}

export function useSaveAiEngine(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { provider: AiProviderId; model: string; api_key?: string; thinking_level?: ThinkingLevel | null }) =>
      api<AiEngine>(`/api/v1/workspaces/${workspaceId}/ai-config`, { method: "PUT", body }),
    onSuccess: (engine) => client.setQueryData(["ai-engine", workspaceId], engine),
    meta: { success: "Engine saved: new runs and rewrites use it", error: "Could not save the engine" },
  });
}

export function useRemoveAiEngine(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api<void>(`/api/v1/workspaces/${workspaceId}/ai-config`, { method: "DELETE" }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["ai-engine", workspaceId] }),
    meta: { success: "Workspace key removed", error: "Could not remove the key" },
  });
}

export function useTestAiEngine(workspaceId: string) {
  return useMutation({
    mutationFn: (body: { provider?: AiProviderId; model?: string; api_key?: string }) =>
      api<AiEngineTest>(`/api/v1/workspaces/${workspaceId}/ai-config/test`, { method: "POST", body, timeoutMs: SLOW_TIMEOUT_MS }),
    meta: { error: "Could not test the engine" },
  });
}

export function useStyleRewrite(workspaceId: string) {
  return useMutation({
    mutationFn: (input: StyleSourceInput & { persona: StylePersona; engine?: "auto" | "rules" }) =>
      api<StyleRewrite>(`/api/v1/workspaces/${workspaceId}/style/rewrite`, {
        method: "POST",
        body: input,
        timeoutMs: SLOW_TIMEOUT_MS,
      }),
    meta: { error: "Could not rewrite the text" },
  });
}

export function useUploadFile(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (file: File) => {
      const form = new FormData();
      form.append("file", file);
      return api<UploadInfo>(`/api/v1/workspaces/${workspaceId}/uploads`, { method: "POST", form });
    },
    onSuccess: () => client.invalidateQueries({ queryKey: ["uploads", workspaceId] }),
  });
}

export function useReindexUploads(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () =>
      api<{ documents: number; passages_before: number; passages_after: number }>(
        `/api/v1/workspaces/${workspaceId}/uploads/reindex`,
        { method: "POST", body: {}, timeoutMs: SLOW_TIMEOUT_MS },
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["uploads", workspaceId] }),
    meta: { error: "Could not re-index the documents" },
  });
}

export function useDeleteUpload(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (uploadId: string) =>
      api<void>(`/api/v1/workspaces/${workspaceId}/uploads/${uploadId}`, { method: "DELETE" }),
    onSettled: () => client.invalidateQueries({ queryKey: ["uploads", workspaceId] }),
    meta: { success: "Document deleted", error: "Could not delete the document" },
  });
}

export function useUsage(runId: string) {
  return useQuery({
    queryKey: ["usage", runId],
    queryFn: () => api<RunUsage>(`/api/v1/runs/${runId}/usage`),
  });
}

export function useWorkspaceUsage(workspaceId: string, days: number) {
  return useQuery({
    queryKey: ["workspace-usage", workspaceId, days],
    queryFn: () => api<WorkspaceUsage>(`/api/v1/workspaces/${workspaceId}/usage?days=${days}`),
  });
}

export function useReviews(runId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["reviews", runId],
    queryFn: () => api<ReviewRound[]>(`/api/v1/runs/${runId}/reviews`),
    enabled,
  });
}

export function useRunInspector(runId: string, enabled = true) {
  return useQuery({
    queryKey: ["inspector", runId],
    queryFn: ({ signal }) => api<RunInspector>(`/api/v1/runs/${runId}/inspector`, { signal }),
    enabled,
  });
}

/** Public service status (ADR 0035): polled slowly while healthy, every few seconds while the
 *  database is unavailable, so the banner clears on its own once the service recovers. */
export function useServiceStatus() {
  return useQuery({
    queryKey: ["service-status"],
    queryFn: ({ signal }) => api<ServiceStatus>("/api/v1/status", { signal, timeoutMs: 10_000 }),
    refetchInterval: (query) => (query.state.data?.status === "degraded" || query.state.error ? 10_000 : 60_000),
    retry: false,
  });
}

export function useReportVersion(runId: string, version: number | null) {
  return useQuery({
    queryKey: ["report-version", runId, version],
    queryFn: () => api<Artifact<ReportBody>>(`/api/v1/reports/${runId}/versions/${version}`),
    enabled: version !== null,
    staleTime: Infinity, // versions are immutable
  });
}

export function useExports(runId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["exports", runId],
    queryFn: () => api<ExportRecord[]>(`/api/v1/runs/${runId}/exports`),
    enabled,
  });
}

export function useExportReport(runId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (version: number) => {
      const file = await download(`/api/v1/reports/${runId}/versions/${version}/export`);
      saveBlob(file.blob, file.filename);
      return file;
    },
    onSettled: () => client.invalidateQueries({ queryKey: ["exports", runId] }),
    meta: { success: "Report downloaded" },
  });
}

/** The export as text on the clipboard: the same Markdown file the download gives, recorded
 *  as an export like any other. */
export function useCopyReport(runId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (version: number) => {
      const file = await download(`/api/v1/reports/${runId}/versions/${version}/export`);
      await navigator.clipboard.writeText(await file.blob.text());
      return file;
    },
    onSettled: () => client.invalidateQueries({ queryKey: ["exports", runId] }),
    meta: { success: "Markdown copied to the clipboard", error: "Could not copy the report" },
  });
}

export function useEditPlan(runId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ baseVersion, plan }: { baseVersion: number; plan: PlanBody }) =>
      api<Artifact<PlanBody>>(`/api/v1/runs/${runId}/plan`, { method: "PUT", body: { base_version: baseVersion, plan } }),
    onSettled: () => client.invalidateQueries({ queryKey: keys.run(runId) }),
    meta: { success: "Plan saved as a new version" },
  });
}

export function useCreateRun(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ brief, idempotencyKey }: { brief: BriefInput; idempotencyKey: string }) =>
      api<RunDetail>("/api/v1/runs", {
        method: "POST",
        body: { workspace_id: workspaceId, brief },
        headers: { "Idempotency-Key": idempotencyKey },
      }),
    onSuccess: (run) => {
      client.setQueryData(keys.run(run.id), run);
      void client.invalidateQueries({ queryKey: keys.runs(workspaceId) });
    },
    meta: { success: "Brief submitted; the planner is working on it" },
  });
}

export type DecisionInput = {
  kind: "plan" | "report";
  version: number;
  digest: string;
  decision: "approve" | "reject" | "revise";
  comment?: string;
};

export function useDecide(runId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ kind, ...body }: DecisionInput) =>
      api<Decision>(
        kind === "plan" ? `/api/v1/runs/${runId}/plan-decisions` : `/api/v1/reports/${runId}/decisions`,
        { method: "POST", body },
      ),
    onSettled: () => client.invalidateQueries({ queryKey: keys.run(runId) }),
    meta: { success: "Decision recorded" },
  });
}

export function useDeleteRun(runId: string, workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api<void>(`/api/v1/runs/${runId}`, { method: "DELETE" }),
    onSuccess: () => {
      client.removeQueries({ queryKey: keys.run(runId) });
      void client.invalidateQueries({ queryKey: keys.runs(workspaceId) });
    },
    meta: { success: "Run deleted" },
  });
}

export function useAuditLog(workspaceId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["audit", workspaceId],
    queryFn: () => api<AuditEvent[]>(`/api/v1/workspaces/${workspaceId}/audit?limit=100`),
    enabled,
  });
}

/** Keeps the browser tab title meaningful for each page (screen readers announce it too). */
export function useDocumentTitle(title: string | null | undefined) {
  useEffect(() => {
    document.title = title ? `${title} · Agent Orchestration` : "Agent Orchestration System";
  }, [title]);
}

export function useRunAction(runId: string, action: "cancel" | "retry") {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api<RunDetail>(`/api/v1/runs/${runId}/${action}`, { method: "POST" }),
    onSuccess: (run) => client.setQueryData(keys.run(runId), run),
    onError: () => client.invalidateQueries({ queryKey: keys.run(runId) }),
    meta: { success: action === "cancel" ? "Cancellation requested" : "Retry started" },
  });
}

export type StreamStatus = "connecting" | "live" | "reconnecting" | "ended";

/** One SSE frame as a run event, or null if it is not one: a malformed frame (a proxy's
 *  error page, a truncated message) is dropped rather than crashing the page. */
export function parseRunEvent(data: string): RunEvent | null {
  try {
    const value = JSON.parse(data) as Partial<RunEvent> | null;
    if (value && typeof value.id === "number" && typeof value.type === "string" && typeof value.created_at === "string") {
      return { ...value, payload: value.payload && typeof value.payload === "object" ? value.payload : {} } as RunEvent;
    }
  } catch {
    // fall through
  }
  return null;
}

type InvalidationTarget = "run" | "usage" | "reviews" | "inspector" | "evidence" | "sources" | "exports";

const EVENT_INVALIDATIONS: Record<string, readonly InvalidationTarget[]> = {
  run_created: ["run"],
  // Keeps run/usage/reviews/inspector in sync on state transitions (and satisfies hooks.sse.test.tsx).
  state_changed: ["run", "usage", "reviews", "inspector"],
  plan_proposed: ["run"],
  plan_edited: ["run"],
  decision_recorded: ["run"],
  source_collected: ["evidence", "sources"],
  source_failed: ["sources"],
  search_results_filtered: [],
  task_completed: ["evidence", "sources", "usage"],
  budget_exhausted: ["usage", "inspector"],
  report_drafted: ["run", "usage", "inspector"],
  review_completed: ["run", "reviews", "inspector"],
  report_exported: ["exports"],
  run_retried: ["run"],
  retry_scheduled: ["usage", "inspector"],
  step_failed: ["usage", "inspector"],
  tool_calls_abandoned: ["usage", "inspector"],
};
const DEFAULT_INVALIDATIONS: readonly InvalidationTarget[] = ["run"];
const END_INVALIDATIONS: readonly InvalidationTarget[] = ["run", "usage", "reviews", "inspector"];
const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000, 15_000] as const;
const EVENT_BATCH_MS = 16;

/** Live run timeline over server-sent events. Tracks Last-Event-ID / `?after=` cursor and
 *  explicitly reconnects with exponential backoff (and immediately on browser `online` or
 *  `aos:service-recovered`) if the stream closes unexpectedly. Batches rapid event frames into
 *  a single React state commit, invalidates only the query keys each event type affects, never
 *  reconnects once a run is terminal, and skips redundant invalidation storms when replaying
 *  an already-terminal run. Note: initial SSE replay still opens on terminal runs because
 *  RunPage has no separate REST endpoint for historical timeline events (and hooks.sse.test.tsx
 *  verifies terminal replay batching). Bump `epoch` (e.g. after a retry) to subscribe again. */
export function useRunEvents(
  runId: string,
  epoch = 0,
  isAlreadyTerminal = false,
): { events: RunEvent[]; status: StreamStatus } {
  const client = useQueryClient();
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [status, setStatus] = useState<StreamStatus>("connecting");
  const seen = useRef(new Set<number>());
  const lastEventIdRef = useRef(0);
  const cleanEndRef = useRef(false);
  const terminalRef = useRef(isAlreadyTerminal);
  terminalRef.current = isAlreadyTerminal;

  useEffect(() => {
    seen.current = new Set();
    lastEventIdRef.current = 0;
    cleanEndRef.current = false;
    setEvents([]);
    setStatus("connecting");

    let disposed = false;
    let source: EventSource | null = null;
    let isOpen = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
    let batchTimer: ReturnType<typeof setTimeout> | undefined;
    let refreshTimer: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;
    let sawTerminalEventInReplay = false;
    let eventQueue: RunEvent[] = [];
    const pending = new Set<InvalidationTarget>();

    const isKnownTerminal = () => {
      if (terminalRef.current) return true;
      const cached = client.getQueryData<RunDetail>(keys.run(runId));
      return cached ? isTerminal(cached.state) : false;
    };

    const shouldSkipTerminalStorm = () => {
      if (isKnownTerminal()) return true;
      if (!cleanEndRef.current || !sawTerminalEventInReplay) return false;
      const queryState = client.getQueryState(keys.run(runId));
      return queryState?.data === undefined && queryState?.fetchStatus === "fetching";
    };

    const invalidateTarget = (target: InvalidationTarget) => {
      switch (target) {
        case "run":
          void client.invalidateQueries({ queryKey: keys.run(runId) });
          break;
        case "evidence":
          void client.invalidateQueries({ queryKey: keys.evidence(runId) });
          break;
        default:
          void client.invalidateQueries({ queryKey: [target, runId] });
          break;
      }
    };

    const flushRefresh = () => {
      refreshTimer = undefined;
      if (disposed || pending.size === 0) return;
      if (shouldSkipTerminalStorm()) {
        pending.clear();
        return;
      }
      for (const target of pending) invalidateTarget(target);
      pending.clear();
    };

    const refresh = (targets: readonly InvalidationTarget[]) => {
      if (targets.length === 0 || isKnownTerminal()) return;
      for (const target of targets) pending.add(target);
      refreshTimer ??= setTimeout(flushRefresh, 250);
    };

    const flushEvents = () => {
      batchTimer = undefined;
      if (disposed || eventQueue.length === 0) return;
      const batch = eventQueue;
      eventQueue = [];
      setEvents((current) => (current.length === 0 ? batch : [...current, ...batch]));
    };

    const scheduleReconnect = () => {
      if (disposed || cleanEndRef.current || isKnownTerminal() || reconnectTimer !== undefined) return;
      const delay = RECONNECT_DELAYS_MS[Math.min(attempt, RECONNECT_DELAYS_MS.length - 1)]!;
      attempt += 1;
      setStatus("reconnecting");
      reconnectTimer = setTimeout(() => {
        reconnectTimer = undefined;
        connect();
      }, delay);
    };

    const connect = () => {
      if (disposed || cleanEndRef.current) return;
      if (reconnectTimer !== undefined) {
        clearTimeout(reconnectTimer);
        reconnectTimer = undefined;
      }
      isOpen = false;
      source?.close();
      const after = lastEventIdRef.current;
      const url = after > 0 ? `/api/v1/runs/${runId}/events?after=${after}` : `/api/v1/runs/${runId}/events`;
      const es = new EventSource(url, { withCredentials: true });
      source = es;

      es.onopen = () => {
        if (disposed || source !== es) return;
        isOpen = true;
        attempt = 0;
        setStatus("live");
      };

      es.onerror = () => {
        if (disposed || source !== es || cleanEndRef.current) return;
        isOpen = false;
        if (isKnownTerminal()) {
          cleanEndRef.current = true;
          es.close();
          setStatus("ended");
          return;
        }
        setStatus("reconnecting");
        if (es.readyState === EventSource.CLOSED) {
          es.close();
          scheduleReconnect();
        }
      };

      es.addEventListener("run_event", (message) => {
        if (disposed || source !== es) return;
        const event = parseRunEvent((message as MessageEvent<string>).data);
        if (event === null || seen.current.has(event.id)) return;
        seen.current.add(event.id);
        if (event.id > lastEventIdRef.current) lastEventIdRef.current = event.id;
        attempt = 0;
        if (event.type === "state_changed" && isTerminal(String(event.payload.to ?? ""))) {
          sawTerminalEventInReplay = true;
        }
        eventQueue.push(event);
        batchTimer ??= setTimeout(flushEvents, EVENT_BATCH_MS);
        refresh(EVENT_INVALIDATIONS[event.type] ?? DEFAULT_INVALIDATIONS);
      });

      es.addEventListener("end", () => {
        if (disposed || source !== es) return;
        cleanEndRef.current = true;
        isOpen = false;
        if (batchTimer !== undefined) {
          clearTimeout(batchTimer);
          batchTimer = undefined;
        }
        flushEvents();
        es.close();
        setStatus("ended");
        if (shouldSkipTerminalStorm()) {
          if (refreshTimer !== undefined) {
            clearTimeout(refreshTimer);
            refreshTimer = undefined;
          }
          pending.clear();
          return;
        }
        refresh(END_INVALIDATIONS);
      });
    };

    const reconnectNow = () => {
      if (disposed || cleanEndRef.current || isKnownTerminal()) return;
      if (source && isOpen && source.readyState !== EventSource.CLOSED) return;
      attempt = 0;
      setStatus("reconnecting");
      connect();
    };

    window.addEventListener("online", reconnectNow);
    window.addEventListener("aos:service-recovered", reconnectNow);
    connect();

    return () => {
      disposed = true;
      isOpen = false;
      window.removeEventListener("online", reconnectNow);
      window.removeEventListener("aos:service-recovered", reconnectNow);
      source?.close();
      if (reconnectTimer !== undefined) clearTimeout(reconnectTimer);
      if (batchTimer !== undefined) clearTimeout(batchTimer);
      if (refreshTimer !== undefined) clearTimeout(refreshTimer);
    };
  }, [runId, client, epoch]);

  return { events, status };
}

export function isTerminal(state: string): boolean {
  return TERMINAL_STATES.has(state as never);
}
