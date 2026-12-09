"""Editorial corrections as first-class evidence.

Correction documents (corrections, errata, author corrections) shipped inside a
paper folder state that published values are wrong. This module

1. finds the correction documents of a paper (:func:`find_correction_documents`),
2. asks the LLM to extract structured notes from their page text and grounds
   every note against the correction document itself
   (:func:`extract_correction_notes`),
3. cross-checks every note against the original paper evidence and classifies
   it deterministically as ``applied`` / ``not_applied`` / ``not_computable``
   (:func:`cross_check_corrections`), including a dedicated header check for
   the Mathys 2019 Supplementary Table 2 column swap.

A correction is never invented: a note is kept only when its evidence id
belongs to a correction document and its quote validates against the stored
content. The results carry ``to_gaps``/``to_data_code_entries`` helpers so the
dossier can report documented problems with their evidence ids.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Literal

from pydantic import Field

from sciaudit.analysis.llm_client import LLMClient, LLMError
from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.models.schemas import (
    CitationRef,
    Claim,
    ComputationRecord,
    DataCodeCheck,
    EvidenceCheck,
    EvidenceItem,
    FileInventoryEntry,
    RejectedCitation,
    ReportingGaps,
    SciAuditModel,
)
from sciaudit.verification.citation_validator import (
    normalize_evidence_id,
    normalize_whitespace,
    validate_citation,
)

# --------------------------------------------------------------------- constants
#: Filename fragments that mark a file as a correction document.
CORRECTION_NAME_HINTS: tuple[str, ...] = ("correction", "erratum", "corrigendum")
#: Words that introduce a correction notice at the start of a PDF's first page.
CORRECTION_NOTICE_RE = re.compile(r"\b(correction|erratum|corrigendum)\b", re.IGNORECASE)
#: Only this much of the first page is inspected for a correction notice.
CORRECTION_NOTICE_CHARS = 400

CORRECTION_MAX_TOKENS = 1600
CORRECTION_TEMPERATURE = 0.0
MAX_CORRECTION_OUTLINE_CHARS = 12000
MAX_CORRECTION_ITEM_CHARS = 4000
MAX_MATCHED_EVIDENCE = 10

#: Default paper collection, used to locate data files named by evidence ids.
DEFAULT_PAPERS_ROOT = (
    Path(__file__).resolve().parents[2]
    / "ai-robotix-hackathon"
    / "AI_Robotix_Hackathon_Papers"
)

#: The Mathys 2019 author correction: Supplementary Table 2, columns Y and Z.
MATHYS_TABLE_FILE = "data/supplementary_table_02.xlsx"
MATHYS_SHEETS: tuple[str, ...] = ("Ex", "In", "Ast", "Oli", "Opc", "Mic")
MATHYS_HEADER_ROW = 1  # 0-based; Excel row 2
MATHYS_Y_COL = 24  # column Y (0-based)
MATHYS_Z_COL = 25  # column Z (0-based)
MATHYS_Y_LABEL = "late.pathology.mean"
MATHYS_Z_LABEL = "early.pathology.mean"
MATHYS_EARLY_LABEL = "early.pathology.mean"
MATHYS_LATE_LABEL = "late.pathology.mean"

CheckClassification = Literal["applied", "not_applied", "not_computable"]

# --------------------------------------------------------------- value matching
_MINUS_CHARS = str.maketrans({"−": "-", "–": "-", "—": "-"})
_SCI_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[×xX*]\s*10\s*(?:\^)?\s*([-+]?\d+)")
_EXP_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[eE]\s*([-+]?\d+)")
_PLAIN_RE = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w]|\.\d)")

_RS_RE = re.compile(r"\brs\d+\b", re.IGNORECASE)
_DOTTED_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_\-]*(?:\.[A-Za-z0-9_\-]+)+\b")
_FIGURE_RE = re.compile(r"\bFigure\s+\d+[A-Za-z]?\b", re.IGNORECASE)
_TABLE_RE = re.compile(r"\b(?:Supplementary\s+)?Table\s+\d+\b", re.IGNORECASE)
_DOT_SPACE_RE = re.compile(r"\.\s+")
_DOTTED_STOPLIST = frozenset({"e.g", "i.e", "vs", "fig", "no", "al"})


def _canonical(token: str, exponent: int = 0) -> str:
    try:
        value = Decimal(token) * (Decimal(10) ** exponent)
    except InvalidOperation:  # pragma: no cover - regex yields valid numbers
        return token
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def value_tokens(text: str | None) -> set[str]:
    """Canonical decimal strings of every numeric value in ``text``.

    Handles plain numbers (``0.05``), scientific notation (``4.6e-5``) and the
    notation used in PDFs (``4.6×10−5``, Unicode minus included) so the same
    value compares equal regardless of how it was printed.
    """
    if not text:
        return set()
    remaining = str(text).translate(_MINUS_CHARS)
    tokens: set[str] = set()
    for pattern in (_SCI_RE, _EXP_RE):
        for match in pattern.finditer(remaining):
            tokens.add(_canonical(match.group(1), int(match.group(2))))
        remaining = pattern.sub(" ", remaining)
    for match in _PLAIN_RE.finditer(remaining):
        tokens.add(_canonical(match.group(0)))
    return tokens


def _contains_all(haystack: str, needles: set[str]) -> bool:
    return bool(needles) and needles <= value_tokens(haystack)


def _collapse_dot_space(text: str) -> str:
    """Join line-broken dotted names: ``late.\\npathology.mean`` -> one token."""
    return _DOT_SPACE_RE.sub(".", text)


# ------------------------------------------------------------------- data models
class CorrectionNote(SciAuditModel):
    """One grounded note extracted from a correction document."""

    description: str
    affected_element: str = ""
    original_value: str | None = None
    corrected_value: str | None = None
    source_evidence_id: str
    quote: str = ""


class CorrectionCheck(SciAuditModel):
    """Deterministic cross-check of one correction against the paper evidence."""

    check_id: str = ""
    note_index: int | None = None
    description: str = ""
    affected_element: str = ""
    identifiers: list[str] = Field(default_factory=list)
    classification: CheckClassification = "not_computable"
    reason: str = ""
    correction_evidence_id: str = ""
    matched_evidence_ids: list[str] = Field(default_factory=list)
    original_value: str | None = None
    corrected_value: str | None = None
    original_value_found: bool = False
    corrected_value_found: bool = False
    claim_ids: list[str] = Field(default_factory=list)
    determined_by: str = "identifier-search"


class CorrectionReport(SciAuditModel):
    """Correction notes, their checks and the model provenance of one paper."""

    paper_id: str
    correction_documents: list[str] = Field(default_factory=list)
    notes: list[CorrectionNote] = Field(default_factory=list)
    checks: list[CorrectionCheck] = Field(default_factory=list)
    rejected: list[RejectedCitation] = Field(default_factory=list)
    model_used: str = ""
    usage: dict[str, int] = Field(default_factory=dict)
    stats: dict[str, int] = Field(default_factory=dict)
    error: str | None = None

    def save(self, path: Path) -> None:
        """Write the report as ``corrections.json`` (UTF-8, pretty-printed)."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2) + "\n", encoding="utf-8")

    def to_gaps(self) -> ReportingGaps:
        """Correction findings as dossier reporting gaps.

        ``not_applied`` corrections are documented problems (the paper still
        contains the value the correction says is wrong); ``not_computable``
        ones are missing information, because nothing could be verified.
        """
        gaps = ReportingGaps()
        for check in self.checks:
            evidence = ", ".join(check.matched_evidence_ids) or "none"
            label = (
                f"CORRECTION {check.check_id or '?'}: "
                f"{check.description or check.affected_element or 'correction'}"
            )
            if check.classification == "not_applied":
                gaps.documented_problems.append(
                    f"{label} -- not applied: {check.reason} "
                    f"(correction evidence: {check.correction_evidence_id or 'n/a'}; "
                    f"paper evidence: {evidence})"
                )
            elif check.classification == "not_computable":
                gaps.missing_information.append(
                    f"{label} -- cannot be verified: {check.reason} "
                    f"(correction evidence: {check.correction_evidence_id or 'n/a'})"
                )
        return gaps

    def to_data_code_entries(self) -> DataCodeCheck:
        """Correction checks as data-and-code check entries."""
        result = DataCodeCheck()
        for check in self.checks:
            entry = (
                f"{check.check_id}: {check.description or check.affected_element} "
                f"[{check.classification}] {check.reason}"
            )
            if check.classification == "applied":
                result.executed.append(entry)
            elif check.classification == "not_applied":
                result.failed.append(entry)
            else:
                result.not_executable.append(entry)
        return result


