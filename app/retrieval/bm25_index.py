"""locate_sections (Tool #3): BM25 search over as_of-correct chunks.

Decision (§4 of the plan): BM25-only for Phase 1 — no bge-m3 dense index yet.
The hybrid BM25+embedding+reranker stack is a Phase 2+ depth upgrade behind
the same locate_sections(query) -> list[Span] contract, so nothing downstream
needs to change when it's added.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from rank_bm25 import BM25Okapi

from app.retrieval.chunker import Chunk, chunk_document

# ASCII alnum runs OR Hangul syllable runs — added for the OpenDART (Korean)
# pipeline; purely additive, changes nothing for ASCII-only text (the
# original EDGAR path), since an ASCII string can never match the Hangul
# alternative and vice versa.
_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+|[가-힣]+")


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for word in _TOKEN_RE.findall(text.lower()):
        if "가" <= word[0] <= "힣":
            # Korean words inflect with attached particles (약정한도/약정한도를/
            # 약정한도가 ...) so whole-word matching misses most real text —
            # no morphological analyzer here, so cheap char-bigram shingling
            # instead (standard lightweight trick for Korean BM25/IR).
            tokens.append(word) if len(word) == 1 else tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
        else:
            tokens.append(word)
    return tokens


@dataclass
class Span:
    text: str
    char_offset_start: int
    char_offset_end: int
    score: float


class BM25Index:
    def __init__(self, document_text: str) -> None:
        self._chunks: list[Chunk] = chunk_document(document_text)
        self._bm25 = BM25Okapi([_tokenize(c.text) for c in self._chunks])

    def search(self, query: str, top_k: int = 5) -> list[Span]:
        scores = self._bm25.get_scores(_tokenize(query))
        ranked = sorted(zip(self._chunks, scores), key=lambda cs: cs[1], reverse=True)
        return [
            Span(text=c.text, char_offset_start=c.char_offset_start, char_offset_end=c.char_offset_end, score=s)
            for c, s in ranked[:top_k]
            if s > 0
        ]


def locate_sections(document_text: str, query: str, top_k: int = 5) -> list[Span]:
    return BM25Index(document_text).search(query, top_k=top_k)
