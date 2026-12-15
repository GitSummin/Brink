"""임베딩 영속화(고도화 5단계, 2026-12-13) 캐시 히트/미스 단위테스트.
app.ledger.repo의 저장/조회 라운드트립과 HybridIndex._ensure_embeddings()가
캐시 히트 시 실제로 모델 인코딩을 건너뛰는지(비용 절감이 실제로 동작하는지)
를 확인한다. 전부 로컬 DB 연산만 — bge-m3 모델도, Claude도 호출하지 않는다
(캐시 히트 경로는 monkeypatch로 모델 호출 자체를 막아 둔다)."""

from __future__ import annotations

import uuid

import numpy as np
import pytest

from app.ledger import repo
from app.ledger.repo import get_cached_chunk_embeddings, save_chunk_embeddings
from app.retrieval import hybrid_index
from app.retrieval.chunker import chunk_document
from app.retrieval.hybrid_index import HybridIndex


def _fake_hash() -> str:
    return f"test_{uuid.uuid4().hex}"


def test_get_cached_chunk_embeddings_returns_none_on_miss():
    assert get_cached_chunk_embeddings(_fake_hash(), "BAAI/bge-m3") is None


def test_save_then_get_round_trips_exact_values():
    content_hash = _fake_hash()
    rows = [
        (0, 0, 10, [0.1, 0.2, 0.3]),
        (1, 10, 20, [0.4, 0.5, 0.6]),
    ]
    save_chunk_embeddings(content_hash, "BAAI/bge-m3", rows)

    cached = get_cached_chunk_embeddings(content_hash, "BAAI/bge-m3")
    assert cached is not None
    assert [r[0] for r in cached] == [0, 1]  # chunk_index 순
    assert cached[0][1:3] == (0, 10)
    assert list(cached[0][3]) == pytest.approx([0.1, 0.2, 0.3])
    assert list(cached[1][3]) == pytest.approx([0.4, 0.5, 0.6])


def test_get_cached_chunk_embeddings_is_scoped_by_model_name():
    content_hash = _fake_hash()
    save_chunk_embeddings(content_hash, "model-a", [(0, 0, 5, [1.0])])
    assert get_cached_chunk_embeddings(content_hash, "model-b") is None
    assert get_cached_chunk_embeddings(content_hash, "model-a") is not None


def test_save_chunk_embeddings_on_conflict_does_nothing_not_crash():
    content_hash = _fake_hash()
    save_chunk_embeddings(content_hash, "BAAI/bge-m3", [(0, 0, 5, [1.0, 2.0])])
    # 같은 (content_hash, chunk_index)로 다시 저장 시도 — 크래시하지 않고,
    # 기존 값도 덮어쓰지 않는다(ON CONFLICT DO NOTHING).
    save_chunk_embeddings(content_hash, "BAAI/bge-m3", [(0, 0, 5, [9.0, 9.0])])
    cached = get_cached_chunk_embeddings(content_hash, "BAAI/bge-m3")
    assert len(cached) == 1
    assert list(cached[0][3]) == pytest.approx([1.0, 2.0])


def test_save_chunk_embeddings_skips_db_call_on_empty_rows(monkeypatch):
    # 이름은 "DB 호출을 건너뛴다"인데 예외만 안 나면 통과하고 있었다 —
    # 호출을 실제로 건너뛰는지는 검증하지 않았다(DEFECT_LOG.md D-119, P5).
    # 연결 자체를 가로채 호출 0회임을 확인한다.
    calls = []

    def _fail_if_called(*args, **kwargs):
        calls.append(args)
        raise AssertionError("rows=[]인데 DB 연결을 열었다")

    monkeypatch.setattr(repo, "get_connection", _fail_if_called)
    save_chunk_embeddings(_fake_hash(), "BAAI/bge-m3", [])
    assert calls == []


def test_hybrid_index_ensure_embeddings_skips_model_on_cache_hit(monkeypatch):
    """캐시 히트 시 _get_model()이 전혀 호출되지 않아야 한다 — 이게 바로
    고도화 5단계가 줄이려는 280~320초/문서 비용이다."""
    document_text = "문단 하나입니다. " * 40 + "\n" + "두 번째 문단입니다. " * 40

    def _boom():
        raise AssertionError("캐시 히트인데 모델을 로드하면 안 된다")

    monkeypatch.setattr(hybrid_index, "_get_model", _boom)

    idx = HybridIndex(document_text)
    expected_chunks = chunk_document(document_text)
    assert len(expected_chunks) >= 1

    fake_rows = [
        (i, c.char_offset_start, c.char_offset_end, [float(i), float(i) + 0.5])
        for i, c in enumerate(expected_chunks)
    ]
    save_chunk_embeddings(idx._content_hash, hybrid_index._MODEL_NAME, fake_rows)

    embeddings = idx._ensure_embeddings()
    assert embeddings.shape == (len(expected_chunks), 2)
    np.testing.assert_allclose(embeddings[0], [0.0, 0.5])


def test_hybrid_index_ensure_embeddings_ignores_cache_with_wrong_chunk_count(monkeypatch):
    """캐시된 행 개수가 현재 chunk_document 분할과 다르면(예: chunker.py가
    바뀐 뒤 옛 캐시가 남은 경우) 신뢰하지 않고 새로 인코딩해야 한다."""
    document_text = "짧은 문서입니다."
    calls = {"n": 0}

    class _FakeModel:
        def encode(self, texts, **kwargs):
            calls["n"] += 1
            return np.zeros((len(texts), 4))

    monkeypatch.setattr(hybrid_index, "_get_model", lambda: _FakeModel())

    idx = HybridIndex(document_text)
    # 청크 1개뿐인 문서에 2개짜리 가짜 캐시를 심어 길이 불일치를 만든다.
    save_chunk_embeddings(
        idx._content_hash, hybrid_index._MODEL_NAME,
        [(0, 0, 5, [1.0, 1.0, 1.0, 1.0]), (1, 5, 10, [2.0, 2.0, 2.0, 2.0])],
    )

    idx._ensure_embeddings()
    assert calls["n"] == 1  # 캐시를 안 믿고 실제로 인코딩했다
