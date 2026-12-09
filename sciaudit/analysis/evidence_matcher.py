"""Deterministic retrieval of candidate evidence for one claim (no LLM).

Every claim is grounded in one source evidence item, but the evidence that can
confirm or contradict it often lives elsewhere: a table row in a CSV file, a
figure caption, a neighbouring page. :func:`retrieve_candidates` ranks the
store against the claim with a small, explainable heuristic:

* token overlap between claim and evidence content (stopwords removed,
  numeric tokens kept),
* a strong bonus for exact numeric matches (``0.50`` == ``0.5``),
* a small bonus for structured evidence (table rows/cells, captions),
* a small bonus when the evidence page is close to the claim's source page,
* for tabular cells, the row label and column header are part of the context
  used for scoring, and matching rows are retrieved as whole rows (label,
  headers and sibling cells together) so a frequency is never separated from
  its denominator.

Bulk cell types (``csv_cell``/``xlsx_cell``) are only admitted when they carry
an exact numeric match, a header match, or belong to a matched row; this keeps
large spreadsheets from flooding the candidate list. Each candidate's
rendered content is truncated by :func:`render_candidates`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.models.schemas import Claim, EvidenceItem

DEFAULT_K = 10
MAX_CANDIDATE_CHARS = 1500
MAX_TOTAL_CHARS = 12000

_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*|[a-z][a-z0-9]*")

_BULK_CELL_TYPES = frozenset({"csv_cell", "xlsx_cell"})
_TABULAR_CELL_TYPES = frozenset({"csv_cell", "xlsx_cell", "table_cell"})
_STRUCTURED_TYPES = frozenset({"table_row", "table_cell", "figure_caption"})

_NUMERIC_MATCH_WEIGHT = 3.0
_STRUCTURED_BONUS = 0.4
_BULK_PENALTY = -0.3
_PAGE_PROXIMITY_BONUS = 0.3
_MAX_NON_TABULAR_PER_FILE = 2

_STOPWORDS = frozenset(
    """a an and are as at be been being both but by can could did do does during each for from
    further had has have having he her here hers herself him himself his how i if in into is it
    its itself just me more most my myself no nor not now of off on once only or other our ours
    ourselves out over own same she should so some such than that the their theirs them
    themselves then there these they this those through to too under until up very was we were
    what when where which while who whom why will with would you your yours yourself yourselves
    also may might must shall upon within without using used use per via et al""".split()
)


def tokenize(text: str) -> set[str]:
    """Lowercase word/number tokens with stopwords removed.

    Numbers are kept (``0.50`` stays one token) because they carry most of the
    signal in statistical claims.
    """
    return {token for token in _TOKEN_RE.findall(text.lower()) if token not in _STOPWORDS}


def canonical_numbers(text: str) -> set[str]:
    """Numeric tokens as canonical decimal strings (``0.50`` -> ``"0.5"``)."""
    values: set[str] = set()
    for token in _TOKEN_RE.findall(text.lower()):
        if not token[0].isdigit():
            continue
        raw = token.replace(",", "")
        try:
            values.add(format(Decimal(raw).normalize(), "f"))
        except InvalidOperation:  # pragma: no cover - regex yields valid numbers
            values.add(raw)
    return values


@dataclass(frozen=True)
class _CellContext:
    """Row label and column header surrounding one tabular cell."""

    row_label: str = ""
    header: str = ""


def _grid_key(item: EvidenceItem) -> str:
    sheet = item.locator.get("sheet")
    return f"{item.source_file}#{sheet}" if sheet else item.source_file


def _tabular_grids(store: EvidenceStore) -> dict[str, dict[int, dict[int, str]]]:
    """Group tabular cells per file (and sheet) into ``row -> col -> value``."""
    grids: dict[str, dict[int, dict[int, str]]] = {}
    for item in store:
        if item.element_type not in _TABULAR_CELL_TYPES:
            continue
        row = item.locator.get("row")
        col = item.locator.get("col", item.locator.get("column"))
        if not isinstance(row, int) or not isinstance(col, int):
            continue
        grids.setdefault(_grid_key(item), {}).setdefault(row, {})[col] = item.content
    return grids


def _cell_contexts(
    store: EvidenceStore, grids: dict[str, dict[int, dict[int, str]]]
) -> dict[str, _CellContext]:
    """Row label (column 0) and column header (first row) for each tabular cell."""
    contexts: dict[str, _CellContext] = {}
    for item in store:
        if item.element_type not in _TABULAR_CELL_TYPES:
            continue
        row = item.locator.get("row")
        col = item.locator.get("col", item.locator.get("column"))
        if not isinstance(row, int) or not isinstance(col, int):
            continue
        grid = grids.get(_grid_key(item), {})
        header_row = min(grid) if grid else 0
        contexts[item.evidence_id] = _CellContext(
            row_label=grid.get(row, {}).get(0, ""),
            header=grid.get(header_row, {}).get(col, ""),
        )
    return contexts


def _page(item: EvidenceItem | None) -> int | None:
    if item is None:
        return None
    page = item.locator.get("page")
    return page if isinstance(page, int) else None


def _score_item(
    claim_tokens: set[str],
    claim_numbers: set[str],
    item: EvidenceItem,
    context: _CellContext | None,
    source_page: int | None,
) -> float:
    content_tokens = tokenize(item.content)
    context_tokens = set()
    if context is not None:
        context_tokens = tokenize(context.header) | tokenize(context.row_label)

    numeric_matches = claim_numbers & canonical_numbers(item.content)
    overlap = len(claim_tokens & (content_tokens | context_tokens))
    score = float(overlap) + _NUMERIC_MATCH_WEIGHT * len(numeric_matches)

    if item.element_type in _STRUCTURED_TYPES:
        score += _STRUCTURED_BONUS
    if item.element_type in _BULK_CELL_TYPES:
        score += _BULK_PENALTY

    page = _page(item)
    if source_page is not None and page is not None and abs(page - source_page) <= 1:
        score += _PAGE_PROXIMITY_BONUS
    return score


def _row_sort_key(
    cells: list[EvidenceItem],
    claim_numbers: set[str],
    claim_tokens: set[str],
    contexts: dict[str, _CellContext],
) -> list[EvidenceItem]:
    """Order a matched row: label first, then matching numerics, then the rest."""

    def priority(item: EvidenceItem) -> tuple:
        col = item.locator.get("col", item.locator.get("column"))
        col = col if isinstance(col, int) else 0
        context = contexts.get(item.evidence_id)
        numeric = bool(claim_numbers & canonical_numbers(item.content))
        header = bool(context and claim_tokens & tokenize(context.header))
        return (0 if col == 0 else 1, 0 if numeric else 1, 0 if header else 1, col)

    return sorted(cells, key=priority)


def retrieve_candidates(store: EvidenceStore, claim: Claim, k: int = DEFAULT_K) -> list[EvidenceItem]:
    """Return up to ``k`` deterministically ranked evidence items for ``claim``.

    The claim's own source evidence is always first (when it resolves), whole
    matched table rows are retrieved together, and the result is deduplicated
    by evidence id.
    """
    if k <= 0:
        return []
    claim_tokens = tokenize(claim.text)
    claim_numbers = canonical_numbers(claim.text)
    source_item = store.get(claim.source.evidence_id)
    source_page = _page(source_item)
    grids = _tabular_grids(store)
    contexts = _cell_contexts(store, grids)

    # ---------------------------------------------------------- tabular rows
    rows: dict[tuple[str, str, int], list[EvidenceItem]] = {}
    row_scores: dict[tuple[str, str, int], float] = {}
    for order, item in enumerate(store):
        if item.element_type not in _TABULAR_CELL_TYPES:
            continue
        row = item.locator.get("row")
        if not isinstance(row, int):
            continue
        key = (_grid_key(item), "", row)
        rows.setdefault(key, []).append(item)
        context = contexts.get(item.evidence_id)
        numeric = bool(claim_numbers & canonical_numbers(item.content))
        label_match = bool(context and claim_tokens & tokenize(context.row_label))
        header_match = bool(context and claim_tokens & tokenize(context.header))
        row_scores[key] = row_scores.get(key, 0.0) + (
            (3.0 if numeric else 0.0) + (1.5 if label_match else 0.0) + (0.5 if header_match else 0.0)
        )

    matched_rows = sorted(
        (key for key, score in row_scores.items() if score > 0),
        key=lambda key: (-row_scores[key], key[0], key[2]),
    )
    row_entries = [
        (row_scores[key], _row_sort_key(rows[key], claim_numbers, claim_tokens, contexts))
        for key in matched_rows
    ]

    selected: list[EvidenceItem] = []
    seen: set[str] = set()
    if source_item is not None:
        selected.append(source_item)
        seen.add(source_item.evidence_id)

    # Round-robin across tabular files; whole rows are admitted while they fit.
    pending = row_entries
    while pending and len(selected) < k:
        progressed = False
        per_file: dict[str, int] = {}
        next_pending: list[tuple[float, list[EvidenceItem]]] = []
        for score, cells in pending:
            file_name = cells[0].source_file
            if per_file.get(file_name, 0) >= 3:
                next_pending.append((score, cells))
                continue
            if len(selected) + len(cells) > k:
                next_pending.append((score, cells))
                continue
            per_file[file_name] = per_file.get(file_name, 0) + 1
            progressed = True
            for item in cells:
                if item.evidence_id not in seen:
                    selected.append(item)
                    seen.add(item.evidence_id)
        pending = next_pending
        if not progressed:
            # Fill the remaining budget with the best partial row.
            for _, cells in pending:
                for item in cells:
                    if len(selected) >= k:
                        break
                    if item.evidence_id not in seen:
                        selected.append(item)
                        seen.add(item.evidence_id)
                if len(selected) >= k:
                    break
            break

    # ------------------------------------------------------ non-tabular items
    non_tabular: dict[str, list[tuple[float, int, EvidenceItem]]] = {}
    for order, item in enumerate(store):
        if item.element_type in _TABULAR_CELL_TYPES:
            continue
        if source_item is not None and item.evidence_id == source_item.evidence_id:
            continue
        score = _score_item(
            claim_tokens, claim_numbers, item, contexts.get(item.evidence_id), source_page
        )
        if score > 0:
            non_tabular.setdefault(item.source_file, []).append((score, order, item))
    for entries in non_tabular.values():
        entries.sort(key=lambda entry: (-entry[0], entry[1]))

    file_order = sorted(non_tabular)
    if source_item is not None and source_item.source_file in non_tabular:
        file_order.remove(source_item.source_file)
        file_order.insert(0, source_item.source_file)
    per_file_count: dict[str, int] = {}
    while len(selected) < k and any(non_tabular.values()):
        progressed = False
        for file_name in file_order:
            if len(selected) >= k:
                break
            entries = non_tabular[file_name]
            if not entries or per_file_count.get(file_name, 0) >= _MAX_NON_TABULAR_PER_FILE:
                continue
            _, _, item = entries.pop(0)
            progressed = True
            per_file_count[file_name] = per_file_count.get(file_name, 0) + 1
            if item.evidence_id not in seen:
                selected.append(item)
                seen.add(item.evidence_id)
        if not progressed:
            break
    return selected[:k]


def _locator_text(item: EvidenceItem) -> str:
    parts = [f"{key}={value}" for key, value in item.locator.items()]
    return ", ".join(parts) if parts else "-"


def render_candidates(candidates: list[EvidenceItem], max_total_chars: int = MAX_TOTAL_CHARS) -> str:
    """Render candidates as ``[evidence_id] (type; locator) content`` lines.

    Each content is truncated to :data:`MAX_CANDIDATE_CHARS`; the whole block
    never exceeds ``max_total_chars``.
    """
    lines: list[str] = []
    total = 0
    for item in candidates:
        content = " ".join(item.content.split())
        if len(content) > MAX_CANDIDATE_CHARS:
            content = content[:MAX_CANDIDATE_CHARS].rstrip() + " …[truncated]"
        line = f"[{item.evidence_id}] ({item.element_type}; {_locator_text(item)}) {content}"
        remaining = max_total_chars - total
        if remaining <= 0:
            break
        if len(line) + 1 > remaining:
            marker = " …[truncated]"
            if remaining > len(marker) + 20:
                lines.append(line[: remaining - len(marker)].rstrip() + marker)
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


__all__ = [
    "DEFAULT_K",
    "MAX_CANDIDATE_CHARS",
    "MAX_TOTAL_CHARS",
    "canonical_numbers",
    "render_candidates",
    "retrieve_candidates",
    "tokenize",
]
