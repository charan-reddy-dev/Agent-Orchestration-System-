"""Originality, multi-model stylometric ML, and multi-layer plagiarism analysis.

Combines three complementary, fully explainable pure-Python techniques (zero heavy ML runtime
dependencies, safe for 512 MB containers):
1. Prose-quality sanitizer (`filter_prose_lines`): strips code blocks, algorithm pseudocode,
   bare index lines (`2: 3: 4:`), and author affiliation/email headers before stylometry so
   PDF layout noise cannot collapse sentence-length burstiness.
2. Calibrated 3-model stylometric ensemble (loads `evaluation/stylometry_benchmark.json` as
   single source of truth; 72-doc balanced multi-domain corpus, strict 5-fold stratified CV):
   - L2-regularized Logistic Regression (10 winsorized stylometric features)
   - Gaussian Naive Bayes (same 10 standardized features, variance-smoothed)
   - Multinomial Bigram Naive Bayes (sublinear log-TF lexical n-grams)
   - Soft-Voting Ensemble (0.45 LR + 0.25 GNB + 0.30 MNB)
   Also emits sentence-by-sentence AI-like prose signal scores and the % of prose words
   exceeding the flagging threshold.
3. Multi-layer plagiarism / overlap engine (quotes and `[citations]` excluded from external
   exact overlap):
   - Exact 5-gram extractive containment (`overlap_pct`)
   - TF-IDF cosine similarity (`tfidf_similarity_pct`) for paraphrased / fuzzy overlap
   - 3-gram Jaccard containment + named per-source attribution (`source_matches`)
   - Internal 4-gram self-repetition (`self_repetition_pct`)

All scores are true computed outputs of the input text — never fabricated bypass guarantees
and never presented as forensic proof of authorship.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from pathlib import Path
from typing import Any

from app.services import style

BENCHMARK_PATH = Path(__file__).resolve().parents[2] / "evaluation" / "stylometry_benchmark.json"

FEATURE_NAMES: tuple[str, ...] = (
    "sentence_length_cv",
    "vocabulary_mattr",
    "normalized_entropy",
    "hapax_ratio",
    "stock_phrases_per_1000_words",
    "opener_repetition_rate",
    "transition_density_per_1000",
    "passive_hedge_per_1000",
    "function_word_ratio",
    "punctuation_variety_per_sent",
)
FEATURE_LABELS: dict[str, str] = {
    "sentence_length_cv": "Sentence-length burstiness (CV)",
    "vocabulary_mattr": "Vocabulary diversity (MATTR-50)",
    "normalized_entropy": "Normalized word entropy",
    "hapax_ratio": "Unique-once word ratio (hapax)",
    "stock_phrases_per_1000_words": "Stock AI-cliché density (/1k words)",
    "opener_repetition_rate": "Adjacent sentence opener repetition",
    "transition_density_per_1000": "Discourse transition density (/1k words)",
    "passive_hedge_per_1000": "Passive / hedge phrasing (/1k words)",
    "function_word_ratio": "Function-word ratio",
    "punctuation_variety_per_sent": "Punctuation & contraction variety",
}

TRANSITION_MARKERS: tuple[str, ...] = (
    "moreover",
    "furthermore",
    "additionally",
    "consequently",
    "therefore",
    "thus",
    "overall",
    "ultimately",
    "specifically",
    "notably",
    "importantly",
    "significantly",
    "meanwhile",
    "subsequently",
    "hence",
    "accordingly",
    "similarly",
    "likewise",
    "nonetheless",
    "nevertheless",
)

PASSIVE_HEDGE_PATTERNS: tuple[str, ...] = (
    "is designed to",
    "are designed to",
    "was designed to",
    "is utilized",
    "are utilized",
    "can be used",
    "has been shown",
    "have been shown",
    "plays a",
    "play a",
    "was implemented",
    "were implemented",
    "was evaluated",
    "were evaluated",
    "demonstrated a",
    "provides a",
    "enables",
    "ensures",
    "facilitates",
    "leverages",
    "enhances",
    "optimizes",
    "supports",
    "fosters",
    "streamlines",
    "showcases",
    "underscores",
    "serves as",
    "stands as",
    "aims to",
)

FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "if",
        "then",
        "else",
        "when",
        "while",
        "as",
        "at",
        "by",
        "for",
        "with",
        "about",
        "against",
        "between",
        "into",
        "through",
        "during",
        "before",
        "after",
        "above",
        "below",
        "to",
        "from",
        "up",
        "down",
        "in",
        "out",
        "on",
        "off",
        "over",
        "under",
        "again",
        "further",
        "once",
        "here",
        "there",
        "all",
        "any",
        "both",
        "each",
        "few",
        "more",
        "most",
        "other",
        "some",
        "such",
        "no",
        "nor",
        "not",
        "only",
        "own",
        "same",
        "so",
        "than",
        "too",
        "very",
        "can",
        "will",
        "just",
        "should",
        "now",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "of",
        "that",
        "this",
        "these",
        "those",
        "it",
        "its",
        "which",
        "who",
    }
)

OVERLAP_TARGET_PCT = 8.0
AI_TARGET_PCT = 10.0
DEFAULT_SHINGLE_SIZE = 5
AI_SENTENCE_FLAG_PCT = 55.0

_QUOTED_SPAN = re.compile(r'["\u201c][^"\u201d\n]{1,500}["\u201d]|\[[^\]\n]{1,80}\]|https?://\S+')
_TOK = re.compile(r"[a-z0-9]+")
_NGRAM_TOK = re.compile(r"[a-z0-9']+")
_TRANSITION_RE = re.compile(r"\b(?:" + "|".join(TRANSITION_MARKERS) + r")\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_CODE_LINE_RE = re.compile(
    r"^\s*(?:const|let|var|function|async function|def |class |import |from |return |if\s*\(|for\s*\(|"
    r"algorithm\s+\d+\s*:|\d+\s*:\s*\d+\s*:|fig\.?\s*\d+\s*:|table\s*\d+\s*:)",
    re.I,
)
_BARE_NUMBERS_RE = re.compile(r"^[\d\s:,.;\-()]+$")
_AFFIL_RE = re.compile(
    r"\b(?:department of|school of|institute of technology|university|faculty of|kattankulathur)\b",
    re.I,
)
_CONTRACTIONS_RE = re.compile(r"\b[a-z]+'[a-z]+\b")


@dataclass(frozen=True, slots=True)
class FeatureContribution:
    name: str
    label: str
    value: float
    z_score: float
    weight: float
    log_odds_impact: float


@dataclass(frozen=True, slots=True)
class ModelScore:
    model_id: str
    label: str
    probability_pct: float
    cv_accuracy: float
    cv_f1: float
    cv_roc_auc: float
    cv_brier: float


@dataclass(frozen=True, slots=True)
class SentenceScore:
    index: int
    text: str
    words: int
    ai_score_pct: float
    ai_flagged: bool
    plagiarized: bool
    matched_source: str | None
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SourceMatch:
    source_label: str
    source_kind: str
    exact_overlap_pct: float
    tfidf_cosine_pct: float
    trigram_jaccard_pct: float
    longest_match_words: int
    matched_phrases: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StylometricClassification:
    uniformity_risk_pct: float
    word_count: int
    confident: bool
    model_name: str
    contributions: tuple[FeatureContribution, ...]
    ensemble_models: tuple[ModelScore, ...] = ()
    ai_flagged_pct: float = 0.0
    prose_sentences: int = 0
    non_prose_lines_skipped: int = 0
    sentence_scores: tuple[SentenceScore, ...] = ()


@dataclass(frozen=True, slots=True)
class OverlapAnalysis:
    overlap_pct: float
    self_repetition_pct: float
    shingle_size: int
    unquoted_words: int
    matched_words: int
    longest_match_words: int
    sources_compared: int
    matched_phrases: tuple[str, ...]
    flagged_sentences: tuple[int, ...]
    tfidf_similarity_pct: float = 0.0
    max_trigram_jaccard_pct: float = 0.0
    source_matches: tuple[SourceMatch, ...] = ()


@dataclass(frozen=True, slots=True)
class OriginalityAssessment:
    stylometry: StylometricClassification
    overlap: OverlapAnalysis
    overlap_target_pct: float
    meets_overlap_target: bool
    methodology: str
    ai_target_pct: float = AI_TARGET_PCT
    meets_ai_target: bool = False


@lru_cache(maxsize=1)
def _artifact() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))
    return data


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _unquoted_tokens(text: str) -> list[str]:
    cleaned = _QUOTED_SPAN.sub(" ", text)
    return _TOK.findall(cleaned.lower())


def _lexical_ngrams(text: str) -> list[str]:
    toks = _NGRAM_TOK.findall(text.lower())
    grams = list(toks)
    grams.extend(f"{toks[i]}_{toks[i + 1]}" for i in range(len(toks) - 1))
    return grams


def filter_prose_lines(text: str) -> tuple[str, int]:
    """Exclude code/pseudocode, emails, affiliation blocks, and bare numeric/caption lines
    from stylometry so PDF layout noise doesn't distort sentence-length burstiness."""
    kept: list[str] = []
    skipped = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            kept.append("")
            continue
        is_noise = (
            bool(_CODE_LINE_RE.match(line) or _BARE_NUMBERS_RE.match(line))
            or line.count("{") + line.count("}") >= 2
            or line.count(";") >= 3
            or bool(_EMAIL_RE.search(line) and (len(line) < 260 or _AFFIL_RE.search(line)))
            or bool(_AFFIL_RE.search(line) and len(style.words(line)) < 28)
        )
        if is_noise:
            skipped += 1
            continue
        kept.append(raw_line)
    cleaned = "\n".join(kept).strip()
    if not cleaned:
        return text, 0
    return cleaned, skipped


