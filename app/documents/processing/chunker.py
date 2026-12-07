from __future__ import annotations

import re

from dataclasses import dataclass,field

from app.documents.processing.structure_analyzer import(
    AnalyzedBlock,
    BlockType,
)

from app.documents.processing.text_normalizer import(
    NormalizedBlock,
    NormalizedDocument,
)




# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ChunkingConfig:
    max_words: int = 180
    overlap_words: int = 30   # budget for the whole chunk, including the "Section:" line
    min_words: int = 40       # smaller sections are merged into a sibling section

    def __post_init__(self)-> None:
         if self.overlap_words < 0:
            raise ValueError("overlap_words cannot be negative")
         if self.overlap_words >= self.max_words:
             raise ValueError("overlap_words must be smaller than max_words")
         if not 0 <= self.min_words < self.max_words:
            raise ValueError("min_words must be between 0 and max_words")
       


# ---------------------------------------------------------------------------
# Output data structures
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ChunkSource:
    page_number: int
    block_index:int
    block_type:BlockType


@dataclass(frozen=True)
class DocumentChunk:
    chunk_index: int
    text: str                          # with "Section:" prefix: this is what gets embedded
    body_text: str                     # without prefix: show this as the citation snippet
    heading_path: tuple[str, ...]
    page_numbers: tuple[int, ...]
    source_blocks: tuple[ChunkSource, ...]
    word_count: int


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------
def _word_count(text: str) ->str:
    return len(text.split())



@dataclass(frozen=True)
class _TextUnit:
    text: str
    source: AnalyzedBlock

@dataclass
class _Section:
    heading_path: tuple[str,...]
    lead: NormalizedBlock | None      # the heading block that opened this section
    blocks: list[NormalizedBlock] = field(default_factory=list)



# its calculates the total words in the section of body
    def body_words(self) -> int:
        return sum(_word_count(b.text) for b in self.blocks)