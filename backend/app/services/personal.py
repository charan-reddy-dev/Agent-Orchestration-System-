"""Personal workspaces and sample briefs (ADR 0034).

Everyone who signs in without a workspace gets one of their own, once, so nobody lands on a
page with nothing to do. Its sample briefs go through the real workflow: the planner proposes
a plan and the run waits for the owner's approval. Nothing is pre-approved and no report or
evidence is invented: approvals and reviews are made by people, in the app.
"""

import json
import logging
import uuid
from functools import lru_cache
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import Principal
from app.auth.sessions import now_utc
from app.config import Settings
from app.contracts import Brief as BriefSpec
from app.db.models import Membership, Role, User, Workspace
from app.services.audit import audit
from app.services.runs import create_run

log = logging.getLogger("aos.workspaces")

SAMPLE_KEY_PREFIX = "aos-sample:"


@lru_cache
def sample_briefs() -> tuple[BriefSpec, ...]:
    raw = json.loads((Path(__file__).resolve().parents[1] / "sample_briefs.json").read_text("utf-8"))
    return tuple(BriefSpec.model_validate(item) for item in raw)


def personal_workspace_name(display_name: str, email: str | None) -> str:
    first = (display_name or "").split()[0] if (display_name or "").strip() else ""
    if not first and email:
        first = email.split("@", 1)[0]
    return f"{(first or 'My')[:60]}'s Research Workspace"


def ensure_personal_workspace(db: Session, settings: Settings, user_id: uuid.UUID) -> Workspace | None:
    """Create the user's personal workspace if they have never had one and belong to none.
    Idempotent and safe under concurrent requests (the user row is locked). The caller
    commits. Returns the new workspace, or None."""
    if not settings.personal_workspaces:
        return None
    if db.scalar(select(User.personal_workspace_at).where(User.id == user_id)) is not None:
        return None  # the common case, without taking a lock
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None or user.personal_workspace_at is not None:
        return None
    user.personal_workspace_at = now_utc()
    if db.scalar(select(func.count()).select_from(Membership).where(Membership.user_id == user.id)):
        return None  # invited before their first sign-in: their team's workspace is enough
    workspace = Workspace(name=personal_workspace_name(user.display_name, user.email))
    db.add(workspace)
    db.flush()
    db.add(Membership(workspace_id=workspace.id, user_id=user.id, role=Role.ADMIN))
    db.flush()
    audit(
        db,
        "workspace.create",
        actor_user_id=user.id,
        workspace_id=workspace.id,
        details={"personal": True},
    )
    if settings.sample_runs:
        seed_sample_runs(db, settings, workspace, user)
    return workspace


def seed_sample_runs(db: Session, settings: Settings, workspace: Workspace, user: User) -> int:
    """Queue the sample briefs as ordinary runs started by the workspace owner."""
    principal = Principal(
        user_id=user.id,
        session_id=uuid.UUID(int=0),
        csrf_token="",
        email=user.email,
        display_name=user.display_name,
    )
    created = 0
    for index, brief in enumerate(sample_briefs(), 1):
        # create_run commits, so the workspace and membership above commit with the first run.
        result = create_run(
            db,
            principal,
            workspace_id=workspace.id,
            brief=brief,
            idempotency_key=f"{SAMPLE_KEY_PREFIX}{index}",
            settings=settings,
        )
        created += int(result.created)
    log.info("sample runs queued", extra={"workspace_id": str(workspace.id), "runs": created})
    return created


def is_sample(idempotency_key: str | None) -> bool:
    return bool(idempotency_key and idempotency_key.startswith(SAMPLE_KEY_PREFIX))
