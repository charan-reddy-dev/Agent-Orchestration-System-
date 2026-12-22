# 0035: Resilient start-up, run inspector and deterministic fault injection

- **Status:** Accepted
- **Date:** 2026-12-22
- **Amends:** [ADR 0022](0022-deployment-variants-ephemeral-storage.md) (single-process start-up and health
  check), [ADR 0018](0018-production-image-render-hardening.md) (error handling)
- **Requirements:** owner's report that the live demo (https://aos-web-8b4t.onrender.com) showed
  only Render's "waking up" page; the deploy log ended in
  `psycopg.OperationalError: failed to resolve host 'dpg-…-a': Name or service not known` and
  `No open ports detected`. Owner's request for an inspectable execution trace, a fidelity and
  verification inspector, self-healing recovery, an offline/fault-injection mode, UI hardening
  and a chaos test suite.

## Context

- **The outage.** `render.free.yaml` creates a free Render Postgres. Render deletes free
  databases after 30 days ([deploy-render.md](../operations/deploy-render.md)). The database
  was created on 2026-11-12, so by 2026-12-22 its internal host name no longer resolved.
- **Why nothing was visible.** `python -m app.serve --migrate` ran `alembic upgrade head`
  *before* uvicorn bound `$PORT`, with no error handling. The process exited with status 1,
  Render found no open port and kept the loading page up. Nobody, the owner included, could see
  why without opening the deploy log.
- **Other silent failures found in the audit:**
  - Unexpected exceptions skipped the JSON error envelope.
  - A value PostgreSQL cannot store (U+0000 in a brief) was a 500.
  - `/readyz` hid the reason behind "Database unavailable or not migrated".
  - A worker whose heartbeat kept failing went on spending model budget after its lease could
    have expired.
  - In the SPA:
    - no error boundary, so a render error blanked the app;
    - no request timeout, so a sleeping server meant an endless spinner;
    - TanStack Query paused mutations while offline, which showed a disabled button with no
      explanation;
    - an unguarded `JSON.parse` on server-sent events.
- **The pipeline view was already live** ([ADR 0034](0034-personal-workspaces-and-report-revisions.md)).
  What a reviewer or examiner could not see was:
  - why the critic rejected a draft;
  - whether a revision changed figures nobody had asked to change;
  - how close each bounded loop came to its limit.

## Decision

1. **Resilient start-up** (`app/serve.py`, `app/db/availability.py`).
   - A connection or migration failure is classified as one of these reasons:
     `dns_unresolved`, `connection_refused`, `timeout`, `auth_failed`, `database_missing`,
     `schema_behind`, `schema_incompatible`, `not_configured` or `unknown`.
   - Each reason comes with an operator hint. Reasons and hints never contain the host,
     user or password.
   - Connectivity failures are retried with exponential backoff for
     `AOS_BOOT_DB_RETRY_SECONDS` (default 60).
   - If the database is still unreachable after that, the server **binds the port anyway in a
     degraded state**:
     - `/readyz` answers **200 with `"status": "degraded"`** and `{reason, hint}` (see the
       amendment below);
     - the new public `GET /api/v1/status` names the same reason;
     - every page shows a banner, and sign-in is paused with an explanation.
   - A background thread retries every 30 s. When it succeeds it migrates, leaves degraded mode
     and starts the worker.
   - **Any other migration failure is a defect in the build** and still stops the process, so
     Render keeps the previous deploy.
   - New connections time out after `AOS_DB_CONNECT_TIMEOUT_SECONDS` (default 10).
2. **Health check per topology** (`scripts/check_blueprints.py`).
   - Single-process blueprints (`render.free.yaml`, `render.hybrid.yaml`) use `/healthz`, so
     the degraded page is reachable instead of hidden behind Render's loader.
   - `render.yaml` (web + worker) migrates in a pre-deploy command and keeps `/readyz`.
3. **Errors never leak and always map to a fitting status** (`app/errors.py`,
   `app/observability/middleware.py`):
   - an unhandled exception is a 500 JSON envelope with the request ID, never a traceback; it
     is then re-raised, so the server logs it in full;
   - a lost database is a 503 `database_unavailable` with `Retry-After`;
   - unstorable data is a 422.
