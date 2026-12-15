"""Groups newline-separated text lines (from EdgarClient.get_filing_text, one
line per leaf text node) back into paragraph-sized chunks with char offsets
into the cached document text — offsets are what evidence_spans.char_offset_*
store, so provenance can point back to an exact substring."""

from __future__ import annotations

from dataclasses import dataclass

_MIN_CHUNK_CHARS = 200
_MAX_CHUNK_CHARS = 1200


@dataclass
class Chunk:
    text: str
    char_offset_start: int
    char_offset_end: int


def chunk_document(text: str) -> list[Chunk]:
    lines = text.split("\n")
    chunks: list[Chunk] = []
    buf_lines: list[str] = []
    buf_start = 0
    cursor = 0

    def flush(end: int) -> None:
        if not buf_lines:
            return
        joined = " ".join(buf_lines)
        chunks.append(Chunk(text=joined, char_offset_start=buf_start, char_offset_end=end))

    for line in lines:
        line_len = len(line)
        if not buf_lines:
            buf_start = cursor
        buf_lines.append(line)
        buf_chars = sum(len(l) for l in buf_lines) + len(buf_lines) - 1
        if buf_chars >= _MIN_CHUNK_CHARS:
            flush(cursor + line_len)
            buf_lines = []
        cursor += line_len + 1  # +1 for the '\n' joiner removed by split
        if buf_lines and sum(len(l) for l in buf_lines) > _MAX_CHUNK_CHARS:
            flush(cursor - 1)
            buf_lines = []

    flush(cursor - 1 if cursor else 0)
    return [c for c in chunks if c.text.strip()]
