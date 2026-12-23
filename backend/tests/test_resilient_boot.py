"""Resilient start-up and outage reporting (ADR 0035): the live Render deploy died because its
free database expired and `serve --migrate` exited before binding a port. These tests pin the
replacement behaviour: classify, retry, serve degraded, recover, and never leak a traceback."""

import socket
import sys
import threading
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app import serve
from app.api import health
from app.db.availability import CONNECTIVITY, Diagnosis, boot_state, classify
from app.db.session import get_db

UNRESOLVABLE = "postgresql+psycopg://aos:pw@aos-db-expired.invalid:5432/aos"


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(autouse=True)
def _fresh_state() -> Iterator[None]:
    boot_state.clear()
    health._status_cache = None
    yield
    boot_state.clear()
    health._status_cache = None


def _unreachable_db(url: str) -> Iterator[Session]:
    engine = create_engine(url, connect_args={"connect_timeout": 3}, pool_pre_ping=True)
    try:
        with sessionmaker(bind=engine)() as session:
            yield session
    finally:
        engine.dispose()


@pytest.fixture
def unreachable_client(client: TestClient) -> Iterator[TestClient]:
    client.app.dependency_overrides[get_db] = lambda: (yield from _unreachable_db(UNRESOLVABLE))  # type: ignore[attr-defined]
    yield client
    client.app.dependency_overrides.pop(get_db, None)  # type: ignore[attr-defined]


# --- classification -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        # The exact message from the failed Render deploy (2026-12-22).
        (
            "(psycopg.OperationalError) failed to resolve host 'dpg-dbqo98ec6qcc73fuq6vg-a': "
            "[Errno -2] Name or service not known",
            "dns_unresolved",
        ),
        ('could not translate host name "db" to address', "dns_unresolved"),
        ('connection to server at "127.0.0.1", port 1 failed: Connection refused', "connection_refused"),
        ("connection timeout expired", "timeout"),
        ('password authentication failed for user "aos"', "auth_failed"),
        ('database "aos" does not exist', "database_missing"),
        ('relation "runs" does not exist', "unknown"),
        ("AOS_DATABASE_URL is not configured", "not_configured"),
        ("division by zero", "unknown"),
    ],
)
def test_failures_are_classified_without_echoing_the_host(message: str, reason: str) -> None:
    assert classify(RuntimeError(message)) == reason
    diagnosis = Diagnosis.from_exception(RuntimeError(message))
    assert "dpg-" not in diagnosis.hint and "127.0.0.1" not in diagnosis.hint


def test_classification_walks_the_exception_chain() -> None:
    outer = RuntimeError("migration failed")
    outer.__cause__ = OSError("Name or service not known")
    assert classify(outer) == "dns_unresolved"
    wrapped = OperationalError("SELECT 1", {}, Exception("password authentication failed"))
    assert classify(wrapped) == "auth_failed", "SQLAlchemy's .orig is followed"


# --- start-up retry -----------------------------------------------------------------------------


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_migration_retries_with_backoff_then_reports_the_outage() -> None:
    clock = FakeClock()
    attempts = 0

    def unreachable() -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("failed to resolve host 'dpg-x': Name or service not known")

    diagnosis = serve.migrate_with_retry(20, run=unreachable, sleep=clock.sleep, clock=clock)
    assert diagnosis is not None and diagnosis.reason == "dns_unresolved"
    assert clock.sleeps == [1.0, 2.0, 4.0, 8.0, 5.0], "exponential, capped by the remaining budget"
    assert attempts == 6 and clock.now == 20


def test_migration_succeeds_once_the_database_answers() -> None:
    clock = FakeClock()
    outcomes = iter([ConnectionRefusedError("Connection refused"), None])

    def flaky() -> None:
        if (exc := next(outcomes)) is not None:
            raise exc

    assert serve.migrate_with_retry(30, run=flaky, sleep=clock.sleep, clock=clock) is None
    assert clock.sleeps == [1.0]


def test_a_defect_in_the_migration_still_stops_start_up() -> None:
    """Not an outage: the platform must keep the previous deploy (fail fast, no degraded mode)."""

    def broken() -> None:
        raise RuntimeError('relation "runs" already exists')

    with pytest.raises(RuntimeError, match="already exists"):
        serve.migrate_with_retry(30, run=broken, sleep=lambda _: None)


def test_serve_binds_the_port_in_degraded_mode_and_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, Any] = {}
    monkeypatch.setattr(serve, "migrate", lambda: (_ for _ in ()).throw(OSError("Name or service not known")))
    monkeypatch.setattr(
        serve.uvicorn, "run", lambda app, **kw: calls.update(app=app, degraded=boot_state.degraded)
    )
    started: list[bool] = []
    monkeypatch.setattr(serve.WorkerSupervisor, "start", lambda self: started.append(True))
    monkeypatch.setattr(serve.Recovery, "start", lambda self: calls.setdefault("recovery", self))
    settings = serve.get_settings().model_copy(update={"boot_db_retry_seconds": 0})
    monkeypatch.setattr(serve, "get_settings", lambda: settings)
    assert serve.main(["--migrate", "--with-worker"]) == 0
    assert calls["app"] == "app.main:app", "uvicorn still binds $PORT"
    assert calls["degraded"] is not None and calls["degraded"].reason == "dns_unresolved"
    assert started == [], "the worker waits for the database"

    recovery: serve.Recovery = calls["recovery"]
    recovery.stopping = threading.Event()  # main() stopped it on the way out
    recovery.run = lambda: None
    recovery.interval = 0.01
    recovery.on_ready = lambda: started.append(True)
    boot_state.set_degraded(calls["degraded"])
    thread = threading.Thread(target=recovery._loop)
    thread.start()
    thread.join(timeout=5)
    assert boot_state.degraded is None and started == [True], "recovered: migrated, worker started"