def opener_repetition_rate(sentence_texts: Sequence[str]) -> float:
    if len(sentence_texts) < 2:
        return 0.0
    openers: list[str] = []
    for sent in sentence_texts:
        tokens = [w.lower() for w in style.words(sent)]
        openers.append(" ".join(tokens[:2]) if len(tokens) >= 2 else (tokens[0] if tokens else ""))
    repeated_bi = sum(1 for a, b in pairwise(openers) if a and a == b)
    firsts = [o.split()[0] if o else "" for o in openers]
    repeated_uni = sum(1 for a, b in pairwise(firsts) if a and a == b)
    return min(1.0, (0.7 * repeated_bi + 0.3 * repeated_uni) / (len(openers) - 1))


def extract_stylometric_features(text: str, *, report: style.StyleReport | None = None) -> dict[str, float]:
    rep = report if report is not None else style.analyze(text)
    toks = [w.lower() for w in style.words(text)]
    n_tok = len(toks)
    lower = text.lower()
    if n_tok:
        counts = Counter(toks)
        hapax = sum(1 for c in counts.values() if c == 1) / n_tok
        denom = math.log2(n_tok) if n_tok > 1 else 1.0
        norm_ent = min(1.0, rep.word_entropy_bits / denom) if denom > 0 else 0.0
        fn_ratio = sum(1 for t in toks if t in FUNCTION_WORDS) / n_tok
        trans_hits = sum(counts.get(m, 0) for m in TRANSITION_MARKERS)
        trans_per_1k = 1000.0 * trans_hits / n_tok
        hedge_hits = sum(lower.count(p) for p in PASSIVE_HEDGE_PATTERNS)
        hedge_per_1k = 1000.0 * hedge_hits / n_tok
    else:
        hapax = norm_ent = fn_ratio = trans_per_1k = hedge_per_1k = 0.0
    sent_texts = [s.text for s in rep.sentence_list]
    n_sents = max(1, len(sent_texts))
    punct_hits = sum(text.count(ch) for ch in ("?", "!", ";", ":", "—", "--", "(", ")"))
    punct_hits += len(_CONTRACTIONS_RE.findall(lower))
    punct_per_sent = min(3.0, punct_hits / n_sents)
    return {
        "sentence_length_cv": round(min(0.85, max(0.0, rep.sentence_length_cv)), 4),
        "vocabulary_mattr": round(rep.vocabulary_mattr, 4),
        "normalized_entropy": round(norm_ent, 4),
        "hapax_ratio": round(hapax, 4),
        "stock_phrases_per_1000_words": round(min(180.0, rep.stock_phrases_per_1000_words), 4),
        "opener_repetition_rate": round(opener_repetition_rate(sent_texts), 4),
        "transition_density_per_1000": round(min(120.0, trans_per_1k), 4),
        "passive_hedge_per_1000": round(min(160.0, hedge_per_1k), 4),
        "function_word_ratio": round(fn_ratio, 4),
        "punctuation_variety_per_sent": round(punct_per_sent, 4),
    }


