"""Originality, stylometric Logistic Regression, model paraphrase loop, and API tests."""

from collections.abc import Callable

from fastapi.testclient import TestClient

from app.contracts import WriterOutput
from app.db.models import Role, Upload, UploadChunk, User, Workspace
from app.providers.llm import LlmResult, LlmUsage
from app.services.inspector import version_fidelity
from app.services.originality import (
    FEATURE_NAMES,
    OVERLAP_TARGET_PCT,
    analyze_originality,
    classify_stylometry,
    measure_source_overlap,
)
from app.services.originality import (
    extract_stylometric_features as extract_features,
)
from app.services.style_model import model_rewrite
from evaluation.calibrate_stylometry import (
    _NATURAL_SAMPLES,
    _TEMPLATE_SAMPLES,
    fit_logistic_regression,
    predict_proba,
    roc_auc,
)
from tests.conftest import LoggedIn


class _FakeStyleLlm:
    name = "fake"
    model = "fake-style-model"

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    def complete(self, *, system: str, user: str, json_output: bool, max_output_tokens: int) -> LlmResult:
        self.calls.append(user)
        reply = self._responses.pop(0)
        return LlmResult(
            text=reply,
            usage=LlmUsage(provider="fake", model=self.model, input_tokens=40, output_tokens=50),
        )


def test_stylometric_logistic_regression_ranks_boilerplate_above_natural_prose() -> None:
    boilerplate = (
        "In today's rapidly evolving landscape, organizations leverage artificial intelligence to "
        "unlock the potential of operational data. Moreover, it is important to note that scalable "
        "pipelines play a crucial role in modern enterprises. Furthermore, teams delve into key "
        "metrics to bolster efficiency and streamline workflows. In conclusion, robust solutions "
        "stand as a testament to transformative innovation across every sector."
    )
    natural = (
        "PostgreSQL 17 handled 100 connections on our staging box. Why did Tuesday's rollout stall? "
        "Two workers raced on the migration lock at 18:04 UTC, so we moved DDL into a pre-deploy step "
        "and dropped pool size to five. Median read latency settled near 14 ms once the cache warmed."
    )

    hi = classify_stylometry(boilerplate)
    lo = classify_stylometry(natural)

    assert hi.confident and lo.confident
    assert len(hi.contributions) == len(FEATURE_NAMES) == 6
    assert hi.uniformity_risk_pct >= 70.0
    assert lo.uniformity_risk_pct <= 25.0
    assert hi.uniformity_risk_pct > lo.uniformity_risk_pct + 45.0


def test_calibrate_stylometry_corpus_converges_cleanly() -> None:
    rows = [[extract_features(doc)[k] for k in FEATURE_NAMES] for doc in _TEMPLATE_SAMPLES + _NATURAL_SAMPLES]
    labels = [1] * len(_TEMPLATE_SAMPLES) + [0] * len(_NATURAL_SAMPLES)
    model = fit_logistic_regression(rows, labels)
    probs = [predict_proba(model, row) for row in rows]
    assert roc_auc(probs, labels) >= 0.95


def test_source_overlap_catches_verbatim_copying_and_ignores_quoted_citations() -> None:
    source = (
        "Transaction poolers reject server-side prepared statements in Neon deployments unless the "
        "driver sets prepare_threshold to zero before opening pooled connections under concurrent load."
    )
    copied = (
        "Transaction poolers reject server-side prepared statements in Neon deployments unless the "
        "driver sets prepare_threshold to zero during failover events across production clusters."
    )
    quoted = (
        'Operators note that "Transaction poolers reject server-side prepared statements in Neon '
        'deployments" [1] when configuring multi-region worker queues for resilient database migrations.'
    )
    paraphrased = (
        "PgBouncer routes multiple clients across shared Postgres backends, requiring drivers to turn "
        "off named statement preparation so concurrent workers avoid protocol errors during traffic spikes."
    )

    copied_ov = measure_source_overlap(copied, [source])
    quoted_ov = measure_source_overlap(quoted, [source])
    paraphrased_ov = measure_source_overlap(paraphrased, [source])

    assert copied_ov.sources_compared == 1
    assert copied_ov.overlap_pct >= 50.0
    assert copied_ov.longest_match_words >= 10
    assert quoted_ov.overlap_pct < OVERLAP_TARGET_PCT
    assert paraphrased_ov.overlap_pct < OVERLAP_TARGET_PCT


def test_analyze_originality_evaluates_target_threshold_honestly() -> None:
    source = (
        "Deterministic review gates check every cited integer and quote against immutable run evidence "
        "before allowing any export or approval token to commit."
    )
    assessment = analyze_originality(source, [source], overlap_target_pct=8.0)
    assert assessment.overlap.overlap_pct == 100.0
    assert assessment.meets_overlap_target is False


