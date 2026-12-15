"""locate_sections_hybrid — BM25 + dense embedding (bge-m3) fused via
reciprocal rank fusion, behind the exact same Span-returning contract as
locate_sections (bm25_index.py's own docstring named this precise upgrade
path: "a Phase 2+ depth upgrade behind the same locate_sections(query) ->
list[Span] contract, so nothing downstream needs to change when it's
added"). Opt-in only — every existing caller (discover_facilities/
investigate/sweep_debt_like/falsify_conclusion/roll_forward_verification/
etc.) keeps calling locate_sections (BM25-only) unchanged; nothing is
rewired to use this by default here. See eval/hybrid_search_pilot.py for
the BM25-vs-hybrid comparison this was built to run.

2026-12-09 feasibility build: embeds a document's chunks once per
HybridIndex instance (same chunking as BM25Index, so char offsets line up
identically) and reuses the embedding matrix across repeated .search()
calls against that instance. The embedding model itself is a lazy
module-level singleton — loading bge-m3 costs real time/memory, so it
happens at most once per process regardless of how many documents get
indexed.

2026-12-13 고도화 5단계 — 임베딩 자체를 app/ledger(DuckDB)에 영속화한다.
chunker.py의 chunk_document는 순수 함수라 같은 content_hash는 항상 같은
chunk_index 분할을 내므로, (content_hash, chunk_index)가 안정된 캐시 키다.
이전까지는 HybridIndex 인스턴스 안에서만 메모이즈돼 프로세스 재시작·다른
케이스의 재분석마다 280~320초(CPU, 1,000+ 청크/10-K)를 매번 다시 치렀다
— 캐시 히트 시 이 비용이 최초 1회로 줄어든다. 프로덕션 호출부(BM25 전용
locate_sections)는 이 파일을 아예 쓰지 않으므로 전혀 영향 없음."""

from __future__ import annotations

import hashlib

import numpy as np

from app.ledger.repo import get_cached_chunk_embeddings, save_chunk_embeddings
from app.retrieval.bm25_index import Span, _tokenize
from app.retrieval.chunker import chunk_document
from rank_bm25 import BM25Okapi

_MODEL_NAME = "BAAI/bge-m3"
_RRF_K = 60  # standard reciprocal-rank-fusion constant (Cormack et al. 2009's own default)
_RERANK_POOL_MIN = 30  # search(use_reranker=True)의 최소 재정렬 후보 풀 크기 —
# 12 -> 30 (WMB 재검증, 2026-12-13): WMB의 결정적 청크가 RRF 융합 순위
# 22~24위(2260개 청크 중)에 있어, 기존 12에서는 reranker가 그 청크를 보지도
# 못한 채 끝났다(실측 확인, eval/hybrid_search_pilot.py 재실행 결과 참고).

_model = None


def _get_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer

        _model = SentenceTransformer(_MODEL_NAME, device="cpu")
    return _model


def _rrf_scores(n: int, *rankings: list[int]) -> np.ndarray:
    scores = np.zeros(n)
    for ranking in rankings:
        for rank_pos, idx in enumerate(ranking):
            scores[idx] += 1.0 / (_RRF_K + rank_pos + 1)
    return scores


class HybridIndex:
    def __init__(self, document_text: str) -> None:
        self._chunks = chunk_document(document_text)
        self._bm25 = BM25Okapi([_tokenize(c.text) for c in self._chunks]) if self._chunks else None
        self._embeddings: np.ndarray | None = None
        self._content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()

    def _ensure_embeddings(self) -> np.ndarray:
        if self._embeddings is not None:
            return self._embeddings

        cached = get_cached_chunk_embeddings(self._content_hash, _MODEL_NAME)
        # 캐시가 있어도 청크 개수가 다르면(예: chunker.py 로직이 바뀐 뒤
        # 옛 content_hash 행이 남아있는 경우) 신뢰하지 않고 다시 임베딩한다
        # — 길이가 안 맞는 캐시를 그대로 쓰면 char_offset이 틀린 청크에
        # 엉뚱한 임베딩이 매칭된다.
        if cached is not None and len(cached) == len(self._chunks):
            self._embeddings = np.asarray([row[3] for row in cached])
            return self._embeddings

        model = _get_model()
        texts = [c.text for c in self._chunks]
        self._embeddings = np.asarray(model.encode(texts, normalize_embeddings=True, show_progress_bar=False))
        save_chunk_embeddings(
            self._content_hash, _MODEL_NAME,
            [
                (i, c.char_offset_start, c.char_offset_end, self._embeddings[i].tolist())
                for i, c in enumerate(self._chunks)
            ],
        )
        return self._embeddings

    def search(self, query: str, top_k: int = 5, *, use_reranker: bool = False) -> list[Span]:
        if not self._chunks:
            return []

        bm25_scores = self._bm25.get_scores(_tokenize(query))
        bm25_rank = list(np.argsort(-bm25_scores))

        model = _get_model()
        q_emb = np.asarray(model.encode([query], normalize_embeddings=True, show_progress_bar=False))[0]
        chunk_embs = self._ensure_embeddings()
        dense_scores = chunk_embs @ q_emb  # cosine similarity — both sides L2-normalized
        dense_rank = list(np.argsort(-dense_scores))

        fused = _rrf_scores(len(self._chunks), bm25_rank, dense_rank)

        # 고도화 5단계(2026-12-13) — WMB 회귀(결정적 문구가 RRF 융합 top_k
        # 바로 밖으로 밀려남) 수정. 기본값 False — 기존 호출부(eval/
        # hybrid_search_pilot.py의 과거 측정치) 동작을 바꾸지 않는다. True면
        # RRF로 더 넓은 후보 풀을 먼저 뽑고(top_k로 바로 자르지 않음)
        # reranker로 그 풀만 재정렬한 뒤에 top_k를 자른다 — 전체 청크를
        # reranker에 넣지 않아(비용은 풀 크기에만 비례) 문서가 커도 안전.
        if use_reranker and len(self._chunks) > top_k:
            from app.retrieval.reranker import rerank

            pool_size = min(len(self._chunks), max(top_k * 3, _RERANK_POOL_MIN))
            pool_order = np.argsort(-fused)[:pool_size]
            pool_order = [i for i in pool_order if fused[i] > 0]
            if pool_order:
                pool_texts = [self._chunks[i].text for i in pool_order]
                rerank_scores = rerank(query, pool_texts)
                ranked = sorted(zip(pool_order, rerank_scores), key=lambda p: -p[1])[:top_k]
                return [
                    Span(
                        text=self._chunks[i].text, char_offset_start=self._chunks[i].char_offset_start,
                        char_offset_end=self._chunks[i].char_offset_end, score=float(score),
                    )
                    for i, score in ranked
                ]
            return []

        order = np.argsort(-fused)[:top_k]
        return [
            Span(
                text=self._chunks[i].text, char_offset_start=self._chunks[i].char_offset_start,
                char_offset_end=self._chunks[i].char_offset_end, score=float(fused[i]),
            )
            for i in order
            if fused[i] > 0
        ]


def locate_sections_hybrid(document_text: str, query: str, top_k: int = 5) -> list[Span]:
    return HybridIndex(document_text).search(query, top_k=top_k)
