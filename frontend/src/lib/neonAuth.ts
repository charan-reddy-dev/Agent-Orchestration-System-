import { createAuthClient } from "@neon/auth";
import { BetterAuthReactAdapter } from "@neon/auth/react/adapters";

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

function createClient(baseUrl: string) {
  return createAuthClient(baseUrl, { adapter: BetterAuthReactAdapter() });
}

export type NeonAuthClient = ReturnType<typeof createClient>;

let cached: { baseUrl: string; client: NeonAuthClient } | null = null;

export function getNeonAuthClient(baseUrl: string): NeonAuthClient {
  const normalized = baseUrl.replace(/\/+$/, "");
  if (!cached || cached.baseUrl !== normalized) {
    cached = { baseUrl: normalized, client: createClient(normalized) };
  }
  return cached.client;
}

export function resetNeonAuthClientCache(): void {
  cached = null;
}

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
    ? { enabled: true, base_url: envUrl.replace(/\/+$/, "") }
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

export async function authenticateWithNeonEmail(params: {
  baseUrl: string;
  mode: "signup" | "signin";
  email: string;
  password: string;
  name?: string;
}): Promise<{ user: NeonUserSummary | null; exchange: NeonExchangeResult }> {
  const client = getNeonAuthClient(params.baseUrl);
  const email = params.email.trim();
  const displayName = (params.name ?? "").trim() || email.split("@")[0] || "User";

  let authResult: { data?: { user?: unknown } | null; error?: { message?: string } | null };
  try {
    authResult =
      params.mode === "signup"
        ? await client.signUp.email({ email, password: params.password, name: displayName })
        : await client.signIn.email({ email, password: params.password });
  } catch (err) {
    throw new Error(
      err instanceof Error
        ? err.message
        : params.mode === "signup"
          ? "Could not create your account."
          : "Invalid email or password.",
    );
  }

  if (authResult?.error) {
    throw new Error(
      authResult.error.message ||
        (params.mode === "signup" ? "Could not create your account." : "Invalid email or password."),
    );
  }

  const sessionRes = await client.getSession().catch(() => null);
  let tokenRes: { data?: { token?: string } | null; error?: { message?: string } | null };
  try {
    tokenRes = await client.token();
  } catch (err) {
    throw new Error(
      err instanceof Error ? err.message : "Could not obtain a session token from Neon Auth.",
    );
  }
  if (tokenRes?.error || !tokenRes?.data?.token) {
    throw new Error(tokenRes?.error?.message || "Could not obtain a session token from Neon Auth.");
  }

  const exchange = await exchangeNeonJwt(tokenRes.data.token);
  const user = (sessionRes?.data?.user ?? authResult.data?.user ?? null) as NeonUserSummary | null;
  return { user, exchange };
}

export async function signOutNeonAuth(baseUrl: string | null | undefined): Promise<void> {
  if (!baseUrl) return;
  try {
    await getNeonAuthClient(baseUrl).signOut();
  } catch {
    // Clearing the first-party AOS cookie still signs the user out even if Neon Auth is unreachable.
  }
}