# ---------------------------------------------------------------- document find
def _is_correction_name(relative_path: str) -> bool:
    name = Path(relative_path).name.casefold()
    return any(hint in name for hint in CORRECTION_NAME_HINTS)


def _first_page_is_notice(items: Iterable[EvidenceItem]) -> bool:
    pages = sorted(
        (item for item in items if item.element_type == "page_text"),
        key=lambda item: (
            item.locator.get("page") if isinstance(item.locator.get("page"), int) else 0,
            item.locator.get("block") if isinstance(item.locator.get("block"), int) else 0,
        ),
    )
    if not pages:
        return False
    head = normalize_whitespace(pages[0].content)[:CORRECTION_NOTICE_CHARS]
    return bool(CORRECTION_NOTICE_RE.search(head))


def find_correction_documents(
    inventory: Iterable[FileInventoryEntry],
    store: EvidenceStore | None = None,
) -> list[FileInventoryEntry]:
    """Inventory entries that are correction documents.

    A file qualifies when its filename mentions a correction/erratum, or --
    when ``store`` is supplied -- when it is a parsed PDF whose first page
    starts with a correction/erratum notice.
    """
    entries = list(inventory)
    by_file: dict[str, list[EvidenceItem]] = {}
    if store is not None:
        for item in store:
            by_file.setdefault(item.source_file, []).append(item)
    found: list[FileInventoryEntry] = []
    for entry in entries:
        if _is_correction_name(entry.relative_path):
            found.append(entry)
            continue
        if entry.format == "pdf" and store is not None:
            if _first_page_is_notice(by_file.get(entry.relative_path, [])):
                found.append(entry)
    return found


