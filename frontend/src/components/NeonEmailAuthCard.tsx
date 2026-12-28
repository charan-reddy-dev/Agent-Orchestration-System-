import { useState, type FormEvent } from "react";

import { useNeonEmailAuth } from "../api/hooks";

type AuthMode = "signup" | "signin";

export function NeonEmailAuthCard({
  baseUrl,
  defaultMode = "signin",
}: {
  baseUrl: string;
  defaultMode?: AuthMode;
}) {
  const [mode, setMode] = useState<AuthMode>(defaultMode);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useNeonEmailAuth();

  function switchMode(nextMode: AuthMode) {
    setMode(nextMode);
    setFormError(null);
    mutation.reset();
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    const trimmedEmail = email.trim();
    if (!trimmedEmail || !password) {
      setFormError("Enter your email address and password.");
      return;
    }
    if (mode === "signup" && password.length < 8) {
      setFormError("Use a password with at least 8 characters.");
      return;
    }
    try {
      await mutation.mutateAsync({
        baseUrl,
        mode,
        email: trimmedEmail,
        password,
        name: mode === "signup" ? name.trim() : undefined,
      });
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Authentication failed.");
    }
  }

  const errorMessage =
    formError ?? (mutation.error instanceof Error ? mutation.error.message : null);

  return (
    <div className="neon-auth-panel">
      <div className="auth-mode-toggle" role="group" aria-label="Email account mode">
        <button
          type="button"
          className={`auth-mode-btn${mode === "signin" ? " active" : ""}`}
          aria-pressed={mode === "signin"}
          onClick={() => switchMode("signin")}
        >
          Sign in
        </button>
        <button
          type="button"
          className={`auth-mode-btn${mode === "signup" ? " active" : ""}`}
          aria-pressed={mode === "signup"}
          onClick={() => switchMode("signup")}
        >
          Sign up
        </button>
      </div>

      <form className="signin-email-form" onSubmit={onSubmit}>
        {mode === "signup" && (
          <label className="field">
            <span>Full name</span>
            <input
              type="text"
              name="name"
              autoComplete="name"
              placeholder="Alex Rivera"
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={120}
              required
            />
          </label>
        )}

        <label className="field">
          <span>Email address</span>
          <input
            type="email"
            name="email"
            autoComplete="email"
            placeholder="you@example.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            maxLength={254}
            required
          />
        </label>

        <label className="field">
          <span>Password</span>
          <input
            type="password"
            name="password"
            autoComplete={mode === "signup" ? "new-password" : "current-password"}
            placeholder={mode === "signup" ? "At least 8 characters" : "Enter your password"}
            minLength={mode === "signup" ? 8 : undefined}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>

        {errorMessage && (
          <p className="banner banner-danger small" role="alert">
            {errorMessage}
          </p>
        )}

        <button
          type="submit"
          className="btn btn-primary btn-block btn-large"
          disabled={mutation.isPending}
        >
          {mutation.isPending
            ? mode === "signup"
              ? "Creating account…"
              : "Signing in…"
            : mode === "signup"
              ? "Create account"
              : "Sign in with email"}
        </button>
      </form>
    </div>
  );
}
