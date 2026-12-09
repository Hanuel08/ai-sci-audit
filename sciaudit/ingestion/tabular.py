"""Tabular readers for CSV/TSV, XLSX, legacy XLS and RDA files.

Cells are addressable by ``row``/``col`` (0-based; row 0 is the header row) and,
for multi-sheet formats, by sheet name. Indexing is bounded: at most
:data:`MAX_INDEXED_CELLS` non-empty cells are stored per sheet, while the sheet
shape and column names are always recorded. A file that cannot be read yields a
:class:`TabularResult` with ``error`` set instead of raising, so one broken file
never stops a paper.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from sciaudit.ingestion.evidence_store import make_evidence
from sciaudit.models.schemas import EvidenceItem

MAX_INDEXED_CELLS = 50_000
# Hard bounds for iteration over pathological Excel dimensions.
MAX_SCAN_ROWS = 200_000
MAX_SCAN_COLS = 2_000
CSV_CHUNK_ROWS = 10_000


@dataclass
class CellRecord:
    """A non-empty cell value at a 0-based row/column position."""

    row: int
    col: int
    value: str


@dataclass
class SheetIndex:
    """Bounded index of one sheet (or one R object / CSV file)."""

    name: str
    n_rows: int
    n_cols: int
    columns: list[str] = field(default_factory=list)
    cells: list[CellRecord] = field(default_factory=list)
    truncated: bool = False


@dataclass
class TabularResult:
    """Outcome of reading one tabular file."""

    format: str
    sheets: list[SheetIndex] = field(default_factory=list)
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    index_base: int = 0

    @property
    def indexed_cells(self) -> int:
        return sum(len(sheet.cells) for sheet in self.sheets)


def _cell_to_text(value: Any) -> str:
    """Convert an arbitrary spreadsheet value to a compact string."""
    if value is None:
        return ""
    # numpy scalars and pandas timestamps expose ``item``/``isoformat``.
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            value = value.item()
        except Exception:
            pass
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ""
        if value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip()
    text = str(value).strip()
    if text.lower() in {"nan", "nat", "none"}:
        return ""
    return text


def _header_names(values: Any) -> list[str]:
    return [_cell_to_text(value) for value in values]


def _read_csv(path: Path, separator: str = ",") -> TabularResult:
    import pandas as pd

    result = TabularResult(format="csv" if separator == "," else "tsv")
    sheet = SheetIndex(name="csv" if separator == "," else "tsv", n_rows=0, n_cols=0)
    result.sheets.append(sheet)
    try:
        reader = pd.read_csv(
            path,
            sep=separator,
            dtype=str,
            keep_default_na=False,
            na_filter=False,
            chunksize=CSV_CHUNK_ROWS,
        )
        header_done = False
        indexed = 0
        for chunk in reader:
            if not header_done:
                sheet.columns = _header_names(chunk.columns)
                sheet.n_cols = len(sheet.columns)
                for col, name in enumerate(sheet.columns):
                    if name and indexed < MAX_INDEXED_CELLS:
                        sheet.cells.append(CellRecord(0, col, name))
                        indexed += 1
                sheet.n_rows = 1
                header_done = True
            for row in chunk.itertuples(index=False, name=None):
                sheet.n_rows += 1
                if sheet.truncated:
                    continue
                for col, value in enumerate(row):
                    text = _cell_to_text(value)
                    if not text:
                        continue
                    if indexed >= MAX_INDEXED_CELLS:
                        sheet.truncated = True
                        result.warnings.append(
                            f"{path.name}: cell limit ({MAX_INDEXED_CELLS}) reached; "
                            "remaining values are counted but not indexed"
                        )
                        break
                    sheet.cells.append(CellRecord(sheet.n_rows - 1, col, text))
                    indexed += 1
        if not header_done:
            # Empty file: pandas raises for an empty stream, so this means no rows.
            sheet.n_rows = 0
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
    return result


def _read_xlsx(path: Path) -> TabularResult:
    from openpyxl import load_workbook

    result = TabularResult(format="xlsx")
    workbook = None
    try:
        workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
        for worksheet in workbook.worksheets:
            reported_rows = worksheet.max_row or 0
            reported_cols = worksheet.max_column or 0
            sheet = SheetIndex(name=worksheet.title, n_rows=reported_rows, n_cols=reported_cols)
            result.sheets.append(sheet)
            indexed = 0
            observed_rows = 0
            observed_cols = 0
            for row_index, row in enumerate(worksheet.iter_rows(values_only=True)):
                if row_index >= MAX_SCAN_ROWS:
                    sheet.truncated = True
                    result.warnings.append(
                        f"{worksheet.title}: row scan limit ({MAX_SCAN_ROWS}) reached"
                    )
                    break
                observed_rows = row_index + 1
                if row_index == 0:
                    sheet.columns = _header_names(row)
                for col_index, value in enumerate(row):
                    if col_index >= MAX_SCAN_COLS:
                        break
                    text = _cell_to_text(value)
                    if not text:
                        continue
                    observed_cols = max(observed_cols, col_index + 1)
                    if indexed >= MAX_INDEXED_CELLS:
                        sheet.truncated = True
                        continue
                    sheet.cells.append(CellRecord(row_index, col_index, text))
                    indexed += 1
                if sheet.truncated and reported_rows:
                    break
            sheet.n_rows = reported_rows or observed_rows
            sheet.n_cols = max(reported_cols, observed_cols)
            if sheet.truncated:
                result.warnings.append(
                    f"{worksheet.title}: cell limit ({MAX_INDEXED_CELLS}) reached; "
                    "shape and column names are preserved"
                )
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
    finally:
        if workbook is not None:
            workbook.close()
    return result


def _read_xls(path: Path) -> TabularResult:
    import xlrd

    result = TabularResult(format="xls")
    try:
        book = xlrd.open_workbook(str(path))
        for sheet_source in book.sheets():
            rows = min(sheet_source.nrows, MAX_SCAN_ROWS)
            cols = min(sheet_source.ncols, MAX_SCAN_COLS)
            sheet = SheetIndex(name=sheet_source.name, n_rows=sheet_source.nrows, n_cols=sheet_source.ncols)
            result.sheets.append(sheet)
            if sheet_source.nrows:
                sheet.columns = [
                    _cell_to_text(sheet_source.cell_value(0, col)) for col in range(cols)
                ]
            indexed = 0
            for row_index in range(rows):
                for col_index in range(cols):
                    text = _cell_to_text(sheet_source.cell_value(row_index, col_index))
                    if not text:
                        continue
                    if indexed >= MAX_INDEXED_CELLS:
                        sheet.truncated = True
                        break
                    sheet.cells.append(CellRecord(row_index, col_index, text))
                    indexed += 1
                if sheet.truncated:
                    break
            if sheet_source.nrows > MAX_SCAN_ROWS or sheet_source.ncols > MAX_SCAN_COLS:
                sheet.truncated = True
            if sheet.truncated:
                result.warnings.append(
                    f"{sheet_source.name}: truncated; shape and column names are preserved"
                )
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
    return result


def _read_rda(path: Path) -> TabularResult:
    import pyreadr

    result = TabularResult(format="rda")
    try:
        objects = pyreadr.read_r(str(path))
        for name, frame in objects.items():
            columns = [str(column) for column in frame.columns]
            sheet = SheetIndex(
                name=str(name),
                n_rows=len(frame) + (1 if columns else 0),
                n_cols=len(columns),
                columns=columns,
            )
            result.sheets.append(sheet)
            indexed = 0
            for col_index, column in enumerate(columns):
                if indexed >= MAX_INDEXED_CELLS:
                    sheet.truncated = True
                    break
                sheet.cells.append(CellRecord(0, col_index, column))
                indexed += 1
            for row_index, row in enumerate(frame.itertuples(index=False, name=None), start=1):
                if row_index > MAX_SCAN_ROWS:
                    sheet.truncated = True
                    break
                for col_index, value in enumerate(row):
                    if col_index >= MAX_SCAN_COLS:
                        continue
                    text = _cell_to_text(value)
                    if not text:
                        continue
                    if indexed >= MAX_INDEXED_CELLS:
                        sheet.truncated = True
                        break
                    sheet.cells.append(CellRecord(row_index, col_index, text))
                    indexed += 1
                if sheet.truncated:
                    break
            if sheet.truncated:
                result.warnings.append(
                    f"{name}: cell limit ({MAX_INDEXED_CELLS}) reached; "
                    "shape and column names are preserved"
                )
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
    return result


def read_tabular(path: Path) -> TabularResult:
    """Read a CSV/TSV/XLSX/XLS/RDA file, recording errors instead of raising."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return _read_csv(path, ",")
    if suffix == ".tsv":
        return _read_csv(path, "\t")
    if suffix == ".xlsx":
        return _read_xlsx(path)
    if suffix == ".xls":
        return _read_xls(path)
    if suffix in {".rda", ".rdata"}:
        return _read_rda(path)
    return TabularResult(format=suffix.lstrip(".") or "unknown", error=f"unsupported tabular format: {suffix}")


