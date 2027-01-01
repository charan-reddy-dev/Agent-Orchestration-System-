"""Deterministic claim-support checks (FR-07). They run on every draft, in fake and LLM mode,
before and alongside the model reviewer: cheap, explainable, and impossible to talk out of.

- Numeric fidelity: every number stated in a fact must literally appear in a cited passage.
- Lexical support: a fact must share meaningful words with its cited passages.
These catch fabricated figures and obviously mis-cited claims; semantic support beyond that
is the model reviewer's and the human reviewer's job.
"""

import re

from app.agents.base import EvidenceView
from app.contracts import ReviewFinding, WriterOutput

_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
_WORD = re.compile(r"[a-z][a-z0-9-]{3,}")
_STOP = frozenset(
    [
        "about",
        "above",
        "after",
        "again",
        "also",
        "among",
        "another",
        "based",
        "because",
        "been",
        "before",
        "being",
        "between",
        "both",
        "could",
        "does",
        "each",
        "from",
        "have",
        "into",
        "more",
        "most",
        "other",
        "over",
        "same",
        "should",
        "some",
        "such",
        "than",
        "that",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "under",
        "very",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "with",
        "within",
        "would",
        "your",
        "documents",
        "point",
        "source",
        "sources",
    ]
)
MIN_CONTENT_WORDS = 4
MIN_OVERLAP = 0.2


def numbers(text: str) -> set[str]:
    return {m.replace(",", "").rstrip(".") for m in _NUMBER.findall(text)}


def content_words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def deterministic_findings(draft: WriterOutput, evidence: dict[str, EvidenceView]) -> list[ReviewFinding]:
    findings: list[ReviewFinding] = []
    ev_numbers: dict[str, set[str]] = {}
    ev_words: dict[str, set[str]] = {}
    for section in draft.sections:
        for claim in section.claims:
            if claim.kind != "fact":
                continue
            cited_nums: set[str] = set()
            cited_words: set[str] = set()
            for e in claim.evidence_ids:
                item = evidence.get(e)
                if item is None:
                    continue
                nums_e = ev_numbers.get(e)
                if nums_e is None:
                    text_e = f"{item.title or ''} {item.text}"
                    nums_e = numbers(text_e)
                    ev_numbers[e] = nums_e
                    ev_words[e] = content_words(text_e)
                cited_nums |= nums_e
                cited_words |= ev_words[e]
            missing_numbers = sorted(numbers(claim.text) - cited_nums)
            if missing_numbers:
                findings.append(
                    ReviewFinding(
                        finding_id=f"d-num-{claim.claim_id}"[:64],
                        severity="blocker",
                        category="unsupported_claim",
                        claim_ids=[claim.claim_id],
                        evidence_ids=list(claim.evidence_ids),
                        requested_action=(
                            f"The figure(s) {', '.join(missing_numbers[:5])} in claim {claim.claim_id} "
                            "do not appear in its cited passages. Cite a passage that states them or "
                            "remove them."
                        )[:500],
                    )
                )
                continue
            words = content_words(claim.text)
            if len(words) >= MIN_CONTENT_WORDS:
                overlap = len(words & cited_words) / len(words)
                if overlap < MIN_OVERLAP:
                    findings.append(
                        ReviewFinding(
                            finding_id=f"d-sup-{claim.claim_id}"[:64],
                            severity="major",
                            category="unsupported_claim",
                            claim_ids=[claim.claim_id],
                            evidence_ids=list(claim.evidence_ids),
                            requested_action=(
                                f"Claim {claim.claim_id} shares little with its cited passages; "
                                "verify support, re-cite, or restate it as an inference or unknown."
                            ),
                        )
                    )
    return findings
