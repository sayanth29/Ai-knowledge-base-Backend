from pathlib import Path

from app.documents.processing.pdf_extractor import extract_pdf
from app.documents.processing.structure_analyzer import (
    analyze_document_structure,
)
from app.documents.processing.text_normalizer import normalize_document


pdf = extract_pdf(Path("sample.pdf"))

analyzed = analyze_document_structure(pdf)

normalized = normalize_document(analyzed)

print("Pages:", normalized.page_count)
print("Blocks:", normalized.block_count)
print("Characters:", normalized.character_count)

for block in normalized.blocks:
    print("\n------------------------------")
    print("Page:", block.source.source.page_number)
    print("Type:", block.source.block_type.value)
    print("Heading:", " > ".join(block.source.heading_path))
    print("Text:", block.text)