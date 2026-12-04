from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf

BoundingBox = tuple[float, float, float, float]

# PyMuPDF span flag bitmasks
_FLAG_ITALIC = 1 << 1  # 2
_FLAG_BOLD = 1 << 4    # 16


class PDFExtractionError(Exception):
    """Raised when a PDF cannot be read, parsed, or contains no extractable text."""


# ---------------------------------------------------------------------------
# Extraction data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExtractedSpan:
    text: str
    font: str
    font_size: float
    flags: int
    bbox: BoundingBox

    @property
    def is_bold(self) -> bool:
        return bool(self.flags & _FLAG_BOLD) or "bold" in self.font.lower()

    @property
    def is_italic(self) -> bool:
        return bool(self.flags & _FLAG_ITALIC) or "italic" in self.font.lower()


@dataclass(frozen=True)
class ExtractedLine:
    text: str
    bbox: BoundingBox
    spans: tuple[ExtractedSpan, ...]


@dataclass(frozen=True)
class ExtractedBlock:
    page_number: int
    block_index: int
    text: str
    bbox: BoundingBox
    lines: tuple[ExtractedLine, ...]

    @property
    def dominant_font_size(self) -> float:
        """Return the most common font size weighted by character count."""
        weights: Counter[float] = Counter()
        for line in self.lines:
            for span in line.spans:
                stripped_len = len(span.text.strip())
                if stripped_len:
                    weights[round(span.font_size, 1)] += stripped_len

        return weights.most_common(1)[0][0] if weights else 0.0

    @property
    def is_bold(self) -> bool:
        """Return True if the majority of non-whitespace characters are bold."""
        bold_chars = 0
        total_chars = 0
        for line in self.lines:
            for span in line.spans:
                length = len(span.text.strip())
                total_chars += length
                if span.is_bold:
                    bold_chars += length

        return total_chars > 0 and (bold_chars / total_chars) >= 0.5


@dataclass(frozen=True)
class ExtractedPDF:
    page_count: int
    blocks: tuple[ExtractedBlock, ...]

    @property
    def character_count(self) -> int:
        return sum(len(block.text) for block in self.blocks)

    @property
    def text_pages(self) -> int:
        return len({block.page_number for block in self.blocks})


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _parse_bbox(value: Any) -> BoundingBox:
    """Convert a PyMuPDF bounding box into a validated 4-float tuple."""
    try:
        coordinates = tuple(float(item) for item in value)
    except (TypeError, ValueError) as exc:
        raise PDFExtractionError("Invalid PDF bounding box data.") from exc

    if len(coordinates) != 4:
        raise PDFExtractionError(
            f"Expected 4 bounding box coordinates, got {len(coordinates)}."
        )

    return (
        coordinates[0],
        coordinates[1],
        coordinates[2],
        coordinates[3],
    )


def _extract_span(raw_span: dict[str, Any]) -> ExtractedSpan | None:
    """Parse a single PyMuPDF span dictionary, preserving intentional spaces."""
    text = raw_span.get("text") or ""
    if not text:
        return None

    return ExtractedSpan(
        text=text,
        font=str(raw_span.get("font") or ""),
        font_size=float(raw_span.get("size") or 0.0),
        flags=int(raw_span.get("flags") or 0),
        bbox=_parse_bbox(raw_span.get("bbox")),
    )


def _extract_line(raw_line: dict[str, Any]) -> ExtractedLine | None:
    """Parse a single PyMuPDF line dictionary, dropping whitespace-only lines."""
    extracted_spans: list[ExtractedSpan] = []

    for raw_span in raw_line.get("spans") or ():
        span = _extract_span(raw_span)
        if span is not None:
            extracted_spans.append(span)

    if not extracted_spans:
        return None

    line_text = "".join(span.text for span in extracted_spans)
    if not line_text.strip():
        return None

    return ExtractedLine(
        text=line_text,
        bbox=_parse_bbox(raw_line.get("bbox")),
        spans=tuple(extracted_spans),
    )


def _extract_block(
    raw_block: dict[str, Any],
    page_number: int,
    block_index: int,
) -> ExtractedBlock | None:
    """Convert one PyMuPDF text block (type 0) into an ExtractedBlock."""
    if raw_block.get("type") != 0:
        return None

    extracted_lines: list[ExtractedLine] = []

    for raw_line in raw_block.get("lines") or ():
        line = _extract_line(raw_line)
        if line is not None:
            extracted_lines.append(line)

    if not extracted_lines:
        return None

    block_text = "\n".join(line.text for line in extracted_lines).strip()
    if not block_text:
        return None

    return ExtractedBlock(
        page_number=page_number,
        block_index=block_index,
        text=block_text,
        bbox=_parse_bbox(raw_block.get("bbox")),
        lines=tuple(extracted_lines),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_pdf(
    path: str | Path,
    *,
    max_pages: int = 300,
) -> ExtractedPDF:
    """
    Extract layout-aware text and typography metadata from a digital PDF.

    Raises:
        PDFExtractionError: If the file is missing, encrypted, exceeds max_pages,
            corrupted, or contains no extractable text (e.g., scanned PDFs).
    """
    pdf_path = Path(path)
    if not pdf_path.is_file():
        raise PDFExtractionError(f"PDF file not found: {pdf_path}")

    extract_flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    extracted_blocks: list[ExtractedBlock] = []

    try:
        with pymupdf.open(pdf_path) as pdf:
            if pdf.needs_pass:
                raise PDFExtractionError(
                    "Password-protected PDFs are not supported."
                )

            page_count = pdf.page_count
            if page_count > max_pages:
                raise PDFExtractionError(
                    f"PDF has {page_count} pages, exceeding the limit of {max_pages}."
                )

            for page_number, page in enumerate(pdf, start=1):
                page_data = page.get_text(
                    "dict",
                    flags=extract_flags,
                    sort=True,
                )

                for block_index, raw_block in enumerate(
                    page_data.get("blocks") or ()
                ):
                    block = _extract_block(
                        raw_block=raw_block,
                        page_number=page_number,
                        block_index=block_index,
                    )
                    if block is not None:
                        extracted_blocks.append(block)

    except PDFExtractionError:
        raise
    except Exception as exc:
        raise PDFExtractionError(
            f"Failed to read or parse PDF '{pdf_path.name}': {exc}"
        ) from exc

    if not extracted_blocks:
        raise PDFExtractionError(
            "No extractable text found. Scanned or image-only PDFs are not supported."
        )

    return ExtractedPDF(
        page_count=page_count,
        blocks=tuple(extracted_blocks),
    )
