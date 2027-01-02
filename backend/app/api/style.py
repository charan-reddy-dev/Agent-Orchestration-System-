"""Writing Style Studio API: measured style metrics and a fact-locked rewrite of text a member
pastes or a document in their workspace. Nothing is stored; results are returned only."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from app.auth.deps import AppSettings, DbSession, WorkspaceAccess, workspace_access
from app.db.models import EvidencePassage, Run, Upload, UploadChunk
from app.errors import NotFound, Unprocessable
from app.policy.permissions import Action
from app.services import ai_engine, originality, style
from app.services.ratelimit import user_limit
from app.services.style_model import model_rewrite

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/style", tags=["style"])


class StyleSource(BaseModel):
    """Exactly one of `text` and `upload_id`, plus optional `run_id` for source-overlap checks."""

    text: str | None = Field(default=None, max_length=style.MAX_CHARS)
    upload_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_source(self) -> StyleSource:
        if (self.text is None) == (self.upload_id is None):
            raise ValueError("send either text or upload_id")
        return self


class RewriteIn(StyleSource):
    persona: Literal["journalist", "academic", "executive", "technical"] = "journalist"
    # auto: the workspace's language model when one is configured (ADR 0029), else the rules.
    engine: Literal["auto", "rules"] = "auto"


class SentenceOut(BaseModel):
    text: str
    words: int
    phrases: list[str]


class BlockOut(BaseModel):
    kind: str
    prefix: str
    text: str
    first_sentence: int
    sentence_count: int


class ReportOut(BaseModel):
    words: int
    sentences: int
    paragraphs: int
    mean_sentence_words: float
    sentence_length_cv: float
    shortest_sentence: int
    longest_sentence: int
    vocabulary_mattr: float
    word_entropy_bits: float
    stock_phrases: int
    stock_phrases_per_1000_words: float
    paragraph_length_cv: float
    flagged: list[int]
    sentence_list: list[SentenceOut]
    blocks: list[BlockOut]


class ChangeOut(BaseModel):
    before: str
    after: str
    rules: list[str]
    accepted: bool


class FactLockOut(BaseModel):
    total: int
    preserved: int
    missing: list[str]


class FeatureContributionOut(BaseModel):
    name: str
    label: str
    value: float
    z_score: float
    weight: float
    log_odds_impact: float


class ModelScoreOut(BaseModel):
    model_id: str
    label: str
    probability_pct: float
    cv_accuracy: float
    cv_f1: float
    cv_roc_auc: float
    cv_brier: float


class SentenceScoreOut(BaseModel):
    index: int
    text: str
    words: int
    ai_score_pct: float
    ai_flagged: bool
    plagiarized: bool
    matched_source: str | None
    reasons: list[str]


class SourceMatchOut(BaseModel):
    source_label: str
    source_kind: str
    exact_overlap_pct: float
    tfidf_cosine_pct: float
    trigram_jaccard_pct: float
    longest_match_words: int
    matched_phrases: list[str]


class StylometricOut(BaseModel):
    uniformity_risk_pct: float
    word_count: int
    confident: bool
    model_name: str
    contributions: list[FeatureContributionOut]
    ensemble_models: list[ModelScoreOut] = []
    ai_flagged_pct: float = 0.0
    prose_sentences: int = 0
    non_prose_lines_skipped: int = 0
    sentence_scores: list[SentenceScoreOut] = []


class OverlapOut(BaseModel):
    overlap_pct: float
    self_repetition_pct: float
    shingle_size: int
    unquoted_words: int
    matched_words: int
    longest_match_words: int
    sources_compared: int
    matched_phrases: list[str]
    flagged_sentences: list[int]
    tfidf_similarity_pct: float = 0.0
    max_trigram_jaccard_pct: float = 0.0
    source_matches: list[SourceMatchOut] = []


class OptimizationStepOut(BaseModel):
    round: int
    ai_risk_pct: float
    human_style_pct: float
    overlap_pct: float
    cliches: int
    accepted: bool
    note: str


class OriginalityOut(BaseModel):
    stylometry: StylometricOut
    overlap: OverlapOut
    overlap_target_pct: float
    meets_overlap_target: bool
    methodology: str
    ai_target_pct: float = 10.0
    meets_ai_target: bool = False
    originality_score_pct: float = 100.0
    human_style_score_pct: float = 100.0


class AnalyzeOut(BaseModel):
    source: str
    text: str
    report: ReportOut
    originality: OriginalityOut


class ScoreOut(BaseModel):
    total: float
    rhythm: float
    vocabulary: float
    plain: float
    facts: float


class EngineUsedOut(BaseModel):
    kind: Literal["model", "rules"]
    note: str


class RewriteOut(BaseModel):
    source: str
    persona: str
    original: str
    rewritten: str
    before: ReportOut
    after: ReportOut
    fact_lock: FactLockOut
    passes: int
    changed_sentences: int
    rejected_changes: int
    changes: list[ChangeOut]
    score_before: ScoreOut
    score_after: ScoreOut
    originality_before: OriginalityOut
    originality_after: OriginalityOut
    engine: EngineUsedOut
    optimization_trace: list[OptimizationStepOut] = []


def _originality_out(assessment: originality.OriginalityAssessment) -> OriginalityOut:
    st = assessment.stylometry
    ov = assessment.overlap
    return OriginalityOut(
        stylometry=StylometricOut(
            uniformity_risk_pct=st.uniformity_risk_pct,
            word_count=st.word_count,
            confident=st.confident,
            model_name=st.model_name,
            contributions=[
                FeatureContributionOut(
                    name=c.name,
                    label=c.label,
                    value=c.value,
                    z_score=c.z_score,
                    weight=c.weight,
                    log_odds_impact=c.log_odds_impact,
                )
                for c in st.contributions
            ],
            ensemble_models=[
                ModelScoreOut(
                    model_id=m.model_id,
                    label=m.label,
                    probability_pct=m.probability_pct,
                    cv_accuracy=m.cv_accuracy,
                    cv_f1=m.cv_f1,
                    cv_roc_auc=m.cv_roc_auc,
                    cv_brier=m.cv_brier,
                )
                for m in st.ensemble_models
            ],
            ai_flagged_pct=st.ai_flagged_pct,
            prose_sentences=st.prose_sentences,
            non_prose_lines_skipped=st.non_prose_lines_skipped,
            sentence_scores=[
                SentenceScoreOut(
                    index=s.index,
                    text=s.text,
                    words=s.words,
                    ai_score_pct=s.ai_score_pct,
                    ai_flagged=s.ai_flagged,
                    plagiarized=s.plagiarized,
                    matched_source=s.matched_source,
                    reasons=list(s.reasons),
                )
                for s in st.sentence_scores
            ],
        ),
        overlap=OverlapOut(
            overlap_pct=ov.overlap_pct,
            self_repetition_pct=ov.self_repetition_pct,
            shingle_size=ov.shingle_size,
            unquoted_words=ov.unquoted_words,
            matched_words=ov.matched_words,
            longest_match_words=ov.longest_match_words,
            sources_compared=ov.sources_compared,
            matched_phrases=list(ov.matched_phrases),
            flagged_sentences=list(ov.flagged_sentences),
            tfidf_similarity_pct=ov.tfidf_similarity_pct,
            max_trigram_jaccard_pct=ov.max_trigram_jaccard_pct,
            source_matches=[
                SourceMatchOut(
                    source_label=sm.source_label,
                    source_kind=sm.source_kind,
                    exact_overlap_pct=sm.exact_overlap_pct,
                    tfidf_cosine_pct=sm.tfidf_cosine_pct,
                    trigram_jaccard_pct=sm.trigram_jaccard_pct,
                    longest_match_words=sm.longest_match_words,
                    matched_phrases=list(sm.matched_phrases),
                )
                for sm in ov.source_matches
            ],
        ),
        overlap_target_pct=assessment.overlap_target_pct,
        meets_overlap_target=assessment.meets_overlap_target,
        methodology=assessment.methodology,
        ai_target_pct=assessment.ai_target_pct,
        meets_ai_target=assessment.meets_ai_target,
        originality_score_pct=round(max(0.0, 100.0 - ov.overlap_pct), 1),
        human_style_score_pct=round(max(0.0, 100.0 - st.uniformity_risk_pct), 1),
    )


MAX_REFERENCE_PASSAGES = 250
MAX_REFERENCE_CHUNKS = 400


def _named_references(
    db: DbSession,
    workspace_id: uuid.UUID,
    *,
    run_id: uuid.UUID | None,
    exclude_upload_id: uuid.UUID | None,
) -> list[tuple[str, str, str]]:
    sources: list[tuple[str, str, str]] = []
    if run_id is not None:
        run = db.get(Run, run_id)
        if run is not None and run.workspace_id == workspace_id:
            passages = db.scalars(
                select(EvidencePassage.text)
                .where(EvidencePassage.run_id == run_id)
                .order_by(EvidencePassage.source_id, EvidencePassage.evidence_id)
                .limit(MAX_REFERENCE_PASSAGES)
            ).all()
            if passages:
                sources.append(("Run evidence", "evidence", "\n\n".join(passages)))
    chunk_query = (
        select(Upload.id, Upload.filename, UploadChunk.text)
        .join(Upload, Upload.id == UploadChunk.upload_id)
        .where(UploadChunk.workspace_id == workspace_id)
        .order_by(Upload.created_at.desc(), UploadChunk.chunk_index)
        .limit(MAX_REFERENCE_CHUNKS)
    )
    if exclude_upload_id is not None:
        chunk_query = chunk_query.where(UploadChunk.upload_id != exclude_upload_id)
    grouped: dict[uuid.UUID, tuple[str, list[str]]] = {}
    for uid, fname, chunk_text in db.execute(chunk_query).all():
        entry = grouped.get(uid)
        if entry is None:
            grouped[uid] = (fname, [chunk_text])
        else:
            entry[1].append(chunk_text)
    for fname, parts in grouped.values():
        sources.append((fname, "upload", "\n\n".join(parts)))
    return sources


def _reference_texts(
    db: DbSession,
    workspace_id: uuid.UUID,
    *,
    run_id: uuid.UUID | None,
    exclude_upload_id: uuid.UUID | None,
) -> list[str]:
    return [
        body
        for _, _, body in _named_references(
            db, workspace_id, run_id=run_id, exclude_upload_id=exclude_upload_id
        )
    ]


def _report(report: style.StyleReport) -> ReportOut:
    return ReportOut(
        **{k: v for k, v in vars(report).items() if k not in {"flagged", "sentence_list", "blocks"}},
        flagged=list(report.flagged),
        sentence_list=[
            SentenceOut(text=s.text, words=s.words, phrases=list(s.phrases)) for s in report.sentence_list
        ],
        blocks=[BlockOut(**vars(b)) for b in report.blocks],
    )


def _text(db: DbSession, workspace_id: uuid.UUID, source: StyleSource) -> tuple[str, str]:
    if source.text is not None:
        if not source.text.strip():
            raise Unprocessable("The text is empty")
        return "pasted text", source.text
    upload = db.get(Upload, source.upload_id)
    if upload is None or upload.workspace_id != workspace_id:
        raise NotFound("Upload not found")
    parts: list[str] = []
    total_chars = 0
    for passage in db.scalars(
        select(UploadChunk.text)
        .where(UploadChunk.upload_id == upload.id)
        .order_by(UploadChunk.chunk_index)
        .limit(80)
    ):
        parts.append(passage)
        total_chars += len(passage) + 2
        if total_chars >= style.MAX_CHARS:
            break
    text = "\n\n".join(parts)[: style.MAX_CHARS]
    if not text.strip():
        raise Unprocessable("This document has no extracted text")
    return upload.filename, text


@router.post("/analyze", response_model=AnalyzeOut, dependencies=[Depends(user_limit("style"))])
def analyze(
    body: StyleSource,
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.WORKSPACE_READ))],
    db: DbSession,
) -> AnalyzeOut:
    source, text = _text(db, access.workspace_id, body)
    named_refs = _named_references(
        db,
        access.workspace_id,
        run_id=body.run_id,
        exclude_upload_id=body.upload_id,
    )
    db.close()
    rep = style.analyze(text)
    return AnalyzeOut(
        source=source,
        text=text,
        report=_report(rep),
        originality=_originality_out(originality.analyze_document(text, named_refs, report=rep)),
    )


@router.post("/rewrite", response_model=RewriteOut, dependencies=[Depends(user_limit("style"))])
def rewrite(
    body: RewriteIn,
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.WORKSPACE_READ))],
    db: DbSession,
    settings: AppSettings,
) -> RewriteOut:
    source, text = _text(db, access.workspace_id, body)
    named_refs = _named_references(
        db,
        access.workspace_id,
        run_id=body.run_id,
        exclude_upload_id=body.upload_id,
    )
    refs = [body_text for _, _, body_text in named_refs]
    engine = EngineUsedOut(kind="rules", note="rewritten with the built-in rules")
    start = text
    llm = ai_engine.engine_llm(db, settings, access.workspace_id) if body.engine == "auto" else None
    # Release the pooled DB connection before any slow LLM call or CPU-bound style/originality work.
    db.close()
    trace: list[OptimizationStepOut] = []
    if llm is not None:
        drafted = model_rewrite(llm, text, body.persona, refs)
        engine = EngineUsedOut(kind="model" if drafted.text else "rules", note=drafted.note)
        start = drafted.text or text
        trace = [
            OptimizationStepOut(
                round=t.round,
                ai_risk_pct=t.ai_risk_pct,
                human_style_pct=t.human_style_pct,
                overlap_pct=t.overlap_pct,
                cliches=t.cliches,
                accepted=t.accepted,
                note=t.note,
            )
            for t in drafted.trace
        ]
    result = style.rewrite(start, body.persona)
    rewritten_text = result.text
    lock = style.fact_lock(text, rewritten_text)
    if lock.missing and start != text and not style.fact_lock(text, start).missing:
        rewritten_text = start
        lock = style.fact_lock(text, rewritten_text)
    before, after = style.analyze(text), style.analyze(rewritten_text)
    orig_before = originality.analyze_document(text, named_refs, report=before)
    orig_after = originality.analyze_document(rewritten_text, named_refs, report=after)
    return RewriteOut(
        source=source,
        persona=body.persona,
        original=text,
        rewritten=rewritten_text,
        before=_report(before),
        after=_report(after),
        fact_lock=FactLockOut(total=lock.total, preserved=lock.preserved, missing=list(lock.missing)),
        passes=result.passes,
        changed_sentences=result.changed_sentences,
        rejected_changes=result.rejected_changes,
        score_before=ScoreOut(**vars(style.style_score(before))),
        score_after=ScoreOut(**vars(style.style_score(after, lock))),
        originality_before=_originality_out(orig_before),
        originality_after=_originality_out(orig_after),
        engine=engine,
        optimization_trace=trace,
        changes=[
            ChangeOut(before=c.before, after=c.after, rules=list(c.rules), accepted=c.accepted)
            for c in result.changes
        ],
    )
