from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf

BoundingBox =tuple[float,float,float,float] #A bounding box represents the coordinates of an object on a PDF page:


class PDFExtractionError(Exception):
    """Raised when a PDF cannot be read, parsed or contains no extractble text"""

@dataclass(frozen=True)
class ExtractedSpan:
    text: str
    font: str
    font_size: float
    flags: int
    bbox: BoundingBox

    
