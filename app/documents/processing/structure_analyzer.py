from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from enum import Enum

from app.documents.processing.pdf_extractor import (
    ExtractedBlock,
    ExtractedPDF,
)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

MIN_HEADING_LENGTH = 2
MAX_HEADING_LENGTH = 180
MAX_HEADING_LINES = 3
MAX_BODY_SIZED_HEADING_LENGTH = 100
MAX_BODY_SIZED_HEADING_LINES = 2
MIN_UPPERCASE_HEADING_LETTERS = 3

HEADING_FONT_SIZE_RATIO = 1.15
FONT_SIZE_CLUSTER_TOLERANCE = 0.5

HEADER_FOOTER_MAX_LENGTH = 120
HEADER_FOOTER_MAX_LINES = 2
HEADER_FOOTER_Y_TOLERANCE = 6.0

_SENTENCE_END_PUNCTUATION = (".", "!", "?", ";", ",")

_LIST_MARKER_PATTERN = re.compile(
    r"^\s*(?P<marker>[•●▪◦‣⁃*\-–—]|\d+[.)])\s+"
)

_BULLET_MARKER_PATTERN = re.compile(
    r"^\s*(?P<marker>[•●▪◦‣⁃*\-–—])\s+"
)

_SINGLE_NUMBERED_PREFIX_PATTERN = re.compile(
    r"^\s*(?P<number>\d+)[.)]\s+\S+"
)

_NUMBERED_HEADING_PATTERN = re.compile(
    r"^\s*(?:(?:chapter|section|part)\s+)?"
    r"(?P<number>\d+(?:\.\d+)+)[.)]?\s+\S+",
    re.IGNORECASE,
)

_NAMED_HEADING_PATTERN = re.compile(
    r"^\s*(?P<kind>chapter|section|part)\s+"
    r"(?P<number>\d+(?:\.\d+)*)\b",
    re.IGNORECASE,
)

_PAGE_NUMBER_PATTERN = re.compile(
    r"^\s*(?:page\s+)?\d+(?:\s*(?:/|of)\s*\d+)?\s*$",
    re.IGNORECASE,
)

_DIGIT_RUN_PATTERN = re.compile(r"\d+")


# ---------------------------------------------------------------------------
# Output data structures
# ---------------------------------------------------------------------------


