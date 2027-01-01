"""Regression tests for SSL/client reuse, lazy imports, ReDoS guard, and O(N) CPU fixes."""

from __future__ import annotations

import gc
import itertools
import os
import re
import ssl
import subprocess
import sys
import threading
import time
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.observability import logging as obs_logging
from app.providers import gemini, open_search, tavily
from app.services import style
from app.tools import chunking, fetcher


def _reference_split_long(sentence: str) -> list[str]:
    parts: list[str] = []
    limit = chunking.PASSAGE_MAX_CHARS
    while len(sentence) > limit:
        cut = sentence.rfind(" ", 0, limit)
        cut = cut if cut > limit // 2 else limit
        parts.append(sentence[:cut].strip())
        sentence = sentence[cut:].strip()
    return [*parts, sentence] if sentence else parts


def _reference_clip(text: str, limit: int = chunking.PASSAGE_MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    kept = ""
    for sentence in chunking.sentences(text):
        if len(kept) + len(sentence) + 1 > limit:
            break
        kept = f"{kept} {sentence}" if kept else sentence
    return kept or _reference_split_long(text)[0]


def test_shared_ssl_context_and_no_double_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx1 = fetcher.get_ssl_context()
    ctx2 = fetcher.get_ssl_context()
    assert ctx1 is ctx2
    assert ctx1.check_hostname is True
    assert ctx1.verify_mode == ssl.CERT_REQUIRED
    assert ctx1.minimum_version >= ssl.TLSVersion.TLSv1_2

    monkeypatch.setenv("SSL_CERT_FILE", "/nonexistent/custom-ca.pem")
    assert fetcher.shared_ssl_context(trust_env=False) is ctx1

    def forbid_super_init(self: Any, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("_PinnedTransport must not call httpx.HTTPTransport.__init__")

    monkeypatch.setattr(httpx.HTTPTransport, "__init__", forbid_super_init)
    safe = fetcher.SafeFetcher()
    try:
        transport = safe._client._transport
        assert isinstance(transport, fetcher._PinnedTransport)
        assert transport._pool._ssl_context is ctx1
    finally:
        safe.close()


def test_provider_shared_clients_reuse_pool_block_cookies_and_preserve_timeouts() -> None:
    monkeypatch_ctx = fetcher.get_ssl_context()
    g1 = gemini.GeminiLlm("k1", "gemini-4-hydrogen", timeout_seconds=123.0)
    g2 = gemini.GeminiLlm("k2", "gemini-4-hydrogen", timeout_seconds=45.0)
    assert g1._client is g2._client
    assert g1._client._transport._pool._ssl_context is monkeypatch_ctx  # type: ignore[union-attr]
    routed = g1.with_role("research")
    assert routed._client is g1._client and routed._pass_timeout is True

    o1 = open_search.OpenWebSearch(timeout_seconds=11.0)
    o2 = open_search.OpenWebSearch(timeout_seconds=22.0)
    assert o1._client is o2._client
    assert o1._client._transport._pool._ssl_context is monkeypatch_ctx  # type: ignore[union-attr]

    t1 = tavily.TavilySearch(SecretStr("tvly-1"), timeout=15.0)
    t2 = tavily.TavilySearch(SecretStr("tvly-2"), timeout=30.0)
    assert t1._http is t2._http
    assert t1._http._transport._pool._ssl_context is monkeypatch_ctx  # type: ignore[union-attr]

    # Shared clients refuse Set-Cookie headers so state never leaks across keys/workspaces.
    for client in (g1._client, o1._client, t1._http):
        req = httpx.Request("GET", "https://example.com/")
        resp = httpx.Response(200, headers={"Set-Cookie": "sid=secret; Path=/"}, request=req)
        client.cookies.extract_cookies(resp)
        assert len(client.cookies) == 0

    # Custom injected clients keep their own timeout handling.
    seen_extensions: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_extensions.append(dict(request.extensions))
        return httpx.Response(
            200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}]}
        )

    custom_client = httpx.Client(timeout=7.5, transport=httpx.MockTransport(handler))
    custom_llm = gemini.GeminiLlm("k", "gemini-4-hydrogen", timeout_seconds=180.0, client=custom_client)
    assert custom_llm._client is custom_client and custom_llm._pass_timeout is False
    assert custom_llm.with_role("research")._pass_timeout is False
    custom_llm.complete(system="S", user="U", json_output=False, max_output_tokens=10)
    assert seen_extensions[0]["timeout"]["read"] == 7.5


