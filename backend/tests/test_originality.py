"""Multi-model ML originality, PDF prose cleanup, chunked model rewrite, and upload analysis API tests."""

from collections.abc import Callable

from fastapi.testclient import TestClient

from app.contracts import WriterOutput
from app.db.models import Role, Upload, UploadChunk, User, Workspace
from app.providers.llm import LlmResult, LlmUsage
from app.services.inspector import version_fidelity
from app.services.originality import (
    FEATURE_NAMES,
    OVERLAP_TARGET_PCT,
    analyze_document,
    analyze_originality,
    classify_stylometry,
    extract_stylometric_features,
    filter_prose_lines,
    measure_named_source_overlap,
    measure_source_overlap,
)
from app.services.style_model import MAX_MODEL_CHARS, model_rewrite
from app.tools.extract import clean_pdf_prose
from evaluation.calibrate_stylometry import evaluate as run_calibration_eval
from tests.conftest import LoggedIn


class _FakeStyleLlm:
    name = "fake"
    model = "fake-style-model"

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    def complete(self, *, system: str, user: str, json_output: bool, max_output_tokens: int) -> LlmResult:
        self.calls.append(user)
        reply = self._responses.pop(0) if self._responses else user
        return LlmResult(
            text=reply,
            usage=LlmUsage(provider="fake", model=self.model, input_tokens=40, output_tokens=50),
        )


def test_ensemble_ranks_boilerplate_and_academic_ai_above_natural_prose() -> None:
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
    assert len(hi.contributions) == len(FEATURE_NAMES) == 10
    assert len(hi.ensemble_models) == 4
    assert hi.uniformity_risk_pct >= 75.0
    assert lo.uniformity_risk_pct <= 25.0
    assert hi.ai_flagged_pct > lo.ai_flagged_pct
    assert len(extract_stylometric_features(boilerplate)) == 10


def test_pdf_cleanup_and_non_prose_filter_remove_layout_noise() -> None:
    raw = (
        "Rakshana Department of Biotechnology, SRM Institute of Technology, Chennai am2169@srmist.edu.in\n"
        "Algorithm 2: Initialization of pose detection\n"
        "13: 14: 15: const modelConfig = { minPoseScore: 0.3, enableTracking: true }\n"
        "This study presents real -time biomechanical analy - sis with esti-\n"
        "mation across fol- lowing joints for athletes."
    )
    cleaned = clean_pdf_prose(raw)
    assert "real-time" in cleaned
    assert "analysis" in cleaned
    assert "estimation" in cleaned
    assert "following" in cleaned

    prose, skipped = filter_prose_lines(cleaned)
    assert skipped >= 3
    assert "const modelConfig" not in prose
    assert "am2169@srmist.edu.in" not in prose
    assert "real-time biomechanical analysis" in prose


def test_calibrate_stylometry_multi_model_cv_is_honest_and_strong() -> None:
    artifact = run_calibration_eval()
    cv = artifact["cv_metrics"]
    assert isinstance(cv, dict)
    assert cv["majority_baseline"]["roc_auc"] == 0.5
    assert cv["majority_baseline"]["pr_auc"] == 0.5
    assert cv["ensemble"]["roc_auc"] >= 0.98
    assert cv["ensemble"]["f1"] >= 0.95
    assert cv["logistic_regression"]["roc_auc"] >= 0.98
    assert cv["gaussian_nb"]["roc_auc"] >= 0.95
    assert cv["multinomial_nb"]["roc_auc"] >= 0.95


def test_source_overlap_catches_verbatim_and_tfidf_paraphrase_similarity() -> None:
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
        "Neon transaction poolers reject prepared statements unless the driver disables statement "
        "preparation before concurrent connections open under heavy load."
    )

    copied_ov = measure_source_overlap(copied, [source])
    quoted_ov = measure_source_overlap(quoted, [source])
    named_ov, _ = measure_named_source_overlap(paraphrased, [("neon_pooler.pdf", "upload", source)])

    assert copied_ov.sources_compared == 1
    assert copied_ov.overlap_pct >= 50.0
    assert copied_ov.longest_match_words >= 10
    assert quoted_ov.overlap_pct < OVERLAP_TARGET_PCT
    assert named_ov.tfidf_similarity_pct >= 30.0
    assert named_ov.source_matches[0].source_label == "neon_pooler.pdf"


def test_analyze_document_reports_sentence_flags_and_overlap_threshold() -> None:
    source = (
        "Deterministic review gates check every cited integer and quote against immutable run evidence "
        "before allowing any export or approval token to commit."
    )
    assessment = analyze_document(source, [("policy.pdf", "upload", source)], overlap_target_pct=8.0)
    assert assessment.overlap.overlap_pct == 100.0
    assert assessment.meets_overlap_target is False
    assert assessment.stylometry.sentence_scores
    assert assessment.stylometry.sentence_scores[0].plagiarized is True
    assert assessment.stylometry.sentence_scores[0].matched_source == "policy.pdf"