class BlockType(str, Enum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"


@dataclass(frozen=True)
class AnalyzedBlock:
    source: ExtractedBlock
    block_type: BlockType
    heading_level: int | None = None
    heading_path: tuple[str, ...] = ()
    list_marker: str | None = None
    is_repeated_header_footer: bool = False
    is_page_number: bool = False


@dataclass(frozen=True)
class AnalyzedPDF:
    page_count: int
    body_font_size: float
    blocks: tuple[AnalyzedBlock, ...]


# ---------------------------------------------------------------------------
# Font analysis
# ---------------------------------------------------------------------------


def _get_body_font_size(pdf: ExtractedPDF) -> float:
    """
    Find the most common font size, weighted by character count.
    """
    font_weights: Counter[float] = Counter()

    for block in pdf.blocks:
        for line in block.lines:
            for span in line.spans:
                character_count = len(span.text.strip())
                if character_count:
                    font_size = round(span.font_size, 1)
                    font_weights[font_size] += character_count

    if not font_weights:
        return 0.0

    return font_weights.most_common(1)[0][0]


# ---------------------------------------------------------------------------
# Running headers, footers, and page-number detection
# ---------------------------------------------------------------------------


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _is_page_number_block(block: ExtractedBlock) -> bool:
    return len(block.lines) == 1 and bool(_PAGE_NUMBER_PATTERN.match(block.text))


def _is_pinned_across_pages(blocks: list[ExtractedBlock]) -> bool:
    distinct_pages = {block.page_number for block in blocks}
    if len(distinct_pages) < 2:
        return False

    y_positions = [block.bbox[1] for block in blocks]
    return max(y_positions) - min(y_positions) <= HEADER_FOOTER_Y_TOLERANCE


def _find_repeated_header_footer_ids(pdf: ExtractedPDF) -> set[int]:
    """
    Identify repeated running headers/footers pinned to the same vertical band
    across two or more pages.
    """
    if pdf.page_count < 2:
        return set()

    exact_groups: dict[str, list[ExtractedBlock]] = defaultdict(list)
    masked_groups: dict[str, list[ExtractedBlock]] = defaultdict(list)

    for block in pdf.blocks:
        normalized = _normalize_whitespace(block.text).lower()
        if (
            not normalized
            or len(normalized) > HEADER_FOOTER_MAX_LENGTH
            or len(block.lines) > HEADER_FOOTER_MAX_LINES
        ):
            continue

        exact_groups[normalized].append(block)
        masked_groups[_DIGIT_RUN_PATTERN.sub("#", normalized)].append(block)

    flagged: set[int] = set()

    for groups in (exact_groups, masked_groups):
        for blocks in groups.values():
            if _is_pinned_across_pages(blocks):
                flagged.update(id(block) for block in blocks)

    return flagged


# ---------------------------------------------------------------------------
# Block classification
# ---------------------------------------------------------------------------


def _get_list_marker(text: str) -> str | None:
    match = _LIST_MARKER_PATTERN.match(text)
    return match.group("marker") if match else None


def _ends_with_sentence_punctuation(text: str) -> bool:
    return text.rstrip().endswith(_SENTENCE_END_PUNCTUATION)


def _get_numbered_heading_level(text: str) -> int | None:
    """
    Detect numbered section headings such as:
        1.1 Introduction
        2.3.1 Technical Requirements
        Chapter 2
        Section 3.1
    """
    for pattern in (_NUMBERED_HEADING_PATTERN, _NAMED_HEADING_PATTERN):
        match = pattern.match(text)
        if match:
            return match.group("number").count(".") + 1

    return None


def _is_short_heading_candidate(block: ExtractedBlock) -> bool:
    text = block.text.strip()
    return (
        MIN_HEADING_LENGTH <= len(text) <= MAX_HEADING_LENGTH
        and len(block.lines) <= MAX_HEADING_LINES
    )


def _is_uppercase_heading(text: str) -> bool:
    alpha_count = sum(1 for char in text if char.isalpha())
    return alpha_count >= MIN_UPPERCASE_HEADING_LETTERS and text.isupper()


def _is_larger_than_body(block: ExtractedBlock, body_font_size: float) -> bool:
    return (
        body_font_size > 0
        and block.dominant_font_size >= body_font_size * HEADING_FONT_SIZE_RATIO
    )


def _is_body_sized_bold_heading(
    block: ExtractedBlock,
    body_font_size: float,
    text: str,
) -> bool:
    if body_font_size <= 0 or not block.is_bold:
        return False

    return (
        block.dominant_font_size >= body_font_size * 0.98
        and len(text) <= MAX_BODY_SIZED_HEADING_LENGTH
        and len(block.lines) <= MAX_BODY_SIZED_HEADING_LINES
        and not _ends_with_sentence_punctuation(text)
    )


def _is_single_numbered_heading(
    block: ExtractedBlock,
    body_font_size: float,
) -> bool:
    """
    Distinguish top-level numbered headings ("1. Introduction") from
    numbered list items ("1. ALL_MEMBERS: Visible to every user.").
    """
    text = block.text.strip()
    if not _SINGLE_NUMBERED_PREFIX_PATTERN.match(text):
        return False

    if not _is_short_heading_candidate(block) or _ends_with_sentence_punctuation(text):
        return False

    return _is_larger_than_body(block, body_font_size) or _is_body_sized_bold_heading(
        block,
        body_font_size,
        text,
    )


def _is_heading(
    block: ExtractedBlock,
    body_font_size: float,
) -> tuple[bool, int | None]:
    """
    Detect headings using numbering, typography, and text shape.

    Returns:
        (is_heading, numbered_heading_level)
    """
    text = block.text.strip()

    if not _is_short_heading_candidate(block):
        return False, None

    # Single-number headings ("1. Introduction") require typographic support
    # so ordinary numbered lists ("1. Step one.") remain list items.
    if _is_single_numbered_heading(block, body_font_size):
        return True, 1

    # Multi-level numbered/named headings ("1.1 Intro", "Chapter 2") are strong
    # structural signals, except body-sized unbolded prose sentences.
    numbered_level = _get_numbered_heading_level(text)
    if numbered_level is not None:
        if (
            not _is_larger_than_body(block, body_font_size)
            and not block.is_bold
            and _ends_with_sentence_punctuation(text)
        ):
            return False, None
        return True, numbered_level

    if body_font_size <= 0:
        return False, None

    # Rule 1: Heading font is significantly larger than body font.
    if _is_larger_than_body(block, body_font_size):
        return True, None

    # Rule 2: Concise bold text at body font size (excluding sentences/notes).
    if _is_body_sized_bold_heading(block, body_font_size, text):
        return True, None

    # Rule 3: Short uppercase heading at body-ish font size.
    if (
        _is_uppercase_heading(text)
        and len(text) <= MAX_BODY_SIZED_HEADING_LENGTH
        and block.dominant_font_size >= body_font_size * 0.98
        and not _ends_with_sentence_punctuation(text)
    ):
        return True, None

    return False, None


# ---------------------------------------------------------------------------
# Heading hierarchy
# ---------------------------------------------------------------------------


def _build_heading_levels(
    heading_blocks: list[ExtractedBlock],
) -> dict[int, int]:
    """
    Assign heading levels (1-6) by clustering similar font sizes within
    FONT_SIZE_CLUSTER_TOLERANCE so minor font drift shares a single level.
    """
    sizes = sorted(
        {
            round(block.dominant_font_size, 1)
            for block in heading_blocks
            if block.dominant_font_size > 0
        },
        reverse=True,
    )

    clusters: list[float] = []
    size_to_level: dict[float, int] = {}

    for size in sizes:
        if not clusters or (clusters[-1] - size) > FONT_SIZE_CLUSTER_TOLERANCE:
            clusters.append(size)
        size_to_level[size] = min(len(clusters), 6)

    return {
        id(block): size_to_level.get(round(block.dominant_font_size, 1), 1)
        for block in heading_blocks
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def analyze_document_structure(pdf: ExtractedPDF) -> AnalyzedPDF:
    """
    Classify extracted PDF blocks and build a heading hierarchy.
    """
    body_font_size = _get_body_font_size(pdf)
    repeated_header_footer_ids = _find_repeated_header_footer_ids(pdf)

    heading_blocks: list[ExtractedBlock] = []
    heading_levels: dict[int, int] = {}
    classifications: dict[int, tuple[BlockType, str | None]] = {}
    noise_flags: dict[int, tuple[bool, bool]] = {}

    # First pass: classify each block and record header/footer/page-number flags.
    for block in pdf.blocks:
        block_id = id(block)
        is_repeated_hf = block_id in repeated_header_footer_ids
        is_page_num = _is_page_number_block(block)
        noise_flags[block_id] = (is_repeated_hf, is_page_num)

        if _BULLET_MARKER_PATTERN.match(block.text):
            classifications[block_id] = (
                BlockType.LIST_ITEM,
                _get_list_marker(block.text),
            )
            continue

        if not is_repeated_hf and not is_page_num:
            is_heading, numbered_level = _is_heading(block, body_font_size)
            if is_heading:
                heading_blocks.append(block)
                if numbered_level is not None:
                    heading_levels[block_id] = numbered_level
                classifications[block_id] = (BlockType.HEADING, None)
                continue

        list_marker = _get_list_marker(block.text)
        if list_marker is not None:
            classifications[block_id] = (BlockType.LIST_ITEM, list_marker)
        else:
            classifications[block_id] = (BlockType.PARAGRAPH, None)

    # Second pass: infer levels for headings without explicit numbering.
    inferred_levels = _build_heading_levels(heading_blocks)
    for block in heading_blocks:
        block_id = id(block)
        if block_id not in heading_levels:
            heading_levels[block_id] = inferred_levels.get(block_id, 1)

    # Third pass: build the heading path and emit immutable AnalyzedBlocks.
    heading_stack: list[tuple[int, str]] = []
    analyzed_blocks: list[AnalyzedBlock] = []

    for block in pdf.blocks:
        block_id = id(block)
        block_type, list_marker = classifications[block_id]
        is_repeated_hf, is_page_num = noise_flags[block_id]
        heading_level: int | None = None

        if block_type == BlockType.HEADING:
            heading_level = heading_levels[block_id]
            while heading_stack and heading_stack[-1][0] >= heading_level:
                heading_stack.pop()
            heading_stack.append((heading_level, _normalize_whitespace(block.text)))

        analyzed_blocks.append(
            AnalyzedBlock(
                source=block,
                block_type=block_type,
                heading_level=heading_level,
                heading_path=tuple(heading for _, heading in heading_stack),
                list_marker=list_marker,
                is_repeated_header_footer=is_repeated_hf,
                is_page_number=is_page_num,
            )
        )

    return AnalyzedPDF(
        page_count=pdf.page_count,
        body_font_size=body_font_size,
        blocks=tuple(analyzed_blocks),
    )