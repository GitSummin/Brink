"""BM25 vs hybrid(BM25+bge-m3) retrieval comparison — Stage B-1 (2026-12-09).

Reuses eval/recall5_pilot.py's exact pre-registered sample (same 8 tickers,
same real filings, same decisive phrases) so the "existing queries" half of
this comparison is directly comparable to the already-published Recall@5
result (7/7 after excluding DIS as XBRL-only). That half exists mainly as a
no-regression check — BM25 is already at ceiling there, so it can only
confirm hybrid doesn't somehow do *worse* on the easy case, not show a win.

The actual comparison signal is the second half: the same filings, same
decisive phrases, but a SECOND set of deliberately paraphrased queries —
natural-language questions using almost none of the filing's own vocabulary,
instead of the production code's keyword-soup style. This is where lexical
(BM25) and semantic (dense) retrieval are expected to diverge; BM25 can only
match tokens it's seen, dense embeddings are expected to generalize across
the vocabulary gap.

Retrieval only — no extract_credit_facility calls, so this script costs
$0 regardless of how many times it's run. "Recall hit" here means the exact
same thing recall5_pilot.py means: the decisive phrase appears as a literal
substring in top_k's merged/stitched window.

Run: PYTHONUTF8=1 python eval/hybrid_search_pilot.py

**Result (2026-12-09, full run, denominator 7 — DIS excluded as XBRL-only)**:
easy(production) query — BM25 7/7, hybrid 6/7. hard(paraphrased) query —
BM25 1/7, hybrid 4/7. Per-ticker: RRX both-both; DUK/NEE hybrid recovers the
hard query BM25 misses; CHTR/PFE/MAR neither recovers the hard query; **WMB
regresses on the easy query** (BM25 hit, hybrid miss) — this is the one real
regression this comparison was designed to catch.

WMB root cause (confirmed by inspecting both methods' retrieved windows
directly): the decisive phrase sits at char offset 291002. BM25's top-3
windows for the production queries include (287726, 292226), which covers
it. Hybrid's RRF-fused top-3 windows for the SAME two queries are
(226439,230939)/(413620,418120)/(530098,534598)/(621939,627514) — none
of them cover 291002. This is a retrieval-ranking miss, not an evidence-
misattribution error: the dense side's notion of "semantically similar" for
this generic, already-lexically-well-matched production query pushed the
correct chunk below the BM25-only top-3 cutoff. No case in this run had
hybrid confidently citing a WRONG facility/number — the failure mode found
is "fails to retrieve" (falls through to "evidence not found" downstream),
not "retrieves the wrong thing and reports it with confidence."

Timing (same full run): BM25 ~7ms/query. Hybrid ~143ms/query once a
document's chunks are embedded, but embedding one filing from scratch takes
~280-320s on this CPU-only environment (1,000+ chunks per 10-K) — a real
practical blocker for using this in the live analysis flow without a
pre-computed, persisted embedding cache per accession.

**Recommendation**: keep BM25 (locate_sections) as the sole production
default. Do not switch any caller to locate_sections_hybrid — the WMB
regression alone is disqualifying until the RRF fusion weighting or
candidate pool size is retuned (or a reranker stage is added) and re-
verified, independent of the embedding-latency problem above.

**Re-verification (2026-12-13, 고도화 5단계 — bge-reranker-v2-m3 added)**:
re-ran with HybridIndex.search(use_reranker=True) (app/retrieval/
reranker.py, reranks a widened RRF pool before truncating to top_k) added
as a third column alongside the original BM25/hybrid-no-reranker numbers.

First attempt (_RERANK_POOL_MIN=12): hybrid_rerank_easy_recall 6/7 — WMB
still missed. Diagnosed directly (not guessed): WMB's decisive chunk sits
at RRF-fused rank 22-24 out of 2260 chunks for both production queries —
outside a pool of 12, so the reranker never even saw it. Widened the pool
to 30 (one targeted adjustment, not a tuning sweep) and re-ran:
**hybrid_rerank_easy_recall 7/7 — WMB recovered, no new regressions among
the other 6.** This is the fix for the one regression this whole
comparison was built to catch.

hybrid_rerank_hard_recall stayed at 1/7 (same as the pool=12 run, worse
than plain hybrid's 4/7) — RRX/DUK/NEE's hard-query hits, which plain
hybrid already got right (so their correct chunks were always well within
any reasonable pool), get displaced by the reranker in favor of a
different chunk it scores higher. Pool size can't fix this — the correct
chunk was already visible to the reranker and still lost. This is a
genuine precision tradeoff of bge-reranker-v2-m3 on these paraphrased
queries, not a coverage gap, so per-plan no further tuning was attempted.

**Recommendation (updated)**: use_reranker=True is safe and net-positive
for recovering production-query misses like WMB. It is NOT recommended
for the paraphrased/"hard" query style on this evidence — it trades a
clear loss there for no gain. Since retrieval_backend defaults to "bm25"
and use_reranker defaults to False everywhere, this finding changes no
production behavior; it's recorded for whoever revisits this flag.
"""

