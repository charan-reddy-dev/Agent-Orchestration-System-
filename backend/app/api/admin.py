"""Platform overview for platform admins (ADR 0034): who uses the deployment, which
workspaces exist, how runs and jobs are doing, and how the model calls perform.

Metadata only. Workspace content (briefs, plans, reports, evidence, documents) stays visible
to members alone (ADR 0021), so this page shows names, counts, states and timings, never a
run's topic or text. Answers 404 to everyone else, like the other admin routes.
"""

import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import Float, Integer, cast, func, select

from app.auth.deps import AppSettings, DbSession, PlatformAdmin
from app.auth.sessions import now_utc
from app.db.models import BudgetReservation, Membership, Run, RunJob, User, Workspace

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

MODEL_WINDOW_DAYS = 7


class AdminMemberOut(BaseModel):
    display_name: str
    email: str | None
    role: str


class AdminWorkspaceDetailOut(BaseModel):
    id: uuid.UUID
    name: str
    created_at: datetime
    members: list[AdminMemberOut]
    runs: int
    last_run_at: datetime | None


class AdminUserOut(BaseModel):
    id: uuid.UUID
    display_name: str
    email: str | None
    created_at: datetime
    last_login_at: datetime | None
    workspaces: int
    platform_admin: bool


class FailedJobOut(BaseModel):
    run_id: uuid.UUID
    workspace: str
    state: str
    attempts: int
    last_error: str | None
    updated_at: datetime


class ModelStatsOut(BaseModel):
    model: str
    calls: int
    errors: int
    avg_latency_ms: int | None
    p95_latency_ms: int | None
    input_tokens: int
    output_tokens: int


class PlatformOverviewOut(BaseModel):
    users: list[AdminUserOut]
    workspaces: list[AdminWorkspaceDetailOut]
    run_states: dict[str, int]
    job_states: dict[str, int]
    failed_jobs: list[FailedJobOut]
    models: list[ModelStatsOut]
    model_window_days: int


@router.get("/overview", response_model=PlatformOverviewOut)
def overview(_: PlatformAdmin, db: DbSession, settings: AppSettings) -> PlatformOverviewOut:
    memberships = db.execute(
        select(Membership.workspace_id, User.display_name, User.email, Membership.role)
        .join(User, User.id == Membership.user_id)
        .order_by(User.display_name)
    ).all()
    members: dict[uuid.UUID, list[AdminMemberOut]] = {}
    for workspace_id, name, email, role in memberships:
        members.setdefault(workspace_id, []).append(AdminMemberOut(display_name=name, email=email, role=role))
    run_counts = {
        w: (n, last)
        for w, n, last in db.execute(
            select(Run.workspace_id, func.count(), func.max(Run.created_at)).group_by(Run.workspace_id)
        ).all()
    }
    workspaces = [
        AdminWorkspaceDetailOut(
            id=w.id,
            name=w.name,
            created_at=w.created_at,
            members=members.get(w.id, []),
            runs=run_counts.get(w.id, (0, None))[0],
            last_run_at=run_counts.get(w.id, (0, None))[1],
        )
        for w in db.scalars(select(Workspace).order_by(Workspace.created_at.desc())).all()
    ]
    user_workspaces = dict(
        db.execute(select(Membership.user_id, func.count()).group_by(Membership.user_id)).all()
    )
    users = [
        AdminUserOut(
            id=u.id,
            display_name=u.display_name,
            email=u.email,
            created_at=u.created_at,
            last_login_at=u.last_login_at,
            workspaces=user_workspaces.get(u.id, 0),
            platform_admin=settings.is_platform_admin(u.email),
        )
        for u in db.scalars(select(User).order_by(User.last_login_at.desc().nulls_last())).all()
    ]
    run_states = dict(db.execute(select(Run.state, func.count()).group_by(Run.state)).all())
    job_states = dict(db.execute(select(RunJob.state, func.count()).group_by(RunJob.state)).all())
    failed = db.execute(
        select(RunJob, Run.state, Run.updated_at, Workspace.name)
        .join(Run, Run.id == RunJob.run_id)
        .join(Workspace, Workspace.id == Run.workspace_id)
        .where(Run.state.in_(("FAILED", "NEEDS_ATTENTION")))
        .order_by(Run.updated_at.desc())
        .limit(10)
    ).all()
    latency = cast(BudgetReservation.usage["latency_ms"].astext, Float)
    model = BudgetReservation.usage["model"].astext
    since = now_utc() - timedelta(days=MODEL_WINDOW_DAYS)
    stats = db.execute(
        select(
            model,
            func.count(),
            func.count().filter(BudgetReservation.usage["error"].astext == "true"),
            func.avg(latency),
            func.percentile_cont(0.95).within_group(latency),
            func.coalesce(func.sum(cast(BudgetReservation.usage["input_tokens"].astext, Integer)), 0),
            func.coalesce(func.sum(cast(BudgetReservation.usage["output_tokens"].astext, Integer)), 0),
        )
        .where(
            BudgetReservation.kind == "llm",
            BudgetReservation.status == "reconciled",
            BudgetReservation.created_at >= since,
            model.is_not(None),
        )
        .group_by(model)
        .order_by(func.count().desc())
    ).all()
    return PlatformOverviewOut(
        users=users,
        workspaces=workspaces,
        run_states=run_states,
        job_states=job_states,
        failed_jobs=[
            FailedJobOut(
                run_id=job.run_id,
                workspace=workspace,
                state=state,
                attempts=job.attempts,
                last_error=job.last_error,
                updated_at=updated,
            )
            for job, state, updated, workspace in failed
        ],
        models=[
            ModelStatsOut(
                model=name,
                calls=calls,
                errors=errors,
                avg_latency_ms=round(avg) if avg is not None else None,
                p95_latency_ms=round(p95) if p95 is not None else None,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
            )
            for name, calls, errors, avg, p95, tokens_in, tokens_out in stats
        ],
        model_window_days=MODEL_WINDOW_DAYS,
    )