def _correction_sources(store: EvidenceStore) -> list[str]:
    """Relative paths of the correction documents present in ``store``."""
    sources: list[str] = []
    for item in store:
        if item.source_file in sources:
            continue
        if _is_correction_name(item.source_file):
            sources.append(item.source_file)
    if sources:
        return sources
    # No telling filename: fall back to a first-page correction notice.
    by_file: dict[str, list[EvidenceItem]] = {}
    for item in store:
        by_file.setdefault(item.source_file, []).append(item)
    for source, items in by_file.items():
        if _first_page_is_notice(items):
            sources.append(source)
    return sources


# -------------------------------------------------------------------- extraction
_SYSTEM_PROMPT = (
    "You are a meticulous scientific editor. You extract editorial corrections "
    "(corrections, errata, author corrections) exactly as they are stated in the "
    "supplied correction documents, grounding every note in the document's evidence."
)

_USER_TEMPLATE = """Paper id: {paper_id}

Correction document evidence (each line starts with its evidence_id in square brackets):

{outline}

Extract every editorial correction stated above as a JSON object with this exact shape:
{{"notes": [{{"description": "...", "affected_element": "...", "original_value": "... or null", "corrected_value": "... or null", "source_evidence_id": "...", "quote": "..."}}]}}

Rules:
- Only corrections explicitly stated in the correction documents. Never invent or infer one.
- "source_evidence_id" must be one of the ids shown above, copied exactly. Never cite the paper itself.
- "quote" must be a verbatim substring of that evidence item (copy it exactly, including numbers and symbols).
- "affected_element": the table, figure, panel, column or section the correction refers to.
- "original_value"/"corrected_value": the value that was wrong / the value it should read; null when the correction does not state one.
- One note per corrected element; do not merge unrelated corrections.
- Reply with JSON only, no prose and no code fences.
"""


