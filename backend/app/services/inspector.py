"""Run inspector (ADR 0035): one read-only view of how a run got where it is.

- Execution trace: time in each state, per-step model/search calls, tokens, latency and cost,
  every scheduled retry (and whether a circuit breaker caused it), and step failures.
- Critic: each automatic review round with its outcome and the reviewer's reasons.
- Fidelity: per report version, a score built from deterministic checks (citations resolve,
  figures appear in the cited passages, claims share words with them) and the findings.
- Anchor preservation: between consecutive report versions, the figures, quotes, links and
  citations that were kept, added or removed, and whether each removal was asked for by a
  review finding on that claim or by a person's revision request. An unrequested removal is
  the signature of a writer silently rewriting facts.
- Budgets: every bounded loop (review rounds, revision requests, manual retries, job
  attempts, spend) with its use and its limit, so nothing can loop unseen.

Everything is derived from data the workflow already stores; nothing here changes a run.
"""

import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.review_checks import MIN_CONTENT_WORDS, MIN_OVERLAP, content_words, numbers
from app.billing.meter import spend_for
from app.contracts import WriterOutput
from app.contracts.run_state import MAX_REVIEW_ROUNDS
from app.db.models import (
    Approval,
    BudgetReservation,
    EvidencePassage,
    ReportVersion,
    ReviewFindingRow,
    Run,
    RunEvent,
    RunJob,
    Source,
)
from app.db.models import Brief as BriefRow
from app.services.runs import MAX_HUMAN_REVISIONS, MAX_MANUAL_RETRIES

AnchorKind = Literal["number", "quote", "link", "citation"]
_QUOTE = re.compile(r"[\"“]([^\"”]{3,200})[\"”]")
_LINK = re.compile(r"https?://[^\s)\]>\"']+")
_QUOTED_SPAN = re.compile(r'["\u201c][^"\u201d\n]{1,500}["\u201d]|\[[^\]\n]{1,80}\]|https?://\S+')
_TOK = re.compile(r"[a-z0-9]+")
_INSPECTOR_EVENT_TYPES = (
    "state_changed",
    "retry_scheduled",
    "step_failed",
    "review_completed",
    "run_retried",
)


def _shared_overlap_pcts(
    proses: Sequence[str],
    reference_texts: Sequence[str],
    *,
    shingle_size: int = 5,
) -> list[float | None]:
    """Compute per-version unquoted k-gram overlap in a single pass over `reference_texts`,
    avoiding re-tokenizing all evidence passages once per report version."""
    refs = [r for r in reference_texts if r and r.strip()]
    if not refs:
        return [None] * len(proses)
    tokenized: list[list[str]] = []
    targets_per_doc: list[set[tuple[str, ...]]] = []
    all_targets: set[tuple[str, ...]] = set()
    for prose in proses:
        if not prose.strip():
            tokenized.append([])
            targets_per_doc.append(set())
            continue
        toks = _TOK.findall(_QUOTED_SPAN.sub(" ", prose).lower())
        tokenized.append(toks)
        if len(toks) >= shingle_size:
            t_set = {tuple(toks[i : i + shingle_size]) for i in range(len(toks) - shingle_size + 1)}
            targets_per_doc.append(t_set)
            all_targets.update(t_set)
        else:
            targets_per_doc.append(set())
    matched_all: set[tuple[str, ...]] = set()
    if all_targets:
        target_len = len(all_targets)
        for ref in refs:
            ref_toks = _TOK.findall(ref.lower())
            if len(ref_toks) < shingle_size:
                continue
            for i in range(len(ref_toks) - shingle_size + 1):
                sh = tuple(ref_toks[i : i + shingle_size])
                if sh in all_targets:
                    matched_all.add(sh)
            if len(matched_all) == target_len:
                break
    out: list[float | None] = []
    for prose, toks, doc_targets in zip(proses, tokenized, targets_per_doc, strict=True):
        if not prose.strip():
            out.append(None)
            continue
        if len(toks) < shingle_size or not doc_targets or not matched_all:
            out.append(0.0)
            continue
        doc_matched = doc_targets & matched_all
        if not doc_matched:
            out.append(0.0)
            continue
        covered = [False] * len(toks)
        for i in range(len(toks) - shingle_size + 1):
            if tuple(toks[i : i + shingle_size]) in doc_matched:
                for j in range(i, i + shingle_size):
                    covered[j] = True
        out.append(round(100.0 * sum(covered) / len(toks), 1))
    return out


