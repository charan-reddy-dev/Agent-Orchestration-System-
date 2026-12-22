"""Run inspector (ADR 0035): execution trace, critic reasons, fidelity scores, anchor
preservation between report versions and every loop's budget."""

import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from fastapi.testclient import TestClient

from app.agents.fake import DEMO_UNSUPPORTED_MARKER, fake_agents
from app.contracts import WriterOutput
from app.db.models import User
from app.services.inspector import anchor_diff, claim_anchors, version_fidelity
from tests import test_review_export
from tests.conftest import LoggedIn
from tests.test_review_export import AlwaysRevise, start, to_report

team = test_review_export.team  # the same fixture: an analyst and a reviewer in one workspace

EVIDENCE = {
    "e1": "Backups ran 37 times in 2024 at https://example.org/report",
    "e2": "Restores are tested monthly",
}


def draft(version: int, claims: list[tuple[str, str, list[str]]]) -> WriterOutput:
    return WriterOutput.model_validate(
        {
            "report_version": version,
            "plan_version": 1,
            "sections": [
                {
                    "section_id": "s1",
                    "title": "Findings",
                    "claims": [
                        {"claim_id": cid, "kind": "fact", "text": text, "evidence_ids": ev}
                        for cid, text, ev in claims
                    ],
                }
            ],
        }
    )


# --- pure functions -----------------------------------------------------------------------------


def test_anchors_are_figures_quotes_links_and_citations() -> None:
    anchors = {
        (a.kind, a.value)
        for a in claim_anchors('It ran 1,200 times, "every night", per https://x.org/a.', ["e1"])
    }
    assert anchors == {
        ("number", "1200"),
        ("quote", "every night"),
        ("link", "https://x.org/a"),
        ("citation", "e1"),
    }


def test_fidelity_scores_supported_figures_full_marks() -> None:
    supported = draft(1, [("c1", "Backups ran 37 times in 2024", ["e1"])])
    fidelity = version_fidelity(supported, EVIDENCE, {}, "pass")
    assert fidelity.citation_validity == 1.0 and fidelity.numeric_fidelity == 1.0
    assert fidelity.score == 100
    assert fidelity.text == ["## Findings", "[c1] Backups ran 37 times in 2024 (e1)"]


def test_fidelity_penalises_fabricated_figures_and_dangling_citations() -> None:
    planted = draft(1, [("c1", "Backups ran 99 times in 2024", ["e1", "e9"])])
    fidelity = version_fidelity(planted, EVIDENCE, {"blocker": 1}, "revise")
    assert fidelity.citation_validity == 0.5, "e9 is not evidence of this run"
    assert fidelity.numeric_fidelity == 0.5, "2024 is in the passage, 99 is not"
    assert fidelity.score < 70


def test_unrequested_removal_of_a_figure_is_flagged() -> None:
    before = draft(
        1, [("c1", "Backups ran 37 times in 2024", ["e1"]), ("c2", "Restores are tested monthly", ["e2"])]
    )
    after = draft(2, [("c1", "Backups ran often", ["e1"]), ("c2", "Restores are tested monthly", ["e2"])])
    diff = anchor_diff(before, after, flagged_claims=set(), human_revision=False)
    assert {(r.kind, r.value, r.requested) for r in diff.removed} == {
        ("number", "37", False),
        ("number", "2024", False),
    }
    assert diff.unrequested_removals == 2
    assert diff.preserved == 2 and diff.total_before == 4 and diff.preservation == 0.5


def test_removal_asked_for_by_a_finding_or_a_person_is_requested() -> None:
    before = draft(1, [("c1", "Backups ran 99 times", ["e1"])])
    after = draft(2, [("c1", "Backups ran regularly", ["e1"])])
    by_finding = anchor_diff(before, after, flagged_claims={"c1"}, human_revision=False)
    assert by_finding.unrequested_removals == 0 and by_finding.removed[0].requested_by == "review finding"
    by_person = anchor_diff(before, after, flagged_claims=set(), human_revision=True)
    assert by_person.removed[0].requested_by == "revision request"


# --- the endpoint on real runs ------------------------------------------------------------------


def test_inspector_explains_a_caught_and_revised_figure(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    run_id = start(client, analyst, team["workspace"], topic=f"Backup tools {DEMO_UNSUPPORTED_MARKER}")
    assert to_report(client, analyst, run_id) == "waiting_report"

    body = client.get(f"/api/v1/runs/{run_id}/inspector").json()
    assert body["state"] == "AWAITING_REPORT_APPROVAL"
    assert {"PLANNING", "AWAITING_PLAN_APPROVAL", "RESEARCHING", "WRITING", "REVIEWING"} <= set(
        body["state_durations_ms"]
    )

    critic = body["critic"]
    assert [(c["report_version"], c["outcome"]) for c in critic] == [(1, "revise"), (2, "pass")]
    reason = critic[0]["reasons"][0]
    assert (
        reason["severity"] == "blocker"
        and reason["claim_ids"] == ["planted"]
        and "37" in reason["requested_action"]
    )

    v1, v2 = body["versions"]
    assert v1["findings"] == {"blocker": 1} and v1["numeric_fidelity"] < 1
    assert v2["numeric_fidelity"] in (None, 1.0) and v2["score"] > v1["score"], (
        "the revision is measurably better"
    )

    (diff,) = body["diffs"]
    assert diff["from_version"] == 1 and diff["to_version"] == 2
    planted = [r for r in diff["removed"] if r["claim_ids"] == ["planted"]]
    assert planted and all(r["requested"] and r["requested_by"] == "review finding" for r in planted)
    assert diff["unrequested_removals"] == 0, "the fake writer only removes what the reviewer flagged"

    budgets = {b["name"]: b for b in body["budgets"]}
    assert (
        budgets["Automatic review rounds"]["used"] == 2 and budgets["Automatic review rounds"]["limit"] == 2
    )
    assert budgets["Revision requests"]["used"] == 0 and budgets["Manual retries"]["limit"] == 3
    attempts = budgets["Worker attempts"]
    assert attempts["limit"] == 5 and 0 <= attempts["used"] <= attempts["limit"], "reset when the run waits"


def test_inspector_shows_an_exhausted_review_budget(
    client: TestClient, team: dict[str, Any], login: Callable[[User], LoggedIn]
) -> None:
    analyst = login(team["analyst"])
    run_id = start(client, analyst, team["workspace"])
    assert (
        to_report(client, analyst, run_id, agents=replace(fake_agents(), reviewer=AlwaysRevise())) == "done"
    )
    body = client.get(f"/api/v1/runs/{run_id}/inspector").json()
    assert body["state"] == "NEEDS_ATTENTION"
    rounds = next(b for b in body["budgets"] if b["name"] == "Automatic review rounds")
    assert rounds["used"] == rounds["limit"] == 2
    assert all(r["requested_action"] == "Still not convincing." for c in body["critic"] for r in c["reasons"])


def test_inspector_of_an_unknown_or_foreign_run_is_404(
    client: TestClient,
    team: dict[str, Any],
    login: Callable[[User], LoggedIn],
    make_user: Callable[..., User],
) -> None:
    analyst = login(team["analyst"])
    run_id = start(client, analyst, team["workspace"])
    assert client.get(f"/api/v1/runs/{uuid.uuid4()}/inspector").status_code == 404
    assert client.get("/api/v1/runs/not-a-uuid/inspector").status_code == 422
    login(make_user("Outsider"))
    assert client.get(f"/api/v1/runs/{run_id}/inspector").status_code == 404, "IDs never leak (ADR 0021)"