def test_model_rewrite_handles_chunked_documents_over_12k_chars() -> None:
    para = (
        "The service handled 42 requests per second cleanly across three worker queues without "
        "dropping frames or altering state."
    )
    # Exceed MAX_MODEL_CHARS (12,000) while remaining within MAX_DOCUMENT_MODEL_CHARS (50,000).
    long_doc = "\n\n".join([para] * 115)
    assert len(long_doc) > MAX_MODEL_CHARS

    class _EchoLlm:
        name = "fake"
        model = "fake-chunk-model"

        def __init__(self) -> None:
            self.calls = 0

        def complete(self, *, system: str, user: str, json_output: bool, max_output_tokens: int) -> LlmResult:
            self.calls += 1
            return LlmResult(
                text=user,
                usage=LlmUsage(provider="fake", model=self.model, input_tokens=40, output_tokens=50),
            )

    llm = _EchoLlm()
    rewritten = model_rewrite(llm, long_doc, "technical")
    assert rewritten.text is not None
    assert llm.calls >= 2
    assert "2/2 chunks" in rewritten.note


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
    rewritten = model_rewrite(llm, draft, "technical", [source], max_passes=2)
    assert len(llm.calls) == 2
    assert rewritten.text == better
    assert measure_source_overlap(better, [source]).overlap_pct < OVERLAP_TARGET_PCT

    llm_fallback = _FakeStyleLlm([draft, "Shared PgBouncer frontends disallow prepared plans completely."])
    kept = model_rewrite(llm_fallback, draft, "technical", [source], max_passes=2)
    assert kept.text == draft


def test_ml_guided_optimizer_drives_down_ai_signal_and_exposes_helium_model() -> None:
    from app.providers.gemini import BY_ID, FALLBACK_CHAIN

    assert "gemini-4-helium" in BY_ID
    assert "gemini-4-helium" in FALLBACK_CHAIN

    boilerplate = (
        "In today's rapidly evolving landscape, organizations leverage artificial intelligence to "
        "unlock the potential of operational data. Moreover, it is important to note that scalable "
        "pipelines play a crucial role across 12 clusters. Furthermore, teams delve into key "
        "metrics to bolster efficiency. In conclusion, robust solutions stand as a testament to innovation."
    )
    natural_best = (
        "All 12 clusters handle our live traffic cleanly. Why did yesterday's pipeline stall? "
        "Two jobs fought over a migration lock at noon, so we cut worker retries and logged latency "
        "straight from Postgres. Median reads dropped fast—nobody missed the buzzword dashboards."
    )
    llm = _FakeStyleLlm([boilerplate, natural_best])
    result = model_rewrite(llm, boilerplate, "journalist")
    assert result.text == natural_best
    assert len(result.trace) >= 3
    assert result.trace[-1].ai_risk_pct < result.trace[0].ai_risk_pct
    assert result.trace[-1].human_style_pct > result.trace[0].human_style_pct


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


def test_analyze_originality_evaluates_target_threshold_honestly() -> None:
    source = (
        "Deterministic review gates check every cited integer and quote against immutable run evidence "
        "before allowing any export or approval token to commit."
    )
    assessment = analyze_originality(source, [source], overlap_target_pct=8.0)
    assert assessment.overlap.overlap_pct == 100.0
    assert assessment.meets_overlap_target is False


def test_style_api_and_upload_analysis_return_ensemble_and_source_attribution(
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
    ref_upload = Upload(
        workspace_id=ws.id,
        created_by=user.id,
        filename="notes.txt",
        media_type="text/plain",
        size_bytes=len(chunk_text),
        sha256="a" * 64,
        object_key="uploads/notes.txt",
        text_chars=len(chunk_text),
    )
    db.add(ref_upload)
    db.flush()
    db.add(UploadChunk(upload_id=ref_upload.id, workspace_id=ws.id, chunk_index=0, text=chunk_text))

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
    doc_upload = Upload(
        workspace_id=ws.id,
        created_by=user.id,
        filename="paper.txt",
        media_type="text/plain",
        size_bytes=len(sample),
        sha256="b" * 64,
        object_key="uploads/paper.txt",
        text_chars=len(sample),
    )
    db.add(doc_upload)
    db.flush()
    db.add(UploadChunk(upload_id=doc_upload.id, workspace_id=ws.id, chunk_index=0, text=sample))
    db.commit()

    auth = login(user)
    doc_res = client.get(f"/api/v1/workspaces/{ws.id}/uploads/{doc_upload.id}/analysis", headers=auth.headers)
    assert doc_res.status_code == 200, doc_res.text
    d_body = doc_res.json()
    assert d_body["filename"] == "paper.txt"
    assert d_body["originality"]["stylometry"]["uniformity_risk_pct"] >= 50.0
    assert len(d_body["originality"]["stylometry"]["ensemble_models"]) == 4
    assert len(d_body["originality"]["stylometry"]["contributions"]) == 10
    assert d_body["originality"]["overlap"]["overlap_pct"] > OVERLAP_TARGET_PCT
    assert d_body["originality"]["overlap"]["source_matches"][0]["source_label"] == "notes.txt"

    analyzed = client.post(
        f"/api/v1/workspaces/{ws.id}/style/analyze",
        headers=auth.headers,
        json={"text": sample},
    )
    assert analyzed.status_code == 200, analyzed.text
    a_body = analyzed.json()
    assert a_body["originality"]["stylometry"]["uniformity_risk_pct"] >= 45.0
    assert len(a_body["originality"]["stylometry"]["contributions"]) == 10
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