# --- pure fidelity functions (unit-tested without a database) -----------------------------------


@dataclass(frozen=True)
class Anchor:
    kind: AnchorKind
    value: str


def claim_anchors(text: str, evidence_ids: Iterable[str]) -> set[Anchor]:
    """The parts of a claim a revision must not change unasked: figures and dates, quotations,
    links and the passages it cites."""
    found = {Anchor("number", n) for n in numbers(text)}
    found |= {Anchor("quote", q.strip()) for q in _QUOTE.findall(text)}
    found |= {Anchor("link", link.rstrip(".,;")) for link in _LINK.findall(text)}
    found |= {Anchor("citation", e) for e in evidence_ids}
    return found


class VersionFidelity(BaseModel):
    version: int
    claims: int
    citations: int
    citation_validity: float
    numeric_fidelity: float | None
    lexical_support: float | None
    findings: dict[str, int]
    review_outcome: str | None
    score: int
    text: list[str]
    uniformity_risk_pct: float | None = None
    source_overlap_pct: float | None = None


def version_fidelity(
    draft: WriterOutput,
    evidence: dict[str, str],
    findings: dict[str, int],
    review_outcome: str | None,
    *,
    ev_numbers: dict[str, set[str]] | None = None,
    ev_words: dict[str, set[str]] | None = None,
    precomputed_overlap_pct: float | None = None,
    reference_texts: Sequence[str] | None = None,
) -> VersionFidelity:
    """Deterministic quality of one report version. `evidence` maps evidence ids of this run to
    their cited text (title and passage). The score weighs resolvable citations (40), stated
    figures found in the cited passages (30) and lexical support (30), less 10 per blocker and
    5 per major finding; a check with nothing to measure counts as met."""
    refs = resolved = 0
    stated = found = 0
    checked = supported = 0
    lines: list[str] = []
    nums_cache = ev_numbers if ev_numbers is not None else {}
    words_cache = ev_words if ev_words is not None else {}
    for section in draft.sections:
        lines.append(f"## {section.title}")
        for claim in section.claims:
            lines.append(
                f"[{claim.claim_id}] {claim.text} ({', '.join(claim.evidence_ids) or 'no citation'})"
            )
            refs += len(claim.evidence_ids)
            resolved += sum(1 for e in claim.evidence_ids if e in evidence)
            if claim.kind != "fact":
                continue
            cited_nums: set[str] = set()
            cited_words: set[str] = set()
            for e in claim.evidence_ids:
                text_e = evidence.get(e)
                if text_e is None:
                    continue
                nums_e = nums_cache.get(e)
                if nums_e is None:
                    nums_e = numbers(text_e)
                    nums_cache[e] = nums_e
                cited_nums |= nums_e
                words_e = words_cache.get(e)
                if words_e is None:
                    words_e = content_words(text_e)
                    words_cache[e] = words_e
                cited_words |= words_e
            claim_numbers = numbers(claim.text)
            stated += len(claim_numbers)
            found += len(claim_numbers & cited_nums)
            words = content_words(claim.text)
            if len(words) >= MIN_CONTENT_WORDS:
                checked += 1
                supported += len(words & cited_words) / len(words) >= MIN_OVERLAP
    validity = resolved / refs if refs else 1.0
    numeric = found / stated if stated else None
    lexical = supported / checked if checked else None
    raw = (
        40 * validity
        + 30 * (1.0 if numeric is None else numeric)
        + 30 * (1.0 if lexical is None else lexical)
    )
    score = max(0, min(100, round(raw - 10 * findings.get("blocker", 0) - 5 * findings.get("major", 0))))
    prose = "\n\n".join(claim.text for section in draft.sections for claim in section.claims)
    uniformity_risk_pct: float | None = None
    source_overlap_pct: float | None = None
    if prose.strip():
        from app.services import originality, style

        rep = style.analyze(prose)
        if precomputed_overlap_pct is not None:
            stylometry = originality.classify_stylometry(prose, report=rep)
            uniformity_risk_pct = stylometry.uniformity_risk_pct
            source_overlap_pct = precomputed_overlap_pct if evidence else None
        else:
            ref_list = reference_texts if reference_texts is not None else list(evidence.values())
            assessment = originality.analyze_originality(prose, ref_list, report=rep)
            uniformity_risk_pct = assessment.stylometry.uniformity_risk_pct
            source_overlap_pct = assessment.overlap.overlap_pct if evidence else None

    return VersionFidelity(
        version=draft.report_version,
        claims=sum(len(s.claims) for s in draft.sections),
        citations=refs,
        citation_validity=round(validity, 4),
        numeric_fidelity=None if numeric is None else round(numeric, 4),
        lexical_support=None if lexical is None else round(lexical, 4),
        findings=findings,
        review_outcome=review_outcome,
        score=score,
        text=lines,
        uniformity_risk_pct=uniformity_risk_pct,
        source_overlap_pct=source_overlap_pct,
    )


