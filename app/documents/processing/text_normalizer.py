from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace

from app.documents.processing.structure_analyzer import (
    AnalyzedBlock,
    AnalyzedPDF,
    BlockType,
)

_REPLACEMENTS = str.maketrans({
    "ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl",
    "\u00a0": " ",   # non-breaking space
    "\u200b": "",    # zero-width space
    "\u00ad": "",    # soft hyphen
})
# NOTE: ZWNJ/ZWJ (\u200c, \u200d) are kept on purpose: Malayalam needs them.



# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


_LINEBREAK_HYPHEN = re.compile(r"(?<=[^\W\d_])-\n(?=[^\W\d_])")
_HORIZONTAL_WS = re.compile(r"[^\S\n]+")
_EXCESS_NEWLINES = re.compile(r"\n{3,}")


def _rejoin_hyphenated(text: str) -> str:
    """Join 'docu-\\nment' but keep 'state-\\nof-the-art' style compounds out."""
    def repl(match: re.Match[str]) -> str:
        following = text[match.end():match.end() + 1]
        return "" if following.islower() else "-\n"

    return _LINEBREAK_HYPHEN.sub(repl, text)


def normalize_text(text: str, *, join_soft_wraps: bool = False) -> str:
    """
    Normalize whitespace and Unicode without changing textual meaning.

    Preserves:
    - Paragraph boundaries
    - Punctuation
    - Numbers and identifiers
    - List markers
    """

    if not text:
        return ""
    # Normalize Unicode into canonical composition.
    text = unicodedata.normalize("NFC", text).translate(_REPLACEMENTS)

    # Normalize line endings.
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Remove control characters except newlines and tabs.
    text = "".join(
        c for c in text if c == "\n" or unicodedata.category(c) not in {"Cc", "Cf"}
        or c in {"\u200c", "\u200d"}
    )

    text = _rejoin_hyphenated(text)
    
    # Normalize horizontal whitespace within each line.
    lines = [_HORIZONTAL_WS.sub(" ", line).strip() for line in text.split("\n")]

    # Trim leading and trailing blank lines.
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()

    normalized = _EXCESS_NEWLINES.sub("\n\n", "\n".join(lines))

    if join_soft_wraps:
        normalized = "\n\n".join(
            " ".join(part for part in paragraph.split("\n") if part)
            for paragraph in normalized.split("\n\n")
        )
    return normalized


    
# ---------------------------------------------------------------------------
# Output data structures
# ---------------------------------------------------------------------------



@dataclass(frozen=True)
class NormalizedBlock:
    source: AnalyzedBlock
    text: str


@dataclass(frozen=True)
class NormalizedDocument:
    page_count: int
    body_font_size: float
    blocks: tuple[NormalizedBlock, ...]

    @property
    def character_count(self) -> int:
        return sum(len(b.text) for b in self.blocks)

    @property
    def block_count(self) -> int:
        return len(self.blocks)




def normalize_document(analyzed: AnalyzedPDF) -> NormalizedDocument:
    """Normalize text and heading paths; headers/footers were already removed."""
    blocks: list[NormalizedBlock] = []

    for block in analyzed.blocks:
        text = normalize_text(
            block.source.text,
            join_soft_wraps=block.block_type in {BlockType.PARAGRAPH, BlockType.HEADING},
        )
        if not text:
            continue

        block = replace(
            block,
            heading_path=tuple(
                normalize_text(h, join_soft_wraps=True) for h in block.heading_path
            ),
        )
        blocks.append(NormalizedBlock(source=block, text=text))

    return NormalizedDocument(
        page_count=analyzed.page_count,
        body_font_size=analyzed.body_font_size,
        blocks=tuple(blocks),
    )