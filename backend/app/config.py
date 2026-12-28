"""Application settings. Values come from environment variables prefixed with AOS_ or from
backend/.env (git-ignored). Secrets are SecretStr so they never appear in logs or reprs."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _is_local_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.endswith(".localhost")  # noqa: S104


def is_neon_pooled_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host.endswith(".neon.tech") and "-pooler." in host


def direct_neon_url(url: str) -> str:
    """Convert a Neon `-pooler.` host into its direct compute host for DDL and checkpointer."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not (host.lower().endswith(".neon.tech") and "-pooler." in host):
        return url
    userinfo, sep, hostport = parts.netloc.rpartition("@")
    new_hostport = hostport.replace("-pooler.", ".", 1)
    netloc = f"{userinfo}{sep}{new_hostport}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _read_env_local_public_vars() -> dict[str, str]:
    """Read only public Neon Auth endpoint URLs from root `.env.local` in local dev."""
    path = BACKEND_DIR.parent / ".env.local"
    if not path.is_file():
        return {}
    allowed = {"NEON_AUTH_BASE_URL", "NEON_AUTH_JWKS_URL"}
    found: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        key = key.strip()
        if key in allowed and raw_val.strip():
            found[key] = raw_val.strip().strip("'\"")
    return found


# Provider key variables read when AOS_LLM_API_KEY is unset, in this order:
# (variable, OpenAI-compatible base URL or None for OpenAI itself, default model).
_LLM_PROVIDERS: tuple[tuple[str, str | None, str], ...] = (
    ("GROQ_API_KEY", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-4-hydrogen"),
    ("OPENAI_API_KEY", None, "gpt-4o-mini"),
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AOS_", env_file=BACKEND_DIR / ".env", extra="ignore", frozen=True
    )

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: SecretStr | None = None
    # SQLAlchemy pool per process (API, worker); the worker's checkpointer adds one connection.
    db_pool_size: int = Field(default=10, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=50)
    # Seconds a new connection may take before failing, so an unreachable database answers
    # quickly instead of hanging requests (ADR 0035).
    db_connect_timeout_seconds: int = Field(default=10, ge=1, le=120)
    # `python -m app.serve --migrate`: how long start-up retries an unreachable database before
    # serving in degraded mode (ADR 0035).
    boot_db_retry_seconds: float = Field(default=60.0, ge=0, le=900)
    log_level: str = "INFO"
    log_json: bool = True

    # Browser-facing origin (the Vite dev server or the reverse proxy in front of the API).
    public_url: str = "http://127.0.0.1:5173"

    session_cookie_name: str = "aos_session"
    session_ttl_minutes: int = 480
    cookie_secure: bool = False

    oidc_issuer: str = "http://127.0.0.1:8001"
    oidc_client_id: str = "aos-local"
    oidc_client_secret: SecretStr | None = None
    oidc_scopes: str = "openid email profile"
    oidc_http_timeout_seconds: float = 10.0
    # Server-to-server base URL for the issuer when it differs from the public issuer URL
    # (for example inside Docker Compose). The `iss` claim is still checked against oidc_issuer.
    oidc_backchannel_url: str | None = None
    # Neon Managed Better Auth (email/password signup & EdDSA JWT verification).
    neon_auth_base_url: str | None = None
    neon_auth_jwks_url: str | None = None
    neon_auth_allow_unverified: bool = False

    # Workflow execution. `auto` (read once at start-up): model agents when an LLM key is
    # configured (AOS_LLM_API_KEY, GROQ_API_KEY, GEMINI_API_KEY or OPENAI_API_KEY), demo otherwise.
    agent_mode: Literal["fake", "llm"] = "fake"
    # LLM provider (ADR 0002): any OpenAI-compatible chat-completions endpoint.
    llm_api_style: Literal["openai", "azure"] = "openai"
    llm_base_url: str | None = None  # e.g. https://api.groq.com/openai/v1, http://127.0.0.1:11434/v1
    llm_api_key: SecretStr | None = None
    # Encrypts model keys that workspace admins save in the app (ADR 0029). Required in
    # production to save a key; any long random string (Render: generateValue).
    secrets_key: SecretStr | None = None
    llm_model: str = "gpt-4o-mini"
    llm_azure_endpoint: str | None = None
    llm_azure_api_version: str = "2024-10-21"
    llm_response_format: Literal["json_object", "none"] = "json_object"
    llm_temperature: float = 0.2
    llm_max_output_tokens: int = 2500
    llm_seed: int | None = 7
    llm_timeout_seconds: float = 60.0
    # A step whose model call fails permanently is done by the deterministic agent, labelled
    # in the timeline and the artifact (ADR 0030). False makes such a run fail instead.
    llm_fallback: bool = True

    # Estimated-cost accounting (FR-09). Configured estimates, not quotes: verify against
    # current provider price pages. Defaults reflect publicly listed small-model pricing.
    price_schedule_id: str = "configured-2026-10"
    price_llm_input_per_million: float = 0.15
    price_llm_output_per_million: float = 0.60
    price_search_per_credit: float = 0.008
    search_provider: Literal["fake", "tavily", "corpus", "open"] = (
        "fake"  # `auto`: tavily with a key, else open
    )
    tavily_api_key: SecretStr | None = None
    corpus_dir: Path = BACKEND_DIR.parent / "eval" / "corpus" / "v1"
    object_store_dir: Path = BACKEND_DIR / ".data" / "objects"
    # Keep copies of uploaded originals and exported reports in the object store. Nothing reads
    # them back, so hosts with ephemeral per-service disks (Render) set false (ADR 0026).
    store_files: bool = True
    upload_max_bytes: int = 10_000_000
    fetch_max_bytes: int = 2_000_000
    fetch_timeout_seconds: float = 10.0
    worker_lease_seconds: float = 30.0
    worker_heartbeat_seconds: float = 10.0
    worker_poll_seconds: float = 1.0
    # Touched by the worker loop and its lease heartbeat; read by `python -m app.healthcheck`.
    worker_alive_file: Path | None = None
    job_max_attempts: int = 5
    retry_backoff_base_seconds: float = 2.0
    retry_backoff_max_seconds: float = 60.0
    approval_ttl_hours: float = 72.0
    sse_poll_seconds: float = 1.0
    # Test-only fault injection (ignored unless env is dev/test).
    crash_at: str | None = None
    # Deterministic provider faults, e.g. "provider_timeout@writer:1" (app/workflow/faults.py,
    # ADR 0035); test and offline-demo only, refused in prod.
    faults: str | None = None
    # Observability (ADR 0016). Traces are off unless an exporter is chosen.
    otel_exporter: Literal["none", "console", "otlp"] = "none"
    otel_endpoint: str = "http://127.0.0.1:4318/v1/traces"
    metrics_token: SecretStr | None = None
    # Rate limits per fixed window (0 disables a limit).
    rate_run_create_per_user_hour: int = 20
    rate_run_create_per_workspace_hour: int = 60
    rate_upload_per_user_hour: int = 30
    rate_export_per_user_hour: int = 60
    rate_style_per_user_hour: int = 120
    rate_ai_test_per_user_hour: int = 30
    rate_login_per_ip_5min: int = 30
    rate_access_request_per_ip_hour: int = 5
    # Proxies in front of the app that append to X-Forwarded-For (ADR 0025). 0: use the socket
    # peer and ignore the header. N: the Nth entry from the right is the client, because only
    # the right-hand entries are written by trusted proxies; the client controls the rest.
    trusted_proxy_hops: int = Field(default=0, ge=0, le=5)
    # Provider circuit breaker: consecutive transient failures before opening, and cooldown.
    breaker_failure_threshold: int = 5
    breaker_cooldown_seconds: float = 60.0
    # Sign-in allowlist (ADR 0018). Comma-separated; matched against the provider's *verified*
    # email. These addresses and domains may always sign in, whatever the signup mode.
    allowed_emails: str = ""
    allowed_email_domains: str = ""
    # Access model (ADR 0021). Who may sign in besides the allowlist and platform admins:
    # - invite: people on the in-app access list or with a pending workspace invitation;
    # - request: the same, plus a public "request access" form that platform admins review;
    # - open: anyone with a verified email (refused in prod together with model agents).
    # Unset: open in dev/test when no allowlist is configured, otherwise invite.
    signup_mode: Literal["invite", "request", "open"] | None = None
    # Comma-separated verified emails that manage access for the whole deployment. Required
    # in prod, so someone can always approve requests and administer the access list.
    platform_admin_emails: str = ""
    # Who may create workspaces. Unset: everyone (ADR 0034; was platform admins in prod), with
    # at most max_workspaces_per_user created by each person who is not a platform admin.
    workspace_creation: Literal["everyone", "platform_admins"] | None = None
    max_workspaces_per_user: int = Field(default=5, ge=1, le=100)
    # Everyone who signs in without a workspace gets a personal one, once (ADR 0034), with
    # sample briefs queued for planning so the plan-approval step can be tried at once.
    personal_workspaces: bool = True
    sample_runs: bool = True
    invitation_ttl_days: int = 14
    # Name shown on the sign-in button ("Continue with ..."). Unset: derived from the issuer.
    oidc_provider_label: str | None = None
    # Single-origin deployment: when set, the API also serves the built SPA from this folder.
    static_dir: Path | None = None
    # Largest accepted request body for JSON endpoints; uploads get upload_max_bytes + 1 MB.
    max_request_bytes: int = 1_000_000
    # Data retention (ADR 0018). 0 disables a sweep.
    retention_run_days: int = 0
    retention_upload_days: int = 0
    # Decided (approved or denied) access requests are removed after this many days.
    retention_access_request_days: int = 90

    @property
    def allowed_email_set(self) -> frozenset[str]:
        return frozenset(e.strip().lower() for e in self.allowed_emails.split(",") if e.strip())

    @property
    def allowed_domain_set(self) -> frozenset[str]:
        return frozenset(
            d.strip().lower().lstrip("@") for d in self.allowed_email_domains.split(",") if d.strip()
        )

    @property
    def platform_admin_set(self) -> frozenset[str]:
        return frozenset(e.strip().lower() for e in self.platform_admin_emails.split(",") if e.strip())

    @property
    def effective_signup_mode(self) -> Literal["invite", "request", "open"]:
        if self.signup_mode is not None:
            return self.signup_mode
        if self.env != "prod" and not self.allowed_email_set and not self.allowed_domain_set:
            return "open"
        return "invite"

    @property
    def effective_workspace_creation(self) -> Literal["everyone", "platform_admins"]:
        if self.workspace_creation is not None:
            return self.workspace_creation
        return "everyone"

    @property
    def provider_label(self) -> str:
        if self.oidc_provider_label:
            return self.oidc_provider_label
        host = (urlsplit(self.oidc_issuer).hostname or "").lower()
        if host == "accounts.google.com":
            return "Google"
        if host == "login.microsoftonline.com":
            return "Microsoft"
        if _is_local_url(self.oidc_issuer):
            return "dev sign-in"
        return "your organization"

    def email_allowed(self, email: str | None) -> bool:
        """Legacy allowlist check: with no allowlist configured, anyone passes."""
        if not self.allowed_email_set and not self.allowed_domain_set:
            return True
        return self.email_on_allowlist(email)

    def email_on_allowlist(self, email: str | None) -> bool:
        if not email:
            return False
        email = email.lower()
        return email in self.allowed_email_set or email.rsplit("@", 1)[-1] in self.allowed_domain_set

    def is_platform_admin(self, email: str | None) -> bool:
        return email is not None and email.lower() in self.platform_admin_set

    @model_validator(mode="before")
    @classmethod
    def _provider_keys(cls, data: Any) -> Any:
        """A provider's own key variable (GROQ_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY,
        TAVILY_API_KEY) configures the client when the AOS_ variable is not set, with that
        provider's endpoint and a default model. `auto` modes use the live service when a key
        is configured and the deterministic fakes otherwise. Keys stay in the environment."""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("llm_api_key"):
            for variable, base_url, model in _LLM_PROVIDERS:
                if key := os.environ.get(variable):
                    out["llm_api_key"] = key
                    if base_url and not out.get("llm_base_url"):
                        out["llm_base_url"] = base_url
                    out.setdefault("llm_model", model)
                    break
        if not out.get("tavily_api_key") and (tavily := os.environ.get("TAVILY_API_KEY")):
            out["tavily_api_key"] = tavily
        if out.get("agent_mode") == "auto":
            has_key = bool(out.get("llm_api_key")) or out.get("llm_api_style") == "azure"
            out["agent_mode"] = "llm" if has_key else "fake"
        if out.get("search_provider") == "auto":
            out["search_provider"] = "tavily" if out.get("tavily_api_key") else "open"
        env_mode = out.get("env") or os.environ.get("AOS_ENV") or "dev"
        if env_mode != "test":
            env_local = _read_env_local_public_vars() if env_mode == "dev" else {}
            if not out.get("neon_auth_base_url") and (
                neon_url := os.environ.get("NEON_AUTH_BASE_URL") or env_local.get("NEON_AUTH_BASE_URL")
            ):
                out["neon_auth_base_url"] = neon_url
            if not out.get("neon_auth_jwks_url") and (
                neon_jwks := os.environ.get("NEON_AUTH_JWKS_URL") or env_local.get("NEON_AUTH_JWKS_URL")
            ):
                out["neon_auth_jwks_url"] = neon_jwks
        return out

    @model_validator(mode="before")
    @classmethod
    def _render_public_url(cls, data: Any) -> Any:
        """F4: on Render, the service's own URL (RENDER_EXTERNAL_URL) is the public URL unless
        AOS_PUBLIC_URL is set (a custom domain)."""
        external = os.environ.get("RENDER_EXTERNAL_URL")
        if external and isinstance(data, dict) and "public_url" not in data:
            return {**data, "public_url": external}
        return data

    @field_validator("public_url", "oidc_issuer")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("faults")
    @classmethod
    def _valid_faults(cls, value: str | None) -> str | None:
        from app.workflow.faults import parse_faults

        if value is not None and not value.strip():
            return None
        if value is not None:
            parse_faults(value)
        return value

    @field_validator("neon_auth_base_url", "neon_auth_jwks_url")
    @classmethod
    def _strip_optional_trailing_slash(cls, value: str | None) -> str | None:
        return value.rstrip("/") if value else None

    @model_validator(mode="after")
    def _corpus_present(self) -> Settings:
        """F9: the production image does not include eval/, so corpus search there would find
        nothing at all. Refuse to start rather than produce evidence-free reports."""
        if self.search_provider == "corpus" and not any(self.corpus_dir.glob("*.json")):
            raise ValueError(
                f"AOS_SEARCH_PROVIDER=corpus needs corpus documents in AOS_CORPUS_DIR ({self.corpus_dir}); "
                "the production image does not include eval/"
            )
        return self

    @model_validator(mode="after")
    def _production_safety(self) -> Settings:
        """Refuse to start in prod with any development default that would be unsafe there.
        Each message names the variable to fix. Settings only the web service uses are checked
        when the web app is created (`web_problems`), so the worker needs none of them."""
        if self.env == "prod":
            problems = []
            if self.database_url is None:
                problems.append("AOS_DATABASE_URL is required")
            if self.effective_signup_mode == "open" and self.agent_mode == "llm":
                problems.append(
                    "AOS_SIGNUP_MODE=open lets any verified account spend model budget; use invite or "
                    "request with AOS_AGENT_MODE=llm"
                )
            if self.crash_at:
                problems.append("AOS_CRASH_AT is a test-only setting")
            if self.faults:
                problems.append("AOS_FAULTS is a test-only setting")
            if problems:
                raise ValueError("unsafe production configuration: " + "; ".join(problems))
        return self

    def web_problems(self) -> list[str]:
        """Production checks for the settings only the web service uses: sign-in, cookies and
        its public URL. Empty outside prod."""
        if self.env != "prod":
            return []
        problems = []
        if not self.cookie_secure:
            problems.append("AOS_COOKIE_SECURE must be true")
        if not self.oidc_issuer.startswith("https://"):
            problems.append("AOS_OIDC_ISSUER must be an https URL of a real identity provider")
        if _is_local_url(self.oidc_issuer) or self.oidc_client_id == "aos-local":
            problems.append("the bundled dev OIDC issuer/client must never be used in prod")
        if self.oidc_backchannel_url and _is_local_url(self.oidc_backchannel_url):
            problems.append("AOS_OIDC_BACKCHANNEL_URL must not point at a local dev issuer in prod")
        if not self.public_url.startswith("https://"):
            problems.append("AOS_PUBLIC_URL must use https")
        if not self.platform_admin_set:
            problems.append(
                "set AOS_PLATFORM_ADMIN_EMAILS (at least one person must be able to manage access)"
            )
        if self.neon_auth_base_url:
            if not self.neon_auth_base_url.startswith("https://") or _is_local_url(self.neon_auth_base_url):
                problems.append("NEON_AUTH_BASE_URL / AOS_NEON_AUTH_BASE_URL must be an https non-local URL")
            jwks = self.effective_neon_auth_jwks_url
            if jwks and (not jwks.startswith("https://") or _is_local_url(jwks)):
                problems.append("NEON_AUTH_JWKS_URL / AOS_NEON_AUTH_JWKS_URL must be an https non-local URL")
        return problems

    @property
    def neon_auth_enabled(self) -> bool:
        return bool(self.neon_auth_base_url)

    @property
    def effective_neon_auth_jwks_url(self) -> str | None:
        if self.neon_auth_jwks_url:
            return self.neon_auth_jwks_url
        if self.neon_auth_base_url:
            return f"{self.neon_auth_base_url}/.well-known/jwks.json"
        return None

    @property
    def neon_auth_origin(self) -> str | None:
        if not self.neon_auth_base_url:
            return None
        parts = urlsplit(self.neon_auth_base_url)
        return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else None

    @property
    def oidc_redirect_uri(self) -> str:
        return f"{self.public_url}/api/v1/auth/callback"

    @property
    def session_cookie(self) -> str:
        """With Secure cookies (prod) the browser enforces `__Host-`: Secure, Path=/, no Domain,
        so no other origin under the same site can set or shadow the session."""
        return f"__Host-{self.session_cookie_name}" if self.cookie_secure else self.session_cookie_name

    @property
    def login_cookie(self) -> str:
        """Scoped to the callback path, so `__Secure-` (which allows a path) rather than `__Host-`."""
        return "__Secure-aos_login" if self.cookie_secure else "aos_login"

    def sqlalchemy_url(self) -> str:
        if self.database_url is None:
            raise RuntimeError("AOS_DATABASE_URL is not configured")
        url = self.database_url.get_secret_value()
        for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        raise RuntimeError("AOS_DATABASE_URL must be a postgresql:// URL")

    def libpq_url(self) -> str:
        """Plain libpq URL for psycopg."""
        return self.sqlalchemy_url().replace("postgresql+psycopg://", "postgresql://", 1)

    def direct_sqlalchemy_url(self) -> str:
        """Direct (non-pooled) SQLAlchemy URL for Alembic migrations."""
        return direct_neon_url(self.sqlalchemy_url())

    def direct_libpq_url(self) -> str:
        """Direct (non-pooled) libpq URL for long-lived session connections (checkpointer)."""
        return direct_neon_url(self.libpq_url())


@lru_cache
def get_settings() -> Settings:
    return Settings()
