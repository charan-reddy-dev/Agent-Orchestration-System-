import hmac
import os
import threading
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.deps import AppSettings, DbSession
from app.db import schema_state
from app.db.availability import Diagnosis, boot_state
from app.errors import AppError, NotFound, Unauthenticated
from app.observability.metrics import http_metrics, workflow_metrics
from app.services.ratelimit import client_address
from app.version import __version__

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]


class LivenessResponse(HealthResponse):
    version: str
    commit: str | None


class VersionResponse(BaseModel):
    version: str
    commit: str | None
    migration_head: str


class NetworkCheckResponse(BaseModel):
    trusted_proxy_hops: int
    forwarded_entries: int
    address_position_from_right: int | None
    rate_limit_uses_address: bool


class NotReady(AppError):
    status_code = 503
    code = "not_ready"


def build_commit() -> str | None:
    """The deployed commit, shortened. Render sets RENDER_GIT_COMMIT; elsewhere AOS_BUILD_COMMIT may."""
    commit = os.environ.get("RENDER_GIT_COMMIT") or os.environ.get("AOS_BUILD_COMMIT")
    return commit[:12] if commit else None


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Liveness (kept for the Day-1 frontend check)."""
    return HealthResponse(status="ok")


@router.get("/healthz", response_model=LivenessResponse)
def healthz(response: Response) -> LivenessResponse:
    """Liveness: the process is serving requests. Checks no dependencies. Names the release and
    commit, which the UI footer shows, so a demo shows exactly what is running."""
    response.headers["Cache-Control"] = "public, max-age=300"
    return LivenessResponse(status="ok", version=__version__, commit=build_commit())


@router.get("/version", response_model=VersionResponse)
def version(response: Response) -> VersionResponse:
    """Which build is serving, for deploy and rollback checks (scripts/smoke_prod.py). No
    database access, no secrets."""
    response.headers["Cache-Control"] = "public, max-age=300"
    return VersionResponse(
        version=__version__,
        commit=build_commit(),
        migration_head=",".join(sorted(schema_state.migration_heads())),
    )


@router.get("/network-check", response_model=NetworkCheckResponse)
def network_check(
    request: Request,
    settings: AppSettings,
    address: Annotated[str, Query(min_length=2, max_length=45)],
) -> NetworkCheckResponse:
    """Deploy check 12 (ADR 0025). The caller names their own public address and learns where it
    sits in this request's X-Forwarded-For (counted from the right) and whether the rate limiter
    keys on it, so AOS_TRUSTED_PROXY_HOPS can be set from evidence. No address is returned or
    logged; the answer only concerns the caller's own request."""
    entries = [
        entry.strip()
        for value in request.headers.getlist("x-forwarded-for")
        for entry in value.split(",")
        if entry.strip()
    ]
    position = next((n for n, entry in enumerate(reversed(entries), 1) if entry == address), None)
    return NetworkCheckResponse(
        trusted_proxy_hops=settings.trusted_proxy_hops,
        forwarded_entries=len(entries),
        address_position_from_right=position,
        rate_limit_uses_address=client_address(request, settings.trusted_proxy_hops) == address,
    )


class ReadinessResponse(BaseModel):
    status: Literal["ok", "degraded"]
    # Present only while the single-process server serves its degraded page.
    database: dict[str, str] | None = None


@router.get("/readyz", response_model=ReadinessResponse, response_model_exclude_none=True)
def readyz(db: DbSession) -> ReadinessResponse:
    """Readiness: the database is reachable *and* its schema is one this code can run on: the
    code's head revision, or a newer revision that declares this code compatible (ADR 0020).
    A deploy whose migrations did not run must not receive traffic (Render health check).
    A 503 names a reason code and a hint, never the host or credentials (ADR 0035).

    One exception (ADR 0035, amended): when `app.serve --migrate` could not reach the database
    at start-up, the process has already chosen to serve a page that explains the outage and
    heals itself once the database answers. It must receive traffic, whatever health-check path
    the platform was configured with, or visitors see only the platform's loading page. It
    answers 200 with `"status": "degraded"` and the reason; monitoring and `smoke_prod.py`
    treat anything but `"ok"` as a failure."""
    if (degraded := boot_state.degraded) is not None:
        return ReadinessResponse(
            status="degraded", database={"reason": degraded.reason, "hint": degraded.hint}
        )
    diagnosis = database_diagnosis(db)
    if diagnosis is not None:
        schema = diagnosis.reason in ("schema_behind", "schema_incompatible")
        raise NotReady(
            diagnosis.hint if schema else "Database unavailable or not migrated",
            details={"reason": diagnosis.reason, "hint": diagnosis.hint},
        )
    return ReadinessResponse(status="ok")


def database_diagnosis(db: Session) -> Diagnosis | None:
    """None when the database is usable by this build; otherwise why not."""
    if (degraded := boot_state.degraded) is not None:
        return degraded
    try:
        status = schema_state.schema_status(db)
    except Exception as exc:
        db.rollback()
        return Diagnosis.from_exception(exc)
    if status.compatible:
        return None
    behind = status.current <= schema_state.known_revisions()
    return Diagnosis("schema_behind" if behind else "schema_incompatible", status.reason)


class DatabaseStatus(BaseModel):
    ok: bool
    reason: str | None = None
    hint: str | None = None


class StatusResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    commit: str | None
    database: DatabaseStatus


_STATUS_CACHE_SECONDS = 5.0
_status_cache: tuple[float, StatusResponse] | None = None
_status_refreshing = False
_status_lock = threading.Lock()


@router.get("/api/v1/status", response_model=StatusResponse)
def service_status(db: DbSession) -> StatusResponse:
    """Public service status for the SPA's degraded-mode page: whether the database is usable
    and, if not, a reason code and an operator hint. No secrets, hosts or user data. Cached
    for a few seconds; refreshes outside the lock so a stalled DB never blocks other routes."""
    global _status_cache, _status_refreshing
    now = time.monotonic()
    with _status_lock:
        if _status_cache is not None and now - _status_cache[0] < _STATUS_CACHE_SECONDS:
            return _status_cache[1]
        if _status_refreshing and _status_cache is not None:
            return _status_cache[1]
        _status_refreshing = True
    try:
        diagnosis = database_diagnosis(db)
        response = StatusResponse(
            status="ok" if diagnosis is None else "degraded",
            version=__version__,
            commit=build_commit(),
            database=DatabaseStatus(ok=True)
            if diagnosis is None
            else DatabaseStatus(ok=False, reason=diagnosis.reason, hint=diagnosis.hint),
        )
        with _status_lock:
            _status_cache = (time.monotonic(), response)
        return response
    finally:
        with _status_lock:
            _status_refreshing = False


@router.get("/metrics", include_in_schema=False, response_class=PlainTextResponse)
def metrics(
    db: DbSession, settings: AppSettings, authorization: Annotated[str | None, Header()] = None
) -> str:
    """Prometheus scrape endpoint. Requires `Authorization: Bearer <AOS_METRICS_TOKEN>` when a
    token is configured; without one it is only served outside production. Metrics carry
    counts and durations only: no run content, user names, or IDs."""
    token = settings.metrics_token.get_secret_value() if settings.metrics_token else None
    if token is None and settings.env == "prod":
        raise NotFound("Not found")
    if token is not None and not hmac.compare_digest(authorization or "", f"Bearer {token}"):
        raise Unauthenticated("Metrics token required")
    return "\n".join([*http_metrics.render(), *workflow_metrics(db)]) + "\n"
