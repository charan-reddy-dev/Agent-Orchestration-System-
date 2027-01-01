"""SSE connection pool unpinning, post-commit wakeup broadcasting, and Postgres LISTEN resilience."""

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from sqlalchemy import QueuePool, create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.deps import get_stream_principal
from app.auth.sessions import create_session
from app.config import Settings, get_settings
from app.db.models import Brief, Membership, Role, Run, RunEvent, User, Workspace
from app.main import create_app
from app.services.events import NOTIFY_CHANNEL, RunEventBroadcaster, append_event, broadcaster
from tests.conftest import free_port


def _init_sqlite_db(db_path: Path, *, pool_size: int = 2, max_overflow: int = 0) -> sessionmaker[Session]:
    """Create a minimal SQLite-backed QueuePool database for SSE pool/concurrency tests."""
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE workspaces (
            id CHAR(32) PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE users (
            id CHAR(32) PRIMARY KEY,
            oidc_issuer TEXT NOT NULL,
            oidc_subject TEXT NOT NULL,
            email TEXT,
            display_name TEXT NOT NULL,
            last_login_at TIMESTAMP,
            personal_workspace_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE memberships (
            workspace_id CHAR(32) NOT NULL,
            user_id CHAR(32) NOT NULL,
            role TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (workspace_id, user_id)
        );
        CREATE TABLE auth_sessions (
            id CHAR(32) PRIMARY KEY,
            token_sha256 TEXT NOT NULL UNIQUE,
            user_id CHAR(32) NOT NULL,
            csrf_token TEXT NOT NULL,
            expires_at TIMESTAMP NOT NULL,
            last_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE briefs (
            id CHAR(32) PRIMARY KEY,
            workspace_id CHAR(32) NOT NULL,
            created_by CHAR(32) NOT NULL,
            body JSON NOT NULL,
            idempotency_key TEXT NOT NULL,
            request_sha256 TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE runs (
            id CHAR(32) PRIMARY KEY,
            workspace_id CHAR(32) NOT NULL,
            brief_id CHAR(32) NOT NULL,
            created_by CHAR(32) NOT NULL,
            state TEXT NOT NULL,
            parent_run_id CHAR(32),
            deadline_at TIMESTAMP NOT NULL,
            cancel_requested_at TIMESTAMP,
            outcome_reason TEXT,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE run_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            event_type TEXT NOT NULL,
            payload JSON NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    con.close()

    engine = create_engine(
        f"sqlite:///{db_path}",
        poolclass=QueuePool,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=1.0,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _set_wal(dbapi_conn: Any, _: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=2000")
        cur.close()

    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def _seed_active_run(
    sm: sessionmaker[Session], *, state: str = "RESEARCHING"
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]:
    now = datetime.now(UTC)
    settings = Settings(env="test", public_url="http://testserver")
    with sm() as db:
        ws = Workspace(name="Team", created_at=now)
        user = User(
            oidc_issuer="https://issuer.test",
            oidc_subject=f"sub-{uuid.uuid4().hex}",
            email="sse@example.test",
            display_name="SSE Viewer",
            created_at=now,
        )
        db.add_all([ws, user])
        db.flush()
        db.add(Membership(workspace_id=ws.id, user_id=user.id, role=Role.ANALYST.value, created_at=now))
        brief = Brief(
            workspace_id=ws.id,
            created_by=user.id,
            body={"topic": "SSE pool test"},
            idempotency_key=uuid.uuid4().hex,
            request_sha256="0" * 64,
            created_at=now,
        )
        db.add(brief)
        db.flush()
        run = Run(
            workspace_id=ws.id,
            brief_id=brief.id,
            created_by=user.id,
            state=state,
            deadline_at=now + timedelta(hours=1),
            updated_at=now,
            created_at=now,
        )
        db.add(run)
        db.flush()
        raw_token, _ = create_session(db, user.id, settings)
        append_event(db, run.id, ws.id, "run_created", {"questions": 1})
        db.commit()
        return ws.id, user.id, run.id, raw_token


@pytest.fixture
def patched_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[sessionmaker[Session], Any]]:
    import app.api.runs as runs_api
    import app.auth.deps as auth_deps
    import app.auth.sessions as auth_sessions

    sm = _init_sqlite_db(tmp_path / "sse.db", pool_size=2, max_overflow=0)
    monkeypatch.setattr(auth_deps, "get_sessionmaker", lambda: sm)
    monkeypatch.setattr(runs_api, "get_sessionmaker", lambda: sm)
    # SQLite returns naive timestamps for DateTime(timezone=True) columns; match in test harness.
    monkeypatch.setattr(auth_sessions, "now_utc", lambda: datetime.now(UTC).replace(tzinfo=None))
    yield sm, sm.kw["bind"]
    sm.kw["bind"].dispose()


def test_stream_principal_releases_connection_before_returning(
    patched_sqlite: tuple[sessionmaker[Session], Any],
) -> None:
    sm, engine = patched_sqlite
    _, user_id, _, raw_token = _seed_active_run(sm)
    settings = Settings(env="test", public_url="http://testserver")

    class FakeRequest:
        method = "GET"
        cookies = {settings.session_cookie: raw_token}
        headers: dict[str, str] = {}

    principal = get_stream_principal(FakeRequest(), settings)  # type: ignore[arg-type]
    assert principal.user_id == user_id
    assert engine.pool.checkedout() == 0, "auth session must return connection to pool immediately"


def test_append_event_notifies_only_after_commit_and_clears_on_rollback(
    patched_sqlite: tuple[sessionmaker[Session], Any],
) -> None:
    sm, _ = patched_sqlite
    ws_id, _, run_id, _ = _seed_active_run(sm)

    async def scenario() -> None:
        sub = broadcaster.subscribe(run_id)
        try:
            with sm() as db:
                append_event(db, run_id, ws_id, "step_failed", {"step": "test", "reason": "rollback"})
                assert not sub.event.is_set(), "uncommitted event must not wake subscribers"
                db.rollback()
            assert not sub.event.is_set(), "rolled-back transaction must never notify"

            with sm() as db:
                append_event(db, run_id, ws_id, "plan_proposed", {"version": 1, "tasks": 1})
                assert not sub.event.is_set(), "must stay unset until commit"
                db.commit()
            assert await broadcaster.wait(sub, timeout=0.5), "committed event must wake subscriber"
        finally:
            broadcaster.unsubscribe(sub)

    asyncio.run(scenario())


@contextmanager
def _uvicorn_app(app: Any) -> Iterator[str]:
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("test uvicorn server did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_concurrent_sse_streams_do_not_exhaust_tiny_pool_and_wake_on_commit(
    patched_sqlite: tuple[sessionmaker[Session], Any],
) -> None:
    """20 concurrent active SSE viewers on QueuePool(pool_size=2, max_overflow=0): zero
    pinned connections, zero TimeoutError, and immediate wakeup on post-commit event."""
    sm, engine = patched_sqlite
    ws_id, _, run_id, raw_token = _seed_active_run(sm, state="RESEARCHING")

    settings = Settings(env="test", public_url="http://testserver", sse_poll_seconds=5.0)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def scenario(base_url: str) -> None:
        headers = {"Cookie": f"{settings.session_cookie}={raw_token}"}
        all_ready = asyncio.Event()
        ready_count = 0
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:

            async def watch_stream() -> list[dict[str, Any]]:
                nonlocal ready_count
                received: list[dict[str, Any]] = []
                async with client.stream("GET", f"/api/v1/runs/{run_id}/events", headers=headers) as resp:
                    assert resp.status_code == 200
                    async for line in resp.aiter_lines():
                        if line.startswith("data: ") and '"type"' in line:
                            received.append(json.loads(line[6:]))
                            if len(received) == 1:
                                ready_count += 1
                                if ready_count == 20:
                                    all_ready.set()
                        if line.startswith("event: end"):
                            break
                return received

            viewers = [asyncio.create_task(watch_stream()) for _ in range(20)]
            await asyncio.wait_for(all_ready.wait(), timeout=5.0)
            # The 20th client receives its first frame right before the threadpool call exits `with sm()`.
            deadline = time.monotonic() + 1.0
            while engine.pool.checkedout() > 0 and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert engine.pool.checkedout() == 0, "20 open SSE streams must pin 0 DB connections"

            # Commit a new event and drive run to terminal state in one transaction.
            with sm() as db:
                run = db.get(Run, run_id)
                assert run is not None
                run.state = "SUCCEEDED"
                append_event(db, run_id, ws_id, "state_changed", {"from": "RESEARCHING", "to": "SUCCEEDED"})
                db.commit()

            results = await asyncio.wait_for(asyncio.gather(*viewers), timeout=5.0)
            assert len(results) == 20
            for stream_events in results:
                assert [e["type"] for e in stream_events] == ["run_created", "state_changed"]
            deadline = time.monotonic() + 1.0
            while engine.pool.checkedout() > 0 and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert engine.pool.checkedout() == 0

    try:
        with _uvicorn_app(app) as base_url:
            asyncio.run(scenario(base_url))
    finally:
        app.dependency_overrides.clear()


def test_sse_stream_closes_with_access_revoked_and_resumes_from_after(
    patched_sqlite: tuple[sessionmaker[Session], Any],
) -> None:
    sm, _ = patched_sqlite
    ws_id, user_id, run_id, raw_token = _seed_active_run(sm, state="RESEARCHING")
    with sm() as db:
        append_event(db, run_id, ws_id, "plan_proposed", {"version": 1, "tasks": 2})
        db.commit()
        first_id = db.scalars(
            select(RunEvent.id).where(RunEvent.run_id == run_id).order_by(RunEvent.id)
        ).first()
    assert first_id is not None

    settings = Settings(env="test", public_url="http://testserver", sse_poll_seconds=0.05)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def scenario(base_url: str) -> None:
        headers = {"Cookie": f"{settings.session_cookie}={raw_token}"}
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
            seen_ids: list[int] = []
            end_payload = ""
            async with client.stream(
                "GET", f"/api/v1/runs/{run_id}/events?after={first_id}", headers=headers
            ) as resp:
                assert resp.status_code == 200
                next_is_end = False
                async for line in resp.aiter_lines():
                    if line.startswith("data: ") and '"type"' in line:
                        seen_ids.append(json.loads(line[6:])["id"])
                        with sm() as db:
                            membership = db.get(Membership, (ws_id, user_id))
                            if membership is not None:
                                db.delete(membership)
                                db.commit()
                    elif line == "event: end":
                        next_is_end = True
                    elif next_is_end and line.startswith("data: "):
                        end_payload = line[6:]
                        break
            assert seen_ids == [first_id + 1]
            assert json.loads(end_payload) == {"reason": "access revoked"}

    try:
        with _uvicorn_app(app) as base_url:
            asyncio.run(scenario(base_url))
    finally:
        app.dependency_overrides.clear()


def test_postgres_listen_uses_direct_url_wakes_and_falls_back_on_drop() -> None:
    """Simulated LISTEN connection verifies Neon -pooler -> direct URL, wakeup delivery,
    listener_healthy=False fallback on socket drop, and exponential reconnect."""
    local_broadcaster = RunEventBroadcaster(ping_interval=60.0, notify_timeout=0.05)
    run_id = uuid.uuid4()
    seen_urls: list[str] = []
    attempt_count = 0
    drop_first = threading.Event()
    reconnected = threading.Event()

    class FakeNotify:
        def __init__(self, payload: str) -> None:
            self.payload = payload

    class FakeConn:
        def __init__(self, should_drop: bool) -> None:
            self.should_drop = should_drop
            self.executed: list[str] = []
            self.closed = False
            self.queued: list[FakeNotify] = [FakeNotify(str(run_id))]

        def execute(self, statement: Any) -> None:
            self.executed.append(str(statement))

        def notifies(self, *, timeout: float | None = None) -> Iterator[FakeNotify]:
            if self.queued:
                yield self.queued.pop(0)
                return
            if self.should_drop and drop_first.wait(0.05):
                raise ConnectionResetError("socket dropped")
            time.sleep(min(timeout or 0.05, 0.05))
            if not self.should_drop:
                reconnected.set()

        def close(self) -> None:
            self.closed = True

    def fake_connect(direct_url: str, *, connect_timeout: int) -> FakeConn:
        nonlocal attempt_count
        seen_urls.append(direct_url)
        attempt_count += 1
        return FakeConn(should_drop=(attempt_count == 1))

    pooled = "postgresql://neondb_owner:pw@ep-test-pooler.c-6.aws.neon.tech/neondb?sslmode=require"
    settings = Settings(env="test", database_url=pooled)
    direct = settings.direct_libpq_url()
    assert "-pooler." not in direct
    assert NOTIFY_CHANNEL == "aos_run_events"

    async def scenario() -> None:
        sub = local_broadcaster.subscribe(run_id)
        try:
            local_broadcaster.start_listener(direct, connect_fn=fake_connect, max_backoff=0.2)
            assert await local_broadcaster.wait(sub, timeout=1.0), "initial NOTIFY wakes subscriber"
            assert local_broadcaster.listener_healthy is True

            sub.event.clear()
            drop_first.set()
            assert await local_broadcaster.wait(sub, timeout=1.0), "drop wakes active streams to fall back"
            assert reconnected.wait(timeout=2.5), "listener reconnects after drop"
            deadline = time.monotonic() + 1.0
            while not local_broadcaster.listener_healthy and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert local_broadcaster.listener_healthy is True
        finally:
            local_broadcaster.unsubscribe(sub)
            local_broadcaster.stop_listener()

    asyncio.run(scenario())
    assert seen_urls == [direct, direct]
    assert local_broadcaster.listener_healthy is False


def test_stream_events_reuses_initial_poll_and_switches_wait_timeout_by_listener_health(
    patched_sqlite: tuple[sessionmaker[Session], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.api.runs as runs_api

    sm, _ = patched_sqlite
    ws_id, _, run_id, raw_token = _seed_active_run(sm, state="SUCCEEDED")

    events_after_calls = 0
    real_events_after = runs_api._events_after

    def counting_events_after(*args: Any, **kwargs: Any) -> list[RunEvent]:
        nonlocal events_after_calls
        events_after_calls += 1
        return real_events_after(*args, **kwargs)

    monkeypatch.setattr(runs_api, "_events_after", counting_events_after)

    settings = Settings(env="test", public_url="http://testserver", sse_poll_seconds=2.0)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def run_terminal_check(base_url: str) -> None:
        headers = {"Cookie": f"{settings.session_cookie}={raw_token}"}
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
            received: list[str] = []
            async with client.stream("GET", f"/api/v1/runs/{run_id}/events", headers=headers) as resp:
                assert resp.status_code == 200
                async for line in resp.aiter_lines():
                    if line:
                        received.append(line)
                    if line == "event: end":
                        break
            assert any('"run_created"' in line for line in received)

    try:
        with _uvicorn_app(app) as base_url:
            asyncio.run(run_terminal_check(base_url))
        assert events_after_calls == 1, "initial poll result must be reused without a 2nd DB poll"

        # Now check active run wait timeout switches between 15.0s (LISTEN healthy) and sse_poll_seconds.
        _, _, active_run_id, active_token = _seed_active_run(sm, state="RESEARCHING")
        observed_timeouts: list[float] = []

        async def fake_wait(sub: Any, timeout: float) -> bool:
            observed_timeouts.append(timeout)
            with sm() as db:
                run = db.get(Run, active_run_id)
                assert run is not None
                run.state = "SUCCEEDED"
                append_event(
                    db, active_run_id, ws_id, "state_changed", {"from": "RESEARCHING", "to": "SUCCEEDED"}
                )
                db.commit()
            return True

        monkeypatch.setattr(broadcaster, "wait", fake_wait)
        monkeypatch.setattr(broadcaster, "ensure_listener", lambda _: True)
        monkeypatch.setattr(RunEventBroadcaster, "listener_healthy", property(lambda _: True))

        async def run_active_check(base_url: str) -> None:
            headers = {"Cookie": f"{settings.session_cookie}={active_token}"}
            async with (
                httpx.AsyncClient(base_url=base_url, timeout=10.0) as client,
                client.stream("GET", f"/api/v1/runs/{active_run_id}/events", headers=headers) as resp,
            ):
                assert resp.status_code == 200
                async for line in resp.aiter_lines():
                    if line == "event: end":
                        break

        with _uvicorn_app(app) as base_url:
            asyncio.run(run_active_check(base_url))
        assert observed_timeouts == [15.0]
    finally:
        app.dependency_overrides.clear()