def _predict_models(
    features: dict[str, float], text: str
) -> tuple[float, float, float, float, list[FeatureContribution]]:
    art = _artifact()
    lr = art["lr"]
    gnb = art["gnb"]
    mnb = art["mnb"]
    w_ens = art["weights_ensemble"]

    # 1. L2 Logistic Regression (with z-score feature contributions)
    logit = float(lr["bias"])
    contributions: list[FeatureContribution] = []
    row: list[float] = []
    for i, name in enumerate(FEATURE_NAMES):
        val = features[name]
        row.append(val)
        z = (val - float(lr["means"][i])) / float(lr["stds"][i])
        z_bounded = max(-3.0, min(3.0, z))
        weight = float(lr["weights"][i])
        impact = weight * z_bounded
        logit += impact
        contributions.append(
            FeatureContribution(
                name=name,
                label=FEATURE_LABELS[name],
                value=round(val, 4),
                z_score=round(z_bounded, 3),
                weight=round(weight, 4),
                log_odds_impact=round(impact, 4),
            )
        )
    p_lr = _sigmoid(logit)

    # 2. Gaussian Naive Bayes (variance-smoothed, temperature-calibrated)
    llr_g = float(gnb["log_prior_odds"])
    for i, val in enumerate(row):
        pm, pv = float(gnb["pos_means"][i]), float(gnb["pos_vars"][i])
        nm, nv = float(gnb["neg_means"][i]), float(gnb["neg_vars"][i])
        lp = -0.5 * math.log(pv) - ((val - pm) ** 2) / (2.0 * pv)
        ln = -0.5 * math.log(nv) - ((val - nm) ** 2) / (2.0 * nv)
        llr_g += max(-4.0, min(4.0, lp - ln))
    p_gnb = _sigmoid(llr_g * 0.45)

    # 3. Multinomial Bigram Naive Bayes (sublinear log(1 + tf) weighting)
    vocab_llrs: dict[str, float] = mnb["vocab_llrs"]
    counts = Counter(_lexical_ngrams(text))
    llr_m = float(mnb["log_prior_odds"])
    for tok, tf in counts.items():
        if tok in vocab_llrs:
            llr_m += (1.0 + math.log(tf)) * float(vocab_llrs[tok])
    p_mnb = _sigmoid(llr_m * 0.28)

    p_ens = (
        float(w_ens["logistic_regression"]) * p_lr
        + float(w_ens["gaussian_nb"]) * p_gnb
        + float(w_ens["multinomial_nb"]) * p_mnb
    )
    return p_lr, p_gnb, p_mnb, p_ens, contributions