class AnchorChange(BaseModel):
    kind: AnchorKind
    value: str
    claim_ids: list[str]
    requested: bool
    requested_by: str | None


class AnchorDiff(BaseModel):
    from_version: int
    to_version: int
    preserved: int
    total_before: int
    preservation: float
    removed: list[AnchorChange]
    added: list[AnchorChange]
    unrequested_removals: int


def anchor_diff(
    before: WriterOutput,
    after: WriterOutput,
    flagged_claims: set[str],
    human_revision: bool,
) -> AnchorDiff:
    """Which anchors survived from `before` to `after`. A removal is requested when a review
    finding on `before` named the claim it came from, or a person asked for a revision."""

    def index(draft: WriterOutput) -> dict[Anchor, list[str]]:
        out: dict[Anchor, list[str]] = {}
        for section in draft.sections:
            for claim in section.claims:
                for anchor in claim_anchors(claim.text, claim.evidence_ids):
                    out.setdefault(anchor, []).append(claim.claim_id)
        return out

    old, new = index(before), index(after)
    removed: list[AnchorChange] = []
    for anchor in sorted(old.keys() - new.keys(), key=lambda a: (a.kind, a.value)):
        claims = sorted(set(old[anchor]))
        by_finding = any(c in flagged_claims for c in claims)
        requested_by = "review finding" if by_finding else "revision request" if human_revision else None
        removed.append(
            AnchorChange(
                kind=anchor.kind,
                value=anchor.value,
                claim_ids=claims,
                requested=requested_by is not None,
                requested_by=requested_by,
            )
        )
    added = [
        AnchorChange(
            kind=a.kind, value=a.value, claim_ids=sorted(set(new[a])), requested=True, requested_by=None
        )
        for a in sorted(new.keys() - old.keys(), key=lambda a: (a.kind, a.value))
    ]
    preserved = len(old.keys() & new.keys())
    return AnchorDiff(
        from_version=before.report_version,
        to_version=after.report_version,
        preserved=preserved,
        total_before=len(old),
        preservation=round(preserved / len(old), 4) if old else 1.0,
        removed=removed,
        added=added,
        unrequested_removals=sum(1 for r in removed if not r.requested),
    )


# --- database aggregation -----------------------------------------------------------------------


class StepTrace(BaseModel):
    step: str
    kind: str
    calls: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    estimated_cost: Decimal
    actual_cost: Decimal | None


class RetryOut(BaseModel):
    at: datetime
    attempt: int
    delay_seconds: float
    reason: str
    circuit_open: bool


class FailureOut(BaseModel):
    at: datetime
    step: str
    reason: str


class CriticReason(BaseModel):
    severity: str
    category: str
    source: str
    claim_ids: list[str]
    requested_action: str


class CriticRound(BaseModel):
    report_version: int
    review_round: int
    outcome: str
    next: str
    at: datetime
    reasons: list[CriticReason]


