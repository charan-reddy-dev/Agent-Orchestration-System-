"""Why the database cannot be used, in words an operator can act on (ADR 0035).

`classify` maps a connection or migration failure to a stable reason code and a hint. Reason
codes and hints never contain the host, user or password: they are shown on the public status
page and in /readyz. `BootState` records, for this process, whether start-up found the
database; the single-process server (`app.serve`) keeps serving in that state instead of
exiting, so the outage is visible rather than an endless platform loading page.
"""

import threading
from dataclasses import dataclass
from typing import Literal

Reason = Literal[
    "not_configured",
    "dns_unresolved",
    "connection_refused",
    "timeout",
    "auth_failed",
    "database_missing",
    "schema_behind",
    "schema_incompatible",
    "unknown",
]

HINTS: dict[Reason, str] = {
    "not_configured": "Set AOS_DATABASE_URL to a postgresql:// URL.",
    "dns_unresolved": (
        "The database host name does not resolve. On Render's free plan the database is deleted "
        "after 30 days: create a new database and update AOS_DATABASE_URL "
        "(docs/operations/deploy-render.md, 'Database expired')."
    ),
    "connection_refused": (
        "The database host refused the connection: is the server running and is the port right?"
    ),
    "timeout": (
        "The database did not answer in time: check the network path, IP allow-list and SSL settings."
    ),
    "auth_failed": "The database rejected the credentials in AOS_DATABASE_URL.",
    "database_missing": "The database named in AOS_DATABASE_URL does not exist on that server.",
    "schema_behind": "The database schema is behind this build: run `alembic upgrade head`.",
    "schema_incompatible": "The database schema is newer than this build and no longer supports it.",
    "unknown": "The database could not be used; the server log has the details.",
}

# Failures of the environment around the code (a missing or misconfigured database). The
# single-process server serves a status page through these; any other start-up failure is a
# defect in the build and still stops the process, so the platform keeps the previous deploy.
CONNECTIVITY: frozenset[Reason] = frozenset(
    {"dns_unresolved", "connection_refused", "timeout", "auth_failed", "database_missing"}
)

_PATTERNS: tuple[tuple[Reason, tuple[str, ...]], ...] = (
    (
        "dns_unresolved",
        (
            "failed to resolve host",
            "could not translate host name",
            "name or service not known",
            "nodename nor servname",
            "getaddrinfo failed",
            "no such host",
            "temporary failure in name resolution",
        ),
    ),
    ("connection_refused", ("connection refused", "actively refused")),
    ("timeout", ("timeout expired", "timed out", "connection timeout")),
    ("auth_failed", ("password authentication failed", "authentication failed", "no password supplied")),
    ("database_missing", ("does not exist",)),
    ("not_configured", ("aos_database_url is not configured",)),
)


def _chain(exc: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    pending: list[BaseException | None] = [exc]
    while pending:
        current = pending.pop()
        if current is None or any(current is s for s in seen):
            continue
        seen.append(current)
        pending.extend([current.__cause__, current.__context__, getattr(current, "orig", None)])
    return seen


def classify(exc: BaseException) -> Reason:
    """The first recognised reason anywhere in the exception chain, else `unknown`."""
    texts = [str(e).lower() for e in _chain(exc)]
    for reason, needles in _PATTERNS:
        if any(needle in text for text in texts for needle in needles):
            if reason == "database_missing" and not any('database "' in t for t in texts):
                continue  # "relation ... does not exist" is a schema problem, not a missing database
            return reason
    return "unknown"


@dataclass(frozen=True)
class Diagnosis:
    reason: Reason
    hint: str

    @classmethod
    def of(cls, reason: Reason) -> Diagnosis:
        return cls(reason, HINTS[reason])

    @classmethod
    def from_exception(cls, exc: BaseException) -> Diagnosis:
        return cls.of(classify(exc))

    @property
    def connectivity(self) -> bool:
        return self.reason in CONNECTIVITY


class BootState:
    """Thread-safe record of this process's start-up: None once the database is usable."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._degraded: Diagnosis | None = None

    def set_degraded(self, diagnosis: Diagnosis) -> None:
        with self._lock:
            self._degraded = diagnosis

    def clear(self) -> None:
        with self._lock:
            self._degraded = None

    @property
    def degraded(self) -> Diagnosis | None:
        with self._lock:
            return self._degraded


boot_state = BootState()