def _score_sentences(
    prose_report: style.StyleReport,
    *,
    flagged_overlap_map: dict[int, str],
    max_sentences: int = 120,
) -> tuple[tuple[SentenceScore, ...], float]:
    """Score each prose sentence using a 3-sentence sliding context window + local lexical cues."""
    sents = prose_report.sentence_list
    if not sents:
        return (), 0.0
    mnb_vocab: dict[str, float] = _artifact()["mnb"]["vocab_llrs"]
    # Pre-tokenize each sentence once so the 3-sentence sliding window never re-runs regexes.
    sent_ngram_counts = [Counter(_lexical_ngrams(s.text)) for s in sents]
    lengths = [s.words for s in sents]

    scores: list[SentenceScore] = []
    flagged_words = 0
    total_words = 0
    for idx, sent in enumerate(sents):
        s_text = sent.text.strip()
        w_count = max(1, sent.words)
        lower = s_text.lower()
        reasons: list[str] = []

        # Local lexical MNB score on centered 3-sentence window for stable short-sentence estimates.
        win_start, win_end = max(0, idx - 1), min(len(sents), idx + 2)
        g_counts: Counter[str] = Counter()
        for w_idx in range(win_start, win_end):
            g_counts.update(sent_ngram_counts[w_idx])
        mnb_llr = sum(
            (1.0 + math.log(tf)) * float(mnb_vocab[t]) for t, tf in g_counts.items() if t in mnb_vocab
        )
        # Mild weight so individual sentences don't saturate to 0/100 from one phrase.
        logit = 0.22 * mnb_llr - 0.65

        if sent.phrases:
            logit += min(2.4, 1.05 * len(sent.phrases))
            reasons.append(f"cliché: {sent.phrases[0]}")
        trans = _TRANSITION_RE.findall(lower)
        if trans:
            logit += min(1.2, 0.55 * len(trans))
            reasons.append(f"transition: {trans[0]}")
        hedges = [p for p in PASSIVE_HEDGE_PATTERNS if p in lower]
        if hedges:
            logit += min(1.5, 0.55 * len(hedges))
            reasons.append(f"passive/hedge: {hedges[0]}")

        win_lens = lengths[win_start:win_end]
        if len(win_lens) >= 3:
            mean_l = sum(win_lens) / len(win_lens)
            if mean_l >= 12:
                std_l = math.sqrt(sum((x - mean_l) ** 2 for x in win_lens) / len(win_lens))
                win_cv = std_l / mean_l
                if win_cv < 0.22:
                    logit += 0.65
                    reasons.append("uniform cadence")
                elif win_cv > 0.55:
                    logit -= 0.55

        if "?" in s_text or _CONTRACTIONS_RE.search(lower):
            logit -= 0.75
        if re.search(r"\b\d+(?:\.\d+)?%?\b", s_text) and ("—" in s_text or ":" in s_text or ";" in s_text):
            logit -= 0.25

        score_pct = round(_sigmoid(logit) * 100.0, 1)
        is_ai = sent.words >= 7 and score_pct >= AI_SENTENCE_FLAG_PCT
        matched_src = flagged_overlap_map.get(idx)
        is_plag = matched_src is not None
        if sent.words >= 5:
            total_words += w_count
            if is_ai:
                flagged_words += w_count
        if not reasons:
            reasons.append("lexical phrasing pattern" if is_ai else "varied phrasing")
        if len(scores) < max_sentences:
            scores.append(
                SentenceScore(
                    index=idx,
                    text=s_text,
                    words=sent.words,
                    ai_score_pct=score_pct,
                    ai_flagged=is_ai,
                    plagiarized=is_plag,
                    matched_source=matched_src,
                    reasons=tuple(reasons[:3]),
                )
            )
    ai_flagged_pct = round(100.0 * flagged_words / total_words, 1) if total_words else 0.0
    return tuple(scores), ai_flagged_pct


