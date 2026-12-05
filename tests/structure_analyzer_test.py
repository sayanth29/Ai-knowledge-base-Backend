import unittest

from app.documents.processing.pdf_extractor import (
    ExtractedBlock,
    ExtractedLine,
    ExtractedPDF,
    ExtractedSpan,
)
from app.documents.processing.structure_analyzer import (
    BlockType,
    analyze_document_structure,
)

_BOLD_FLAG = 1 << 4


def _make_block(
    text: str,
    *,
    page_number: int = 1,
    block_index: int = 0,
    font_size: float = 11.0,
    bold: bool = False,
    y0: float = 100.0,
) -> ExtractedBlock:
    flags = _BOLD_FLAG if bold else 0
    raw_lines = text.split("\n")
    extracted_lines = []
    for offset, line_text in enumerate(raw_lines):
        line_y0 = y0 + offset * 14.0
        bbox = (50.0, line_y0, 400.0, line_y0 + 12.0)
        span = ExtractedSpan(
            text=line_text,
            font="Helvetica-Bold" if bold else "Helvetica",
            font_size=font_size,
            flags=flags,
            bbox=bbox,
        )
        extracted_lines.append(
            ExtractedLine(text=line_text, bbox=bbox, spans=(span,))
        )

    return ExtractedBlock(
        page_number=page_number,
        block_index=block_index,
        text=text.strip(),
        bbox=(50.0, y0, 400.0, y0 + 14.0 * len(raw_lines)),
        lines=tuple(extracted_lines),
    )


