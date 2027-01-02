"""Style studio with a language model (ADR 0029): the model rewrites prose in the chosen voice;
the result is accepted only if every fact survives and the Markdown structure is unchanged,
otherwise the model gets one correction round and then the built-in rules are used.

Documents longer than 12,000 characters are now rewritten in paragraph-aligned chunks up to
50,000 characters so long PDFs and capstone papers still get real model paraphrasing instead
of silently falling back to rules for the whole document.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.providers.llm import LlmProvider
from app.services.originality import OVERLAP_TARGET_PCT, measure_source_overlap
from app.services.style import Persona, blocks, fact_lock, stock_phrases

MAX_MODEL_CHARS = 12_000
MAX_DOCUMENT_MODEL_CHARS = 50_000
CHUNK_TARGET_CHARS = 9_000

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
- Paraphrase unquoted sentences thoroughly in natural language rather than echoing source phrasing.
- Remove templated phrasing ("In today's rapidly evolving ...", "delve into", "a testament to",
  "It is important to note that", "In conclusion,", "Not only ... but also").
- Vary sentence length: mix short sentences with longer ones.
Return only the rewritten Markdown, with no commentary and no code fences."""

_FENCE = re.compile(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", re.S)


@dataclass(frozen=True)
class ModelRewrite:
    text: str | None  # None: rejected or failed; use the rules
    note: str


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


def _rewrite_chunk(
    llm: LlmProvider,
    text: str,
    persona: Persona,
    reference_texts: Sequence[str] = (),
) -> ModelRewrite:
    system = _SYSTEM.format(voice=_VOICES[persona])
    user = text
    problem = ""
    best_valid: tuple[str, float, str] | None = None
    for attempt in range(2):
        try:
            result = llm.complete(
                system=system,
                user=user,
                json_output=False,
                max_output_tokens=min(8000, len(text) // 2 + 1500),
            )
        except Exception as exc:  # provider down or key rejected: the rules still work
            if best_valid is not None:
                return ModelRewrite(best_valid[0], best_valid[2])
            return ModelRewrite(
                None, f"model unavailable ({str(exc)[:120]}): rewritten with the built-in rules"
            )
        out = result.text.strip()
        fenced = _FENCE.match(out)
        out = fenced.group(1).strip() if fenced else out
        lock = fact_lock(text, out)
        if lock.missing:
            problem = "it changed or dropped: " + ", ".join(lock.missing[:10])
            feedback = problem
        elif _shape(out) != _shape(text):
            problem = "it changed the headings, lists, quotes or code"
            feedback = problem
        else:
            candidate = out + ("\n" if text.endswith("\n") else "")
            overlap = measure_source_overlap(candidate, reference_texts) if reference_texts else None
            overlap_pct = overlap.overlap_pct if overlap else 0.0
            note = f"rewritten by {result.usage.model}"
            if best_valid is None or overlap_pct < best_valid[1]:
                best_valid = (candidate, overlap_pct, note)
            cliches = stock_phrases(candidate)
            needs_paraphrase = (
                overlap is not None and overlap.overlap_pct >= OVERLAP_TARGET_PCT and overlap.matched_phrases
            )
            if not needs_paraphrase and not cliches:
                return ModelRewrite(candidate, note)
            if attempt == 0:
                hints: list[str] = []
                if needs_paraphrase and overlap is not None:
                    spans = "; ".join(f'"{p}"' for p in overlap.matched_phrases[:3])
                    hints.append(
                        f"unquoted wording still overlaps source text ({overlap.overlap_pct}%): "
                        f"paraphrase {spans}"
                    )
                if cliches:
                    hints.append("remove remaining stock phrases: " + ", ".join(cliches[:5]))
                user = (
                    f"{candidate}\n\n---\nGood facts and structure, but {'; '.join(hints)}. "
                    "Revise while keeping every number, quote, citation, URL, and heading exact."
                )
                continue
            return ModelRewrite(best_valid[0], best_valid[2])
        user = (
            f"{text}\n\n---\nYour previous rewrite was rejected because {feedback}. "
            "Rewrite the document above again and keep all of it exactly."
        )
    if best_valid is not None:
        return ModelRewrite(best_valid[0], best_valid[2])
    return ModelRewrite(
        None, f"the model's rewrite was rejected ({problem}): rewritten with the built-in rules"
    )


def model_rewrite(
    llm: LlmProvider,
    text: str,
    persona: Persona,
    reference_texts: Sequence[str] = (),
) -> ModelRewrite:
    if len(text) > MAX_DOCUMENT_MODEL_CHARS:
        return ModelRewrite(
            None, f"longer than {MAX_DOCUMENT_MODEL_CHARS:,} characters: rewritten with the built-in rules"
        )
    if len(text) <= MAX_MODEL_CHARS:
        return _rewrite_chunk(llm, text, persona, reference_texts)

    chunks = _split_chunks(text, CHUNK_TARGET_CHARS)
    out_chunks: list[str] = []
    model_used = 0
    model_name = llm.model
    for chunk in chunks:
        if len(chunk) > MAX_MODEL_CHARS:
            # Extremely long single paragraph without breaks: leave for rule-based pass.
            out_chunks.append(chunk)
            continue
        drafted = _rewrite_chunk(llm, chunk, persona, reference_texts)
        if drafted.text is not None:
            out_chunks.append(drafted.text.strip())
            model_used += 1
            if drafted.note.startswith("rewritten by "):
                model_name = drafted.note.removeprefix("rewritten by ")
        else:
            out_chunks.append(chunk)

    if model_used == 0:
        return ModelRewrite(
            None, "model could not rewrite chunks within fact-lock: rewritten with the built-in rules"
        )
    joined = "\n\n".join(out_chunks) + ("\n" if text.endswith("\n") else "")
    fallback_count = len(chunks) - model_used
    if fallback_count == 0:
        note = f"rewritten by {model_name} ({model_used}/{len(chunks)} chunks)"
    else:
        note = f"rewritten by {model_name} ({model_used}/{len(chunks)} chunks; {fallback_count} kept rules)"
    return ModelRewrite(joined, note)
