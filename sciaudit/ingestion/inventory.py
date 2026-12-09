"""File inventory and ingestion orchestration.

For every file in a paper folder the inventory records its relative path,
format, size, SHA-256, capabilities, parse status and whether it exposes
evidence locations. Parsed evidence is normalised and written next to it::

    {out}/{paper_id}/inventory.json
    {out}/{paper_id}/evidence.jsonl
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sciaudit.ingestion import code_indexer, pdf_parser, tabular
from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.models.schemas import Capability, ElementType, EvidenceItem, FileInventoryEntry, FileStatus

_HASH_CHUNK_BYTES = 1024 * 1024
_MAX_RECORDED_DIAGNOSTICS = 50

_TABULAR_FORMATS = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".xlsx": "xlsx",
    ".xls": "xls",
    ".rda": "rda",
    ".rdata": "rda",
}


def classify_file(path: Path) -> tuple[str, list[Capability]]:
    """Return the semantic format and capabilities for a file."""
    suffix = path.suffix.lower()
    name = path.name.lower()
    if suffix == ".pdf":
        return "pdf", ["pdf_text"]
    if suffix in _TABULAR_FORMATS:
        fmt = _TABULAR_FORMATS[suffix]
        if fmt == "xlsx":
            return fmt, ["tabular_data", "multi_sheet"]
        if fmt == "xls":
            return fmt, ["tabular_data", "multi_sheet", "legacy_excel"]
        if fmt == "rda":
            return fmt, ["rda"]
        return fmt, ["tabular_data"]
    if suffix == ".py":
        return "python", ["code"]
    if suffix == ".r":
        return "r", ["code"]
    if suffix == ".md":
        return "markdown", ["markdown"]
    if suffix in {".rd", ".txt"} or name in {"description", "license"}:
        return "text", ["markdown"]
    return (suffix.lstrip(".") or "unknown"), []


def iter_paper_files(paper_dir: Path) -> Iterator[tuple[str, Path]]:
    """Yield ``(relative_posix_path, absolute_path)`` for non-hidden files."""
    for path in sorted(paper_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(paper_dir)
        if any(part.startswith(".") for part in relative.parts):
            continue
        yield relative.as_posix(), path


def sha256_file(path: Path) -> str:
    """Stream a file through SHA-256 without loading it into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _looks_binary(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            sample = handle.read(8192)
    except OSError:
        return False
    return b"\x00" in sample


def _capped(values: Sequence[str]) -> list[str]:
    return list(values[:_MAX_RECORDED_DIAGNOSTICS])


def _parse_file(
    paper_id: str,
    relative_path: str,
    path: Path,
    fmt: str,
    capabilities: list[Capability],
) -> tuple[list[EvidenceItem], FileStatus, str | None, dict[str, Any]]:
    """Dispatch one file to its reader.

    Returns ``(evidence, status, error, metadata)``. Readers themselves are
    expected to record failures instead of raising; this function also catches
    unexpected exceptions at the edges.
    """
    if "pdf_text" in capabilities:
        result = pdf_parser.parse_pdf(path)
        evidence = pdf_parser.pdf_evidence(paper_id, relative_path, result)
        metadata: dict[str, Any] = {
            "parser": result.parser,
            "fallback": result.used_fallback,
            "pages": len(result.pages),
            "text_blocks": sum(len(page.blocks) for page in result.pages),
            "tables": len(result.tables),
            "table_cells": sum(
                1 for table in result.tables for row in table.rows for cell in row if cell
            ),
        }
        if result.fallback_reason:
            metadata["fallback_reason"] = result.fallback_reason
        if result.page_errors:
            metadata["page_errors"] = _capped(result.page_errors)
        if result.warnings:
            metadata["warnings"] = _capped(result.warnings)
        if not result.pages:
            error = result.page_errors[0] if result.page_errors else "PDF could not be parsed"
            return evidence, "failed", error, metadata
        return evidence, "parsed", None, metadata

    if "tabular_data" in capabilities or "rda" in capabilities:
        result = tabular.read_tabular(path)
        evidence = tabular.tabular_evidence(paper_id, relative_path, fmt, result)
        metadata = tabular.tabular_summary(result)
        if result.error:
            return evidence, "failed", result.error, metadata
        return evidence, "parsed", None, metadata

    if "code" in capabilities or "markdown" in capabilities:
        blocks = code_indexer.index_file(path)
        element_type: ElementType = "code_block" if "code" in capabilities else "markdown"
        evidence = code_indexer.text_evidence(paper_id, relative_path, fmt, element_type, blocks)
        line_count = sum(block.end_line - block.start_line + 1 for block in blocks)
        return evidence, "parsed", None, {"blocks": len(blocks), "indexed_lines": line_count}

    return [], "unsupported", None, {}


@dataclass
class PaperIngestResult:
    """Summary of ingesting one paper."""

    paper_id: str
    paper_dir: Path
    output_dir: Path
    inventory: list[FileInventoryEntry] = field(default_factory=list)
    evidence: list[EvidenceItem] = field(default_factory=list)

    @property
    def counts_by_element_type(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.evidence:
            counts[item.element_type] = counts.get(item.element_type, 0) + 1
        return dict(sorted(counts.items()))

    @property
    def files_parsed(self) -> int:
        return sum(1 for entry in self.inventory if entry.status == "parsed")

    @property
    def files_failed(self) -> int:
        return sum(1 for entry in self.inventory if entry.status == "failed")

    @property
    def files_unsupported(self) -> int:
        return sum(1 for entry in self.inventory if entry.status == "unsupported")


def ingest_paper(paper_dir: Path, out_dir: Path) -> PaperIngestResult:
    """Ingest every file of one paper and persist inventory + evidence."""
    paper_dir = Path(paper_dir)
    out_dir = Path(out_dir)
    paper_id = paper_dir.name
    paper_out = out_dir / paper_id
    paper_out.mkdir(parents=True, exist_ok=True)

    entries: list[FileInventoryEntry] = []
    all_evidence: list[EvidenceItem] = []

    for relative_path, path in iter_paper_files(paper_dir):
        fmt, capabilities = classify_file(path)
        entry = FileInventoryEntry(
            relative_path=relative_path,
            format=fmt,
            size_bytes=path.stat().st_size,
            sha256=sha256_file(path),
            capabilities=capabilities,
            status="unsupported",
        )
        try:
            if not capabilities:
                entry.error = "no reader for this file type"
            elif set(capabilities) <= {"code", "markdown"} and _looks_binary(path):
                entry.error = "binary file without a supported reader"
            else:
                evidence, status, error, metadata = _parse_file(
                    paper_id, relative_path, path, fmt, capabilities
                )
                entry.status = status
                entry.error = error
                entry.metadata = metadata
                entry.evidence_locations = bool(evidence)
                all_evidence.extend(evidence)
        except Exception as exc:  # defensive: one file must never stop the paper
            entry.status = "failed"
            entry.error = f"{type(exc).__name__}: {exc}"
        entries.append(entry)

    store = EvidenceStore(all_evidence)
    store.save_jsonl(paper_out / "evidence.jsonl")
    inventory_path = paper_out / "inventory.json"
    inventory_path.write_text(
        json.dumps([entry.model_dump(mode="json") for entry in entries], indent=2, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    return PaperIngestResult(
        paper_id=paper_id,
        paper_dir=paper_dir,
        output_dir=paper_out,
        inventory=entries,
        evidence=all_evidence,
    )


def discover_papers(papers_dir: Path, paper_filter: Sequence[str] | None = None) -> list[Path]:
    """List paper folders, optionally filtered by exact id or unique prefix."""
    papers_dir = Path(papers_dir)
    if not papers_dir.is_dir():
        raise ValueError(f"not a directory: {papers_dir}")
    available = sorted(
        path for path in papers_dir.iterdir() if path.is_dir() and not path.name.startswith(".")
    )
    if not paper_filter:
        return available
    selected: list[Path] = []
    for wanted in paper_filter:
        exact = [path for path in available if path.name == wanted]
        matches = exact or [path for path in available if path.name.startswith(wanted)]
        if not matches:
            raise ValueError(f"paper not found: {wanted!r}")
        if len(matches) > 1:
            candidates = ", ".join(path.name for path in matches)
            raise ValueError(f"ambiguous paper filter {wanted!r}; matches: {candidates}")
        if matches[0] not in selected:
            selected.append(matches[0])
    return selected


def ingest_collection(
    papers_dir: Path,
    out_dir: Path,
    paper_filter: Sequence[str] | None = None,
) -> list[PaperIngestResult]:
    """Ingest every selected paper folder under ``papers_dir``."""
    papers = discover_papers(papers_dir, paper_filter)
    if not papers:
        raise ValueError(f"no paper folders found in {papers_dir}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    return [ingest_paper(paper, out_dir) for paper in papers]


__all__ = [
    "PaperIngestResult",
    "classify_file",
    "discover_papers",
    "ingest_collection",
    "ingest_paper",
    "iter_paper_files",
    "sha256_file",
]
