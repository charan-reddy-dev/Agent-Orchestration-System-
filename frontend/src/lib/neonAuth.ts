import { api } from "../api/client";

export interface NeonAuthConfig {
  enabled: boolean;
  base_url: string | null;
}

export interface NeonExchangeResult {
  authenticated: boolean;
  user_id: string;
  email_verified: boolean;
}

export interface NeonUserSummary {
  id: string;
  email: string;
  name?: string | null;
  emailVerified?: boolean;
}

interface BetterAuthResponse<T> {
  data: T | null;
  error: { message?: string; code?: string } | null;
  jwt: string | null;
}

function normalizeBaseUrl(baseUrl: string): string {
  return baseUrl.replace(/\/+$/, "");
}

function extractErrorMessage(body: unknown, status: number, statusText: string, fallback: string): string {
  if (body && typeof body === "object") {
    const rec = body as { message?: unknown; error?: unknown };
    if (typeof rec.message === "string" && rec.message) return rec.message;
    if (rec.error && typeof rec.error === "object") {
      const nested = (rec.error as { message?: unknown }).message;
      if (typeof nested === "string" && nested) return nested;
    }
    if (typeof rec.error === "string" && rec.error) return rec.error;
  }
  return status > 0 ? `HTTP ${status} ${statusText}`.trim() || fallback : fallback;
}

async function betterAuthFetch<T>(
  baseUrl: string,
  path: string,
  options: { method: "GET" | "POST"; body?: Record<string, unknown>; fallbackError: string },
): Promise<BetterAuthResponse<T>> {
  const headers: Record<string, string> = { Accept: "application/json" };
  let serializedBody: string | undefined;
  if (options.method === "POST") {
    headers["Content-Type"] = "application/json";
    serializedBody = JSON.stringify(options.body ?? {});
  }
  const response = await fetch(`${normalizeBaseUrl(baseUrl)}${path}`, {
    method: options.method,
    headers,
    credentials: "include",
    ...(serializedBody !== undefined ? { body: serializedBody } : {}),
  });
  const jwt = response.headers?.get("set-auth-jwt") ?? null;
  const payload = (await response.json().catch(() => null)) as unknown;
  if (!response.ok) {
    return {
      data: null,
      error: {
        message: extractErrorMessage(payload, response.status, response.statusText, options.fallbackError),
        code:
          payload && typeof payload === "object" && typeof (payload as { code?: unknown }).code === "string"
            ? ((payload as { code: string }).code)
            : undefined,
      },
      jwt,
    };
  }
  return { data: payload as T | null, error: null, jwt };
}

/** Retained as a no-op for callers/tests; direct fetch holds no client cache. */
export function resetNeonAuthClientCache(): void {}

export async function fetchNeonAuthConfig(): Promise<NeonAuthConfig> {
  try {
    const res = await fetch("/api/v1/auth/neon/config", { credentials: "same-origin" });
    if (res.ok) {
      const data = (await res.json()) as NeonAuthConfig;
      if (data.enabled && data.base_url) return data;
    }
  } catch {
    // Fall back to build-time VITE_NEON_AUTH_URL if backend config is not reachable.
  }
  const envUrl = import.meta.env.VITE_NEON_AUTH_URL?.trim();
  return envUrl
    ? { enabled: true, base_url: normalizeBaseUrl(envUrl) }
    : { enabled: false, base_url: null };
}

async function exchangeNeonJwt(token: string): Promise<NeonExchangeResult> {
  return api<NeonExchangeResult>("/api/v1/auth/neon/exchange", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
    },
  });
}

/** Direct Better Auth HTTP calls matching @neon/auth's 5 endpoints (sign-up/email, sign-in/email,
 *  get-session, token, sign-out) without pulling the 159 kB SDK bundle. */
export async function authenticateWithNeonEmail(params: {
  baseUrl: string;
  mode: "signup" | "signin";
  email: string;
  password: string;
  name?: string;
}): Promise<{ user: NeonUserSummary | null; exchange: NeonExchangeResult }> {
  const email = params.email.trim();
  const displayName = (params.name ?? "").trim() || email.split("@")[0] || "User";
  const fallback =
    params.mode === "signup" ? "Could not create your account." : "Invalid email or password.";

  let authResult: BetterAuthResponse<{ user?: unknown; token?: string | null }>;
  try {
    authResult =
      params.mode === "signup"
        ? await betterAuthFetch(params.baseUrl, "/sign-up/email", {
            method: "POST",
            body: { email, password: params.password, name: displayName },
            fallbackError: fallback,
          })
        : await betterAuthFetch(params.baseUrl, "/sign-in/email", {
            method: "POST",
            body: { email, password: params.password },
            fallbackError: fallback,
          });
  } catch (err) {
    throw new Error(err instanceof Error ? err.message : fallback);
  }

  if (authResult.error) {
    throw new Error(authResult.error.message || fallback);
  }

  const sessionRes = await betterAuthFetch<{ session?: unknown; user?: unknown }>(
    params.baseUrl,
    "/get-session",
    { method: "GET", fallbackError: "Could not read your session." },
  ).catch(() => null);

  let tokenRes: BetterAuthResponse<{ token?: string }>;
  try {
    tokenRes = await betterAuthFetch(params.baseUrl, "/token", {
      method: "GET",
      fallbackError: "Could not obtain a session token from Neon Auth.",
    });
  } catch (err) {
    throw new Error(
      err instanceof Error ? err.message : "Could not obtain a session token from Neon Auth.",
    );
  }
  const token = tokenRes.data?.token ?? tokenRes.jwt ?? null;
  if (tokenRes.error || !token) {
    throw new Error(tokenRes.error?.message || "Could not obtain a session token from Neon Auth.");
  }

  const exchange = await exchangeNeonJwt(token);
  const user = (sessionRes?.data?.user ?? authResult.data?.user ?? null) as NeonUserSummary | null;
  return { user, exchange };
}

export async function signOutNeonAuth(baseUrl: string | null | undefined): Promise<void> {
  if (!baseUrl) return;
  try {
    await betterAuthFetch(baseUrl, "/sign-out", {
      method: "POST",
      body: {},
      fallbackError: "Could not sign out from Neon Auth.",
    });
  } catch {
    // Clearing the first-party AOS cookie still signs the user out even if Neon Auth is unreachable.
  }
}