class StructureAnalyzerTests(unittest.TestCase):
    def test_single_number_headings_vs_numbered_list_items(self) -> None:
        pdf = ExtractedPDF(
            page_count=2,
            blocks=(
                _make_block("Employee Onboarding Guide", page_number=1, font_size=22.0, y0=70.0),
                _make_block("1. Introduction", page_number=1, font_size=16.0, y0=110.0),
                _make_block(
                    "Welcome to the platform. Please read this guide carefully before starting.",
                    page_number=1,
                    font_size=11.0,
                    y0=135.0,
                ),
                _make_block("1.1 Workspace Access", page_number=1, font_size=13.0, y0=175.0),
                _make_block(
                    "1. ALL_MEMBERS: Visible to every active user in the company.",
                    page_number=1,
                    font_size=11.0,
                    y0=200.0,
                ),
                _make_block("2. Document Policies", page_number=2, font_size=16.0, y0=70.0),
                _make_block(
                    "Uploaded PDFs are stored securely and indexed by visibility level.",
                    page_number=2,
                    font_size=11.0,
                    y0=95.0,
                ),
            ),
        )

        analyzed = analyze_document_structure(pdf)
        blocks = analyzed.blocks

        self.assertEqual(blocks[1].block_type, BlockType.HEADING)
        self.assertEqual(blocks[1].heading_level, 1)
        self.assertEqual(blocks[1].heading_path, ("1. Introduction",))

        self.assertEqual(blocks[3].block_type, BlockType.HEADING)
        self.assertEqual(blocks[3].heading_level, 2)
        self.assertEqual(
            blocks[3].heading_path,
            ("1. Introduction", "1.1 Workspace Access"),
        )

        self.assertEqual(blocks[4].block_type, BlockType.LIST_ITEM)
        self.assertEqual(blocks[4].list_marker, "1.")

        self.assertEqual(blocks[5].block_type, BlockType.HEADING)
        self.assertEqual(blocks[5].heading_level, 1)
        self.assertEqual(blocks[5].heading_path, ("2. Document Policies",))
        self.assertEqual(blocks[6].heading_path, ("2. Document Policies",))

    def test_bold_single_number_heading_vs_bold_numbered_sentence(self) -> None:
        pdf = ExtractedPDF(
            page_count=1,
            blocks=(
                _make_block("1. Prerequisites", font_size=11.0, bold=True, y0=70.0),
                _make_block(
                    "1. Install Python 3.12 before continuing.",
                    font_size=11.0,
                    bold=True,
                    y0=95.0,
                ),
                _make_block(
                    "This section has enough body text to establish 11pt as the dominant body font size.",
                    font_size=11.0,
                    y0=120.0,
                ),
            ),
        )

        analyzed = analyze_document_structure(pdf)
        self.assertEqual(analyzed.blocks[0].block_type, BlockType.HEADING)
        self.assertEqual(analyzed.blocks[1].block_type, BlockType.LIST_ITEM)

    def test_hyphen_and_dash_bullets_vs_negative_numbers(self) -> None:
        pdf = ExtractedPDF(
            page_count=1,
            blocks=(
                _make_block("Checklist", font_size=16.0, y0=70.0),
                _make_block("- Accept your invitation link.", font_size=11.0, y0=100.0),
                _make_block("– Configure your API key.", font_size=11.0, y0=120.0),
                _make_block("-5 degrees Celsius is the minimum operating temperature.", font_size=11.0, y0=140.0),
            ),
        )

        analyzed = analyze_document_structure(pdf)
        self.assertEqual(analyzed.blocks[1].block_type, BlockType.LIST_ITEM)
        self.assertEqual(analyzed.blocks[1].list_marker, "-")
        self.assertEqual(analyzed.blocks[2].block_type, BlockType.LIST_ITEM)
        self.assertEqual(analyzed.blocks[2].list_marker, "–")
        self.assertEqual(analyzed.blocks[3].block_type, BlockType.PARAGRAPH)

    def test_repeated_headers_footers_and_page_numbers_do_not_reset_heading_path(self) -> None:
        pdf = ExtractedPDF(
            page_count=2,
            blocks=(
                _make_block("CONFIDENTIAL", page_number=1, font_size=11.0, bold=True, y0=20.0),
                _make_block("1. Security Policy", page_number=1, font_size=16.0, y0=80.0),
                _make_block(
                    "Passwords must be rotated only on compromise and stored with Argon2.",
                    page_number=1,
                    font_size=11.0,
                    y0=110.0,
                ),
                _make_block("Page 1 of 2", page_number=1, font_size=11.0, y0=760.0),
                _make_block("CONFIDENTIAL", page_number=2, font_size=11.0, bold=True, y0=20.0),
                _make_block(
                    "Continued rules for all workspace members and administrators on page two.",
                    page_number=2,
                    font_size=11.0,
                    y0=80.0,
                ),
                _make_block("Page 2 of 2", page_number=2, font_size=11.0, y0=760.0),
            ),
        )

        analyzed = analyze_document_structure(pdf)
        self.assertEqual(analyzed.blocks[0].block_type, BlockType.PARAGRAPH)
        self.assertEqual(analyzed.blocks[3].block_type, BlockType.PARAGRAPH)
        self.assertEqual(analyzed.blocks[4].block_type, BlockType.PARAGRAPH)
        self.assertEqual(analyzed.blocks[6].block_type, BlockType.PARAGRAPH)
        self.assertEqual(analyzed.blocks[5].heading_path, ("1. Security Policy",))

    def test_numbered_sections_at_varying_y_positions_are_not_flagged_as_headers(self) -> None:
        pdf = ExtractedPDF(
            page_count=2,
            blocks=(
                _make_block("Section 1", page_number=1, font_size=15.0, y0=90.0),
                _make_block("Body text for the first section in the document.", page_number=1, font_size=11.0, y0=120.0),
                _make_block("Section 2", page_number=2, font_size=15.0, y0=240.0),
                _make_block("Body text for the second section in the document.", page_number=2, font_size=11.0, y0=270.0),
            ),
        )

        analyzed = analyze_document_structure(pdf)
        self.assertEqual(analyzed.blocks[0].block_type, BlockType.HEADING)
        self.assertEqual(analyzed.blocks[2].block_type, BlockType.HEADING)
        self.assertEqual(analyzed.blocks[3].heading_path, ("Section 2",))

    def test_bold_sentences_short_acronyms_and_numeric_prose_are_paragraphs(self) -> None:
        pdf = ExtractedPDF(
            page_count=1,
            blocks=(
                _make_block("Overview", font_size=16.0, y0=70.0),
                _make_block("Note: Please restart the worker.", font_size=11.0, bold=True, y0=100.0),
                _make_block("OK", font_size=11.0, y0=120.0),
                _make_block("N/A", font_size=11.0, y0=140.0),
                _make_block("2.1 million documents were processed last year.", font_size=11.0, y0=160.0),
                _make_block(
                    "Standard body text describing normal system behavior in detail.",
                    font_size=11.0,
                    y0=190.0,
                ),
            ),
        )

        analyzed = analyze_document_structure(pdf)
        for index in (1, 2, 3, 4):
            self.assertEqual(analyzed.blocks[index].block_type, BlockType.PARAGRAPH)
            self.assertEqual(analyzed.blocks[index].heading_path, ("Overview",))

    def test_multiline_heading_normalizes_whitespace_in_heading_path(self) -> None:
        pdf = ExtractedPDF(
            page_count=1,
            blocks=(
                _make_block("1.1 Security and\nAccess Control", font_size=14.0, y0=70.0),
                _make_block("Every request validates tenant membership.", font_size=11.0, y0=110.0),
            ),
        )

        analyzed = analyze_document_structure(pdf)
        self.assertEqual(
            analyzed.blocks[1].heading_path,
            ("1.1 Security and Access Control",),
        )


if __name__ == "__main__":
    unittest.main()
