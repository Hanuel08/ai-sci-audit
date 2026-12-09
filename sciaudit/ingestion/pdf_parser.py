"""PDF text, structure and table extraction with page-level traceability.

Text and blocks come from PyMuPDF. If PyMuPDF cannot open or parse the file,
the parser falls back to ``pdftotext -layout`` and records that decision in the
result metadata. Tables are extracted separately with pdfplumber. A failure on
one page or one table is recorded and never aborts the whole paper.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

from sciaudit.ingestion.evidence_store import make_evidence
from sciaudit.models.schemas import EvidenceItem

# Heuristic limits keep a pathological PDF from producing unbounded evidence.
MAX_TABLE_CELLS = 5000
MAX_TABLES = 200

_KNOWN_SECTION_NAMES = {
    "abstract",
    "summary",
    "introduction",
    "background",
    "methods",
    "method",
    "materials and methods",
    "experimental procedures",
    "online methods",
    "results",
    "findings",
    "discussion",
    "conclusions",
    "conclusion",
    "limitations",
    "references",
    "bibliography",
    "acknowledgments",
    "acknowledgements",
    "author contributions",
    "competing interests",
    "data availability",
    "code availability",
    "supplementary information",
    "supporting information",
    "supplementary material",
    "statistical analysis",
    "figure legends",
}

_NUMBERED_HEADING_RE = re.compile(r"^(?:\d+(?:\.\d+)*\.?|[IVXLC]+\.)\s+[A-Z]")
_CAPTION_RE = re.compile(r"^(figure|fig\.?|table)\s*[\dIVXS]", re.IGNORECASE)
_REFERENCE_ENTRY_RE = re.compile(r"^\d+\.\s*(?:[A-Z][A-Za-z'\u2019-]+,|[A-Z][A-Za-z'\u2019-]+\s+[A-Z]\.)")


@dataclass
class PDFBlock:
    """One text block on a page (0-based index within the page)."""

    block_index: int
    text: str
    section: str | None = None
    caption_kind: str | None = None
    is_heading: bool = False
    bbox: tuple[float, float, float, float] | None = None


@dataclass
class PDFPage:
    """A parsed page; page numbers are 1-based as printed by humans."""

    page_number: int
    full_text: str
    blocks: list[PDFBlock] = field(default_factory=list)


@dataclass
class PDFTable:
    """A table extracted from a page (``table_index`` is per page)."""

    page_number: int
    table_index: int
    rows: list[list[str]] = field(default_factory=list)


@dataclass
class PDFParseResult:
    """Everything extracted from a single PDF file."""

    pages: list[PDFPage] = field(default_factory=list)
    tables: list[PDFTable] = field(default_factory=list)
    parser: str = "pymupdf"
    used_fallback: bool = False
    fallback_reason: str | None = None
    page_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _clean_text(text: str) -> str:
    """Normalise line endings, trailing whitespace and blank-line runs."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _normalize_heading(text: str) -> str:
    return re.sub(r"^[\dIVXLC]+(?:\.\d+)*[.)]?\s+", "", text).strip(" .:;-").lower()


def _looks_like_reference_entry(text: str) -> bool:
    """Heuristic guard against numbered bibliography entries."""
    if not re.match(r"^\d+\.\s", text):
        return False
    if "et al." in text or re.search(r"\((?:19|20)\d{2}[a-z]?\)", text):
        return True
    return bool(_REFERENCE_ENTRY_RE.match(text))