def _render_outline(items: list[EvidenceItem]) -> str:
    lines: list[str] = []
    total = 0
    for item in items:
        content = normalize_whitespace(item.content)
        if not content:
            continue
        if len(content) > MAX_CORRECTION_ITEM_CHARS:
            content = content[:MAX_CORRECTION_ITEM_CHARS].rstrip() + " …[truncated]"
        line = f"[{item.evidence_id}] {content}"
        remaining = MAX_CORRECTION_OUTLINE_CHARS - total
        if remaining <= 0:
            break
        if len(line) + 1 > remaining:
            lines.append(line[: remaining - 1].rstrip() + " …")
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def _fast_model(client: LLMClient) -> str | None:
    settings = getattr(client, "settings", None)
    return getattr(settings, "llm_model_fast", None)


def _optional_value(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def extract_correction_notes(
    store: EvidenceStore,
    client: LLMClient,
    paper_id: str,
) -> CorrectionReport:
    """Extract and ground the notes of the paper's correction documents.

    One LLM call is made over the correction documents' page text only. Every
    returned note is kept only when its evidence id belongs to a correction
    document and its quote validates against the stored content; the others are
    recorded in ``rejected``. Notes are never invented locally.
    """
    sources = _correction_sources(store)
    source_set = set(sources)
    items = [
        item
        for item in store
        if item.source_file in source_set and item.element_type == "page_text"
    ]
    if not items:
        return CorrectionReport(paper_id=paper_id, correction_documents=sources)

    outline = _render_outline(items)
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": _USER_TEMPLATE.format(paper_id=paper_id, outline=outline),
        },
    ]
    try:
        payload, llm_result = client.complete_json(
            messages,
            model=_fast_model(client),
            max_tokens=CORRECTION_MAX_TOKENS,
            temperature=CORRECTION_TEMPERATURE,
        )
    except LLMError as exc:
        return CorrectionReport(
            paper_id=paper_id,
            correction_documents=sources,
            error=str(exc),
        )

    raw_notes = payload.get("notes")
    if not isinstance(raw_notes, list):
        raw_notes = payload.get("corrections")
    entries = raw_notes if isinstance(raw_notes, list) else []

    # The model may only cite evidence of the correction documents themselves.
    allowed_ids = {item.evidence_id for item in store if item.source_file in source_set}
    notes: list[CorrectionNote] = []
    rejected: list[RejectedCitation] = []
    kept: set[tuple[str, str, str]] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            rejected.append(
                RejectedCitation(
                    evidence_id="",
                    quote_or_value=None,
                    reason="malformed correction note (expected an object)",
                )
            )
            continue
        evidence_id = normalize_evidence_id(str(entry.get("source_evidence_id") or ""))
        quote = str(entry.get("quote") or "").strip()
        description = str(entry.get("description") or "").strip()
        if evidence_id not in allowed_ids:
            rejected.append(
                RejectedCitation(
                    evidence_id=evidence_id,
                    quote_or_value=quote or None,
                    reason="evidence id does not belong to a correction document",
                )
            )
            continue
        if not description:
            rejected.append(
                RejectedCitation(
                    evidence_id=evidence_id,
                    quote_or_value=quote or None,
                    reason="correction note has no description",
                )
            )
            continue
        citation = CitationRef(evidence_id=evidence_id, quote_or_value=quote or None)
        validation = validate_citation(citation, store)
        if not validation.valid:
            rejected.append(
                RejectedCitation(
                    evidence_id=evidence_id,
                    quote_or_value=quote or None,
                    reason=validation.reason,
                )
            )
            continue
        note = CorrectionNote(
            description=description,
            affected_element=str(entry.get("affected_element") or "").strip(),
            original_value=_optional_value(entry.get("original_value")),
            corrected_value=_optional_value(entry.get("corrected_value")),
            source_evidence_id=evidence_id,
            quote=quote,
        )
        key = (
            note.description.casefold(),
            note.affected_element.casefold(),
            (note.corrected_value or "").casefold(),
        )
        if key in kept:
            rejected.append(
                RejectedCitation(
                    evidence_id=evidence_id,
                    quote_or_value=quote or None,
                    reason="duplicate correction note",
                )
            )
            continue
        kept.add(key)
        notes.append(note)

    return CorrectionReport(
        paper_id=paper_id,
        correction_documents=sources,
        notes=notes,
        rejected=rejected,
        model_used=llm_result.model_used,
        usage=llm_result.usage,
        stats={"returned": len(entries), "kept": len(notes), "rejected": len(rejected)},
    )


