"""Text helpers shared by the parsing and analysis modules."""

from __future__ import annotations

import re
from html.parser import HTMLParser

__all__ = ["collapse_whitespace", "html_to_text", "sentence_containing"]

_BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "li",
    "ul",
    "ol",
    "tr",
    "table",
    "section",
    "article",
    "header",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
}


class _TextExtractor(HTMLParser):
    """Collect the visible text of an HTML document."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip_depth:
            self._skip_depth -= 1
        elif tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self._chunks.append(data)

    def text(self) -> str:
        return "".join(self._chunks)


def html_to_text(html: str) -> str:
    """Convert an HTML fragment into readable plain text."""
    if not html:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # pragma: no cover - malformed markup must not crash a run
        return collapse_whitespace(re.sub(r"<[^>]+>", " ", html))
    return collapse_whitespace(parser.text())


def collapse_whitespace(text: str) -> str:
    """Collapse runs of whitespace into single spaces and tidy the result."""
    if not text:
        return ""
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return "\n".join(line.strip() for line in text.splitlines()).strip()


def sentence_containing(text: str, needle: str) -> str:
    """Return the sentence of ``text`` that contains ``needle`` (best effort)."""
    if not text or not needle:
        return ""
    for chunk in re.split(r"(?<=[.!?])\s+|\n+", text):
        if needle.lower() in chunk.lower():
            return chunk.strip()[:400]
    return ""
