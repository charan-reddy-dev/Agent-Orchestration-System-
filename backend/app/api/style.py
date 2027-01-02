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


class StylometricOut(BaseModel):
    uniformity_risk_pct: float
    word_count: int
    confident: bool
    model_name: str
    contributions: list[FeatureContributionOut]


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


class OriginalityOut(BaseModel):
    stylometry: StylometricOut
    overlap: OverlapOut
    overlap_target_pct: float
    meets_overlap_target: bool
    methodology: str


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
        ),
        overlap_target_pct=assessment.overlap_target_pct,
        meets_overlap_target=assessment.meets_overlap_target,
        methodology=assessment.methodology,
    )


MAX_REFERENCE_PASSAGES = 250
MAX_REFERENCE_CHUNKS = 250


def _reference_texts(
    db: DbSession,
    workspace_id: uuid.UUID,
    *,
    run_id: uuid.UUID | None,
    exclude_upload_id: uuid.UUID | None,
) -> list[str]:
    refs: list[str] = []
    if run_id is not None:
        run = db.get(Run, run_id)
        if run is not None and run.workspace_id == workspace_id:
            passages = db.scalars(
                select(EvidencePassage.text)
                .where(EvidencePassage.run_id == run_id)
                .order_by(EvidencePassage.source_id, EvidencePassage.evidence_id)
                .limit(MAX_REFERENCE_PASSAGES)
            ).all()
            refs.extend(passages)
    chunk_query = select(UploadChunk.text).where(UploadChunk.workspace_id == workspace_id)
    if exclude_upload_id is not None:
        chunk_query = chunk_query.where(UploadChunk.upload_id != exclude_upload_id)
    refs.extend(
        db.scalars(
            chunk_query.order_by(UploadChunk.upload_id, UploadChunk.chunk_index).limit(MAX_REFERENCE_CHUNKS)
        ).all()
    )
    return refs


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
    refs = _reference_texts(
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
        originality=_originality_out(originality.analyze_originality(text, refs, report=rep)),
    )


@router.post("/rewrite", response_model=RewriteOut, dependencies=[Depends(user_limit("style"))])
def rewrite(
    body: RewriteIn,
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.WORKSPACE_READ))],
    db: DbSession,
    settings: AppSettings,
) -> RewriteOut:
    source, text = _text(db, access.workspace_id, body)
    refs = _reference_texts(
        db,
        access.workspace_id,
        run_id=body.run_id,
        exclude_upload_id=body.upload_id,
    )
    engine = EngineUsedOut(kind="rules", note="rewritten with the built-in rules")
    start = text
    llm = ai_engine.engine_llm(db, settings, access.workspace_id) if body.engine == "auto" else None
    # Release the pooled DB connection before any slow LLM call or CPU-bound style/originality work.
    db.close()
    if llm is not None:
        drafted = model_rewrite(llm, text, body.persona, refs)
        engine = EngineUsedOut(kind="model" if drafted.text else "rules", note=drafted.note)
        start = drafted.text or text
    result = style.rewrite(start, body.persona)
    rewritten_text = result.text
    lock = style.fact_lock(text, rewritten_text)
    if lock.missing and start != text and not style.fact_lock(text, start).missing:
        rewritten_text = start
        lock = style.fact_lock(text, rewritten_text)
    before, after = style.analyze(text), style.analyze(rewritten_text)
    orig_before = originality.analyze_originality(text, refs, report=before)
    orig_after = originality.analyze_originality(rewritten_text, refs, report=after)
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
        changes=[
            ChangeOut(before=c.before, after=c.after, rules=list(c.rules), accepted=c.accepted)
            for c in result.changes
        ],
    )
