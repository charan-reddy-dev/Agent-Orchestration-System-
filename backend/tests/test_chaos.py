"""Chaos and abuse suite (ADR 0035): provider outages, a database lost mid-pass, and hostile or
empty input. Every failure must end in a visible, recoverable state with a clean error body:
4xx for bad input, never a 500, never a traceback."""

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from app.config import Settings, get_settings
from app.db.models import Role, User, Workspace
from app.workers import runner
from app.workers.runner import Heartbeat, process_one
from app.workflow.faults import injector_for, parse_faults
from tests.conftest import SAMPLE_BRIEF, LoggedIn
from tests.test_workflow import decide, event_types, start_run

LEAK_MARKERS = ("Traceback", 'File "', "psycopg", "sqlalchemy", "NoneType")


@pytest.fixture
def team(
    make_user: Callable[..., User], make_workspace: Callable[..., Workspace], checkpointer_ready: None
) -> dict[str, Any]:
    analyst, reviewer = make_user("Ana"), make_user("Rev")
    workspace = make_workspace("Team", {analyst: Role.ANALYST, reviewer: Role.REVIEWER})
    return {"analyst": analyst, "reviewer": reviewer, "workspace": workspace}


@pytest.fixture(autouse=True)
def _fresh_injectors() -> Iterator[None]:
    injector_for.cache_clear()
    yield
    injector_for.cache_clear()


def faulty(spec: str, **override: Any) -> Settings:
    return get_settings().model_copy(update={"faults": spec, "retry_backoff_base_seconds": 0.01, **override})


def work_until(run_id: str, settings: Settings, *, stop: set[str], passes: int = 8) -> list[str]:
    outcomes: list[str] = []
    for _ in range(passes):
        outcome = process_one(settings, run_id=uuid.UUID(run_id))
        if outcome == "no_job":
            time.sleep(0.05)  # backoff not yet elapsed
            continue
        outcomes.append(outcome)
        if outcome in stop:
            break
    return outcomes


def assert_clean(response: Any) -> None:
    for marker in LEAK_MARKERS:
        assert marker not in response.text, f"{marker!r} leaked in {response.status_code} body"


# --- fault specification --------------------------------------------------------------------


def test_fault_rules_parse_and_reject_typos() -> None:
    rules = parse_faults("provider_timeout@writer:2, provider_unreachable@any, step_error@planner")
    assert [(r.kind, r.step, r.count) for r in rules] == [
        ("provider_timeout", "writer", 2),
        ("provider_unreachable", "any", 1),
        ("step_error", "planner", 1),
    ]
    for bad in ("provider_timeout", "timeout@writer", "provider_timeout@editor", "provider_timeout@writer:0"):
        with pytest.raises(ValueError, match="AOS_FAULTS"):
            parse_faults(bad)
    with pytest.raises(ValidationError, match="AOS_FAULTS"):
        Settings(faults="provider_timeout@nowhere")
    assert Settings(faults="  ").faults is None, "an empty variable means no faults"


# --- provider outages -----------------------------------------------------------------------