# ------------------------------------------------------------------- cross-check
def _identifiers_for(
    affected_element: str,
    description: str = "",
    quote: str = "",
    original_value: str | None = None,
    corrected_value: str | None = None,
) -> list[str]:
    """Stable identifiers a correction is about (rs id, column, figure, table)."""
    text = " ".join(
        part
        for part in (
            affected_element,
            description,
            quote,
            original_value or "",
            corrected_value or "",
        )
        if part
    )
    identifiers: list[str] = []
    seen: set[str] = set()
    for pattern in (_RS_RE, _DOTTED_RE, _FIGURE_RE, _TABLE_RE):
        for match in pattern.finditer(text):
            token = " ".join(match.group(0).split())
            folded = token.casefold()
            if folded in seen:
                continue
            if pattern is _DOTTED_RE and (
                len(token) < 5 or folded in _DOTTED_STOPLIST
            ):
                continue
            seen.add(folded)
            identifiers.append(token)
            if len(identifiers) >= 3:
                return identifiers
    if not identifiers:
        fallback = affected_element.strip()
        if len(fallback) >= 4:
            identifiers.append(fallback)
    return identifiers


def _match_identifiers(
    identifiers: list[str],
    store: EvidenceStore,
    excluded_sources: set[str],
) -> list[str]:
    """Evidence ids of the original paper that mention one of ``identifiers``."""
    matched: list[str] = []
    seen: set[str] = set()
    for identifier in identifiers:
        needle = _collapse_dot_space(identifier).casefold()
        for item in store:
            if item.source_file in excluded_sources or item.evidence_id in seen:
                continue
            if needle in _collapse_dot_space(normalize_whitespace(item.content)).casefold():
                matched.append(item.evidence_id)
                seen.add(item.evidence_id)
                if len(matched) >= MAX_MATCHED_EVIDENCE:
                    return matched
    return matched


