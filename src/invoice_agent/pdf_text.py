"""PDF to text for the extractors.

Layout mode keeps table columns aligned (line items stay on one row with
their numbers), which helps both the rule-based baseline and the LLM. Some
PDFs break pypdf's layout mode or come out empty in it; then the plain
extraction is used. A PDF with no text layer at all (a scan) raises
``NoTextLayerError``: OCR is out of scope.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pypdf import PdfReader
from pypdf.errors import DependencyError, PdfReadError

log = logging.getLogger(__name__)

Mode = Literal["layout", "plain"]
MIN_CHARS = 20
"""Below this many non-space characters a page set is treated as having no text."""


class NoTextLayerError(ValueError):
    """The PDF has no extractable text (probably a scanned image)."""


@dataclass(frozen=True)
class PdfText:
    text: str
    pages: int
    mode: Mode


def _reader(source: str | Path | bytes) -> PdfReader:
    try:
        reader = PdfReader(io.BytesIO(source) if isinstance(source, bytes) else source)
        # Many PDFs are "encrypted" with an empty user password; those open fine.
        locked = reader.is_encrypted and not reader.decrypt("")
    except (PdfReadError, DependencyError) as exc:
        raise ValueError(f"not a readable PDF: {exc}") from exc
    if locked:
        raise ValueError("PDF is password-protected")
    return reader


def _extract(reader: PdfReader, mode: Mode) -> str:
    pages = []
    for page in reader.pages:
        if mode == "layout":
            text = page.extract_text(extraction_mode="layout")
            # Layout mode pads with long runs of spaces and blank lines; trim the edges.
            lines = [line.rstrip() for line in text.splitlines()]
            pages.append("\n".join(lines).strip("\n"))
        else:
            pages.append(page.extract_text())
    return "\n\n".join(pages)


def _has_text(text: str) -> bool:
    return len("".join(text.split())) >= MIN_CHARS


def pdf_to_text(source: str | Path | bytes, prefer: Mode = "layout") -> PdfText:
    """Extract text, falling back to the other mode when the preferred one fails."""
    reader = _reader(source)
    order: list[Mode] = [prefer, "plain" if prefer == "layout" else "layout"]
    for mode in order:
        try:
            text = _extract(reader, mode)
        except Exception as exc:  # pypdf raises assorted errors on odd layouts
            log.warning("pdf text extraction in %s mode failed: %s", mode, exc)
            continue
        if _has_text(text):
            return PdfText(text=text, pages=len(reader.pages), mode=mode)
    raise NoTextLayerError("PDF has no extractable text layer (scanned image?)")