def detect_heading(text: str) -> str | None:
    """Heuristically decide whether a block is a section heading.

    Recognises well-known section names (Abstract, Introduction, Methods,
    Results, Discussion, References, ...), numbered headings such as
    ``2.1 Data collection`` and short ALL-CAPS headings.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    first = lines[0]
    if len(first) > 120:
        return None
    if _normalize_heading(first) in _KNOWN_SECTION_NAMES:
        return first
    if len(lines) > 2:
        return None
    if _looks_like_reference_entry(first):
        return None
    if _NUMBERED_HEADING_RE.match(first) and len(first.split()) <= 14 and not first.endswith("."):
        return first
    if (
        first.isupper()
        and not any(char.isdigit() for char in first)
        and 2 <= len(first.split()) <= 10
        and not first.endswith(".")
    ):
        return first
    return None


def detect_caption_kind(text: str) -> str | None:
    """Return ``"figure"`` or ``"table"`` when the block starts with a caption."""
    match = _CAPTION_RE.match(_first_line(text))
    if not match:
        return None
    return "table" if match.group(1).lower().startswith("table") else "figure"


def _is_inside_references(section: str | None) -> bool:
    if not section:
        return False
    lowered = section.lower()
    return "reference" in lowered or "bibliography" in lowered


def _build_blocks(raw_blocks: list[Any], current_section: str | None) -> tuple[list[PDFBlock], str | None]:
    """Convert PyMuPDF block tuples into :class:`PDFBlock` objects.

    Returns the blocks and the (possibly updated) current section.
    """
    text_blocks = [block for block in raw_blocks if len(block) >= 7 and block[6] == 0 and str(block[4]).strip()]
    blocks: list[PDFBlock] = []
    for raw in text_blocks:
        text = _clean_text(str(raw[4]))
        if not text:
            continue
        caption_kind = detect_caption_kind(text)
        heading = None if caption_kind else detect_heading(text)
        if heading and _is_inside_references(current_section) and heading.lower() not in _KNOWN_SECTION_NAMES:
            heading = None
        if heading:
            current_section = heading
        blocks.append(
            PDFBlock(
                block_index=len(blocks),
                text=text,
                section=current_section,
                caption_kind=caption_kind,
                is_heading=heading is not None,
                bbox=(float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])),
            )
        )
    return blocks, current_section


def _parse_with_pymupdf(path: Path) -> PDFParseResult:
    result = PDFParseResult(parser="pymupdf")
    document = pymupdf.open(str(path))
    try:
        current_section: str | None = None
        for page_index in range(document.page_count):
            page_number = page_index + 1
            try:
                page = document.load_page(page_index)
                full_text = _clean_text(page.get_text("text") or "")
                raw_blocks = page.get_text("blocks") or []
                blocks, current_section = _build_blocks(raw_blocks, current_section)
                result.pages.append(PDFPage(page_number=page_number, full_text=full_text, blocks=blocks))
            except Exception as exc:  # one bad page must not kill the paper
                result.page_errors.append(f"page {page_number}: {type(exc).__name__}: {exc}")
                result.pages.append(PDFPage(page_number=page_number, full_text="", blocks=[]))
    finally:
        document.close()
    return result


def _parse_with_pdftotext(path: Path) -> PDFParseResult:
    """Fallback parser using the ``pdftotext -layout`` command line tool."""
    try:
        process = subprocess.run(
            ["pdftotext", "-layout", str(path), "-"],
            capture_output=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"pdftotext could not run: {type(exc).__name__}: {exc}") from exc
    if process.returncode != 0:
        stderr = process.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"pdftotext exited with {process.returncode}: {stderr}")

    raw_text = process.stdout.decode("utf-8", errors="replace")
    raw_pages = raw_text.split("\f")
    if raw_pages and not raw_pages[-1].strip():
        raw_pages.pop()

    result = PDFParseResult(parser="pdftotext")
    current_section: str | None = None
    for page_number, page_text in enumerate(raw_pages, start=1):
        cleaned_page = _clean_text(page_text)
        blocks: list[PDFBlock] = []
        for chunk in re.split(r"\n\s*\n", cleaned_page):
            text = _clean_text(chunk)
            if not text:
                continue
            caption_kind = detect_caption_kind(text)
            heading = None if caption_kind else detect_heading(text)
            if heading:
                current_section = heading
            blocks.append(
                PDFBlock(
                    block_index=len(blocks),
                    text=text,
                    section=current_section,
                    caption_kind=caption_kind,
                    is_heading=heading is not None,
                )
            )
        if not cleaned_page and not blocks:
            # Keep the page so page numbers stay aligned with the document.
            result.pages.append(PDFPage(page_number=page_number, full_text="", blocks=[]))
            continue
        result.pages.append(PDFPage(page_number=page_number, full_text=cleaned_page, blocks=blocks))
    return result


def _clean_cell(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _extract_tables(path: Path, warnings: list[str]) -> list[PDFTable]:
    """Extract tables with pdfplumber, isolating page-level failures."""
    tables: list[PDFTable] = []
    total_cells = 0
    try:
        import pdfplumber  # imported lazily: text extraction must not depend on it

        with pdfplumber.open(str(path)) as pdf:
            for page_number, page in enumerate(pdf.pages, start=1):
                if len(tables) >= MAX_TABLES:
                    warnings.append(f"table limit ({MAX_TABLES}) reached; remaining tables skipped")
                    break
                try:
                    extracted = page.extract_tables() or []
                except Exception as exc:
                    warnings.append(f"table extraction failed on page {page_number}: {type(exc).__name__}: {exc}")
                    continue
                for table_index, rows in enumerate(extracted):
                    if len(tables) >= MAX_TABLES:
                        break
                    cleaned_rows: list[list[str]] = []
                    for row in rows:
                        cells = [_clean_cell(cell) for cell in row]
                        if total_cells + len(cells) > MAX_TABLE_CELLS:
                            remaining = max(MAX_TABLE_CELLS - total_cells, 0)
                            cells = cells[:remaining]
                            warnings.append(
                                f"table cell limit ({MAX_TABLE_CELLS}) reached at page {page_number}, "
                                f"table {table_index}; remaining cells skipped"
                            )
                        total_cells += len(cells)
                        cleaned_rows.append(cells)
                    if any(any(cell for cell in row) for row in cleaned_rows):
                        tables.append(PDFTable(page_number=page_number, table_index=table_index, rows=cleaned_rows))
    except Exception as exc:
        warnings.append(f"table extraction unavailable: {type(exc).__name__}: {exc}")
    return tables


def parse_pdf(path: Path) -> PDFParseResult:
    """Parse a PDF with PyMuPDF (falling back to pdftotext) and pdfplumber."""
    try:
        result = _parse_with_pymupdf(path)
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        try:
            result = _parse_with_pdftotext(path)
        except Exception as fallback_exc:
            result = PDFParseResult(parser="none", used_fallback=True, fallback_reason=reason)
            result.page_errors.append(f"pymupdf failed: {reason}")
            result.page_errors.append(f"pdftotext failed: {type(fallback_exc).__name__}: {fallback_exc}")
            return result
        result.used_fallback = True
        result.fallback_reason = reason
    result.tables = _extract_tables(path, result.warnings)
    return result


def pdf_evidence(paper_id: str, source_file: str, result: PDFParseResult) -> list[EvidenceItem]:
    """Turn a :class:`PDFParseResult` into addressable evidence items."""
    items: list[EvidenceItem] = []
    for page in result.pages:
        if page.full_text:
            items.append(
                make_evidence(
                    paper_id=paper_id,
                    source_file=source_file,
                    file_type="pdf",
                    element_type="page_text",
                    locator={"page": page.page_number},
                    locator_suffix=f"p{page.page_number}",
                    content=page.full_text,
                    metadata={"kind": "page_full_text"},
                )
            )
        for block in page.blocks:
            locator: dict[str, Any] = {"page": page.page_number, "block": block.block_index}
            if block.section:
                locator["section"] = block.section
            if block.is_heading:
                element_type = "section"
            elif block.caption_kind:
                element_type = "figure_caption"
            else:
                element_type = "page_text"
            metadata: dict[str, Any] = {}
            if block.caption_kind:
                metadata["caption_kind"] = block.caption_kind
            if block.bbox:
                metadata["bbox"] = [round(value, 2) for value in block.bbox]
            items.append(
                make_evidence(
                    paper_id=paper_id,
                    source_file=source_file,
                    file_type="pdf",
                    element_type=element_type,
                    locator=locator,
                    locator_suffix=f"p{page.page_number}:b{block.block_index}",
                    content=block.text,
                    metadata=metadata,
                )
            )
    for table in result.tables:
        for row_index, row in enumerate(table.rows):
            row_text = "\t".join(row).strip()
            if row_text:
                items.append(
                    make_evidence(
                        paper_id=paper_id,
                        source_file=source_file,
                        file_type="pdf",
                        element_type="table_row",
                        locator={
                            "page": table.page_number,
                            "table_id": table.table_index,
                            "row": row_index,
                        },
                        locator_suffix=f"p{table.page_number}:table{table.table_index}:r{row_index}",
                        content=row_text,
                        metadata={"cells": len(row)},
                    )
                )
            for col_index, cell in enumerate(row):
                if not cell:
                    continue
                items.append(
                    make_evidence(
                        paper_id=paper_id,
                        source_file=source_file,
                        file_type="pdf",
                        element_type="table_cell",
                        locator={
                            "page": table.page_number,
                            "table_id": table.table_index,
                            "row": row_index,
                            "col": col_index,
                        },
                        locator_suffix=f"p{table.page_number}:table{table.table_index}:r{row_index}:c{col_index}",
                        content=cell,
                    )
                )
    return items


__all__ = [
    "PDFBlock",
    "PDFPage",
    "PDFParseResult",
    "PDFTable",
    "detect_caption_kind",
    "detect_heading",
    "parse_pdf",
    "pdf_evidence",
]
