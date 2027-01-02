"""Run timeline events, post-commit wakeup broadcasting, and validated state transitions."""

import asyncio
import json
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg import sql
from sqlalchemy import event, select, text, update
from sqlalchemy.orm import Session

from app.contracts.run_state import RunState, check_transition
from app.db.models import Run, RunEvent

if TYPE_CHECKING:
    from app.config import Settings

log = logging.getLogger("aos.events")

NOTIFY_CHANNEL = "aos_run_events"
_NOTIFY_RUN_IDS_KEY = "notify_run_ids"
_POSTGRES_PREFIXES = ("postgresql+psycopg://", "postgresql://", "postgres://")


@dataclass
class _RunFrameCache:
    """Bounded ring buffer of pre-serialized SSE frames shared across all viewers of a run."""

    fetch_lock: threading.Lock = field(default_factory=threading.Lock)
    frames: deque[tuple[int, str]] = field(default_factory=lambda: deque(maxlen=1000))
    last_id: int = 0
    terminal: bool = False
    initialized: bool = False
    fetched_at: float = 0.0
    version: int = 0


def format_sse_frame(event_id: int, event_type: str, payload: dict[str, Any], created_at: Any) -> str:
    """Serialize one run event into its final SSE wire frame once for all subscribers."""
    ts = created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at)
    data = json.dumps(
        {"id": event_id, "type": event_type, "payload": payload, "created_at": ts},
        separators=(",", ":"),
    )
    return f"id: {event_id}\nevent: run_event\ndata: {data}\n\n"


@dataclass(frozen=True, eq=False)
class RunSubscription:
    """Async wakeup handle for one SSE stream watching one run."""

    run_id: uuid.UUID
    loop: asyncio.AbstractEventLoop
    event: asyncio.Event


def _connect_listener(direct_url: str, *, connect_timeout: int) -> psycopg.Connection[Any]:
    return psycopg.connect(
        direct_url,
        autocommit=True,
        prepare_threshold=0,
        connect_timeout=connect_timeout,
        application_name="aos-events-listener",
    )


