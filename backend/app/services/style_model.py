"""Style studio with a closed-loop ML-guided language model optimizer (ADR 0029+).

Rewrites prose in the chosen voice (supports Gemini 4 Helium / Hydrogen / Argon / etc. plus
Groq and OpenAI). Every candidate MUST preserve 100% of facts (`fact_lock`) and exact Markdown
structure (`_shape`). Each valid candidate is scored by our REAL calibrated 3-model stylometric
ensemble (`LR + GNB + MNB`) and unquoted 5-gram overlap engine; up to 3 bounded rounds feed
exact ML feature diagnostics and overlapping phrases back to the LLM to drive AI-like signal
toward < 10% and overlap toward < 8% without ever fabricating or clamping a score.

Documents longer than 12,000 characters are rewritten in paragraph-aligned chunks up to
50,000 characters so long PDFs and capstone papers get real model paraphrasing.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.providers.llm import LlmProvider
from app.services.originality import (
    AI_TARGET_PCT,
    OVERLAP_TARGET_PCT,
    classify_stylometry,
    measure_source_overlap,
)
from app.services.style import Persona, blocks, fact_lock, stock_phrases

MAX_MODEL_CHARS = 12_000
MAX_DOCUMENT_MODEL_CHARS = 50_000
CHUNK_TARGET_CHARS = 9_000
MAX_OPTIMIZATION_PASSES = 3

_VOICES: dict[Persona, str] = {
    "journalist": "a news reader: concrete, active verbs, plain words, short and long sentences mixed",
    "academic": "an academic reader: precise and formal, full words instead of contractions, careful hedging",
    "executive": "a busy executive: direct, no hedges or filler, the point of each paragraph first",
    "technical": "an engineer: precise terms, no vague intensifiers, one idea per sentence",
}

_SYSTEM = """You edit prose for {voice}.
Rewrite the Markdown document the user sends. Rules:
- Keep every heading, list item, block quote, code block and table, in the same order, with the
  same Markdown markers. Keep paragraph breaks.
- Copy exactly every number, date, percentage, quoted passage, bracketed citation such as [1],
  and URL. Never add facts, claims, names, figures or sources.
- Paraphrase unquoted sentences thoroughly in authentic, human-sounding prose rather than echoing
  source phrasing or uniform AI sentence patterns.
- Remove templated phrasing ("In today's rapidly evolving ...", "delve into", "a testament to",
  "It is important to note that", "In conclusion,", "Not only ... but also") and cut stacked
  academic transitions ("Moreover", "Furthermore", "Additionally", "Consequently", "Overall").