def classify_stylometry(
    text: str,
    *,
    report: style.StyleReport | None = None,
    flagged_overlap_map: dict[int, str] | None = None,
    include_sentences: bool = True,
) -> StylometricClassification:
    cleaned_prose, skipped_lines = filter_prose_lines(text)
    if skipped_lines > 0 or report is None:
        prose_report = style.analyze(cleaned_prose)
        scoring_text = cleaned_prose
    else:
        prose_report = report
        scoring_text = text

    raw_words = style.words(scoring_text)
    features = extract_stylometric_features(scoring_text, report=prose_report)
    p_lr, p_gnb, p_mnb, p_ens, contributions = _predict_models(features, scoring_text)

    cv = _artifact()["cv_metrics"]
    ensemble_models = (
        ModelScore(
            model_id="ensemble",
            label="Soft-Voting Ensemble (LR + GNB + MNB)",
            probability_pct=round(p_ens * 100.0, 1),
            cv_accuracy=round(float(cv["ensemble"]["accuracy"]) * 100.0, 1),
            cv_f1=round(float(cv["ensemble"]["f1"]) * 100.0, 1),
            cv_roc_auc=round(float(cv["ensemble"]["roc_auc"]), 4),
            cv_brier=round(float(cv["ensemble"]["brier"]), 4),
        ),
        ModelScore(
            model_id="logistic_regression",
            label="L2 Logistic Regression (10 features)",
            probability_pct=round(p_lr * 100.0, 1),
            cv_accuracy=round(float(cv["logistic_regression"]["accuracy"]) * 100.0, 1),
            cv_f1=round(float(cv["logistic_regression"]["f1"]) * 100.0, 1),
            cv_roc_auc=round(float(cv["logistic_regression"]["roc_auc"]), 4),
            cv_brier=round(float(cv["logistic_regression"]["brier"]), 4),
        ),
        ModelScore(
            model_id="gaussian_nb",
            label="Gaussian Naive Bayes (10 features)",
            probability_pct=round(p_gnb * 100.0, 1),
            cv_accuracy=round(float(cv["gaussian_nb"]["accuracy"]) * 100.0, 1),
            cv_f1=round(float(cv["gaussian_nb"]["f1"]) * 100.0, 1),
            cv_roc_auc=round(float(cv["gaussian_nb"]["roc_auc"]), 4),
            cv_brier=round(float(cv["gaussian_nb"]["brier"]), 4),
        ),
        ModelScore(
            model_id="multinomial_nb",
            label="Multinomial Bigram Naive Bayes",
            probability_pct=round(p_mnb * 100.0, 1),
            cv_accuracy=round(float(cv["multinomial_nb"]["accuracy"]) * 100.0, 1),
            cv_f1=round(float(cv["multinomial_nb"]["f1"]) * 100.0, 1),
            cv_roc_auc=round(float(cv["multinomial_nb"]["roc_auc"]), 4),
            cv_brier=round(float(cv["multinomial_nb"]["brier"]), 4),
        ),
    )
    if include_sentences:
        sent_scores, ai_flagged_pct = _score_sentences(
            prose_report,
            flagged_overlap_map=flagged_overlap_map or {},
        )
    else:
        sent_scores, ai_flagged_pct = (), 0.0

    return StylometricClassification(
        uniformity_risk_pct=round(p_ens * 100.0, 1),
        word_count=len(raw_words),
        confident=len(raw_words) >= 20,
        model_name="Calibrated 3-Model Ensemble (LR + Gaussian NB + Bigram MNB)",
        contributions=tuple(contributions),
        ensemble_models=ensemble_models,
        ai_flagged_pct=ai_flagged_pct,
        prose_sentences=prose_report.sentences,
        non_prose_lines_skipped=skipped_lines,
        sentence_scores=sent_scores,
    )


