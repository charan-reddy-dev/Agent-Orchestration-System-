"""Regression tests for CPU, memory, and complexity optimizations (chunking, style, originality, exports)."""

import time

from app.services import originality, style
from app.tools import chunking


def test_chunking_unwrapped_line_scales_linearly() -> None:
    text = " ".join(f"Distributed consensus node {i} committed entry {i * 3}." for i in range(1800))
    assert len(text) > 90_000
    t0 = time.perf_counter()
    passages = chunking.split_passages(text, limit=8)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(passages) == 8
    assert elapsed_ms < 500.0, f"split_passages regressed to {elapsed_ms:.1f} ms"


def test_style_sentences_and_rewrite_handle_large_inputs_fast_and_preserve_facts() -> None:
    one_para = " ".join(
        f'Operators recorded "{i} nodes online" [{i % 9 + 1}] with latency {i % 40 + 5} ms.'
        for i in range(800)
    )
    t0 = time.perf_counter()
    sents = style.sentences(one_para)
    sent_ms = (time.perf_counter() - t0) * 1000.0
    assert len(sents) == 800
    assert sent_ms < 500.0, f"style.sentences regressed to {sent_ms:.1f} ms"

    uniform = "\n\n".join(
        f"In today's rapidly evolving landscape, team {i} monitors 42 nodes across regional clusters "
        "cleanly, and operators verify backups reliably."
        for i in range(120)
    )
    t1 = time.perf_counter()
    res = style.rewrite(uniform, "journalist")
    rw_ms = (time.perf_counter() - t1) * 1000.0
    lock = style.fact_lock(uniform, res.text)
    assert lock.preserved == lock.total
    assert rw_ms < 1500.0, f"style.rewrite regressed to {rw_ms:.1f} ms"


def test_originality_inverted_probe_matches_exact_overlap_and_accepts_cached_report() -> None:
    source = (
        "PgBouncer transaction poolers reject named server-side prepared statements unless client drivers "
        "set prepare_threshold to zero before opening pooled sessions."
    )
    candidate = (
        "PgBouncer transaction poolers reject named server-side prepared statements during bursts. "
        'Operators note "set prepare_threshold to zero" [1] before failover drills on 12 nodes.'
    )
    rep = style.analyze(candidate)
    direct = originality.analyze_originality(candidate, [source, "unrelated passage alpha beta gamma delta"])
    cached = originality.analyze_originality(
        candidate, [source, "unrelated passage alpha beta gamma delta"], report=rep
    )
    assert cached == direct
    assert cached.overlap.overlap_pct == 47.4
    assert cached.overlap.longest_match_words >= 8
    assert cached.overlap.flagged_sentences == (0,)
