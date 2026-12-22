"""Single-process deployment for hosts without pre-deploy commands or background workers
(Render's free plan; render.free.yaml, ADR 0022).

    python -m app.serve --migrate --with-worker

1. `--migrate`: apply migrations (`alembic upgrade head`) before serving. Migrations are
   additive and the previous build stays compatible (ADR 0020), so this is safe on restart.
2. `--with-worker`: run the background worker as a child process, restarted if it exits.
3. Serve the API and the built SPA with uvicorn on $PORT, as the Dockerfile's default command.

If the database cannot be reached (host gone, refused, timeout, bad credentials), start-up
retries for AOS_BOOT_DB_RETRY_SECONDS and then serves anyway in a degraded state: /readyz and
/api/v1/status name the reason, the SPA shows it, and a background thread keeps retrying, then
migrates and starts the worker. Any other migration failure is a defect in the build and still
stops the process (ADR 0035).

SIGTERM stops uvicorn gracefully, then asks the worker to finish its current pass.
"""

import argparse
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable

import uvicorn

from app.config import BACKEND_DIR, get_settings
from app.db.availability import Diagnosis, boot_state
from app.observability.logging import configure_logging

log = logging.getLogger("aos.serve")


def migrate() -> None:
    from alembic import command
    from alembic.config import Config

    log.info("applying migrations")
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")


def migrate_with_retry(
    budget_seconds: float,
    *,
    run: Callable[[], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    max_delay: float = 30.0,
) -> Diagnosis | None:
    """Migrate, retrying connectivity failures with exponential backoff for `budget_seconds`.
    Returns None once migrated, or the last diagnosis when the budget runs out. Failures that
    are not about reaching the database are raised at once."""
    run = run or migrate
    deadline = clock() + budget_seconds
    delay = 1.0
    while True:
        try:
            run()
            return None
        except Exception as exc:
            diagnosis = Diagnosis.from_exception(exc)
            if not diagnosis.connectivity:
                raise
            remaining = deadline - clock()
            log.error(
                "database unavailable at start-up",
                extra={
                    "reason": diagnosis.reason,
                    "hint": diagnosis.hint,
                    "retry_in_s": round(min(delay, max(remaining, 0)), 1),
                },
            )
            if remaining <= 0:
                return diagnosis
            sleep(min(delay, remaining))
            delay = min(delay * 2, max_delay)


class Recovery:
    """While degraded, retries migration in the background; on success clears the degraded
    state and calls `on_ready` (which starts the worker)."""

    def __init__(
        self,
        on_ready: Callable[[], None],
        *,
        interval: float = 30.0,
        run: Callable[[], None] | None = None,
    ) -> None:
        self.on_ready = on_ready
        self.interval = interval
        self.run = run or migrate
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="db-recovery", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _loop(self) -> None:
        while not self.stopping.wait(self.interval):
            try:
                self.run()
            except Exception as exc:
                diagnosis = Diagnosis.from_exception(exc)
                boot_state.set_degraded(diagnosis)
                log.error(
                    "database still unavailable", extra={"reason": diagnosis.reason, "hint": diagnosis.hint}
                )
                continue
            boot_state.clear()
            log.info("database available; leaving degraded mode")
            self.on_ready()
            return

    def stop(self) -> None:
        self.stopping.set()


class WorkerSupervisor:
    """Keeps one `python -m app.workers.runner` child alive until stopped."""

    def __init__(self, restart_delay: float = 5.0) -> None:
        self.restart_delay = restart_delay
        self.stopping = threading.Event()
        self.process: subprocess.Popen[bytes] | None = None
        self.thread = threading.Thread(target=self._run, name="worker-supervisor", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _run(self) -> None:
        while not self.stopping.is_set():
            self.process = subprocess.Popen([sys.executable, "-m", "app.workers.runner"])
            code = self.process.wait()
            if self.stopping.is_set():
                return
            log.error("worker exited; restarting", extra={"exit_code": code, "delay_s": self.restart_delay})
            self.stopping.wait(self.restart_delay)

    def stop(self, timeout: float = 25.0) -> None:
        self.stopping.set()
        process = self.process
        if process is None or process.poll() is not None:
            return
        process.terminate()  # SIGTERM: the worker finishes its current pass, then exits
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            log.warning("worker did not stop in time; killing it")
            process.kill()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--migrate", action="store_true", help="run alembic upgrade head first")
    parser.add_argument("--with-worker", action="store_true", help="also run the background worker")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    supervisor = WorkerSupervisor() if args.with_worker else None
    recovery: Recovery | None = None
    degraded = migrate_with_retry(settings.boot_db_retry_seconds) if args.migrate else None
    if degraded is not None:
        boot_state.set_degraded(degraded)
        log.error(
            "serving in degraded mode until the database is reachable",
            extra={"reason": degraded.reason, "hint": degraded.hint},
        )
        recovery = Recovery(supervisor.start if supervisor else lambda: None)
        recovery.start()
    elif supervisor:
        supervisor.start()
    try:
        uvicorn.run(
            "app.main:app",
            host="0.0.0.0",  # noqa: S104 - the platform's load balancer is the only route in
            port=int(os.environ.get("PORT", "10000")),
            # Forwarded headers are read by the app only, as AOS_TRUSTED_PROXY_HOPS allows (ADR 0025).
            proxy_headers=False,
            timeout_graceful_shutdown=20,
            log_config=None,
        )
    finally:
        if recovery:
            recovery.stop()
        if supervisor:
            supervisor.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
