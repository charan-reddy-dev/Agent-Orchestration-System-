import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

const neonMocks = vi.hoisted(() => ({
  signUpEmail: vi.fn(),
  signInEmail: vi.fn(),
  getSession: vi.fn(),
  token: vi.fn(),
  signOut: vi.fn(),
}));

vi.mock("@neon/auth", () => ({
  createAuthClient: () => ({
    signUp: { email: neonMocks.signUpEmail },
    signIn: { email: neonMocks.signInEmail },
    getSession: neonMocks.getSession,
    token: neonMocks.token,
    signOut: neonMocks.signOut,
  }),
}));

import { resetNeonAuthClientCache } from "../lib/neonAuth";
import { mockFetch, renderRoutes } from "../test/utils";
import { SignInPage } from "./SignInPage";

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
    neonMocks.signUpEmail.mockResolvedValue({
      data: {
        token: null,
        user: { id: "u-neon-1", email: "newuser@example.com", name: "New User", emailVerified: false },
      },
      error: null,
    });
    neonMocks.getSession.mockResolvedValue({
      data: {
        session: { id: "s-1" },
        user: { id: "u-neon-1", email: "newuser@example.com", name: "New User", emailVerified: false },
      },
      error: null,
    });
    neonMocks.token.mockResolvedValue({ data: { token: "neon.jwt.token" }, error: null });

    let signedIn = false;
    const fetchCalls: { method: string; url: string; auth?: string }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        const headers = (init?.headers ?? {}) as Record<string, string>;
        fetchCalls.push({ method, url, auth: headers.Authorization });
        if (url === "/api/v1/auth/config") {
          return new Response(JSON.stringify({ provider_label: "Google", signup_mode: "open" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url === "/api/v1/auth/neon/config") {
          return new Response(
            JSON.stringify({ enabled: true, base_url: "https://auth.example.neon.tech/neondb/auth" }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url === "/api/v1/auth/neon/exchange" && method === "POST") {
          signedIn = true;
          return new Response(
            JSON.stringify({ authenticated: true, user_id: "00000000-0000-0000-0000-000000000001", email_verified: false }),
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
    expect(neonMocks.signUpEmail).toHaveBeenCalledWith({
      email: "newuser@example.com",
      password: "StrongPass!123",
      name: "New User",
    });
    expect(neonMocks.getSession).toHaveBeenCalled();
    expect(neonMocks.token).toHaveBeenCalled();
    expect(fetchCalls.find((c) => c.url === "/api/v1/auth/neon/exchange")?.auth).toBe(
      "Bearer neon.jwt.token",
    );
  });

  it("shows an accessible error when email sign-in is rejected", async () => {
    resetNeonAuthClientCache();
    neonMocks.signInEmail.mockResolvedValue({
      data: null,
      error: { message: "Invalid email or password" },
    });

    mockFetch([
      { path: "/api/v1/auth/me", status: 401, body: { error: { code: "unauthenticated", message: "no session" } } },
      { path: "/api/v1/auth/config", body: { provider_label: "Google", signup_mode: "open" } },
      {
        path: "/api/v1/auth/neon/config",
        body: { enabled: true, base_url: "https://auth.example.neon.tech/neondb/auth" },
      },
      { path: "/api/v1/health", body: { status: "ok" } },
    ]);

    const user = userEvent.setup();
    renderSignIn();

    await user.type(await screen.findByLabelText("Email address"), "alice@example.com");
    await user.type(screen.getByLabelText("Password"), "wrongpass");
    await user.click(screen.getByRole("button", { name: "Sign in with email" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password");
    expect(neonMocks.signInEmail).toHaveBeenCalledWith({
      email: "alice@example.com",
      password: "wrongpass",
    });
  });
});
