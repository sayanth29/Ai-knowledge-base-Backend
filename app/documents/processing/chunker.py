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


# Latin/Indic sentence ends need following whitespace; CJK ends do not.
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?।])\s+|(?<=[。！？])")


def _word_count(text: str) ->str:
    return len(text.split())



# ---------------------------------------------------------------------------
# Text splitting
# ---------------------------------------------------------------------------


def _split_sentences(text: str, max_words: int ) ->list[str]:
    """Split into sentences. A senttence longer than max_words is cut at word 
    boundaries.sentences are not packed together here: the chunker packs them, 
    so overlap works at sentence granularity """
    result: list[str] = []
    for sentence in _SENTENCE_BOUNDARY.split(text.strip()):
        sentence = sentence.strip()
        if not sentence:
            continue
        words = sentence.split()
        if len(words)<= max_words:
         result.append(sentence)

        else:
            for start in range(0,len(words),max_words):
               result.append(" ".join(words[start:start + max_words]))
    return result


def _create_text_units(block: NormalizedBlock,max_words: int) ->list[_TextUnit]:
        return [
            _TextUnit(text=sentence, source=block.source)
            for sentence in _split_sentences(block.text,max_words)   
                ]



# ---------------------------------------------------------------------------
# Overlap
# ---------------------------------------------------------------------------

def _get_overlap_units(units: list[_TextUnit],overlap_words: int) -> list[_TextUnit]:
    """Keep the trailing words of the previous chunk,preserving source metadata"""
    if overlap_words <= 0:
        return[]
    
    result: list[_TextUnit] = []
    remaining = overlap_words(units)
    
    for unit in reversed(units):
        words = unit.text.split()
        if len(words) <= remaining:
            result.append(unit)
            remaining -= len(words)
        else:
            result.append(_TextUnit(text=" ".join(words[-remaining:]), source=unit.source))
            remaining = 0
        if remaining <= 0:
            break

    result.reverse()
    return result

#Purpose: join sentence units into one text with correct spacing.
def _format_units(units:list[_TextUnit])-> str:
    """joining the text_units single text combine both are make single sentaces and 
        /n it can easy to identifly other line or somthing.
        turns a flat list of sentence pieces back into readable text that preserves paragraph 
        and list structure, so chunks look like the original document and embed with their 
        structure intact.
        """
    parts:list[str] = []
    previous:_TextUnit | None = None

    for unit in units:
        if previous in None:
            separator = ""
        elif (
            previous.source.source.page_number == unit.source.source.page_number
            and previous.source.source.block_index == unit.source.source.block_index
            ):
          separator = " "   # sentences from the same source block
        elif(
            previous.source.block_type == BlockType.LIST_ITEM
            and unit.source.block_type == BlockType.LIST_ITEM
        ):
            separator = "\n"
        else:
            separator = "\n\n"

        parts.append(separator + unit.text)
        previous = unit

        return "".join(parts)


def _section_prefix(heading_path: tuple[str,...]) -> str:
    return f"Section: {' > '.join(heading_path)}\n\n" if heading_path else ""
    

def _create_chunk(chunk_index:int,units:list[_TextUnit],heading_path:tuple[str,...],)->
     DocumentChunk:
    