class RunEventBroadcaster:
    """Thread-safe in-process pub/sub with optional cross-process PostgreSQL LISTEN/NOTIFY."""

    def __init__(self, *, ping_interval: float = 25.0, notify_timeout: float = 1.0) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[uuid.UUID, set[RunSubscription]] = {}
        self._caches: dict[uuid.UUID, _RunFrameCache] = {}
        self._job_wakeup = threading.Event()
        self._listener_healthy = False
        self._listener_url: str | None = None
        self._listener_stop: threading.Event | None = None
        self._listener_thread: threading.Thread | None = None
        self._ping_interval = ping_interval
        self._notify_timeout = notify_timeout

    def wait_job_wakeup(self, timeout: float, stopping: threading.Event | None = None) -> bool:
        """Sleep up to `timeout` seconds, waking immediately on local/PG run notifications."""
        if stopping is not None and stopping.is_set():
            return False
        woken = self._job_wakeup.wait(timeout)
        self._job_wakeup.clear()
        return woken

    def _get_cache(self, run_id: uuid.UUID) -> _RunFrameCache:
        with self._lock:
            cache = self._caches.get(run_id)
            if cache is None:
                cache = _RunFrameCache()
                self._caches[run_id] = cache
            return cache

    def fetch_frames(
        self,
        run_id: uuid.UUID,
        after: int,
        fetch_fn: Callable[[int], tuple[list[tuple[int, str]], bool]],
        *,
        limit: int = 200,
    ) -> tuple[list[tuple[int, str]], bool]:
        """Single-flight shared fan-out: one leader fetches `id > cache.last_id` per wakeup,
        appends pre-serialized frames to a bounded ring buffer, and serves all co-located
        subscribers from memory without redundant DB queries or json.dumps calls."""
        cache = self._get_cache(run_id)
        with self._lock:
            observed_version = cache.version
        with cache.fetch_lock:
            # If another subscriber already refreshed since we woke up (or cache already covers
            # this wakeup for a live run), serve directly from memory.
            needs_fetch = (not cache.initialized) or (
                not cache.terminal and cache.version == observed_version
            )
            if needs_fetch and cache.initialized and cache.terminal:
                needs_fetch = False
            if needs_fetch:
                start_after = cache.last_id if cache.initialized else after
                if not cache.initialized and after > 0:
                    # Don't skip earlier events for future subscribers: fetch from `after`,
                    # and only advance `initialized` once we have a contiguous suffix.
                    rows, terminal = fetch_fn(after)
                    if after > 0 and not cache.initialized:
                        # Serve directly without polluting the shared ring buffer if caller
                        # jumped ahead of id=0; subsequent polls can still share fresh deltas.
                        return rows[:limit], terminal
                else:
                    rows, terminal = fetch_fn(start_after)
                    if rows:
                        for item in rows:
                            if item[0] > cache.last_id:
                                cache.frames.append(item)
                                cache.last_id = item[0]
                    cache.terminal = terminal
                    cache.initialized = True
                    cache.fetched_at = time.monotonic()
                    cache.version += 1
            elif cache.initialized and cache.frames and after >= cache.frames[0][0] - 1:
                pass
            elif cache.initialized and after < (cache.frames[0][0] - 1 if cache.frames else cache.last_id):
                # Historical replay evicted from the ring buffer: fall back to a direct fetch
                # without mutating the shared live tail.
                rows, terminal = fetch_fn(after)
                return rows[:limit], terminal

            if cache.initialized:
                matched = [item for item in cache.frames if item[0] > after][:limit]
                return matched, cache.terminal
            rows, terminal = fetch_fn(after)
            return rows[:limit], terminal

    @property
    def listener_healthy(self) -> bool:
        with self._lock:
            return self._listener_healthy

    def subscriber_count(self, run_id: uuid.UUID | None = None) -> int:
        with self._lock:
            if run_id is not None:
                return len(self._subscribers.get(run_id, ()))
            return sum(len(group) for group in self._subscribers.values())

    def subscribe(self, run_id: uuid.UUID) -> RunSubscription:
        sub = RunSubscription(
            run_id=run_id,
            loop=asyncio.get_running_loop(),
            event=asyncio.Event(),
        )
        with self._lock:
            self._subscribers.setdefault(run_id, set()).add(sub)
            self._caches.setdefault(run_id, _RunFrameCache())
        return sub

    def unsubscribe(self, subscription: RunSubscription) -> None:
        with self._lock:
            group = self._subscribers.get(subscription.run_id)
            if group is None:
                return
            group.discard(subscription)
            if not group:
                self._subscribers.pop(subscription.run_id, None)
                self._caches.pop(subscription.run_id, None)

    def notify_local(self, run_id: uuid.UUID) -> None:
        self._job_wakeup.set()
        with self._lock:
            subs = tuple(self._subscribers.get(run_id, ()))
        for sub in subs:
            self._wake_subscriber(sub)

    def notify_all_local(self) -> None:
        self._job_wakeup.set()
        with self._lock:
            subs = tuple(sub for group in self._subscribers.values() for sub in group)
        for sub in subs:
            self._wake_subscriber(sub)

    @staticmethod
    def _wake_subscriber(sub: RunSubscription) -> None:
        if sub.loop.is_closed():
            return
        with suppress(RuntimeError):
            sub.loop.call_soon_threadsafe(sub.event.set)

    async def wait(self, target: RunSubscription | uuid.UUID, timeout: float) -> bool:
        if isinstance(target, uuid.UUID):
            sub = self.subscribe(target)
            try:
                return await self._wait_subscription(sub, timeout)
            finally:
                self.unsubscribe(sub)
        return await self._wait_subscription(target, timeout)

    async def _wait_subscription(self, sub: RunSubscription, timeout: float) -> bool:
        if sub.event.is_set():
            return True
        try:
            await asyncio.wait_for(sub.event.wait(), timeout=timeout)
            return True
        except TimeoutError:
            return False

    def ensure_listener(self, settings: Settings) -> bool:
        """Start the PostgreSQL LISTEN thread once if a PostgreSQL URL is configured."""
        if settings.database_url is None:
            return False
        raw_url = settings.database_url.get_secret_value()
        if not raw_url.startswith(_POSTGRES_PREFIXES):
            return False
        direct_url = settings.direct_libpq_url()
        with self._lock:
            if (
                self._listener_url == direct_url
                and self._listener_thread is not None
                and self._listener_thread.is_alive()
            ):
                return True
        self.start_listener(direct_url, connect_timeout=min(settings.db_connect_timeout_seconds, 10))
        return True

    def start_listener(
        self,
        direct_url: str,
        *,
        connect_timeout: int = 10,
        connect_fn: Callable[..., Any] | None = None,
        max_backoff: float = 30.0,
    ) -> None:
        self.stop_listener()
        stopping = threading.Event()
        connector = connect_fn or _connect_listener
        thread = threading.Thread(
            target=self._listen_loop,
            args=(direct_url, stopping, connect_timeout, connector, max_backoff),
            name="aos-events-listener",
            daemon=True,
        )
        with self._lock:
            self._listener_url = direct_url
            self._listener_stop = stopping
            self._listener_thread = thread
            self._listener_healthy = False
        thread.start()

    def stop_listener(self) -> None:
        with self._lock:
            stopping = self._listener_stop
            thread = self._listener_thread
            self._listener_stop = None
            self._listener_thread = None
            self._listener_url = None
            self._listener_healthy = False
        if stopping is not None:
            stopping.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)

    def _set_listener_healthy(self, healthy: bool, stopping: threading.Event) -> None:
        changed = False
        with self._lock:
            if stopping is not self._listener_stop:
                return
            if self._listener_healthy != healthy:
                self._listener_healthy = healthy
                changed = True
        if changed:
            # Wake waiting streams so they immediately switch between 15s and sse_poll_seconds.
            self.notify_all_local()

    def _listen_once(self, conn: Any, stopping: threading.Event) -> None:
        conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(NOTIFY_CHANNEL)))
        self._set_listener_healthy(True, stopping)
        last_ping = time.monotonic()
        while not stopping.is_set():
            for notify in conn.notifies(timeout=self._notify_timeout):
                if stopping.is_set():
                    return
                with suppress(ValueError):
                    self.notify_local(uuid.UUID(str(notify.payload)))
                last_ping = time.monotonic()
            if self.subscriber_count() > 0 and time.monotonic() - last_ping >= self._ping_interval:
                conn.execute("SELECT 1")
                last_ping = time.monotonic()

    def _listen_loop(
        self,
        direct_url: str,
        stopping: threading.Event,
        connect_timeout: int,
        connect_fn: Callable[..., Any],
        max_backoff: float,
    ) -> None:
        delay = 1.0
        while not stopping.is_set():
            conn: Any = None
            try:
                conn = connect_fn(direct_url, connect_timeout=connect_timeout)
                delay = 1.0
                self._listen_once(conn, stopping)
            except Exception as exc:
                if stopping.is_set():
                    return
                self._set_listener_healthy(False, stopping)
                log.warning(
                    "postgres LISTEN connection unavailable; falling back to polling",
                    extra={"error": type(exc).__name__, "retry_in_s": delay},
                )
            finally:
                self._set_listener_healthy(False, stopping)
                if conn is not None:
                    with suppress(Exception):
                        conn.close()
            if stopping.wait(delay):
                return
            delay = min(max_backoff, delay * 2)