class Budget(BaseModel):
    name: str
    used: float
    limit: float
    unit: str


class InspectorOut(BaseModel):
    run_id: uuid.UUID
    state: str
    state_durations_ms: dict[str, int]
    steps: list[StepTrace]
    retries: list[RetryOut]
    failures: list[FailureOut]
    critic: list[CriticRound]
    versions: list[VersionFidelity]
    diffs: list[AnchorDiff]
    budgets: list[Budget]


def _state_durations(
    events: Sequence[tuple[str, dict[str, object], datetime]], now: datetime, current: str
) -> dict[str, int]:
    durations: dict[str, int] = {}
    state, since = "QUEUED", None
    for event_type, payload, created_at in events:
        if event_type != "state_changed":
            continue
        if since is not None:
            durations[state] = durations.get(state, 0) + int((created_at - since).total_seconds() * 1000)
        state, since = str(payload.get("to", state)), created_at
    if since is not None and state == current:
        durations[state] = durations.get(state, 0) + max(0, int((now - since).total_seconds() * 1000))
    return durations


def inspect_run(db: Session, run: Run) -> InspectorOut:
    raw_events = db.execute(
        select(RunEvent.event_type, RunEvent.payload, RunEvent.created_at)
        .where(RunEvent.run_id == run.id, RunEvent.event_type.in_(_INSPECTOR_EVENT_TYPES))
        .order_by(RunEvent.id)
    ).all()
    events: list[tuple[str, dict[str, object], datetime]] = [
        (event_type, payload, created_at) for event_type, payload, created_at in raw_events
    ]
    now = db.scalar(select(func.now()))
    assert now is not None

    steps = [
        StepTrace(
            step=step,
            kind=kind,
            calls=calls,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            latency_ms=latency,
            estimated_cost=estimated or Decimal(0),
            actual_cost=actual,
        )
        for step, kind, calls, tokens_in, tokens_out, latency, estimated, actual in db.execute(
            select(
                BudgetReservation.step,
                BudgetReservation.kind,
                func.count(),
                func.coalesce(func.sum(BudgetReservation.usage["input_tokens"].as_integer()), 0),
                func.coalesce(func.sum(BudgetReservation.usage["output_tokens"].as_integer()), 0),
                func.coalesce(func.sum(BudgetReservation.usage["latency_ms"].as_integer()), 0),
                func.sum(BudgetReservation.estimated_cost),
                func.sum(BudgetReservation.actual_cost),
            )
            .where(BudgetReservation.run_id == run.id)
            .group_by(BudgetReservation.step, BudgetReservation.kind)
            .order_by(BudgetReservation.step, BudgetReservation.kind)
        ).all()
    ]
    retries = [
        RetryOut(
            at=created_at,
            attempt=int(str(payload.get("attempt", 0))),
            delay_seconds=float(str(payload.get("delay_seconds", 0))),
            reason=str(payload.get("reason", ""))[:200],
            circuit_open="circuit open" in str(payload.get("reason", "")),
        )
        for event_type, payload, created_at in events
        if event_type == "retry_scheduled"
    ]
    failures = [
        FailureOut(
            at=created_at,
            step=str(payload.get("step", "")),
            reason=str(payload.get("reason", ""))[:500],
        )
        for event_type, payload, created_at in events
        if event_type == "step_failed"
    ]

    finding_rows = db.scalars(select(ReviewFindingRow).where(ReviewFindingRow.run_id == run.id)).all()
    order = {"blocker": 0, "major": 1, "minor": 2}
    by_version: dict[int, list[ReviewFindingRow]] = {}
    for row in sorted(finding_rows, key=lambda r: (order.get(r.severity, 3), r.finding_id)):
        by_version.setdefault(row.report_version, []).append(row)
    critic: dict[int, CriticRound] = {}
    for event_type, payload, created_at in events:
        if event_type != "review_completed":
            continue
        version = int(str(payload["report_version"]))
        critic.setdefault(  # a re-executed reviewer may log twice; the first event stands
            version,
            CriticRound(
                report_version=version,
                review_round=int(str(payload["round"])),
                outcome=str(payload["outcome"]),
                next=str(payload["next"]),
                at=created_at,
                reasons=[
                    CriticReason(
                        severity=r.severity,
                        category=r.category,
                        source=r.source,
                        claim_ids=list(r.claim_ids),
                        requested_action=r.requested_action,
                    )
                    for r in by_version.get(version, [])
                ],
            ),
        )

    evidence = {
        evidence_id: f"{title or ''} {text}"
        for evidence_id, text, title in db.execute(
            select(EvidencePassage.evidence_id, EvidencePassage.text, Source.title)
            .join(
                Source,
                (Source.run_id == EvidencePassage.run_id) & (Source.source_id == EvidencePassage.source_id),
            )
            .where(EvidencePassage.run_id == run.id)
        ).all()
    }
    decisions = db.scalars(
        select(Approval).where(Approval.run_id == run.id).order_by(Approval.decided_at)
    ).all()
    revised_versions = {
        a.artifact_version for a in decisions if a.artifact_kind == "report" and a.decision == "revise"
    }
    drafts = [
        WriterOutput.model_validate(r.body)
        for r in db.scalars(
            select(ReportVersion).where(ReportVersion.run_id == run.id).order_by(ReportVersion.version)
        ).all()
    ]
    ref_texts = list(evidence.values())
    ev_numbers: dict[str, set[str]] = {}
    ev_words: dict[str, set[str]] = {}
    precomputed_overlaps: list[float | None] = [None] * len(drafts)
    if ref_texts and len(drafts) > 1:
        from app.services import originality

        proses = [
            "\n\n".join(claim.text for section in draft.sections for claim in section.claims)
            for draft in drafts
        ]
        precomputed_overlaps = _shared_overlap_pcts(
            proses, ref_texts, shingle_size=originality.DEFAULT_SHINGLE_SIZE
        )
    versions = []
    for draft, overlap_pct in zip(drafts, precomputed_overlaps, strict=True):
        severities: dict[str, int] = {}
        for row in by_version.get(draft.report_version, []):
            severities[row.severity] = severities.get(row.severity, 0) + 1
        review = critic.get(draft.report_version)
        versions.append(
            version_fidelity(
                draft,
                evidence,
                severities,
                review.outcome if review else None,
                ev_numbers=ev_numbers,
                ev_words=ev_words,
                precomputed_overlap_pct=overlap_pct,
                reference_texts=ref_texts,
            )
        )
    diffs = [
        anchor_diff(
            before,
            after,
            {c for row in by_version.get(before.report_version, []) for c in row.claim_ids},
            before.report_version in revised_versions,
        )
        for before, after in pairwise(drafts)
    ]

    brief = db.get(BriefRow, run.brief_id)
    job = db.get(RunJob, run.id)
    assert brief is not None
    assert job is not None
    limit = Decimal(str(brief.body["budget"]["max_estimated_cost"]))
    spend = spend_for(db, run.id, limit)
    budgets = [
        Budget(
            name="Automatic review rounds",
            used=max((c.review_round for c in critic.values()), default=0),
            limit=MAX_REVIEW_ROUNDS,
            unit="rounds",
        ),
        Budget(
            name="Revision requests", used=len(revised_versions), limit=MAX_HUMAN_REVISIONS, unit="requests"
        ),
        Budget(
            name="Manual retries",
            used=sum(1 for event_type, _, _ in events if event_type == "run_retried"),
            limit=MAX_MANUAL_RETRIES,
            unit="retries",
        ),
        Budget(name="Worker attempts", used=job.attempts, limit=job.max_attempts, unit="attempts"),
        Budget(
            name="Estimated spend",
            used=float(spend.committed),
            limit=float(limit),
            unit=brief.body["budget"].get("currency", "USD"),
        ),
    ]
    return InspectorOut(
        run_id=run.id,
        state=run.state,
        state_durations_ms=_state_durations(events, now, run.state),
        steps=steps,
        retries=retries,
        failures=failures,
        critic=list(critic.values()),
        versions=versions,
        diffs=diffs,
        budgets=budgets,
    )
