"""Periodic housekeeping run by every worker between passes. Safe under concurrency: rows
are locked with SKIP LOCKED, so workers never block each other or a decision in progress."""

import uuid

from sqlalchemy import case, func, insert, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contracts.run_state import RunState, check_transition
from app.db.models import Run, RunEvent, RunJob, ToolExecution
from app.services.events import NOTIFY_CHANNEL

_NOTIFY_RUN_IDS_KEY = "notify_run_ids"


def _queue_notifications(session: Session, run_ids: set[uuid.UUID]) -> None:
    if not run_ids:
        return
    pending: set[uuid.UUID] | None = session.info.get(_NOTIFY_RUN_IDS_KEY)
    if pending is None:
        pending = set()
        session.info[_NOTIFY_RUN_IDS_KEY] = pending
    pending.update(run_ids)
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_notify(:channel, id) FROM unnest(CAST(:ids AS text[])) AS id"),
            {"channel": NOTIFY_CHANNEL, "ids": [str(rid) for rid in run_ids]},
        )


def expire_overdue_waits(sm: sessionmaker[Session], batch: int = 50) -> int:
    """Approval waits past their deadline become EXPIRED (PRD §3.5). A decision racing this
    either commits first (the job is no longer WAITING) or finds the run already expired."""
    with sm() as session, session.begin():
        jobs = session.execute(
            select(RunJob.run_id, RunJob.waiting_for)
            .where(RunJob.state == "WAITING", RunJob.wait_deadline_at < func.now())
            .order_by(RunJob.wait_deadline_at)
            .limit(batch)
            .with_for_update(skip_locked=True)
        ).all()
        if not jobs:
            return 0
        waiting_by_run = dict(jobs)
        run_ids = list(waiting_by_run)
        runs = session.execute(
            select(Run.id, Run.workspace_id, Run.state).where(Run.id.in_(run_ids)).with_for_update()
        ).all()
        by_reason: dict[str, list[uuid.UUID]] = {}
        event_rows: list[dict[str, object]] = []
        notify_ids: set[uuid.UUID] = set()
        for run_id, workspace_id, state_str in runs:
            current = RunState(state_str)
            if current == RunState.EXPIRED:
                continue
            check_transition(current, RunState.EXPIRED)
            reason = f"No {waiting_by_run[run_id]} decision before the deadline"[:500]
            by_reason.setdefault(reason, []).append(run_id)
            event_rows.append(
                {
                    "run_id": run_id,
                    "workspace_id": workspace_id,
                    "event_type": "state_changed",
                    "payload": {"from": current.value, "to": RunState.EXPIRED.value, "reason": reason},
                }
            )
            notify_ids.add(run_id)
        for reason, ids in by_reason.items():
            session.execute(
                update(Run).where(Run.id.in_(ids)).values(state=RunState.EXPIRED.value, outcome_reason=reason)
            )
        if event_rows:
            session.execute(insert(RunEvent), event_rows)
        _queue_notifications(session, notify_ids)
        session.execute(
            update(RunJob)
            .where(RunJob.run_id.in_(run_ids))
            .values(state="DONE", waiting_for=None, wait_deadline_at=None, resume_payload=None)
        )
    return len(run_ids)