def tabular_summary(result: TabularResult) -> dict[str, Any]:
    """Compact, JSON-safe description of a tabular read for inventory metadata."""
    return {
        "index_base": result.index_base,
        "indexed_cells": result.indexed_cells,
        "sheets": [
            {
                "name": sheet.name,
                "rows": sheet.n_rows,
                "cols": sheet.n_cols,
                "columns": sheet.columns,
                "indexed_cells": len(sheet.cells),
                "truncated": sheet.truncated,
            }
            for sheet in result.sheets
        ],
        "warnings": result.warnings,
    }


def tabular_evidence(
    paper_id: str,
    source_file: str,
    file_type: str,
    result: TabularResult,
) -> list[EvidenceItem]:
    """Turn a :class:`TabularResult` into addressable evidence items."""
    items: list[EvidenceItem] = []
    for sheet in result.sheets:
        for cell in sheet.cells:
            column = sheet.columns[cell.col] if cell.col < len(sheet.columns) else None
            metadata = {"column": column} if column else {}
            if file_type in {"xlsx", "xls"}:
                element_type = "xlsx_cell"
                locator = {"sheet": sheet.name, "row": cell.row, "col": cell.col}
                suffix = f"sheet:{sheet.name}:r{cell.row}:c{cell.col}"
            elif file_type == "rda":
                element_type = "rda_object"
                locator = {"sheet": sheet.name, "row": cell.row, "col": cell.col}
                suffix = f"obj:{sheet.name}:r{cell.row}:c{cell.col}"
            else:  # csv / tsv
                element_type = "csv_cell"
                locator = {"row": cell.row, "col": cell.col}
                suffix = f"r{cell.row}:c{cell.col}"
            items.append(
                make_evidence(
                    paper_id=paper_id,
                    source_file=source_file,
                    file_type=file_type,
                    element_type=element_type,
                    locator=locator,
                    locator_suffix=suffix,
                    content=cell.value,
                    metadata=metadata,
                )
            )
    return items


__all__ = [
    "MAX_INDEXED_CELLS",
    "CellRecord",
    "SheetIndex",
    "TabularResult",
    "read_tabular",
    "tabular_evidence",
    "tabular_summary",
]