def _check_note(
    note: CorrectionNote,
    index: int,
    store: EvidenceStore,
    excluded_sources: set[str],
) -> CorrectionCheck:
    identifiers = _identifiers_for(
        note.affected_element,
        note.description,
        note.quote,
        note.original_value,
        note.corrected_value,
    )
    base = {
        "note_index": index,
        "description": note.description,
        "affected_element": note.affected_element,
        "identifiers": identifiers,
        "correction_evidence_id": note.source_evidence_id,
        "original_value": note.original_value,
        "corrected_value": note.corrected_value,
    }
    if not identifiers:
        return CorrectionCheck(
            **base,
            classification="not_computable",
            reason="no identifier (rs id, figure/table/column name) could be derived from the note",
        )
    matched = _match_identifiers(identifiers, store, excluded_sources)
    if not matched:
        return CorrectionCheck(
            **base,
            classification="not_computable",
            reason=f"identifier(s) {', '.join(identifiers)} not found in the paper evidence",
        )

    matched_items = [store.resolve(evidence_id) for evidence_id in matched]
    original = value_tokens(note.original_value)
    corrected = value_tokens(note.corrected_value)
    if original == corrected:  # the same value twice tells us nothing
        original = set()
    corrected_found = any(_contains_all(item.content, corrected) for item in matched_items)
    original_found = any(_contains_all(item.content, original) for item in matched_items)

    if corrected_found and not original_found:
        classification = "applied"
        reason = (
            f"the paper evidence already contains the corrected value "
            f"{note.corrected_value!r} next to {', '.join(identifiers)}"
        )
    elif original_found and not corrected_found:
        classification = "not_applied"
        reason = (
            f"the paper evidence still contains the original value "
            f"{note.original_value!r} next to {', '.join(identifiers)}"
        )
    elif original_found and corrected_found:
        classification = "not_computable"
        reason = (
            f"both the original value {note.original_value!r} and the corrected value "
            f"{note.corrected_value!r} appear next to {', '.join(identifiers)}"
        )
    elif not corrected and not original:
        classification = "not_computable"
        reason = (
            f"{', '.join(identifiers)} was located but the note states no comparable "
            "original/corrected value"
        )
    else:
        classification = "not_computable"
        reason = (
            f"{', '.join(identifiers)} was located but neither the original value "
            f"{note.original_value!r} nor the corrected value {note.corrected_value!r} appears"
        )
    return CorrectionCheck(
        **base,
        classification=classification,
        reason=reason,
        matched_evidence_ids=matched,
        original_value_found=original_found,
        corrected_value_found=corrected_found,
    )


# -------------------------------------------------- Mathys column-swap check
def _locate_source_file(paper_id: str, source_file: str, paper_dir: Path | None) -> Path | None:
    base = Path(paper_dir) if paper_dir is not None else DEFAULT_PAPERS_ROOT / paper_id
    candidate = base / source_file
    return candidate if candidate.is_file() else None


def _read_mathys_headers(path: Path) -> dict[str, tuple[str, str]]:
    """Y/Z header labels per sheet, read from the real workbook (read-only)."""
    from openpyxl import load_workbook

    headers: dict[str, tuple[str, str]] = {}
    workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
    try:
        for sheet_name in MATHYS_SHEETS:
            if sheet_name not in workbook.sheetnames:
                continue
            worksheet = workbook[sheet_name]
            row = next(
                worksheet.iter_rows(
                    min_row=MATHYS_HEADER_ROW + 1,
                    max_row=MATHYS_HEADER_ROW + 1,
                    min_col=MATHYS_Y_COL + 1,
                    max_col=MATHYS_Z_COL + 1,
                    values_only=True,
                )
            )
            y = "" if row[0] is None else str(row[0]).strip()
            z = "" if len(row) < 2 or row[1] is None else str(row[1]).strip()
            headers[sheet_name] = (y, z)
    finally:
        workbook.close()
    return headers