def _shingles(tokens: Sequence[str], k: int) -> set[tuple[str, ...]]:
    if len(tokens) < k:
        return set()
    return {tuple(tokens[i : i + k]) for i in range(len(tokens) - k + 1)}


def _covered_spans(tokens: Sequence[str], ref_shingles: set[tuple[str, ...]], k: int) -> list[bool]:
    covered = [False] * len(tokens)
    if len(tokens) < k or not ref_shingles:
        return covered
    for i in range(len(tokens) - k + 1):
        if tuple(tokens[i : i + k]) in ref_shingles:
            for j in range(i, i + k):
                covered[j] = True
    return covered


def _longest_run_and_phrases(
    tokens: Sequence[str], covered: Sequence[bool], max_phrases: int = 5
) -> tuple[int, tuple[str, ...]]:
    longest = 0
    phrases: list[str] = []
    seen: set[str] = set()
    start: int | None = None
    for idx, hit in enumerate(covered):
        if hit and start is None:
            start = idx
        elif not hit and start is not None:
            span_len = idx - start
            longest = max(longest, span_len)
            phrase = " ".join(tokens[start:idx])
            if phrase not in seen:
                seen.add(phrase)
                phrases.append(phrase)
            start = None
    if start is not None:
        span_len = len(tokens) - start
        longest = max(longest, span_len)
        phrase = " ".join(tokens[start:])
        if phrase not in seen:
            phrases.append(phrase)
    phrases.sort(key=len, reverse=True)
    return longest, tuple(phrases[:max_phrases])


def _tfidf_cosine_pct(target_counts: Counter[str], ref_counts: Counter[str], idf: dict[str, float]) -> float:
    if not target_counts or not ref_counts:
        return 0.0
    common = set(target_counts) & set(ref_counts)
    if not common:
        return 0.0
    dot = 0.0
    for term in common:
        w = idf.get(term, 1.0)
        dot += (1.0 + math.log(target_counts[term])) * w * (1.0 + math.log(ref_counts[term])) * w
    norm_t = math.sqrt(sum(((1.0 + math.log(tf)) * idf.get(t, 1.0)) ** 2 for t, tf in target_counts.items()))
    norm_r = math.sqrt(sum(((1.0 + math.log(tf)) * idf.get(t, 1.0)) ** 2 for t, tf in ref_counts.items()))
    if norm_t == 0.0 or norm_r == 0.0:
        return 0.0
    return round(min(100.0, 100.0 * dot / (norm_t * norm_r)), 1)