- Vary sentence rhythm sharply: alternate crisp 4-to-9-word sentences with concrete 20-to-30-word
  explanations. Use active voice, specific verbs, and natural punctuation (colons, dashes,
  parentheticals, or rhetorical questions where fitting)."""

_FENCE = re.compile(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", re.S)


@dataclass(frozen=True)
class OptimizationStep:
    round: int
    ai_risk_pct: float
    human_style_pct: float
    overlap_pct: float
    cliches: int
    accepted: bool
    note: str


@dataclass(frozen=True)
class ModelRewrite:
    text: str | None  # None: rejected or failed; use the rules
    note: str
    trace: tuple[OptimizationStep, ...] = ()


def _shape(text: str) -> list[str]:
    return [b.kind for b in blocks(text) if b.kind in ("heading", "item", "quote", "verbatim")]


def _split_chunks(text: str, max_chars: int = CHUNK_TARGET_CHARS) -> list[str]:
    """Split a long document on paragraph boundaries without cutting sentences mid-line."""
    if len(text) <= max_chars:
        return [text]
    paragraphs = text.split("\n\n")
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for para in paragraphs:
        added = len(para) + (2 if current else 0)
        if current and current_len + added > max_chars:
            chunks.append("\n\n".join(current))
            current = [para]
            current_len = len(para)
        else:
            current.append(para)
            current_len += added
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def _score_candidate(
    text: str, reference_texts: Sequence[str]
) -> tuple[float, float, int, tuple[str, ...], list[str]]:
    """Return (ai_risk_pct, overlap_pct, cliche_count, matched_phrases, top_risk_drivers)."""
    st = classify_stylometry(text, include_sentences=False)
    ov = measure_source_overlap(text, reference_texts) if reference_texts else None
    overlap_pct = ov.overlap_pct if ov else 0.0
    matched = ov.matched_phrases[:3] if ov else ()
    cliches = len(stock_phrases(text))
    # Surface the strongest positive log-odds drivers so the next LLM round targets real flaws.
    drivers = sorted(
        (c for c in st.contributions if c.log_odds_impact > 0.25),
        key=lambda c: c.log_odds_impact,
        reverse=True,
    )
    hints = [f"{c.label} ({c.value})" for c in drivers[:3]]
    return st.uniformity_risk_pct, overlap_pct, cliches, matched, hints


def _rank_key(ai_risk_pct: float, overlap_pct: float, cliches: int) -> tuple[float, float, int]:
    """Prefer candidates meeting <8% overlap first, then lowest real ensemble AI-signal %."""
    overlap_excess = max(0.0, overlap_pct - OVERLAP_TARGET_PCT)
    return (round(overlap_excess, 2), round(ai_risk_pct, 2), cliches)


def _rewrite_chunk(
    llm: LlmProvider,
    text: str,
    persona: Persona,
    reference_texts: Sequence[str] = (),
    *,
    target_ai_pct: float = AI_TARGET_PCT,
    max_passes: int = MAX_OPTIMIZATION_PASSES,
) -> ModelRewrite:
    system = _SYSTEM.format(voice=_VOICES[persona])
    user = text
    problem = ""
    best: tuple[tuple[float, float, int], str, float, str] | None = None
    trace: list[OptimizationStep] = []

    init_risk, init_ov, init_cliches, _, _ = _score_candidate(text, reference_texts)
    trace.append(
        OptimizationStep(
            round=0,
            ai_risk_pct=init_risk,
            human_style_pct=round(max(0.0, 100.0 - init_risk), 1),
            overlap_pct=init_ov,
            cliches=init_cliches,
            accepted=True,
            note="baseline",
        )
    )

    for attempt in range(max_passes):
        try:
            result = llm.complete(
                system=system,
                user=user,
                json_output=False,
                max_output_tokens=min(8000, len(text) // 2 + 1500),
            )
        except Exception as exc:  # provider down or key rejected: keep best valid or fall back
            if best is not None:
                return ModelRewrite(best[1], best[3], tuple(trace))
            if problem:
                return ModelRewrite(
                    None,
                    f"the model's rewrite was rejected ({problem}): rewritten with the built-in rules",
                    tuple(trace),
                )
            return ModelRewrite(
                None,
                f"model unavailable ({str(exc)[:120]}): rewritten with the built-in rules",
                tuple(trace),
            )
        out = result.text.strip()
        fenced = _FENCE.match(out)
        out = fenced.group(1).strip() if fenced else out
        lock = fact_lock(text, out)
        if lock.missing:
            problem = "it changed or dropped: " + ", ".join(lock.missing[:10])
            trace.append(
                OptimizationStep(
                    round=attempt + 1,
                    ai_risk_pct=init_risk,
                    human_style_pct=round(max(0.0, 100.0 - init_risk), 1),
                    overlap_pct=init_ov,
                    cliches=init_cliches,
                    accepted=False,
                    note=f"rejected: fact-lock missing {len(lock.missing)} item(s)",
                )
            )
            user = (
                f"{text}\n\n---\nYour previous rewrite was rejected because {problem}. "
                "Rewrite the document above again and keep all of it exactly."
            )
            continue
        if _shape(out) != _shape(text):
            problem = "it changed the headings, lists, quotes or code"
            trace.append(
                OptimizationStep(
                    round=attempt + 1,
                    ai_risk_pct=init_risk,
                    human_style_pct=round(max(0.0, 100.0 - init_risk), 1),
                    overlap_pct=init_ov,
                    cliches=init_cliches,
                    accepted=False,
                    note="rejected: structure changed",
                )
            )
            user = (
                f"{text}\n\n---\nYour previous rewrite was rejected because {problem}. "
                "Rewrite the document above again and keep all headings, lists, quotes and code exact."
            )
            continue

        candidate = out + ("\n" if text.endswith("\n") else "")
        ai_risk, ov_pct, cliche_n, matched, risk_drivers = _score_candidate(candidate, reference_texts)
        score = _rank_key(ai_risk, ov_pct, cliche_n)
        improved = best is None or score < best[0]
        note = f"rewritten by {result.usage.model}"
        if improved:
            best = (score, candidate, ai_risk, note)
        trace.append(
            OptimizationStep(
                round=attempt + 1,
                ai_risk_pct=ai_risk,
                human_style_pct=round(max(0.0, 100.0 - ai_risk), 1),
                overlap_pct=ov_pct,
                cliches=cliche_n,
                accepted=improved,
                note="new best" if improved else "kept earlier better draft",
            )
        )

        needs_paraphrase = ov_pct >= OVERLAP_TARGET_PCT and bool(matched)
        needs_style = ai_risk >= target_ai_pct or cliche_n > 0
        if not needs_paraphrase and not needs_style and best is not None:
            return ModelRewrite(best[1], f"{best[3]} (target met in {attempt + 1} pass(es))", tuple(trace))

        if attempt + 1 < max_passes:
            hints: list[str] = []
            if needs_paraphrase:
                spans = "; ".join(f'"{p}"' for p in matched)
                hints.append(f"unquoted wording still overlaps source text ({ov_pct}%): paraphrase {spans}")
            if ai_risk >= target_ai_pct:
                driver_msg = f" (top signals: {', '.join(risk_drivers)})" if risk_drivers else ""
                hints.append(
                    f"ML ensemble AI-like signal is {ai_risk}% (target < {target_ai_pct}%){driver_msg}: "
                    "sharply vary sentence lengths (mix 5-word and 25-word sentences), replace passive/hedge "
                    "constructions with active concrete verbs, and drop formulaic transitions"
                )
            if cliche_n > 0:
                left = stock_phrases(candidate)
                hints.append("remove remaining stock phrases: " + ", ".join(left[:5]))
            base_doc = best[1] if best is not None else candidate
            user = (
                f"{base_doc}\n\n---\nGood facts and structure, but {'; '.join(hints)}. "
                "Revise thoroughly while keeping every number, date, percentage, quote, "
                "citation, URL, and heading exact."
            )

    if best is not None:
        return ModelRewrite(
            best[1],
            f"{best[3]} (best of {max_passes} ML-guided passes; {best[2]:.1f}% AI-like signal)",
            tuple(trace),
        )
    return ModelRewrite(
        None,
        f"the model's rewrite was rejected ({problem}): rewritten with the built-in rules",
        tuple(trace),
    )


def model_rewrite(
    llm: LlmProvider,
    text: str,
    persona: Persona,
    reference_texts: Sequence[str] = (),
    *,
    target_ai_pct: float = AI_TARGET_PCT,
    max_passes: int = MAX_OPTIMIZATION_PASSES,
) -> ModelRewrite:
    if len(text) > MAX_DOCUMENT_MODEL_CHARS:
        return ModelRewrite(
            None, f"longer than {MAX_DOCUMENT_MODEL_CHARS:,} characters: rewritten with the built-in rules"
        )
    if len(text) <= MAX_MODEL_CHARS:
        return _rewrite_chunk(
            llm,
            text,
            persona,
            reference_texts,
            target_ai_pct=target_ai_pct,
            max_passes=max_passes,
        )

    chunks = _split_chunks(text, CHUNK_TARGET_CHARS)
    out_chunks: list[str] = []
    model_used = 0
    model_name = llm.model
    # Keep per-chunk budget crisp (2 passes) on multi-chunk papers to avoid long HTTP timeouts.
    chunk_passes = min(max_passes, 2)
    for chunk in chunks:
        if len(chunk) > MAX_MODEL_CHARS:
            out_chunks.append(chunk)
            continue
        drafted = _rewrite_chunk(
            llm,
            chunk,
            persona,
            reference_texts,
            target_ai_pct=target_ai_pct,
            max_passes=chunk_passes,
        )
        if drafted.text is not None:
            out_chunks.append(drafted.text.strip())
            model_used += 1
            if drafted.note.startswith("rewritten by "):
                model_name = drafted.note.removeprefix("rewritten by ").split(" (", 1)[0]
        else:
            out_chunks.append(chunk)

    if model_used == 0:
        return ModelRewrite(
            None, "model could not rewrite chunks within fact-lock: rewritten with the built-in rules"
        )
    joined = "\n\n".join(out_chunks) + ("\n" if text.endswith("\n") else "")
    before_risk, before_ov, before_cl, _, _ = _score_candidate(text, reference_texts)
    after_risk, after_ov, after_cl, _, _ = _score_candidate(joined, reference_texts)
    trace = (
        OptimizationStep(
            round=0,
            ai_risk_pct=before_risk,
            human_style_pct=round(max(0.0, 100.0 - before_risk), 1),
            overlap_pct=before_ov,
            cliches=before_cl,
            accepted=True,
            note="baseline",
        ),
        OptimizationStep(
            round=1,
            ai_risk_pct=after_risk,
            human_style_pct=round(max(0.0, 100.0 - after_risk), 1),
            overlap_pct=after_ov,
            cliches=after_cl,
            accepted=True,
            note=f"{model_used}/{len(chunks)} chunks optimized",
        ),
    )
    fallback_count = len(chunks) - model_used
    if fallback_count == 0:
        note = (
            f"rewritten by {model_name} ({model_used}/{len(chunks)} chunks; {after_risk:.1f}% AI-like signal)"
        )
    else:
        note = f"rewritten by {model_name} ({model_used}/{len(chunks)} chunks; {fallback_count} kept rules)"
    return ModelRewrite(joined, note, trace)