def test_gemini_slots_weakref_reclaims_idle_keys_and_bounds_concurrency() -> None:
    gc.collect()
    for i in range(10_000):
        with gemini._slot(f"rotating-key-{i}"):
            pass
    gc.collect()
    assert len(gemini._SLOTS) == 0

    active = 0
    peak = 0
    lock = threading.Lock()
    barrier = threading.Barrier(6)

    def worker() -> None:
        nonlocal active, peak
        barrier.wait()
        slot = gemini._slot("shared-burst-key")
        with slot:
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.03)
            with lock:
                active -= 1

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    gc.collect()
    assert peak == gemini.MAX_CONCURRENT_PER_KEY
    assert len(gemini._SLOTS) == 0


def test_app_main_import_skips_openai_when_fake_mode() -> None:
    env = os.environ.copy()
    env["AOS_AGENT_MODE"] = "fake"
    env["AOS_SEARCH_PROVIDER"] = "fake"
    proc = subprocess.run(
        [sys.executable, "-c", "import sys, app.main; assert 'openai' not in sys.modules"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_openai_compatible_llm_lazy_exception_handling() -> None:
    code = (
        "import sys\n"
        "from types import SimpleNamespace\n"
        "from app.config import Settings\n"
        "from app.providers.llm import OpenAICompatibleLlm\n"
        "class FakeCompletions:\n"
        "    def create(self, **kw):\n"
        "        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='hi'))],"
        " model='m', usage=SimpleNamespace(prompt_tokens=1, completion_tokens=2))\n"
        "class BoomCompletions:\n"
        "    def create(self, **kw): raise RuntimeError('boom')\n"
        "s = Settings(_env_file=None, agent_mode='fake')\n"
        "fc = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))\n"
        "llm = OpenAICompatibleLlm(s, client=fc)\n"
        "assert llm.complete(system='s', user='u', json_output=False, max_output_tokens=10).text == 'hi'\n"
        "bc = SimpleNamespace(chat=SimpleNamespace(completions=BoomCompletions()))\n"
        "bad = OpenAICompatibleLlm(s, client=bc)\n"
        "try:\n"
        "    bad.complete(system='s', user='u', json_output=False, max_output_tokens=10)\n"
        "except RuntimeError as e:\n"
        "    assert str(e) == 'boom'\n"
        "else:\n"
        "    raise AssertionError('expected RuntimeError')\n"
        "assert 'openai' not in sys.modules\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_pg_url_redaction_edge_cases_and_no_redos() -> None:
    assert (
        obs_logging.redact("postgresql://user:p:a:s:s@db.internal:5432/aos")
        == "postgresql://user:[REDACTED]@db.internal:5432/aos"
    )
    assert (
        obs_logging.redact("postgres://u:secret@h/db postgresql+psycopg://v:other@h2/db2")
        == "postgres://u:[REDACTED]@h/db postgresql+psycopg://v:[REDACTED]@h2/db2"
    )
    unchanged = [
        "postgresql://useronly@db/aos",
        "postgresql://:nopass@db/aos",
        "postgresql://user:@db/aos",
        "postgresql://host/path?next=a:b@c",
        "postgresql://noat:" + "x" * 100,
    ]
    for sample in unchanged:
        assert obs_logging.redact(sample) == sample

    adversarial = [
        "postgresql://" + "a" * 60_000,
        "postgresql://u:" + "a:" * 30_000,
        "postgresql://u:" + "a:" * 30_000 + " ok x@y",
        ("postgresql://" + "a:" * 1_000) * 30,
        ("postgresql://u:" + "a" * 50) * 1_000 + " x@y",
    ]
    for sample in adversarial:
        t0 = time.perf_counter()
        assert obs_logging.redact(sample) == sample
        assert (time.perf_counter() - t0) * 1000.0 < 50.0


def test_chunking_split_long_and_clip_exact_parity_and_speed() -> None:
    samples = [
        "",
        "short sentence.",
        "a" * 2000,
        "a" * 2001,
        "a" * 2001 + "   ",
        "a" * 2000 + "   ",
        "   " + "a" * 3000 + "   ",
        "a" * 1000 + " " + "b" * 1001,
        "a" * 1990 + " " + "b" * 100,
        "a" * 500 + "   " + "b" * 2000,
        ("word " * 1200).strip(),
    ]
    for sample in samples:
        assert chunking._split_long(sample) == _reference_split_long(sample)

    clip_samples = [
        "Short text.",
        "a" * 2000,
        "a" * 1998 + ". " + "b" * 500,
        "a" * 1999 + ". " + "b" * 500,
        " " * 200 + "Hello. " + " " * 200 + "World. " + "x" * 3000,
        "Hello. " + " " * 200 + "a" * 1990 + ". Next.",
        "Dr. Smith tested latency. " * 200,
        "a" * 1998 + "." + " " * 100,
        "a" * 1998 + "." + '"' * 70 + " next",
        "Hello. " + "x" * 5000,
    ]
    for sample in clip_samples:
        assert chunking.clip(sample) == _reference_clip(sample)

    huge_spaced = ("word " * 320_000).strip()
    t0 = time.perf_counter()
    parts = chunking._split_long(huge_spaced)
    assert (time.perf_counter() - t0) * 1000.0 < 200.0
    assert len(parts) == 800

    huge_unpunct = "a" * 525_000
    t1 = time.perf_counter()
    clipped = chunking.clip(huge_unpunct)
    assert (time.perf_counter() - t1) * 1000.0 < 50.0
    assert len(clipped) == chunking.PASSAGE_MAX_CHARS


def test_stock_phrases_interval_sweep_exact_parity_and_speed() -> None:
    def naive(text: str) -> list[str]:
        hits: list[str] = []
        covered: list[tuple[int, int]] = []
        for label, pattern in style._OPENER_LABELS:
            for match in pattern.finditer(text):
                hits.append(label)
                covered.append(match.span())
        for sentence in style.sentences(text):
            if style._AS_OPENER.match(sentence):
                hits.append("as … delve into opener")
            if style._NOT_ONLY_INVERTED.match(sentence):
                hits.append("not only … but (inverted)")
        hits += [
            m.group(1).lower()
            for m in style._PHRASE_PATTERN.finditer(text)
            if not any(start <= m.start() < end for start, end in covered)
        ]
        hits += ["not only … but also"] * len(re.findall(style._NOT_ONLY, text))
        return hits

    sample = (
        "In today's rapidly evolving world, teams leverage robust systems. "
        "It is important to note that metrics matter. "
        "In summary, moreover, this is a tapestry of myriad details. "
        "In an era of rapidly evolving landscape of cloud tools, we utilize seamless pipelines. "
    )
    assert style.stock_phrases(sample) == naive(sample)

    repeated = "In summary, we leverage robust tools. " * 10_000
    t0 = time.perf_counter()
    hits = style.stock_phrases(repeated)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(hits) == 30_000
    assert elapsed_ms < 500.0


def test_arxiv_turn_does_not_hold_lock_while_sleeping() -> None:
    orig_interval = open_search.ARXIV_INTERVAL_SECONDS
    orig_last = open_search._ARXIV_LAST[0]
    try:
        open_search.ARXIV_INTERVAL_SECONDS = 0.06
        open_search._ARXIV_LAST[0] = float("-inf")
        # First call must not sleep unnecessarily.
        t0 = time.perf_counter()
        open_search._arxiv_turn()
        assert (time.perf_counter() - t0) * 1000.0 < 15.0

        open_search._ARXIV_LAST[0] = float("-inf")
        times: list[float] = []
        tlock = threading.Lock()
        barrier = threading.Barrier(4)
        stop = threading.Event()
        max_wait_ms = 0.0

        def probe() -> None:
            nonlocal max_wait_ms
            while not stop.is_set():
                s = time.perf_counter()
                assert open_search._ARXIV_LOCK.acquire(timeout=0.5)
                max_wait_ms = max(max_wait_ms, (time.perf_counter() - s) * 1000.0)
                open_search._ARXIV_LOCK.release()
                time.sleep(0.002)

        def worker() -> None:
            barrier.wait()
            open_search._arxiv_turn()
            with tlock:
                times.append(time.monotonic())

        pt = threading.Thread(target=probe, daemon=True)
        pt.start()
        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stop.set()
        pt.join()

        times.sort()
        gaps = [b - a for a, b in itertools.pairwise(times)]
        assert all(gap >= 0.045 for gap in gaps), gaps
        assert max_wait_ms < 20.0, f"lock held during sleep: {max_wait_ms:.2f} ms"
    finally:
        open_search.ARXIV_INTERVAL_SECONDS = orig_interval
        open_search._ARXIV_LAST[0] = orig_last


def test_wikipedia_fetches_multiple_titles_concurrently_in_order() -> None:
    titles = ["Alpha", "Beta", "Gamma"]
    active = 0
    peak = 0
    lock = threading.Lock()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        params = dict(request.url.params)
        if params.get("list") == "search":
            return httpx.Response(200, json={"query": {"search": [{"title": t} for t in titles]}})
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.08)
        with lock:
            active -= 1
        title = params["titles"]
        assert "exintro" not in params
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "1": {
                            "title": title,
                            "extract": f"{title} detailed article content. " * 12,
                            "revisions": [{"timestamp": "2026-10-01T00:00:00Z"}],
                        }
                    }
                }
            },
        )

    search = open_search.OpenWebSearch(client=httpx.Client(transport=httpx.MockTransport(handler)))
    t0 = time.perf_counter()
    hits = search._wikipedia("alpha beta gamma", 3)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert [h.title for h in hits] == ["Alpha (Wikipedia)", "Beta (Wikipedia)", "Gamma (Wikipedia)"]
    assert peak >= 2
    assert elapsed_ms < 200.0
