"""bge-reranker-v2-m3 — 고도화 5단계(검색 인프라 스케일링, 2026-12-13).
로드맵 문서가 지정한 모델("BM25+bge-m3+reranker" 전체 스택의 마지막 조각).
hybrid_index.py의 RRF 융합 뒤에, top_k로 자르기 전에 더 넓은 후보 풀을
재정렬하는 용도로만 쓴다 — 이 모듈 자체는 BM25/bge-m3를 모르고 그냥
(query, passage) 쌍의 점수만 매긴다(단일 책임).

sentence-transformers.CrossEncoder가 bge-reranker 계열을 직접 지원한다 —
새 top-level 패키지 불필요(hybrid_index.py와 같은 sentence-transformers
설치를 공유). 모델은 모듈 싱글턴으로 최초 1회만 로드."""

from __future__ import annotations

_MODEL_NAME = "BAAI/bge-reranker-v2-m3"

_model = None


def _get_model():
    global _model
    if _model is None:
        from sentence_transformers import CrossEncoder

        _model = CrossEncoder(_MODEL_NAME, device="cpu")
    return _model


def rerank(query: str, passages: list[str]) -> list[float]:
    """passages와 같은 길이·같은 순서의 점수 리스트(높을수록 관련성 높음).
    빈 입력은 빈 리스트(모델 호출 자체를 건너뛴다 — CrossEncoder.predict([])
    가 빈 배열을 돌려주는지 보장이 없어 명시적으로 처리)."""
    if not passages:
        return []
    model = _get_model()
    scores = model.predict([(query, p) for p in passages])
    return [float(s) for s in scores]