def test_model_rewrite_runs_paraphrase_pass_and_keeps_valid_fallback() -> None:
    source = (
        "Transaction poolers reject server-side prepared statements in Neon deployments unless drivers "
        "disable prepared execution across concurrent worker connections."
    )
    draft = (
        "Transaction poolers reject server-side prepared statements in Neon deployments unless drivers "
        "turn off statement caches across 12 worker nodes."
    )
    better = (
        "Shared PgBouncer frontends disallow client-bound prepared plans on Neon endpoints, so drivers "
        "skip statement caching across 12 worker nodes."
    )
    llm = _FakeStyleLlm([draft, better])
    rewritten = model_rewrite(llm, draft, "technical", [source])
    assert len(llm.calls) == 2
    assert rewritten.text == better
    assert measure_source_overlap(better, [source]).overlap_pct < OVERLAP_TARGET_PCT

    # If the second attempt drops a fact (12), the best valid attempt 1 is retained.
    llm_fallback = _FakeStyleLlm([draft, "Shared PgBouncer frontends disallow prepared plans completely."])
    kept = model_rewrite(llm_fallback, draft, "technical", [source])
    assert kept.text == draft


def test_inspector_version_fidelity_populates_originality_fields() -> None:
    draft = WriterOutput.model_validate(
        {
            "report_version": 1,
            "plan_version": 1,
            "sections": [
                {
                    "section_id": "s1",
                    "title": "Findings",
                    "claims": [
                        {
                            "claim_id": "c1",
                            "kind": "fact",
                            "text": "Backups ran 37 times cleanly according to telemetry logs.",
                            "evidence_ids": ["e1"],
                        }
                    ],
                }
            ],
        }
    )
    evidence = {"e1": "Telemetry verified backups completed 37 times across primary clusters."}
    fidelity = version_fidelity(draft, evidence, {}, "pass")
    assert fidelity.uniformity_risk_pct is not None
    assert fidelity.source_overlap_pct is not None
    assert fidelity.source_overlap_pct < OVERLAP_TARGET_PCT


def test_style_api_returns_originality_metrics_and_upload_overlap(
    client: TestClient,
    db: object,
    make_user: Callable[..., User],
    make_workspace: Callable[..., Workspace],
    login: Callable[[User], LoggedIn],
) -> None:
    from sqlalchemy.orm import Session

    assert isinstance(db, Session)
    user = make_user("Analyst")
    ws = make_workspace("Research", {user: Role.ANALYST})
    chunk_text = (
        "PostgreSQL transaction poolers require drivers to disable named prepared statements "
        "before reusing pooled connections under load."
    )
    upload = Upload(
        workspace_id=ws.id,
        created_by=user.id,
        filename="notes.txt",
        media_type="text/plain",
        size_bytes=len(chunk_text),
        sha256="a" * 64,
        object_key="uploads/notes.txt",
        text_chars=len(chunk_text),
    )
    db.add(upload)
    db.flush()
    db.add(
        UploadChunk(
            upload_id=upload.id,
            workspace_id=ws.id,
            chunk_index=0,
            text=chunk_text,
        )
    )
    db.commit()

    auth = login(user)
    sample = (
        "In today's rapidly evolving landscape, organizations leverage PostgreSQL transaction poolers "
        "require drivers to disable named prepared statements for production teams. "
        "Moreover, it is important to note that these database systems play a crucial role across "
        "42 nodes at 99.9% uptime. "
        "Furthermore, engineering teams delve into pool metrics to bolster reliability and streamline "
        'workflows when "Pool latency dropped sharply" [1] after tuning. '
        "In conclusion, robust pooling configurations stand as a testament to transformative innovation "
        "and operational efficiency across every modern enterprise cluster."
    )
    analyzed = client.post(
        f"/api/v1/workspaces/{ws.id}/style/analyze",
        headers=auth.headers,
        json={"text": sample},
    )
    assert analyzed.status_code == 200, analyzed.text
    a_body = analyzed.json()
    assert a_body["originality"]["stylometry"]["uniformity_risk_pct"] >= 45.0
    assert len(a_body["originality"]["stylometry"]["contributions"]) == 6
    assert a_body["originality"]["overlap"]["overlap_pct"] > OVERLAP_TARGET_PCT

    rewritten = client.post(
        f"/api/v1/workspaces/{ws.id}/style/rewrite",
        headers=auth.headers,
        json={"text": sample, "persona": "journalist", "engine": "rules"},
    )
    assert rewritten.status_code == 200, rewritten.text
    r_body = rewritten.json()
    assert r_body["fact_lock"]["preserved"] == r_body["fact_lock"]["total"]
    assert (
        r_body["originality_after"]["stylometry"]["uniformity_risk_pct"]
        <= r_body["originality_before"]["stylometry"]["uniformity_risk_pct"]
    )