4. **Heartbeat guard** (`app/workers/runner.py`). If lease renewals fail until the lease would
   have expired, the context is marked dead, so the next fenced write stops the pass before
   more budget is spent.
5. **Run inspector** (`GET /api/v1/runs/{id}/inspector`, `app/services/inspector.py`,
   `RunInspector.tsx`). It is read-only and derived from data the workflow already stores. It
   shows:
   - **Execution trace:** time in each state; calls, tokens, latency and cost for each step;
     every scheduled retry, flagged when a circuit breaker caused it; step failures.
   - **Critic:** each review round with its outcome and reasons.
   - **Fidelity:** each report version scored from deterministic checks, as follows:
     - 40 points for citations that resolve;
     - 30 for stated figures that appear in the cited passages;
     - 30 for lexical support;
     - minus 10 per blocker and 5 per major finding.
   - **Anchor preservation:** figures, quotes, links and citations kept, added or removed
     between consecutive versions, side by side with a line diff. A removal counts as
     *requested* only if a review finding named its claim or a person requested a revision.
     Anything else is flagged as an unrequested change.
   - **Budgets:** review rounds, revision requests, manual retries, worker attempts and
     spend, each with its limit.
6. **Deterministic fault injection** (`AOS_FAULTS`, `app/workflow/faults.py`).
   - Rules have the form `kind@step[:count]`, with `kind` one of `provider_timeout`,
     `provider_unreachable` or `step_error`. Each rule fires a fixed number of times per process.
   - Faults are applied outside the model fallback, so they exercise the worker's real retry,
     backoff and failure paths, offline and without keys.
   - Production configuration refuses `AOS_FAULTS`, as it already refused `AOS_CRASH_AT`.
7. **SPA resilience:**
   - an error boundary and a router error element;
   - a 30 s timeout on every request (150 s for model calls and uploads);
   - platform HTML 502/503/504 pages explained as "starting up or temporarily unavailable";
   - an offline banner, and every query refetches when the connection returns;
   - mutations fail fast when offline (`networkMode: "always"`);
   - malformed SSE frames dropped;
   - loading skeletons;
   - inline validation on the brief form that mirrors the server's rules.

## Consequences

- A deleted or misconfigured database now produces a page that says what is wrong and how to fix
  it, and the service heals itself once `AOS_DATABASE_URL` points at a working database. The data
  in a deleted free database is still lost. Only a non-expiring database prevents that: the
  hybrid blueprint, a paid plan, or an external provider
  ([deploy-render.md, "Database expired"](../operations/deploy-render.md#database-expired)).
- **Trade-off:** single-process blueprints no longer gate traffic on `/readyz`. During a deploy, a
  database blip can therefore put the new instance into degraded mode instead of failing the
  deploy. It recovers within about 30 s.
- The inspector adds no write path and no schema change. Its scores measure support, not truth;
  the UI says so.
- `AOS_FAULTS` is in-process: counts reset when a worker restarts. Use `AOS_CRASH_AT` for crash
  points.

## Amendment (2026-12-22): readiness while degraded

**What happened.** The first deploy with this ADR (`a380eb6`) still failed. The build behaved as
designed: it bound port 10000, served the degraded page, and the recovery thread logged
`dns_unresolved` every 30 s. But the live `aos-web` service still had its health-check path set to
`/readyz` in the Render dashboard. A service only takes a blueprint's settings when the Blueprint
is synced, and this change to `render.free.yaml` never was. `/readyz` answered 503, so Render
timed out after 15 minutes ("Timed out after waiting for internal health check … /readyz"),
stopped the instance and kept showing its loading page.

**Decision.** While `app.serve` has deliberately entered degraded mode (`boot_state.degraded`),
`/readyz` answers **200 with `{"status": "degraded", "database": {reason, hint}}`**. Readiness means
"should receive traffic", and the explanation page should. This holds whatever health-check path
the platform uses.

**What is unchanged:**
- `render.yaml` runs uvicorn directly, never enters degraded mode, and keeps strict `/readyz`.
- A schema that is behind or incompatible, or a database lost *after* a healthy start, still
  answers 503.
- `scripts/smoke_prod.py` requires `"status": "ok"`, so a degraded deployment still fails the
  deploy check (`tests/test_smoke_prod.py`).

The sign-in page disables its button while degraded, because signing in needs the database and
would otherwise end in a JSON 503.