def _self_repetition_pct(sentence_texts: Sequence[str], k: int = 4) -> float:
    sent_tokens = [_unquoted_tokens(s) for s in sentence_texts]
    total = sum(len(t) for t in sent_tokens)
    if total < k * 2:
        return 0.0
    shingle_to_sents: dict[tuple[str, ...], set[int]] = {}
    for s_idx, toks in enumerate(sent_tokens):
        for sh in _shingles(toks, k):
            shingle_to_sents.setdefault(sh, set()).add(s_idx)
    repeated_shingles = {sh for sh, idxs in shingle_to_sents.items() if len(idxs) > 1}
    if not repeated_shingles:
        return 0.0
    covered_total = 0
    for toks in sent_tokens:
        covered_total += sum(_covered_spans(toks, repeated_shingles, k))
    return round(100.0 * covered_total / total, 1)


def measure_named_source_overlap(
    text: str,
    named_sources: Sequence[tuple[str, str, str]],
    *,
    shingle_size: int = DEFAULT_SHINGLE_SIZE,
    report: style.StyleReport | None = None,
) -> tuple[OverlapAnalysis, dict[int, str]]:
    """Compare unquoted prose against labeled `(label, kind, body)` sources with exact 5-grams,
    3-gram Jaccard containment, and TF-IDF cosine similarity."""
    tokens = _unquoted_tokens(text)
    rep = report if report is not None else style.analyze(text)
    sent_texts = [s.text for s in rep.sentence_list]
    self_rep = _self_repetition_pct(sent_texts, k=max(4, shingle_size - 1))

    sources = [(lbl, kind, body) for lbl, kind, body in named_sources if body and body.strip()]
    if not sources or len(tokens) < shingle_size:
        return (
            OverlapAnalysis(
                overlap_pct=0.0,
                self_repetition_pct=self_rep,
                shingle_size=shingle_size,
                unquoted_words=len(tokens),
                matched_words=0,
                longest_match_words=0,
                sources_compared=len(sources),
                matched_phrases=(),
                flagged_sentences=(),
                tfidf_similarity_pct=0.0,
                max_trigram_jaccard_pct=0.0,
                source_matches=(),
            ),
            {},
        )

    target_shingles = _shingles(tokens, shingle_size)
    target_trigrams = _shingles(tokens, 3)
    target_content_counts = Counter(t for t in tokens if t not in FUNCTION_WORDS and len(t) > 2)

    ref_token_lists: list[list[str]] = []
    ref_doc_counts: list[Counter[str]] = []
    df: Counter[str] = Counter(target_content_counts.keys())
    for _, _, body in sources:
        r_toks = _TOK.findall(body.lower())
        ref_token_lists.append(r_toks)
        rc = Counter(t for t in r_toks if t not in FUNCTION_WORDS and len(t) > 2)
        ref_doc_counts.append(rc)
        df.update(rc.keys())

    n_docs = len(sources) + 1
    idf = {term: math.log((1.0 + n_docs) / (1.0 + count)) + 1.0 for term, count in df.items()}

    global_matched_shingles: set[tuple[str, ...]] = set()
    shingle_owner: dict[tuple[str, ...], str] = {}
    source_matches: list[SourceMatch] = []
    max_cosine = 0.0
    max_jaccard = 0.0

    for (label, kind, _), r_toks, rc in zip(sources, ref_token_lists, ref_doc_counts, strict=True):
        src_matched: set[tuple[str, ...]] = set()
        if len(r_toks) >= shingle_size:
            for i in range(len(r_toks) - shingle_size + 1):
                sh = tuple(r_toks[i : i + shingle_size])
                if sh in target_shingles:
                    src_matched.add(sh)
                    global_matched_shingles.add(sh)
                    shingle_owner.setdefault(sh, label)
        if src_matched:
            src_cov = _covered_spans(tokens, src_matched, shingle_size)
            src_matched_words = sum(src_cov)
            src_exact_pct = round(100.0 * src_matched_words / len(tokens), 1)
            src_longest, src_phrases = _longest_run_and_phrases(tokens, src_cov, max_phrases=3)
        else:
            src_exact_pct = 0.0
            src_longest = 0
            src_phrases = ()

        cosine_pct = _tfidf_cosine_pct(target_content_counts, rc, idf)
        max_cosine = max(max_cosine, cosine_pct)

        if target_trigrams and len(r_toks) >= 3:
            r_tri = _shingles(r_toks, 3)
            union = len(target_trigrams | r_tri)
            jaccard = round(100.0 * len(target_trigrams & r_tri) / union, 1) if union else 0.0
        else:
            jaccard = 0.0
        max_jaccard = max(max_jaccard, jaccard)

        if src_exact_pct > 0.0 or cosine_pct >= 12.0 or jaccard >= 5.0:
            source_matches.append(
                SourceMatch(
                    source_label=label,
                    source_kind=kind,
                    exact_overlap_pct=src_exact_pct,
                    tfidf_cosine_pct=cosine_pct,
                    trigram_jaccard_pct=jaccard,
                    longest_match_words=src_longest,
                    matched_phrases=src_phrases,
                )
            )

    source_matches.sort(key=lambda m: (m.exact_overlap_pct, m.tfidf_cosine_pct), reverse=True)
    covered = _covered_spans(tokens, global_matched_shingles, shingle_size)
    matched_count = sum(covered)
    longest, phrases = _longest_run_and_phrases(tokens, covered)

    flagged: list[int] = []
    flagged_map: dict[int, str] = {}
    if global_matched_shingles:
        for idx, sent in enumerate(sent_texts):
            s_toks = _unquoted_tokens(sent)
            for sh in _shingles(s_toks, shingle_size):
                if sh in global_matched_shingles:
                    flagged.append(idx)
                    flagged_map[idx] = shingle_owner[sh]
                    break

    pct = round(100.0 * matched_count / len(tokens), 1) if tokens else 0.0
    return (
        OverlapAnalysis(
            overlap_pct=pct,
            self_repetition_pct=self_rep,
            shingle_size=shingle_size,
            unquoted_words=len(tokens),
            matched_words=matched_count,
            longest_match_words=longest,
            sources_compared=len(sources),
            matched_phrases=phrases,
            flagged_sentences=tuple(flagged),
            tfidf_similarity_pct=round(max_cosine, 1),
            max_trigram_jaccard_pct=round(max_jaccard, 1),
            source_matches=tuple(source_matches[:10]),
        ),
        flagged_map,
    )


