import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { resetNeonAuthClientCache, signOutNeonAuth } from "../lib/neonAuth";
import { mockFetch, renderRoutes } from "../test/utils";
import { SignInPage } from "./SignInPage";

const NEON_BASE = "https://auth.example.neon.tech/neondb/auth";

function renderSignIn(initialPath = "/signin") {
  return renderRoutes(
    [
      { path: "/signin", element: <SignInPage /> },
      { path: "/", element: <p>workspace home</p> },
    ],
    initialPath,
  );
}

describe("SignInPage with Neon Managed Better Auth", () => {
  it("creates an account with email and password, reads back user, exchanges JWT, and navigates", async () => {
    resetNeonAuthClientCache();
    let signedIn = false;
    const fetchCalls: {
      method: string;
      url: string;
      auth?: string;
      credentials?: RequestCredentials;
      body?: unknown;
    }[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        const headers = (init?.headers ?? {}) as Record<string, string>;
        fetchCalls.push({
          method,
          url,
          auth: headers.Authorization,
          credentials: init?.credentials,
          body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
        });
        if (url === "/api/v1/auth/config") {
          return new Response(JSON.stringify({ provider_label: "Google", signup_mode: "open" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url === "/api/v1/auth/neon/config") {
          return new Response(JSON.stringify({ enabled: true, base_url: NEON_BASE }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url === `${NEON_BASE}/sign-up/email` && method === "POST") {
          return new Response(
            JSON.stringify({
              token: null,
              user: { id: "u-neon-1", email: "newuser@example.com", name: "New User", emailVerified: false },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url === `${NEON_BASE}/get-session` && method === "GET") {
          return new Response(
            JSON.stringify({
              session: { id: "s-1" },
              user: { id: "u-neon-1", email: "newuser@example.com", name: "New User", emailVerified: false },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url === `${NEON_BASE}/token` && method === "GET") {
          return new Response(JSON.stringify({ token: "neon.jwt.token" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url === "/api/v1/auth/neon/exchange" && method === "POST") {
          signedIn = true;
          return new Response(
            JSON.stringify({
              authenticated: true,
              user_id: "00000000-0000-0000-0000-000000000001",
              email_verified: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url === "/api/v1/auth/me") {
          if (!signedIn) {
            return new Response(JSON.stringify({ error: { code: "unauthenticated", message: "no session" } }), {
              status: 401,
              headers: { "Content-Type": "application/json" },
            });
          }
          return new Response(
            JSON.stringify({
              user_id: "00000000-0000-0000-0000-000000000001",
              email: "newuser@example.com",
              display_name: "New User",
              csrf_token: "csrf-123",
              memberships: [],
              deployment: { environment: "dev", agent_mode: "fake" },
              is_platform_admin: false,
              can_create_workspace: true,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    const user = userEvent.setup();
    renderSignIn();

    await user.click(await screen.findByRole("button", { name: "Sign up" }));
    await user.type(screen.getByLabelText("Full name"), "New User");
    await user.type(screen.getByLabelText("Email address"), "newuser@example.com");
    await user.type(screen.getByLabelText("Password"), "StrongPass!123");
    await user.click(screen.getByRole("button", { name: "Create account" }));

    // Confirms navigation after /api/v1/auth/me reads the signed-in user back.
    expect(await screen.findByText("workspace home")).toBeInTheDocument();
    const signup = fetchCalls.find((c) => c.url === `${NEON_BASE}/sign-up/email`);
    expect(signup).toMatchObject({
      method: "POST",
      credentials: "include",
      body: { email: "newuser@example.com", password: "StrongPass!123", name: "New User" },
    });
    expect(fetchCalls.find((c) => c.url === `${NEON_BASE}/get-session`)).toMatchObject({
      method: "GET",
      credentials: "include",
    });
    expect(fetchCalls.find((c) => c.url === `${NEON_BASE}/token`)).toMatchObject({
      method: "GET",
      credentials: "include",
    });
    expect(fetchCalls.find((c) => c.url === "/api/v1/auth/neon/exchange")?.auth).toBe(
      "Bearer neon.jwt.token",
    );
  });

  it("shows an accessible error when email sign-in is rejected", async () => {
    resetNeonAuthClientCache();
    const calls = mockFetch([
      { path: "/api/v1/auth/me", status: 401, body: { error: { code: "unauthenticated", message: "no session" } } },
      { path: "/api/v1/auth/config", body: { provider_label: "Google", signup_mode: "open" } },
      { path: "/api/v1/auth/neon/config", body: { enabled: true, base_url: NEON_BASE } },
      { path: `${NEON_BASE}/sign-in/email`, method: "POST", status: 401, body: { message: "Invalid email or password" } },
      { path: "/api/v1/health", body: { status: "ok" } },
    ]);

    const user = userEvent.setup();
    renderSignIn();

    await user.type(await screen.findByLabelText("Email address"), "alice@example.com");
    await user.type(screen.getByLabelText("Password"), "wrongpass");
    await user.click(screen.getByRole("button", { name: "Sign in with email" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password");
    expect(calls.find((c) => c.url === `${NEON_BASE}/sign-in/email`)?.body).toEqual({
      email: "alice@example.com",
      password: "wrongpass",
    });
  });

  it("posts sign-out with credentials and ignores network errors", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ success: true }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await signOutNeonAuth(`${NEON_BASE}/`);
    expect(fetchMock).toHaveBeenCalledWith(
      `${NEON_BASE}/sign-out`,
      expect.objectContaining({ method: "POST", credentials: "include", body: "{}" }),
    );

    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new Error("offline"))));
    await expect(signOutNeonAuth(NEON_BASE)).resolves.toBeUndefined();
  });
});
