# Intentional behaviours

These behaviours can look like bugs, missing features or odd choices on first reading. Each one
is deliberate and recorded in an ADR. Keep them unless the ADR is revisited.

| Behaviour | Why | Where |
| --- | --- | --- |
| A run, upload or workspace the caller cannot access answers **404, never 403** | IDs never reveal that something exists in someone else's workspace | [ADR 0021](decisions/0021-access-model.md), `app/errors.py` (`NotFound`) |
| Admin routes answer 404 to non-admins | Same: the routes do not reveal that they exist | `app/auth/deps.py` (`get_platform_admin`) |
| `GET /api/v1/auth/me` answers **401** when signed out (the browser logs it as a failed request) | That is how the sign-in page learns it is needed | `app/api/auth.py`; allowed by name in `e2e/chaos.spec.ts` |
| `GET /api/v1/status` is **public** | The degraded-mode banner must work before sign-in. It names only a database reason code and an operator hint | [ADR 0035](decisions/0035-resilient-startup-inspector-and-faults.md), `tests/test_authz.py` |
| Approving plan v2 never approves an edited v3 | Approvals bind to a version **and** a digest | [ADR 0006](decisions/0006-workflow-and-contracts.md) |
| At most 2 automatic review rounds and 2 human revision requests; at most 3 manual retries | Every loop is bounded, so a run cannot loop forever; the run inspector shows each budget | `contracts/run_state.py`, `services/runs.py` |
| Execution is **at least once**; a provider call after a worker crash may be charged twice and is flagged `uncertain` | Fencing tokens prevent stale writes, not repeated external calls; the cost is shown, not hidden | [ADR 0008](decisions/0008-job-leasing-and-dispatch.md), `workers/jobs.py` |
| Single-process blueprints use `/healthz`, not `/readyz`, as the Render health check; and a single-process server in degraded mode answers `/readyz` **200 `"degraded"`** | A dead database shows a page that names the reason instead of an endless platform loader, whatever health-check path the dashboard holds. A migration *defect* still stops start-up, and `smoke_prod.py` accepts only `"ok"` | [ADR 0035](decisions/0035-resilient-startup-inspector-and-faults.md) (and its amendment) |
| Sign-in is disabled while the service is degraded | Sign-in needs the database; without it the button would lead to a JSON 503 | `pages/SignInPage.tsx` |
| Retention is `0` (keep until deleted) in every blueprint | The demo must last until the viva | [data-retention.md](operations/data-retention.md) |
| `render.yaml` runs the **deterministic demo agents** | It demonstrates the workflow, not model quality | `render.yaml` header |
| `AOS_CRASH_AT` and `AOS_FAULTS` are refused in production | Fault injection is for tests and offline demos only | `config.py` (`_production_safety`) |
| Offline, a decision fails at once instead of being queued | A decision sent later, when the person may no longer intend it, is worse than a clear error | `api/queryClient.ts` (`networkMode: "always"`) |
| A brief's text is stored and returned **verbatim**, including markup | The SPA renders it as text and React escapes it; changing input would break the idempotency digest | `tests/test_chaos.py`, `e2e/chaos.spec.ts` |
| Style studio metrics describe text; they make **no detector-evasion claims** | Honest metrics | [ADR 0027](decisions/0027-style-studio-honest-metrics.md) |
| Inspector fidelity scores come from deterministic checks only | They measure support for each claim (citations resolve, figures appear in the cited passages), not truth; the UI says so | [ADR 0035](decisions/0035-resilient-startup-inspector-and-faults.md) |
| `AOS_TRUSTED_PROXY_HOPS=3` on Render | Measured with `/network-check` on 2026-11-12 | [ADR 0025](decisions/0025-client-address-behind-proxy.md) |
