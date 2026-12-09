"""Normalised evidence storage.

Evidence is persisted as JSON Lines (one :class:`EvidenceItem` per line) and
loaded into an in-memory index keyed by ``evidence_id`` so the rest of the
pipeline can resolve a citation back to its exact source location.

Evidence id scheme::

    {paper_id}/{relative_file}#{locator}

Locator examples: ``p3:b5`` (PDF text block), ``p3:table0:r2:c1`` (PDF table
cell), ``r4:c0`` (CSV cell), ``sheet:Sheet1:r4:c0`` (Excel cell),
``L41-L80`` (code block).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from sciaudit.models.schemas import ElementType, EvidenceItem


def sha256_text(text: str) -> str:
    """Return the SHA-256 hex digest of a UTF-8 string."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_evidence_id(paper_id: str, source_file: str, locator: str) -> str:
    """Compose ``{paper_id}/{relative_file}#{locator}``."""
    return f"{paper_id}/{source_file}#{locator}"


def make_evidence(
    *,
    paper_id: str,
    source_file: str,
    file_type: str,
    element_type: ElementType,
    locator: dict[str, Any],
    locator_suffix: str,
    content: str,
    metadata: dict[str, Any] | None = None,
) -> EvidenceItem:
    """Build an :class:`EvidenceItem` with a consistent id and content hash."""
    return EvidenceItem(
        evidence_id=build_evidence_id(paper_id, source_file, locator_suffix),
        paper_id=paper_id,
        source_file=source_file,
        file_type=file_type,
        element_type=element_type,
        locator={key: value for key, value in locator.items() if value is not None},
        content=content,
        content_hash=sha256_text(content),
        metadata=metadata or {},
    )


class EvidenceStore:
    """Addressable collection of evidence items keyed by ``evidence_id``."""

    def __init__(self, items: Iterable[EvidenceItem] = ()) -> None:
        self._items: dict[str, EvidenceItem] = {}
        for item in items:
            self.add(item)

    def add(self, item: EvidenceItem) -> None:
        """Add an item, rejecting duplicate ids (they would be ambiguous)."""
        if item.evidence_id in self._items:
            raise ValueError(f"duplicate evidence_id: {item.evidence_id}")
        self._items[item.evidence_id] = item

    def get(self, evidence_id: str) -> EvidenceItem | None:
        """Return the item for ``evidence_id`` or ``None``."""
        return self._items.get(evidence_id)

    def resolve(self, evidence_id: str) -> EvidenceItem:
        """Return the item for ``evidence_id`` or raise a descriptive ``KeyError``."""
        try:
            return self._items[evidence_id]
        except KeyError:
            raise KeyError(f"unknown evidence_id: {evidence_id!r}") from None

    def counts_by_element_type(self) -> dict[str, int]:
        """Number of items per ``element_type``, sorted by type name."""
        counts = Counter(item.element_type for item in self._items.values())
        return dict(sorted(counts.items()))

    def __contains__(self, evidence_id: object) -> bool:
        return evidence_id in self._items

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[EvidenceItem]:
        return iter(self._items.values())

    def save_jsonl(self, path: Path) -> None:
        """Write every item as one JSON object per line (UTF-8)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for item in self._items.values():
                handle.write(item.model_dump_json())
                handle.write("\n")

    @classmethod
    def load_jsonl(cls, path: Path) -> "EvidenceStore":
        """Load a store from a JSONL file written by :meth:`save_jsonl`."""
        store = cls()
        with path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    item = EvidenceItem.model_validate(json.loads(stripped))
                except Exception as exc:  # pragma: no cover - corrupt file guard
                    raise ValueError(f"invalid evidence at {path}:{line_number}: {exc}") from exc
                store.add(item)
        return store


__all__ = [
    "EvidenceStore",
    "build_evidence_id",
    "make_evidence",
    "sha256_text",
]
