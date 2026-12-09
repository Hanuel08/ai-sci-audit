"""Deterministic data checks over the tabular evidence of one claim (no LLM).

The checks are deliberately modest and conservative:

1. allele/frequency columns of a proper allele table must sum to ~1.0;
2. every numeric value quoted in the claim must appear (exact or rounded) in
   some candidate table cell -- otherwise the record is ``not_computable``,
   never a claimed mismatch;
3. when a frequency and a chromosome-count column coexist, ``frequency * N``
   must be close to an integer (a rounded allele count), which is recorded;
4. when two files report the same allele with different frequencies *and*
   different denominators, the record is a ``mismatch``.

No mismatch is ever asserted without a concrete numeric contradiction.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sciaudit.analysis.evidence_matcher import canonical_numbers
from sciaudit.models.schemas import Claim, ComputationRecord, EvidenceItem

_TABULAR_CELL_TYPES = frozenset({"csv_cell", "xlsx_cell", "table_cell"})
_NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)*")
_ALLELE_ROW_RE = re.compile(r"^E\d+$", re.IGNORECASE)
_ALLELE_IN_HEADER_RE = re.compile(r"(?:^|[^a-z0-9])(e[234])(?:[^a-z0-9]|$)", re.IGNORECASE)

SUM_TOLERANCE = 0.01
COUNT_TOLERANCE = 0.5


@dataclass(frozen=True)
class _Observation:
    """One frequency value with its denominator and source file."""

    group: str
    source_file: str
    frequency: float
    count: float | None
    count_label: str


def _table_key(item: EvidenceItem) -> str:
    sheet = item.locator.get("sheet")
    return f"{item.source_file}#{sheet}" if sheet else item.source_file


def _tables(candidates: list[EvidenceItem]) -> dict[str, dict[int, dict[int, str]]]:
    tables: dict[str, dict[int, dict[int, str]]] = {}
    for item in candidates:
        if item.element_type not in _TABULAR_CELL_TYPES:
            continue
        row = item.locator.get("row")
        col = item.locator.get("col", item.locator.get("column"))
        if not isinstance(row, int) or not isinstance(col, int):
            continue
        tables.setdefault(_table_key(item), {}).setdefault(row, {})[col] = item.content.strip()
    return tables


def _number(value: str) -> float | None:
    match = _NUMBER_RE.search(value)
    if match is None:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _header(table: dict[int, dict[int, str]], col: int) -> str:
    header_row = min(table) if table else 0
    return table.get(header_row, {}).get(col, "")


def _is_frequency_column(values: list[float]) -> bool:
    return bool(values) and all(0.0 <= value <= 1.0 for value in values)


def _group_for_row(table: dict[int, dict[int, str]], row: int, freq_cols: list[int]) -> str | None:
    label = table.get(row, {}).get(0, "").strip()
    if _ALLELE_ROW_RE.match(label):
        return label.upper()
    for col in freq_cols:
        match = _ALLELE_IN_HEADER_RE.search(_header(table, col))
        if match:
            return match.group(1).upper()
    return None


def _count_column(table: dict[int, dict[int, str]], row: int) -> tuple[str, float] | None:
    candidates: list[tuple[int, str, float]] = []
    for col, value in table.get(row, {}).items():
        number = _number(value)
        if number is None:
            continue
        header = _header(table, col).lower()
        if "chromosome" in header:
            priority = 0
        elif any(hint in header for hint in ("people", "patient", "control", "count", "subjects")):
            priority = 1
        else:
            continue
        candidates.append((priority, _header(table, col), number))
    if not candidates:
        return None
    candidates.sort(key=lambda entry: (entry[0], entry[1]))
    _, label, value = candidates[0]
    return label, value


def _format(value: float) -> str:
    return f"{value:.4g}"


def _observations(tables: dict[str, dict[int, dict[int, str]]]) -> list[_Observation]:
    observations: list[_Observation] = []
    for source_file, table in tables.items():
        header_row = min(table) if table else 0
        freq_cols = []
        for col in table.get(header_row, {}):
            values = [
                number
                for row, cells in table.items()
                if row != header_row and (number := _number(cells.get(col, ""))) is not None
            ]
            header = _header(table, col).lower()
            if ("freq" in header or "allele" in header) and _is_frequency_column(values):
                freq_cols.append(col)
        for row in sorted(table):
            if row == header_row:
                continue
            group = _group_for_row(table, row, freq_cols)
            if group is None:
                continue
            count = _count_column(table, row)
            for col in freq_cols:
                frequency = _number(table[row].get(col, ""))
                if frequency is None:
                    continue
                observations.append(
                    _Observation(
                        group=group,
                        source_file=source_file,
                        frequency=frequency,
                        count=count[1] if count else None,
                        count_label=count[0] if count else "",
                    )
                )
    return observations


def _sum_violations(tables: dict[str, dict[int, dict[int, str]]]) -> list[str]:
    violations: list[str] = []
    for source_file, table in tables.items():
        header_row = min(table) if table else 0
        allele_rows = [
            row
            for row in sorted(table)
            if row != header_row and _ALLELE_ROW_RE.match(table[row].get(0, "").strip())
        ]
        if len(allele_rows) < 3:
            continue
        for col in table.get(header_row, {}):
            values = [_number(table[row].get(col, "")) for row in allele_rows]
            numeric = [value for value in values if value is not None]
            header = _header(table, col).lower()
            if "freq" not in header or len(numeric) != len(allele_rows):
                continue
            total = sum(numeric)
            if abs(total - 1.0) > SUM_TOLERANCE:
                violations.append(
                    f"frequency column {_header(table, col)!r} in {Path(source_file.split('#')[0]).name} "
                    f"sums to {total:.3f} (expected 1.0 ± {SUM_TOLERANCE})"
                )
    return violations


def audit_claim_data(claim: Claim, candidates: list[EvidenceItem]) -> ComputationRecord | None:
    """Run the deterministic tabular checks for ``claim``; ``None`` if nothing applies."""
    tables = _tables(candidates)
    if not tables:
        return None

    observations = _observations(tables)

    # 1. Cross-file frequency mismatch with different denominators. For each
    #    file the primary (largest) frequency of the allele is compared, so
    #    the "affected" stratum is not paired with a "controls" stratum.
    by_group: dict[str, list[_Observation]] = {}
    for observation in observations:
        by_group.setdefault(observation.group, []).append(observation)
    for group, entries in sorted(by_group.items()):
        primary: dict[str, _Observation] = {}
        for observation in entries:
            current = primary.get(observation.source_file)
            if current is None or (observation.frequency, observation.count or 0.0) > (
                current.frequency,
                current.count or 0.0,
            ):
                primary[observation.source_file] = observation
        files = sorted(primary)
        best: tuple[float, _Observation, _Observation] | None = None
        for index, first_file in enumerate(files):
            for second_file in files[index + 1 :]:
                first, second = primary[first_file], primary[second_file]
                delta = abs(first.frequency - second.frequency)
                if delta <= SUM_TOLERANCE:
                    continue
                if first.count is not None and second.count is not None:
                    if abs(first.count - second.count) <= COUNT_TOLERANCE:
                        continue
                if best is None or delta > best[0]:
                    best = (delta, first, second)
        if best is None:
            continue
        _, first, second = best
        first_file = Path(first.source_file.split("#")[0]).name
        second_file = Path(second.source_file.split("#")[0]).name
        details = [
            f"{group} frequency mismatch across files: {first.frequency:.2f} with "
            f"N={_format(first.count) if first.count is not None else '?'} ({first_file}) vs "
            f"{second.frequency:.2f} with "
            f"N={_format(second.count) if second.count is not None else '?'} ({second_file})"
        ]
        if first.count is not None and second.count is not None:
            details.append(
                f"different denominators ({_format(first.count)} vs {_format(second.count)})"
            )
            details.append(
                f"derived allele counts {first.frequency * first.count:.2f}≈{round(first.frequency * first.count)} "
                f"vs {second.frequency * second.count:.2f}≈{round(second.frequency * second.count)}"
            )
        return ComputationRecord(
            method="; ".join(details),
            reported=first.frequency,
            recomputed=second.frequency,
            tolerance=SUM_TOLERANCE,
            result="mismatch",
        )

    # 2. Frequency columns that do not sum to 1.
    violations = _sum_violations(tables)
    if violations:
        return ComputationRecord(
            method="; ".join(violations),
            reported=1.0,
            recomputed=None,
            tolerance=SUM_TOLERANCE,
            result="mismatch",
        )

    # 3. Every claim number must be present (exact or rounded) in a table cell.
    claim_numbers = canonical_numbers(claim.text)
    cell_numbers = canonical_numbers(
        " ".join(value for table in tables.values() for cells in table.values() for value in cells.values())
    )

    def _decimals(token: str) -> int:
        return len(token.split(".", 1)[1]) if "." in token else 0

    missing: list[str] = []
    for token in sorted(claim_numbers):
        if token in cell_numbers:
            continue
        try:
            wanted = Decimal(token)
        except InvalidOperation:  # pragma: no cover - canonical tokens are valid
            missing.append(token)
            continue
        matched = False
        for candidate_token in cell_numbers:
            try:
                value = Decimal(candidate_token)
            except InvalidOperation:  # pragma: no cover
                continue
            if round(value, _decimals(token)) == wanted:
                matched = True
                break
        if not matched:
            missing.append(token)
    if missing:
        return ComputationRecord(
            method=(
                "claim value(s) "
                + ", ".join(missing)
                + " not found in any candidate table cell; no mismatch asserted"
            ),
            reported=None,
            recomputed=None,
            tolerance=None,
            result="not_computable",
        )

    # 4. Everything checks out: record the derived allele counts (only for
    #    claims that actually quote numbers).
    if not claim_numbers:
        return None
    derived = [
        f"{observation.group}: {observation.frequency:.2f} × "
        f"{_format(observation.count)} = {observation.frequency * observation.count:.2f}"
        f"≈{round(observation.frequency * observation.count)}"
        for observation in observations
        if observation.count is not None
        and abs(observation.frequency * observation.count - round(observation.frequency * observation.count))
        <= COUNT_TOLERANCE
    ]
    first = observations[0] if observations else None
    return ComputationRecord(
        method=(
            "tabular values consistent"
            + ("; derived allele counts " + ", ".join(derived) if derived else "")
        ),
        reported=first.frequency if first else None,
        recomputed=(
            round(first.frequency * first.count)
            if first is not None and first.count is not None
            else None
        ),
        tolerance=SUM_TOLERANCE,
        result="match",
    )


__all__ = ["COUNT_TOLERANCE", "SUM_TOLERANCE", "audit_claim_data"]