broadcaster = RunEventBroadcaster()


@event.listens_for(Session, "before_commit")
def _emit_pg_notify_once(session: Session) -> None:
    """Emit at most one pg_notify per run_id per transaction instead of once per event."""
    run_ids: set[uuid.UUID] | None = session.info.get(_NOTIFY_RUN_IDS_KEY)
    if not run_ids:
        return
    bind = session.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    for run_id in run_ids:
        session.execute(
            text("SELECT pg_notify(:channel, :run_id)"), {"channel": NOTIFY_CHANNEL, "run_id": str(run_id)}
        )


@event.listens_for(Session, "after_commit")
def _notify_after_commit(session: Session) -> None:
    run_ids: set[uuid.UUID] | None = session.info.pop(_NOTIFY_RUN_IDS_KEY, None)
    if not run_ids:
        return
    for run_id in run_ids:
        broadcaster.notify_local(run_id)


@event.listens_for(Session, "after_soft_rollback")
def _clear_notify_on_rollback(session: Session, _previous_transaction: Any) -> None:
    if not session.in_transaction():
        session.info.pop(_NOTIFY_RUN_IDS_KEY, None)


def append_event(
    session: Session, run_id: uuid.UUID, workspace_id: uuid.UUID, event_type: str, payload: dict[str, Any]
) -> None:
    """Append to the timeline in the caller's transaction. Payloads are structured summaries
    only: never prompts, model output, or source text."""
    session.add(RunEvent(run_id=run_id, workspace_id=workspace_id, event_type=event_type, payload=payload))
    pending: set[uuid.UUID] | None = session.info.get(_NOTIFY_RUN_IDS_KEY)
    if pending is None:
        pending = set()
        session.info[_NOTIFY_RUN_IDS_KEY] = pending
    pending.add(run_id)


def set_run_state(session: Session, run_id: uuid.UUID, target: RunState, reason: str | None = None) -> bool:
    """Validated transition (ADR 0006). Returns False if already in `target` (re-executed node)."""
    run = session.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one()
    current = RunState(run.state)
    if current == target:
        return False
    check_transition(current, target)
    values: dict[str, Any] = {"state": target.value}
    if reason is not None:
        values["outcome_reason"] = reason[:500]
    session.execute(update(Run).where(Run.id == run_id).values(**values))
    payload: dict[str, Any] = {"from": current.value, "to": target.value}
    if reason:
        payload["reason"] = reason[:500]
    append_event(session, run_id, run.workspace_id, "state_changed", payload)
    return True