def mathys_column_swap_check(
    store: EvidenceStore,
    paper_dir: Path | None = None,
) -> CorrectionCheck | None:
    """Deterministic Y/Z header check for Mathys 2019 Supplementary Table 2.

    Reads columns Y and Z of the real workbook (openpyxl, read-only) and
    compares them with the author correction, which says the
    ``early.pathology.mean``/``late.pathology.mean`` labels were reversed.
    Returns ``None`` when the workbook is not part of the paper.
    """
    source = next(
        (item.source_file for item in store if item.source_file.endswith(MATHYS_TABLE_FILE)),
        None,
    )
    if source is None:
        return None
    paper_id = next(item.paper_id for item in store if item.source_file == source)

    stored: dict[str, dict[int, tuple[str, str]]] = {}
    for item in store:
        if (
            item.source_file == source
            and item.element_type == "xlsx_cell"
            and item.locator.get("row") == MATHYS_HEADER_ROW
            and item.locator.get("col") in (MATHYS_Y_COL, MATHYS_Z_COL)
        ):
            stored.setdefault(str(item.locator.get("sheet")), {})[
                int(item.locator["col"])
            ] = (item.content.strip(), item.evidence_id)

    path = _locate_source_file(paper_id, source, paper_dir)
    observed = _read_mathys_headers(path) if path is not None else {}

    labels: dict[str, tuple[str, str]] = {}
    evidence_ids: list[str] = []
    for sheet in MATHYS_SHEETS:
        if sheet in observed:
            labels[sheet] = observed[sheet]
        elif sheet in stored:
            labels[sheet] = (
                stored[sheet].get(MATHYS_Y_COL, ("", ""))[0],
                stored[sheet].get(MATHYS_Z_COL, ("", ""))[0],
            )
        for col in (MATHYS_Y_COL, MATHYS_Z_COL):
            entry = stored.get(sheet, {}).get(col)
            if entry is not None and entry[1] not in evidence_ids:
                evidence_ids.append(entry[1])
    if not labels:
        return None

    y_labels = {y for y, _ in labels.values()}
    z_labels = {z for _, z in labels.values()}
    source_kind = (
        "the distributed workbook" if observed else "the ingested workbook evidence"
    )
    check = CorrectionCheck(
        description=(
            "Author correction: Supplementary Table 2 column labels "
            "'early.pathology.mean' and 'late.pathology.mean' were reversed "
            "(columns Y and Z)"
        ),
        affected_element=(
            "Supplementary Table 2, sheets Ex, In, Ast, Oli, Opc, Mic, columns Y and Z"
        ),
        identifiers=[MATHYS_EARLY_LABEL, MATHYS_LATE_LABEL],
        correction_evidence_id="",
        matched_evidence_ids=evidence_ids,
        original_value=f"Y={MATHYS_Y_LABEL}, Z={MATHYS_Z_LABEL}",
        corrected_value=f"Y={MATHYS_EARLY_LABEL}, Z={MATHYS_LATE_LABEL}",
        determined_by="mathys-header",
    )
    if y_labels == {MATHYS_Y_LABEL} and z_labels == {MATHYS_Z_LABEL}:
        check.classification = "not_applied"
        check.original_value_found = True
        check.reason = (
            f"{source_kind} still labels column Y as {MATHYS_Y_LABEL!r} and column Z as "
            f"{MATHYS_Z_LABEL!r} in every checked sheet ({', '.join(sorted(labels))}); the "
            "published author correction says these labels were reversed, so the correction "
            "applies: values in Y/Z must be interpreted swapped "
            f"(Y = {MATHYS_EARLY_LABEL}, Z = {MATHYS_LATE_LABEL})"
        )
    elif y_labels == {MATHYS_EARLY_LABEL} and z_labels == {MATHYS_LATE_LABEL}:
        check.classification = "applied"
        check.corrected_value_found = True
        check.reason = (
            f"{source_kind} already has Y = {MATHYS_EARLY_LABEL!r} and "
            f"Z = {MATHYS_LATE_LABEL!r}; the author correction is applied"
        )
    else:
        check.classification = "not_computable"
        check.reason = (
            f"unexpected Y/Z header labels in {source_kind}: "
            + ", ".join(f"{sheet}: Y={y!r}, Z={z!r}" for sheet, (y, z) in sorted(labels.items()))
        )
    return check


def _mentions_pathology_swap(*texts: str) -> bool:
    combined = _collapse_dot_space(" ".join(texts).casefold())
    return (
        "pathology.mean" in combined
        and "early" in combined
        and "late" in combined
    )


