from __future__ import annotations


from dataclasses import dataclass
from pathlib import Path

import pymupdf

BoundingBox = tuple[float, float, float, float]

class PDFExtractionError(Exception):
         """Raised when a PDF cannot be extracted or is unsupported"""


# ---------------------------------------------------------------------------
# Extraction data structures
# ---------------------------------------------------------------------------


