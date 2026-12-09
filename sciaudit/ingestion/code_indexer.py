"""Line-numbered indexing of source and documentation text files.

Files are sliced into fixed-size blocks (40 lines by default) so every block
has an unambiguous ``L{start}-L{end}`` locator that can be cited later.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sciaudit.ingestion.evidence_store import make_evidence
from sciaudit.models.schemas import ElementType, EvidenceItem

BLOCK_LINES = 40


@dataclass
class TextBlock:
    """A contiguous range of lines (1-based, inclusive)."""

    start_line: int
    end_line: int
    text: str


def index_file(path: Path, block_lines: int = BLOCK_LINES) -> list[TextBlock]:
    """Split a text file into line-numbered blocks, skipping blank blocks."""
    if block_lines < 1:
        raise ValueError("block_lines must be >= 1")
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    blocks: list[TextBlock] = []
    for start in range(0, len(lines), block_lines):
        chunk = lines[start : start + block_lines]
        if not any(line.strip() for line in chunk):
            continue
        blocks.append(
            TextBlock(
                start_line=start + 1,
                end_line=min(start + block_lines, len(lines)),
                text="\n".join(chunk),
            )
        )
    return blocks


def text_evidence(
    paper_id: str,
    source_file: str,
    file_type: str,
    element_type: ElementType,
    blocks: list[TextBlock],
    metadata: dict | None = None,
) -> list[EvidenceItem]:
    """Turn indexed text blocks into addressable evidence items."""
    items: list[EvidenceItem] = []
    for block in blocks:
        items.append(
            make_evidence(
                paper_id=paper_id,
                source_file=source_file,
                file_type=file_type,
                element_type=element_type,
                locator={"line_start": block.start_line, "line_end": block.end_line},
                locator_suffix=f"L{block.start_line}-L{block.end_line}",
                content=block.text,
                metadata=metadata or {},
            )
        )
    return items


__all__ = ["BLOCK_LINES", "TextBlock", "index_file", "text_evidence"]