def reap_exhausted_jobs(sm: sessionmaker[Session], batch: int = 50) -> int:
    """Each claim counts an attempt, so a job whose lease expired after its last allowed
    attempt (a worker crashing on the same step every time) is never claimed again. Fail it
    visibly instead of leaving it stuck, fence off any zombie owner, and mark its in-flight
    tool calls abandoned. A pending cancellation still wins."""
    with sm() as session, session.begin():
        jobs = session.execute(
            select(RunJob.run_id, RunJob.attempts)
            .where(
                RunJob.state == "LEASED",
                RunJob.lease_expires_at < func.now(),
                RunJob.attempts >= RunJob.max_attempts,
            )
            .limit(batch)
            .with_for_update(skip_locked=True)
        ).all()
        if not jobs:
            return 0
        attempts_by_run = dict(jobs)
        run_ids = list(attempts_by_run)
        runs_by_id = {
            run_id: (workspace_id, state_str)
            for run_id, workspace_id, state_str in session.execute(
                select(Run.id, Run.workspace_id, Run.state).where(Run.id.in_(run_ids)).with_for_update()
            ).all()
        }
        state_updates: dict[tuple[str, str], list[uuid.UUID]] = {}
        event_rows: list[dict[str, object]] = []
        notify_ids: set[uuid.UUID] = set()
        job_state_map: dict[uuid.UUID, str] = {}
        job_error_map: dict[uuid.UUID, str] = {}
        distinct_job_states: set[str] = set()
        distinct_job_errors: set[str] = set()

        for run_id in run_ids:
            run_info = runs_by_id.get(run_id)
            assert run_info is not None
            workspace_id, state_str = run_info
            attempts = attempts_by_run[run_id]
            reason = f"worker crashed or stalled on {attempts} consecutive attempts"
            current = RunState(state_str)
            cancelling = current == RunState.CANCEL_REQUESTED
            target = RunState.CANCELLED if cancelling else RunState.FAILED
            outcome = ("Cancelled; the worker had stopped" if cancelling else f"worker: {reason}")[:500]
            if current != target:
                check_transition(current, target)
                state_updates.setdefault((target.value, outcome), []).append(run_id)
                event_rows.append(
                    {
                        "run_id": run_id,
                        "workspace_id": workspace_id,
                        "event_type": "state_changed",
                        "payload": {"from": current.value, "to": target.value, "reason": outcome},
                    }
                )
                notify_ids.add(run_id)
            if not cancelling:
                event_rows.append(
                    {
                        "run_id": run_id,
                        "workspace_id": workspace_id,
                        "event_type": "step_failed",
                        "payload": {"step": "worker", "reason": reason},
                    }
                )
                notify_ids.add(run_id)
            j_state = "DONE" if cancelling else "FAILED"
            job_state_map[run_id] = j_state
            job_error_map[run_id] = reason
            distinct_job_states.add(j_state)
            distinct_job_errors.add(reason)

        if len(state_updates) == 1:
            (target_state, outcome_reason), ids = next(iter(state_updates.items()))
            session.execute(
                update(Run).where(Run.id.in_(ids)).values(state=target_state, outcome_reason=outcome_reason)
            )
        elif state_updates:
            run_state_map: dict[uuid.UUID, str] = {}
            run_outcome_map: dict[uuid.UUID, str] = {}
            for (target_state, outcome_reason), ids in state_updates.items():
                for rid in ids:
                    run_state_map[rid] = target_state
                    run_outcome_map[rid] = outcome_reason
            session.execute(
                update(Run)
                .where(Run.id.in_(list(run_state_map)))
                .values(
                    state=case(run_state_map, value=Run.id),
                    outcome_reason=case(run_outcome_map, value=Run.id),
                )
            )

        if event_rows:
            session.execute(insert(RunEvent), event_rows)
        _queue_notifications(session, notify_ids)
        session.execute(
            update(ToolExecution)
            .where(ToolExecution.run_id.in_(run_ids), ToolExecution.status == "started")
            .values(status="abandoned", finished_at=func.now())
        )
        session.execute(
            update(RunJob)
            .where(RunJob.run_id.in_(run_ids))
            .values(
                state=(
                    next(iter(distinct_job_states))
                    if len(distinct_job_states) == 1
                    else case(job_state_map, value=RunJob.run_id)
                ),
                lease_owner=None,
                lease_expires_at=None,
                last_error=(
                    next(iter(distinct_job_errors))
                    if len(distinct_job_errors) == 1
                    else case(job_error_map, value=RunJob.run_id)
                ),
                fencing_token=RunJob.fencing_token + 1,
            )
        )
    return len(run_ids)


def run_retention(settings: Settings, sm: sessionmaker[Session]) -> dict[str, int]:
    """Retention sweeps (ADR 0018, 0021). Runs and uploads only when AOS_RETENTION_*_DAYS are
    set; decided access requests after AOS_RETENTION_ACCESS_REQUEST_DAYS (default 90)."""
    from app.services.access import purge_decided_requests
    from app.services.retention import sweep

    removed: dict[str, int] = {}
    if settings.retention_run_days > 0 or settings.retention_upload_days > 0:
        done = sweep(sm, run_days=settings.retention_run_days, upload_days=settings.retention_upload_days)
        removed.update({k: v for k, v in (("runs", done.runs), ("uploads", done.uploads)) if v})
    if settings.retention_access_request_days > 0:
        with sm() as db, db.begin():
            requests = purge_decided_requests(db, settings.retention_access_request_days)
        if requests:
            removed["access_requests"] = requests
    return removed