def measure_source_overlap(
    text: str,
    reference_texts: Sequence[str] = (),
    *,
    shingle_size: int = DEFAULT_SHINGLE_SIZE,
    report: style.StyleReport | None = None,
) -> OverlapAnalysis:
    named = [(f"Source {i}", "reference", ref) for i, ref in enumerate(reference_texts, 1)]
    overlap, _ = measure_named_source_overlap(text, named, shingle_size=shingle_size, report=report)
    return overlap


def _build_assessment(
    text: str,
    named_sources: Sequence[tuple[str, str, str]],
    *,
    overlap_target_pct: float = OVERLAP_TARGET_PCT,
    report: style.StyleReport | None = None,
) -> OriginalityAssessment:
    rep = report if report is not None else style.analyze(text)
    overlap, flagged_map = measure_named_source_overlap(text, named_sources, report=rep)
    stylometry = classify_stylometry(text, report=rep, flagged_overlap_map=flagged_map)
    cv_ens = _artifact()["cv_metrics"]["ensemble"]
    return OriginalityAssessment(
        stylometry=stylometry,
        overlap=overlap,
        overlap_target_pct=overlap_target_pct,
        meets_overlap_target=overlap.overlap_pct < overlap_target_pct,
        methodology=(
            f"Calibrated 3-model ensemble (L2 LR + Gaussian NB + Bigram MNB, 10 features, "
            f"72-doc 5-fold CV ROC-AUC {float(cv_ens['roc_auc']):.3f}, F1 {float(cv_ens['f1']):.3f}) + "
            "unquoted 5-gram extractive overlap & TF-IDF cosine paraphrase similarity"
        ),
        ai_target_pct=AI_TARGET_PCT,
        meets_ai_target=stylometry.uniformity_risk_pct < AI_TARGET_PCT,
    )


def analyze_document(
    text: str,
    named_sources: Sequence[tuple[str, str, str]] = (),
    *,
    overlap_target_pct: float = OVERLAP_TARGET_PCT,
    report: style.StyleReport | None = None,
) -> OriginalityAssessment:
    return _build_assessment(text, named_sources, overlap_target_pct=overlap_target_pct, report=report)


def analyze_originality(
    text: str,
    reference_texts: Sequence[str] = (),
    *,
    overlap_target_pct: float = OVERLAP_TARGET_PCT,
    report: style.StyleReport | None = None,
) -> OriginalityAssessment:
    named = [(f"Source {i}", "reference", ref) for i, ref in enumerate(reference_texts, 1)]
    return _build_assessment(text, named, overlap_target_pct=overlap_target_pct, report=report)
