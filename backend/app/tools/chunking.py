"""Passage chunking shared by web evidence and uploads (ADR 0031).

Passages end on a paragraph, line or sentence boundary, never mid-word or mid-sentence, so
every cited passage reads as complete text. A single sentence longer than the hard limit is
the only thing ever split inside, at a word boundary.
"""

import re

PASSAGE_TARGET_CHARS = 1600
PASSAGE_MAX_CHARS = 2000
MAX_PASSAGES_PER_SOURCE = 8

# A sentence ends at . ! ? (optionally followed by a closing quote or bracket) and whitespace,
# unless the period belongs to a common abbreviation or an initial.
_BOUNDARY = re.compile(r"(?<=[.!?])([\"'\u201d\u2019)\]]*)\s+")
_ABBREVIATION = re.compile(
    r"(?:\b(?:e\.g|i\.e|etc|vs|Dr|Mr|Ms|Mrs|Prof|Inc|Ltd|No|Fig|al|approx)|\b[A-Z])\.$"
)


def normalise(text: str) -> str:
    """Unify line endings, drop trailing spaces and soft hyphens, re-join words hyphenated
    across a line break, and collapse runs of blank lines and spaces."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00ad", "").replace("\u00a0", " ")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def sentences(text: str) -> list[str]:
    out: list[str] = []
    start = 0
    for match in _BOUNDARY.finditer(text):
        # Bound tail check so unwrapped multi-100KB lines stay O(N) instead of O(N^2).
        tail_start = max(0, match.start() - 32)
        if _ABBREVIATION.search(text[tail_start : match.start()].rstrip("\"'\u201d\u2019)]")):
            continue
        out.append(text[start : match.start() + len(match.group(1))].strip())
        start = match.end()
    if text[start:].strip():
        out.append(text[start:].strip())
    return [s for s in out if s]


def _split_long(sentence: str) -> list[str]:
    """Only for a single sentence longer than PASSAGE_MAX_CHARS: cut at word boundaries."""
    n = len(sentence)
    if n <= PASSAGE_MAX_CHARS:
        return [sentence] if sentence else []
    parts: list[str] = []
    pos = 0
    end_limit = n
    trimmed_tail = False
    half = PASSAGE_MAX_CHARS // 2
    while end_limit - pos > PASSAGE_MAX_CHARS:
        cut = sentence.rfind(" ", pos, pos + PASSAGE_MAX_CHARS)
        cut = cut if cut > pos + half else pos + PASSAGE_MAX_CHARS
        parts.append(sentence[pos:cut].strip())
        pos = cut
        while pos < end_limit and sentence[pos].isspace():
            pos += 1
        if not trimmed_tail:
            while end_limit > pos and sentence[end_limit - 1].isspace():
                end_limit -= 1
            trimmed_tail = True
    if pos < end_limit:
        parts.append(sentence[pos:end_limit])
    return parts


def _units(text: str) -> list[tuple[str, str]]:
    """(separator before it, unit): lines within paragraphs; an over-long line becomes its
    sentences, and only an over-long single sentence is cut at word boundaries."""
    units: list[tuple[str, str]] = []
    for p_index, paragraph in enumerate(text.split("\n\n")):
        lines = [line.strip() for line in paragraph.split("\n") if line.strip()]
        for l_index, line in enumerate(lines):
            separator = ("\n" if l_index else "\n\n") if (p_index or l_index) else ""
            pieces = [line] if len(line) <= PASSAGE_TARGET_CHARS else sentences(line)
            pieces = [part for piece in pieces for part in _split_long(piece)]
            for s_index, piece in enumerate(pieces):
                units.append((separator if s_index == 0 else " ", piece))
    return units


def split_passages(text: str, *, limit: int | None = MAX_PASSAGES_PER_SOURCE) -> list[str]:
    """Pack whole paragraphs, lines and sentences into passages of about PASSAGE_TARGET_CHARS
    (at most PASSAGE_MAX_CHARS) so each passage is a complete, citable unit."""
    passages: list[str] = []
    current = ""
    normalised = normalise(text)
    for p_index, paragraph in enumerate(normalised.split("\n\n")):
        lines = [line.strip() for line in paragraph.split("\n") if line.strip()]
        for l_index, line in enumerate(lines):
            separator = ("\n" if l_index else "\n\n") if (p_index or l_index) else ""
            pieces = [line] if len(line) <= PASSAGE_TARGET_CHARS else sentences(line)
            for s_index, raw_piece in enumerate(pieces):
                for part_index, unit in enumerate(_split_long(raw_piece)):
                    sep = separator if (s_index == 0 and part_index == 0) else " "
                    if current and len(current) + len(sep) + len(unit) > PASSAGE_TARGET_CHARS:
                        passages.append(current)
                        if limit is not None and len(passages) >= limit:
                            return passages
                        current = unit
                    else:
                        current = f"{current}{sep}{unit}" if current else unit
    if current:
        passages.append(current)
    return passages if limit is None else passages[:limit]


def _clip_sentences(text: str, limit: int, *, is_prefix: bool) -> tuple[str, bool]:
    kept = ""
    start = 0
    for match in _BOUNDARY.finditer(text):
        tail_start = max(0, match.start() - 32)
        if _ABBREVIATION.search(text[tail_start : match.start()].rstrip("\"'\u201d\u2019)]")):
            continue
        piece = text[start : match.start() + len(match.group(1))].strip()
        start = match.end()
        if not piece:
            continue
        if len(kept) + len(piece) + 1 > limit:
            return kept, True
        kept = f"{kept} {piece}" if kept else piece
    tail = text[start:].strip()
    if not tail:
        return kept, not is_prefix
    if is_prefix:
        # When scanning a prefix slice, only conclude early if even the incomplete tail overflows.
        if len(kept) + len(tail) + 1 > limit:
            return kept, True
        return kept, False
    if len(kept) + len(tail) + 1 <= limit:
        return (f"{kept} {tail}" if kept else tail), True
    return kept, True


def clip(text: str, limit: int = PASSAGE_MAX_CHARS) -> str:
    """Whole sentences up to `limit` characters (a passage stored before sentence-aware
    chunking may be longer); never ends mid-word."""
    if len(text) <= limit:
        return text
    window_end = limit + 64
    if window_end < len(text):
        kept, decided = _clip_sentences(text[:window_end], limit, is_prefix=True)
        if not decided:
            kept, _ = _clip_sentences(text, limit, is_prefix=False)
    else:
        kept, _ = _clip_sentences(text, limit, is_prefix=False)
    if kept:
        return kept
    sample = text[: PASSAGE_MAX_CHARS + 1] if len(text) > PASSAGE_MAX_CHARS else text
    return _split_long(sample)[0]