from __future__ import annotations

import json
import re
import time
from datetime import date

from app.ingestion.edgar_client import EdgarClient, Filing
from app.orchestration.graph import _stitch_windows
from app.retrieval.bm25_index import BM25Index
from app.retrieval.hybrid_index import HybridIndex
from eval.recall5_pilot import SAMPLE

TOP_K = 3
WINDOW_CHARS = 4500


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text)


# Deliberately paraphrased — natural-language questions sharing almost no
# vocabulary with either the filing text or the production queries
# (_FACILITY_DISCOVERY_QUERY / _INVESTIGATE_LIQUIDITY_QUERY in graph.py).
# Each still targets the SAME decisive phrase as the matching SAMPLE entry.
HARD_QUERIES = {
    "RRX": "how much extra cash could the company get its hands on right away if it tapped its bank credit line",
    "DUK": "what backup funding has the utility lined up that it hasn't touched yet",
    "CHTR": "how much untapped borrowing room is left on the company's bank loans",
    "PFE": "does the drugmaker keep a standby loan arrangement it can draw on in a pinch",
    "WMB": "what is the total emergency borrowing cushion the pipeline operator has arranged with its banks",
    "NEE": "has the utility holding company set up standby loan deals directly with individual banks",
    "MAR": "does the hotel company have a flexible loan arrangement letting it borrow in more than one currency",
}


def _window_for(document_text: str, index, *queries: str, use_reranker: bool = False) -> str:
    """Mirrors recall5_pilot.py's own merge order exactly: when given more
    than one query, every query's spans are pooled and sorted by position
    BEFORE stitching once — not stitched separately per query and then
    concatenated. The two are not equivalent: _stitch_windows merges a span
    into the previous window when its start falls inside that window's
    already-extended end, which only happens with the full pooled ordering.
    Getting this wrong understates recall for both methods identically, but
    it's still wrong and was caught by comparing against recall5_pilot.py's
    own published 7/7 before trusting any of this script's numbers.

    use_reranker=True only ever matters when `index` is a HybridIndex —
    BM25Index.search() has no such parameter, so BM25 passes are always
    called with use_reranker left at its default (False) regardless of this
    argument (see call sites in main())."""
    search_kwargs = {"use_reranker": True} if use_reranker else {}
    spans = sorted((s for q in queries for s in index.search(q, top_k=TOP_K, **search_kwargs)), key=lambda s: s.char_offset_start)
    window_text, _ = _stitch_windows(document_text, spans, WINDOW_CHARS)
    return window_text