def test_recovery_keeps_reporting_the_latest_reason() -> None:
    attempts = iter([RuntimeError("password authentication failed"), None])

    def run() -> None:
        if (exc := next(attempts)) is not None:
            raise exc

    ready = threading.Event()
    recovery = serve.Recovery(ready.set, interval=0.01, run=run)
    boot_state.set_degraded(Diagnosis.of("dns_unresolved"))
    recovery.start()
    assert ready.wait(5)
    assert boot_state.degraded is None


def test_the_single_process_blueprints_keep_the_page_reachable_during_an_outage() -> None:
    from tests.test_blueprints import load_script

    script = load_script()
    for name, expected in (
        ("render.yaml", "/readyz"),
        ("render.free.yaml", "/healthz"),
        ("render.hybrid.yaml", "/healthz"),
    ):
        import yaml

        doc = yaml.safe_load((script.ROOT / name).read_text(encoding="utf-8"))
        web = next(s for s in doc["services"] if s["type"] == "web")
        assert web["healthCheckPath"] == expected, name


# --- what clients see -----------------------------------------------------------------------


def test_readyz_and_status_name_the_reason_while_degraded(client: TestClient) -> None:
    """The degraded server must receive traffic whatever health-check path the platform uses
    (Render kept `/readyz` from before the blueprint changed): 200, but never `"ok"`."""
    boot_state.set_degraded(Diagnosis.of("dns_unresolved"))
    ready = client.get("/readyz")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "degraded" and body["database"]["reason"] == "dns_unresolved"
    assert "30 days" in body["database"]["hint"]

    status = client.get("/api/v1/status").json()
    assert status["status"] == "degraded"
    assert status["database"] == {"ok": False, "reason": "dns_unresolved", "hint": body["database"]["hint"]}
    assert client.get("/healthz").status_code == 200, "liveness keeps the page reachable"

    boot_state.clear()
    healthy = client.get("/readyz")
    assert healthy.status_code in (200, 503) and healthy.json().get("status") != "degraded", (
        "the exception ends with recovery"
    )


def test_readyz_is_plain_ok_when_healthy(client: TestClient, db: Session) -> None:
    response = client.get("/readyz")
    assert response.status_code == 200 and response.json() == {"status": "ok"}


def test_status_is_ok_on_a_healthy_database(client: TestClient, db: Session) -> None:
    body = client.get("/api/v1/status").json()
    assert body["status"] == "ok" and body["database"] == {"ok": True, "reason": None, "hint": None}


def test_readyz_classifies_a_real_unresolvable_host(unreachable_client: TestClient) -> None:
    response = unreachable_client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["error"]["details"]["reason"] == "dns_unresolved"
    assert "invalid" not in response.text, "the host name is never echoed"


def test_readyz_classifies_a_refused_connection(client: TestClient) -> None:
    url = f"postgresql+psycopg://aos:pw@127.0.0.1:{_closed_port()}/aos"
    client.app.dependency_overrides[get_db] = lambda: (yield from _unreachable_db(url))  # type: ignore[attr-defined]
    try:
        response = client.get("/readyz")
    finally:
        client.app.dependency_overrides.pop(get_db, None)  # type: ignore[attr-defined]
    assert response.status_code == 503
    # Linux answers a closed port with RST ("Connection refused"); Windows retries the SYN until
    # libpq's connect_timeout and reports "connection timeout expired".
    expected = "timeout" if sys.platform == "win32" else "connection_refused"
    assert response.json()["error"]["details"]["reason"] == expected


def test_an_api_call_during_an_outage_is_a_503_envelope(unreachable_client: TestClient) -> None:
    unreachable_client.cookies.set("aos_session", "x" * 40)
    response = unreachable_client.get("/api/v1/auth/me")
    unreachable_client.cookies.clear()
    assert response.status_code == 503
    assert response.headers["retry-after"] == "10"
    error = response.json()["error"]
    assert error["code"] == "database_unavailable" and error["details"] == {"reason": "dns_unresolved"}
    assert error["request_id"] == response.headers["x-request-id"]
    assert "psycopg" not in response.text and "invalid" not in response.text


def test_an_unhandled_defect_is_a_500_envelope_without_a_traceback() -> None:
    from app.main import create_app

    app: FastAPI = create_app()

    @app.get("/api/v1/_boom")
    def boom() -> None:
        raise RuntimeError("secret internal detail at C:/srv/app.py line 42")

    @app.get("/api/v1/_db_boom")
    def db_boom() -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = test_client.get("/api/v1/_boom", headers={"X-Request-ID": f"req-{uuid.uuid4().hex[:12]}"})
        db_response = test_client.get("/api/v1/_db_boom")
    assert response.status_code == 500
    assert response.headers["content-type"] == "application/json"
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["request_id"] == response.headers["x-request-id"]
    for leak in ("Traceback", "secret internal detail", "RuntimeError", "app.py"):
        assert leak not in response.text
    assert (
        db_response.status_code == 503
        and db_response.json()["error"]["details"]["reason"] == "connection_refused"
    )


def test_connectivity_reasons_are_the_degradable_ones() -> None:
    assert {
        "dns_unresolved",
        "connection_refused",
        "timeout",
        "auth_failed",
        "database_missing",
    } == CONNECTIVITY