def test_a_provider_timeout_is_retried_and_the_run_completes(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    run_id = start_run(client, analyst, team["workspace"])
    settings = faulty("provider_timeout@planner:1")
    assert work_until(run_id, settings, stop={"waiting_plan", "failed"}) == ["retry", "waiting_plan"]
    retry = next(
        e for e in client.get(f"/api/v1/runs/{run_id}/timeline").json() if e["type"] == "retry_scheduled"
    )
    assert "timed out (injected fault)" in retry["payload"]["reason"]
    inspector = client.get(f"/api/v1/runs/{run_id}/inspector").json()
    assert [r["attempt"] for r in inspector["retries"]] == [1]
    assert client.get(f"/api/v1/runs/{run_id}").json()["state"] == "AWAITING_PLAN_APPROVAL"


def test_a_provider_that_stays_down_fails_visibly_then_recovers_on_retry(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    run_id = start_run(client, analyst, team["workspace"])
    down = faulty("provider_unreachable@planner:50", job_max_attempts=2)
    assert work_until(run_id, down, stop={"failed"}) == ["retry", "failed"]
    detail = client.get(f"/api/v1/runs/{run_id}").json()
    assert detail["state"] == "FAILED"
    assert "transient errors persisted after 2 attempts" in detail["outcome_reason"]
    assert detail["job"]["state"] == "FAILED", "no spinner: the run is final until someone retries"

    # Connectivity returns: a person retries and the run resumes from its checkpoint.
    retried = client.post(f"/api/v1/runs/{run_id}/retry", headers=analyst.headers)
    assert retried.status_code == 200, retried.text
    assert work_until(run_id, get_settings(), stop={"waiting_plan", "failed"}) == ["waiting_plan"]
    assert event_types(client, run_id).count("run_retried") == 1


def test_a_malformed_model_answer_fails_the_step_with_a_reason(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    run_id = start_run(client, analyst, team["workspace"])
    assert process_one(get_settings(), run_id=uuid.UUID(run_id)) == "waiting_plan"
    assert decide(client, analyst, run_id, "plan").status_code == 201
    outcome = process_one(faulty("step_error@writer:1"), run_id=uuid.UUID(run_id))
    assert outcome == "failed"
    detail = client.get(f"/api/v1/runs/{run_id}").json()
    assert detail["state"] == "FAILED" and "malformed output" in detail["outcome_reason"]
    failures = client.get(f"/api/v1/runs/{run_id}/inspector").json()["failures"]
    assert failures and failures[0]["step"] == "writer"
    # Research done before the failure is kept: retry goes straight to the writer.
    assert client.post(f"/api/v1/runs/{run_id}/retry", headers=analyst.headers).status_code == 200
    assert process_one(get_settings(), run_id=uuid.UUID(run_id)) == "waiting_report"


# --- the database lost mid-pass ----------------------------------------------------------------


def test_heartbeat_stops_the_pass_once_the_lease_cannot_be_renewed(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(*_: Any) -> None:
        raise OperationalError("UPDATE run_jobs", {}, Exception("connection refused"))

    monkeypatch.setattr(runner.jobs, "heartbeat", unreachable)
    ctx = SimpleNamespace(
        settings=SimpleNamespace(worker_heartbeat_seconds=0.01, worker_lease_seconds=0.1),
        sm=None,
        lease=None,
        run_id=uuid.uuid4(),
        alive=threading.Event(),
    )
    ctx.alive.set()
    beat = Heartbeat(ctx)  # type: ignore[arg-type]
    beat.start()
    beat.join(timeout=5)
    assert not beat.is_alive() and not ctx.alive.is_set(), "the next fenced write stops the pass"
    assert beat.failures >= 2


def test_one_failed_heartbeat_does_not_stop_a_healthy_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def flaky(*_: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("UPDATE run_jobs", {}, Exception("connection reset"))

    monkeypatch.setattr(runner.jobs, "heartbeat", flaky)
    monkeypatch.setattr(runner, "mark_alive", lambda _: None)
    ctx = SimpleNamespace(
        settings=SimpleNamespace(worker_heartbeat_seconds=0.01, worker_lease_seconds=10),
        sm=None,
        lease=None,
        run_id=uuid.uuid4(),
        alive=threading.Event(),
    )
    ctx.alive.set()
    beat = Heartbeat(ctx)  # type: ignore[arg-type]
    beat.start()
    while calls < 4:
        time.sleep(0.01)
    beat.stop.set()
    beat.join(timeout=5)
    assert ctx.alive.is_set() and beat.failures == 0, "recovered on the next renewal"


# --- empty and hostile input ------------------------------------------------------------------


def create(
    client: TestClient, session: LoggedIn, workspace: Workspace, brief: Any, key: str | None = None
) -> Any:
    return client.post(
        "/api/v1/runs",
        json={"workspace_id": str(workspace.id), "brief": brief},
        headers={**session.headers, "Idempotency-Key": key or uuid.uuid4().hex},
    )


@pytest.mark.parametrize(
    "brief",
    [
        {**SAMPLE_BRIEF, "topic": ""},
        {**SAMPLE_BRIEF, "topic": "    "},
        {**SAMPLE_BRIEF, "topic": "\t\n  \u00a0 "},
        {**SAMPLE_BRIEF, "research_questions": []},
        {**SAMPLE_BRIEF, "research_questions": ["   "]},
        {**SAMPLE_BRIEF, "topic": "x" * 10_000},
        {**SAMPLE_BRIEF, "topic": None},
        {**SAMPLE_BRIEF, "topic": ["not", "text"]},
        {},
        "a string",
        None,
    ],
    ids=[
        "empty-topic",
        "whitespace-topic",
        "unicode-whitespace-topic",
        "no-questions",
        "blank-question",
        "huge-topic",
        "null-topic",
        "list-topic",
        "empty-brief",
        "string-brief",
        "null-brief",
    ],
)
def test_empty_or_malformed_briefs_are_422_never_500(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn], brief: Any
) -> None:
    analyst = login(team["analyst"])
    response = create(client, analyst, team["workspace"], brief)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"
    assert_clean(response)


def test_null_bytes_are_rejected_not_a_database_error(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    """PostgreSQL cannot store U+0000 in text or JSONB; it must be a 422, not a 500."""
    analyst = login(team["analyst"])
    response = create(
        client, analyst, team["workspace"], {**SAMPLE_BRIEF, "topic": "Backup\u0000 tools compared"}
    )
    assert response.status_code == 422, response.text
    assert_clean(response)


def test_malformed_json_and_wrong_content_type_are_clean_4xx(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    headers = {**analyst.headers, "Idempotency-Key": uuid.uuid4().hex, "Content-Type": "application/json"}
    # Undecodable bytes are a 400 ("error parsing the body"); parseable but invalid JSON a 422.
    for body, status in (
        (b"{", 422),
        (b'{"workspace_id": ', 422),
        (b"\xff\xfe\x00", 400),
        (b"[]", 422),
        (b"null", 422),
    ):
        response = client.post("/api/v1/runs", content=body, headers=headers)
        assert response.status_code == status, (body, response.text)
        assert response.json()["error"]["request_id"]
        assert_clean(response)


def test_an_oversized_body_is_413(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    big = {**SAMPLE_BRIEF, "topic": "x" * (get_settings().max_request_bytes + 10)}
    response = create(client, analyst, team["workspace"], big)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


def test_script_and_unicode_payloads_are_stored_as_data(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    topic = "<script>alert(1)</script> \u202eRTL\u202c 数据 🚀 ' OR 1=1 --"
    response = create(client, analyst, team["workspace"], {**SAMPLE_BRIEF, "topic": topic})
    assert response.status_code == 201, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json()["topic"] == topic, "kept verbatim; the SPA renders it as text"
    listed = client.get(f"/api/v1/runs?workspace_id={team['workspace'].id}")
    assert listed.status_code == 200 and listed.json()[0]["topic"] == topic


def test_concurrent_duplicate_submissions_create_one_run(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    key = uuid.uuid4().hex
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(
            pool.map(lambda _: create(client, analyst, team["workspace"], SAMPLE_BRIEF, key), range(8))
        )
    assert {r.status_code for r in responses} <= {200, 201, 409}, [r.text for r in responses]
    ids = {r.json()["id"] for r in responses if r.status_code in (200, 201)}
    assert len(ids) == 1, "one run for one idempotency key"
    for r in responses:
        assert_clean(r)


def test_a_double_clicked_approval_is_recorded_once(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    run_id = start_run(client, analyst, team["workspace"])
    assert process_one(get_settings(), run_id=uuid.UUID(run_id)) == "waiting_plan"
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: decide(client, analyst, run_id, "plan"), range(4)))
    assert sorted(r.status_code for r in responses).count(201) == 1, [r.text for r in responses]
    assert all(r.status_code in (201, 409) for r in responses)
    decisions = client.get(f"/api/v1/runs/{run_id}").json()["decisions"]
    assert len(decisions) == 1


def test_cancel_mid_run_and_twice(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    run_id = start_run(client, analyst, team["workspace"])
    assert process_one(get_settings(), run_id=uuid.UUID(run_id)) == "waiting_plan"
    first = client.post(f"/api/v1/runs/{run_id}/cancel", headers=analyst.headers)
    assert first.status_code == 200 and first.json()["state"] == "CANCELLED"
    second = client.post(f"/api/v1/runs/{run_id}/cancel", headers=analyst.headers)
    assert second.status_code in (200, 409)
    assert_clean(second)
    assert client.get(f"/api/v1/runs/{run_id}").json()["state"] == "CANCELLED", "state integrity kept"
    assert process_one(get_settings(), run_id=uuid.UUID(run_id)) == "no_job"


@pytest.mark.parametrize(
    ("path", "status"),
    [
        (f"/api/v1/runs/{uuid.UUID(int=0)}", 404),
        (f"/api/v1/runs/{uuid.uuid4()}/inspector", 404),
        (f"/api/v1/runs/{uuid.uuid4()}/timeline", 404),
        ("/api/v1/runs/not-a-uuid", 422),
        ("/api/v1/runs/%00", 422),
        ("/api/v1/runs/../../etc/passwd", 404),
        ("/api/v1/does-not-exist", 404),
    ],
)
def test_unknown_and_malformed_ids_are_clean_4xx(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn], path: str, status: int
) -> None:
    login(team["analyst"])
    response = client.get(path)
    assert response.status_code == status, response.text
    assert response.json()["error"]["request_id"]
    assert_clean(response)