def main() -> None:
    from app.orchestration.graph import _FACILITY_DISCOVERY_QUERY, _INVESTIGATE_LIQUIDITY_QUERY

    # 고도화 5단계(2026-12-13)로 graph.py의 두 상수가 시장별 dict가 됐다 —
    # 이 파일은 EDGAR(미국) 필링 7개만 다루므로 "us-gaap" 쪽을 고정으로 쓴다.
    facility_discovery_query = _FACILITY_DISCOVERY_QUERY["us-gaap"]
    investigate_liquidity_query = _INVESTIGATE_LIQUIDITY_QUERY["us-gaap"]

    edgar = EdgarClient()
    results = []
    bm25_query_times: list[float] = []
    hybrid_query_times: list[float] = []
    hybrid_embed_times: list[float] = []

    for case in SAMPLE:
        ticker = case["ticker"]
        if case["xbrl_only"]:
            results.append({"ticker": ticker, "note": "XBRL 전용 — 원문 검색 대상 아님(분모 제외)"})
            continue

        filing = Filing(
            accession=case["accession"], form="10-K", filed_at=date(2026, 1, 1),
            primary_document=case["primary_document"], cik=case["cik"],
        )
        document_text = edgar.get_filing_text(filing)
        decisive = case["decisive_phrase"]
        entry: dict = {"ticker": ticker}

        # One index per document, reused across all 3 queries below — a
        # naive per-call rebuild (re-chunk + re-embed the whole filing every
        # time) was the first version of this script and made a single
        # ticker take minutes; this is the realistic "ingest once, query
        # many times" shape a real integration would actually use.
        bm25_idx = BM25Index(document_text)
        t0 = time.time()
        hybrid_idx = HybridIndex(document_text)
        hybrid_idx.search(facility_discovery_query, top_k=TOP_K)  # forces embedding now, not lazily inside the timed block below
        hybrid_embed_times.append(time.time() - t0)

        # --- existing production queries (easy case — no-regression check) ---
        t0 = time.time()
        w = _window_for(document_text, bm25_idx, facility_discovery_query, investigate_liquidity_query)
        bm25_query_times.append(time.time() - t0)
        entry["bm25_easy_hit"] = decisive in _normalize_ws(w)

        t0 = time.time()
        w = _window_for(document_text, hybrid_idx, facility_discovery_query, investigate_liquidity_query)
        hybrid_query_times.append(time.time() - t0)
        entry["hybrid_easy_hit"] = decisive in _normalize_ws(w)

        # --- 고도화 5단계(2026-12-13) — WMB 회귀 재검증: reranker를 추가한
        # 같은 쿼리 쌍. hybrid_easy_hit과 비교해 WMB가 복구되는지, 다른
        # 6개사에서 새 회귀가 없는지 본다.
        w = _window_for(document_text, hybrid_idx, facility_discovery_query, investigate_liquidity_query, use_reranker=True)
        entry["hybrid_rerank_easy_hit"] = decisive in _normalize_ws(w)

        # --- hard paraphrased query (the actual comparison signal) ---
        hard_q = HARD_QUERIES.get(ticker)
        if hard_q:
            t0 = time.time()
            w = _window_for(document_text, bm25_idx, hard_q)
            bm25_query_times.append(time.time() - t0)
            entry["bm25_hard_hit"] = decisive in _normalize_ws(w)

            t0 = time.time()
            w = _window_for(document_text, hybrid_idx, hard_q)
            hybrid_query_times.append(time.time() - t0)
            entry["hybrid_hard_hit"] = decisive in _normalize_ws(w)

            w = _window_for(document_text, hybrid_idx, hard_q, use_reranker=True)
            entry["hybrid_rerank_hard_hit"] = decisive in _normalize_ws(w)

        results.append(entry)
        print(f"...done: {ticker} -> {entry}", flush=True)

    denom = sum(1 for r in results if "note" not in r)
    summary = {
        "denominator": denom,
        "bm25_easy_recall": sum(1 for r in results if r.get("bm25_easy_hit")),
        "hybrid_easy_recall": sum(1 for r in results if r.get("hybrid_easy_hit")),
        "hybrid_rerank_easy_recall": sum(1 for r in results if r.get("hybrid_rerank_easy_hit")),
        "bm25_hard_recall": sum(1 for r in results if r.get("bm25_hard_hit")),
        "hybrid_hard_recall": sum(1 for r in results if r.get("hybrid_hard_hit")),
        "hybrid_rerank_hard_recall": sum(1 for r in results if r.get("hybrid_rerank_hard_hit")),
        "bm25_avg_seconds_per_query": sum(bm25_query_times) / len(bm25_query_times) if bm25_query_times else None,
        "hybrid_avg_seconds_per_query_after_embedding": sum(hybrid_query_times) / len(hybrid_query_times) if hybrid_query_times else None,
        "hybrid_avg_seconds_to_embed_one_document": sum(hybrid_embed_times) / len(hybrid_embed_times) if hybrid_embed_times else None,
    }
    print(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