def cross_check_corrections(
    notes: list[CorrectionNote],
    store: EvidenceStore,
    paper_dir: Path | None = None,
) -> list[CorrectionCheck]:
    """Locate each correction's identifiers in the paper and classify it.

    ``applied`` means the paper already shows the corrected value,
    ``not_applied`` means it still shows the original one (a documented
    problem), and ``not_computable`` means the value could not be located (the
    reason says why). The Mathys Y/Z swap is verified from the real workbook
    header whenever the correction mentions those columns.
    """
    excluded = set(_correction_sources(store))
    swap_mentioned = _mentions_pathology_swap(
        *[
            " ".join(
                filter(
                    None,
                    [
                        note.description,
                        note.affected_element,
                        note.quote,
                        note.original_value or "",
                        note.corrected_value or "",
                    ],
                )
            )
            for note in notes
        ],
        *[
            item.content
            for item in store
            if item.source_file in excluded and item.element_type == "page_text"
        ],
    )
    swap_check = mathys_column_swap_check(store, paper_dir) if swap_mentioned else None

    checks: list[CorrectionCheck] = []
    if swap_check is not None:
        checks.append(swap_check)
    for index, note in enumerate(notes):
        if swap_check is not None and _mentions_pathology_swap(
            note.description,
            note.affected_element,
            note.quote,
            note.original_value or "",
            note.corrected_value or "",
        ):
            continue  # already covered by the deterministic header check
        checks.append(_check_note(note, index, store, excluded))

    for number, check in enumerate(checks, start=1):
        if not check.check_id:
            check.check_id = f"CC{number}"
    return checks


# ------------------------------------------------------------- claim tie-in
def tie_corrections_to_claims(
    report: CorrectionReport,
    claims: list[Claim],
    checks: list[EvidenceCheck],
) -> list[str]:
    """Tie ``not_applied`` corrections to checked claims.

    A claim is tied when it mentions the correction's identifier, cites one of
    the matched evidence ids (directly or through a check citation). When the
    original value was located the claim's computation is set to ``mismatch``
    (which can raise the recommendation through the existing rules); otherwise
    a missing-information entry is returned.
    """
    missing: list[str] = []
    checks_by_claim = {check.claim_id: check for check in checks}
    for correction in report.checks:
        if correction.classification != "not_applied":
            continue
        needles = [identifier.casefold() for identifier in correction.identifiers if identifier]
        matched = set(correction.matched_evidence_ids)
        for claim in claims:
            if claim.claim_id in correction.claim_ids:
                continue
            tied = any(needle in claim.text.casefold() for needle in needles)
            if not tied and claim.source.evidence_id in matched:
                tied = True
            target = checks_by_claim.get(claim.claim_id)
            if not tied and target is not None:
                tied = any(citation.evidence_id in matched for citation in target.citations)
            if not tied:
                continue
            correction.claim_ids.append(claim.claim_id)
            if target is None:
                continue
            if correction.original_value_found:
                target.computation = ComputationRecord(
                    method=(
                        f"correction {correction.check_id}: {correction.description} -- the paper "
                        f"still shows {correction.original_value!r}; the correction says "
                        f"{correction.corrected_value!r}"
                    ),
                    reported=correction.original_value,
                    recomputed=correction.corrected_value,
                    result="mismatch",
                )
            else:
                missing.append(
                    f"{claim.claim_id}: correction {correction.check_id} affects this claim but "
                    f"the mismatch cannot be computed ({correction.reason})"
                )
    return missing


__all__ = [
    "CORRECTION_NAME_HINTS",
    "CorrectionCheck",
    "CorrectionNote",
    "CorrectionReport",
    "DEFAULT_PAPERS_ROOT",
    "MATHYS_EARLY_LABEL",
    "MATHYS_LATE_LABEL",
    "MATHYS_SHEETS",
    "MATHYS_TABLE_FILE",
    "cross_check_corrections",
    "extract_correction_notes",
    "find_correction_documents",
    "mathys_column_swap_check",
    "tie_corrections_to_claims",
    "value_tokens",
]
