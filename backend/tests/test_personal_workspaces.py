"""ADR 0034: personal workspaces with sample briefs, self-serve workspaces, report revision
requests, and the platform overview."""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import Approval, AuditEvent, BudgetReservation, Membership, Role, Run, User, Workspace
from app.main import app
from app.services.personal import personal_workspace_name, sample_briefs
from tests.conftest import LoggedIn
from tests.test_auth_oidc import sign_in_via_dev_issuer
from tests.test_workflow import decide, start_run, work

PLATFORM_ADMIN = "boss@example.test"


@pytest.fixture
def configure(client: TestClient) -> Iterator[Callable[..., Settings]]:
    def apply(**changes: Any) -> Settings:
        settings = get_settings().model_copy(update=changes)
        app.dependency_overrides[get_settings] = lambda: settings
        return settings

    yield apply
    app.dependency_overrides.pop(get_settings, None)


def me(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


# --- personal workspaces --------------------------------------------------------------------


def test_first_sign_in_gets_a_personal_workspace_with_sample_runs_once(
    client: TestClient, db: Session, oidc_against: Any, configure: Callable[..., Settings]
) -> None:
    configure(signup_mode="open", personal_workspaces=True, sample_runs=True)
    assert sign_in_via_dev_issuer(client, "dev-erin", next_path="/").headers["location"] == "/"
    body = me(client)
    assert len(body["memberships"]) == 1
    membership = body["memberships"][0]
    assert membership["role"] == "admin" and membership["workspace_name"].endswith("'s Research Workspace")

    runs = client.get("/api/v1/runs", params={"workspace_id": membership["workspace_id"]}).json()
    assert len(runs) == len(sample_briefs()) == 2
    assert all(r["sample"] and r["state"] == "QUEUED" for r in runs)
    assert {r["topic"] for r in runs} == {b.topic for b in sample_briefs()}
    assert db.scalar(select(func.count()).select_from(Approval)) == 0, "nothing is pre-approved"

    client.cookies.clear()
    sign_in_via_dev_issuer(client, "dev-erin", next_path="/")
    assert len(me(client)["memberships"]) == 1, "provisioned once"
    created = db.scalars(select(AuditEvent).where(AuditEvent.action == "workspace.create")).all()
    assert [e.details for e in created] == [{"personal": True}]

    db.execute(delete(Membership))
    db.commit()
    assert me(client)["memberships"] == [], "someone who leaves every workspace is not given a new one"


def test_invited_people_join_their_team_instead(
    client: TestClient,
    db: Session,
    oidc_against: Any,
    configure: Callable[..., Settings],
    make_user: Callable[..., User],
    make_workspace: Callable[..., Workspace],
    login: Callable[[User], LoggedIn],
) -> None:
    configure(signup_mode="invite", personal_workspaces=True)
    admin = make_user("Adm")
    team = make_workspace("Team", {admin: Role.ADMIN})
    invited = client.post(
        f"/api/v1/workspaces/{team.id}/invitations",
        json={"email": "dana@example.test", "role": "analyst"},
        headers=login(admin).headers,
    )
    assert invited.status_code == 201, invited.text
    client.cookies.clear()
    sign_in_via_dev_issuer(client, "dev-dana", next_path="/")
    assert [m["workspace_name"] for m in me(client)["memberships"]] == ["Team"]
    assert db.scalar(select(func.count()).select_from(Workspace)) == 1


def test_people_already_signed_in_get_theirs_on_the_next_visit(
    client: TestClient,
    db: Session,
    configure: Callable[..., Settings],
    make_user: Callable[..., User],
    login: Callable[[User], LoggedIn],
) -> None:
    configure(personal_workspaces=True, sample_runs=False)
    user = make_user("Charan Kumar")
    login(user)
    body = me(client)
    assert [m["workspace_name"] for m in body["memberships"]] == ["Charan's Research Workspace"]
    assert db.scalar(select(func.count()).select_from(Run)) == 0, "sample runs can be turned off"


def test_personal_workspace_names() -> None:
    assert personal_workspace_name("Bcharan Kumar Reddy", "x@example.test") == "Bcharan's Research Workspace"
    assert (
        personal_workspace_name("", "charan.workmaill@gmail.com") == "charan.workmaill's Research Workspace"
    )


def test_everyone_may_create_workspaces_up_to_a_limit(
    client: TestClient,
    configure: Callable[..., Settings],
    make_user: Callable[..., User],
    login: Callable[[User], LoggedIn],
) -> None:
    configure(env="test", workspace_creation=None, max_workspaces_per_user=2)
    session = login(make_user("Owner"))
    for name in ("One", "Two"):
        created = client.post("/api/v1/workspaces", json={"name": name}, headers=session.headers)
        assert created.status_code == 201, created.text
    refused = client.post("/api/v1/workspaces", json={"name": "Three"}, headers=session.headers)
    assert refused.status_code == 403 and "most allowed" in refused.json()["error"]["message"]
    assert get_settings().model_copy(update={"env": "prod"}).effective_workspace_creation == "everyone"


def test_platform_admins_are_not_limited(
    client: TestClient,
    configure: Callable[..., Settings],
    make_user: Callable[..., User],
    login: Callable[[User], LoggedIn],
    db: Session,
) -> None:
    configure(platform_admin_emails=PLATFORM_ADMIN, max_workspaces_per_user=1)
    boss = make_user("Boss")
    boss.email = PLATFORM_ADMIN
    db.commit()
    session = login(boss)
    for name in ("One", "Two"):
        assert (
            client.post("/api/v1/workspaces", json={"name": name}, headers=session.headers).status_code == 201
        )


# --- report revision requests ---------------------------------------------------------------


@pytest.fixture
def team(
    make_user: Callable[..., User], make_workspace: Callable[..., Workspace], checkpointer_ready: None
) -> dict[str, Any]:
    analyst, reviewer = make_user("Ana"), make_user("Rev")
    workspace = make_workspace("Team", {analyst: Role.ANALYST, reviewer: Role.REVIEWER})
    return {"analyst": analyst, "reviewer": reviewer, "workspace": workspace}


def test_a_reviewer_can_send_the_report_back_with_instructions(
    client: TestClient, db: Session, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    run_id = start_run(client, analyst, team["workspace"])
    work(run_id)
    assert decide(client, analyst, run_id, "plan", "revise", comment="x").status_code == 422
    assert decide(client, analyst, run_id, "plan").status_code == 201
    assert work(run_id) == "waiting_report"

    reviewer = login(team["reviewer"])
    first = client.get(f"/api/v1/runs/{run_id}").json()["report"]["version"]
    assert decide(client, reviewer, run_id, "report", "revise").status_code == 422, "instructions required"
    sent = decide(client, reviewer, run_id, "report", "revise", comment="Shorten the summary to two claims.")
    assert sent.status_code == 201, sent.text
    assert work(run_id) == "waiting_report"
    detail = client.get(f"/api/v1/runs/{run_id}").json()
    assert detail["state"] == "AWAITING_REPORT_APPROVAL"
    assert detail["report"]["version"] > first and detail["pending_decision"]["kind"] == "report"
    revise = [d for d in detail["decisions"] if d["decision"] == "revise"]
    assert revise and revise[0]["comment"] == "Shorten the summary to two claims."
    types = [e["type"] for e in client.get(f"/api/v1/runs/{run_id}/timeline").json()]
    assert types.count("report_drafted") >= 2 and types.count("review_completed") >= 2

    assert decide(client, reviewer, run_id, "report", "revise", comment="Once more.").status_code == 201
    assert work(run_id) == "waiting_report"
    third = decide(client, reviewer, run_id, "report", "revise", comment="And again.")
    assert third.status_code == 409 and "2 revision requests" in third.json()["error"]["message"]
    assert decide(client, reviewer, run_id, "report").status_code == 201
    assert work(run_id) == "done"
    assert client.get(f"/api/v1/runs/{run_id}").json()["state"] == "SUCCEEDED"


# --- platform overview ----------------------------------------------------------------------


def test_platform_overview_is_for_platform_admins_only(
    client: TestClient,
    db: Session,
    configure: Callable[..., Settings],
    team: dict[str, Any],
    make_user: Callable[..., User],
    login: Callable[[User], LoggedIn],
) -> None:
    configure(platform_admin_emails=PLATFORM_ADMIN)
    analyst = login(team["analyst"])
    run_id = start_run(client, analyst, team["workspace"])
    work(run_id)
    db.add(
        BudgetReservation(
            run_id=run_id,
            workspace_id=team["workspace"].id,
            step="planner",
            kind="llm",
            status="reconciled",
            estimated_cost=0,
            actual_cost=0,
            usage={"model": "gemini-4-hydrogen", "input_tokens": 10, "output_tokens": 5, "latency_ms": 1200},
            price_snapshot={},
            fencing_token=1,
        )
    )
    db.commit()
    assert client.get("/api/v1/admin/overview").status_code == 404

    boss = make_user("Boss")
    boss.email = PLATFORM_ADMIN
    db.commit()
    login(boss)
    body = client.get("/api/v1/admin/overview").json()
    assert [w["name"] for w in body["workspaces"]] == ["Team"]
    assert {m["role"] for m in body["workspaces"][0]["members"]} == {"analyst", "reviewer"}
    assert body["workspaces"][0]["runs"] == 1
    assert body["run_states"] == {"AWAITING_PLAN_APPROVAL": 1}
    assert body["job_states"] == {"WAITING": 1}
    assert any(u["platform_admin"] for u in body["users"])
    hydrogen = next(m for m in body["models"] if m["model"] == "gemini-4-hydrogen")
    assert (
        hydrogen["calls"] == 1 and hydrogen["avg_latency_ms"] == 1200 and hydrogen["p95_latency_ms"] == 1200
    )
    assert "topic" not in str(body["workspaces"]), "metadata only, never workspace content"
