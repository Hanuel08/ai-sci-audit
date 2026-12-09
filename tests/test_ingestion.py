"""End-to-end ingestion tests against the example paper collection.

The papers are competition material and are not redistributed with the
repository, so paper-dependent tests skip cleanly when they are absent.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.ingestion.inventory import ingest_paper
from sciaudit.ingestion.pdf_parser import parse_pdf
from sciaudit.ingestion.tabular import read_tabular
from sciaudit.models.schemas import CitationRef
from sciaudit.verification.citation_validator import validate_citation

REPO_ROOT = Path(__file__).resolve().parents[1]
PAPERS_DIR = REPO_ROOT / "ai-robotix-hackathon" / "AI_Robotix_Hackathon_Papers"
PAPER_03 = PAPERS_DIR / "03_Strittmatter_1993_APOE_Alzheimers"
PAPER_04 = PAPERS_DIR / "04_Parsons_2008_Glioblastoma"
PAPER_05 = PAPERS_DIR / "05_Mathys_2019_Alzheimers_Single_Cell"

requires_papers = pytest.mark.skipif(
    not PAPERS_DIR.is_dir(), reason="example papers are not present in this checkout"
)


def _ingest_paper_03(tmp_path: Path):
    return ingest_paper(PAPER_03, tmp_path)


@requires_papers
def test_ingest_paper_03_end_to_end(tmp_path: Path) -> None:
    result = _ingest_paper_03(tmp_path)

    assert result.paper_id == PAPER_03.name
    assert len(result.inventory) == 4
    assert {entry.relative_path for entry in result.inventory} == {
        "paper.pdf",
        "README.md",
        "data/table_1_allele_frequencies.csv",
        "data/reported_e4_frequency_one_patient_per_family.csv",
    }
    assert all(entry.status == "parsed" for entry in result.inventory), [
        (entry.relative_path, entry.status, entry.error) for entry in result.inventory
    ]

    # PDF pages were parsed with 1-based page numbers.
    pdf_entry = next(entry for entry in result.inventory if entry.format == "pdf")
    page_count = pdf_entry.metadata["pages"]
    assert page_count > 0
    assert pdf_entry.evidence_locations
    page_items = [
        item
        for item in result.evidence
        if item.element_type == "page_text" and item.metadata.get("kind") == "page_full_text"
    ]
    page_numbers = {item.locator["page"] for item in page_items}
    assert page_numbers, "expected full-page evidence with page numbers"
    assert all(1 <= number <= page_count for number in page_numbers)
    block_items = [
        item for item in result.evidence if item.element_type in {"page_text", "section", "figure_caption"}
        and "block" in item.locator
    ]
    assert block_items
    assert all(item.locator["page"] >= 1 for item in block_items)

    # CSV cells are addressable by row/column.
    csv_cells = [item for item in result.evidence if item.element_type == "csv_cell"]
    assert csv_cells
    assert all({"row", "col"} <= set(item.locator) for item in csv_cells)

    # Every sampled evidence_id resolves back to the same item.
    store = EvidenceStore.load_jsonl(tmp_path / PAPER_03.name / "evidence.jsonl")
    assert len(store) == len(result.evidence)
    step = max(1, len(result.evidence) // 25)
    for item in result.evidence[::step]:
        resolved = store.resolve(item.evidence_id)
        assert resolved.evidence_id == item.evidence_id
        assert resolved.content_hash == item.content_hash

    # inventory.json is written as a list of file entries.
    inventory = json.loads((tmp_path / PAPER_03.name / "inventory.json").read_text(encoding="utf-8"))
    assert isinstance(inventory, list)
    assert len(inventory) == 4
    assert all(entry["sha256"] for entry in inventory)


@requires_papers
def test_validator_accepts_real_pdf_quote_and_rejects_fabricated(tmp_path: Path) -> None:
    _ingest_paper_03(tmp_path)
    store = EvidenceStore.load_jsonl(tmp_path / PAPER_03.name / "evidence.jsonl")

    item = next(
        evidence
        for evidence in store
        if evidence.element_type == "page_text"
        and "block" in evidence.locator
        and len(evidence.content) > 300
    )
    quote = next(line.strip() for line in item.content.splitlines() if len(line.strip()) > 40)

    accepted = validate_citation(
        CitationRef(evidence_id=item.evidence_id, quote_or_value=quote), store
    )
    assert accepted.valid, accepted.reason
    assert accepted.matched_content

    fabricated = validate_citation(
        CitationRef(
            evidence_id=item.evidence_id,
            quote_or_value="Fabricated evidence: the authors proved that unicorns cause Alzheimer disease.",
        ),
        store,
    )
    assert not fabricated.valid
    assert fabricated.matched_content is None

    missing = validate_citation(
        CitationRef(evidence_id=f"{PAPER_03.name}/paper.pdf#p1:b9999"), store
    )
    assert not missing.valid


@requires_papers
def test_paper_05_legacy_xls_is_read() -> None:
    xls_path = PAPER_05 / "data" / "supplementary_table_08.xls"
    if not xls_path.exists():
        pytest.skip("paper 05 legacy .xls file is not present")
    result = read_tabular(xls_path)
    assert result.error is None, result.error
    assert result.sheets
    assert any(sheet.n_rows > 0 for sheet in result.sheets)
    assert result.indexed_cells > 0
    assert all(sheet.n_cols >= 0 for sheet in result.sheets)


@requires_papers
def test_paper_04_rda_is_read_or_recorded_as_failed() -> None:
    rda_path = PAPER_04 / "data" / "ParsonsGBM08.rda"
    if not rda_path.exists():
        pytest.skip("paper 04 .rda file is not present")
    result = read_tabular(rda_path)
    if result.error:
        # Recorded as failed with a reason; never crashes the paper.
        assert result.sheets == []
        assert result.error
    else:
        assert result.sheets
        assert result.indexed_cells > 0
        assert all(sheet.columns for sheet in result.sheets)


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext is not installed")
@requires_papers
def test_pdf_parser_falls_back_to_pdftotext(monkeypatch: pytest.MonkeyPatch) -> None:
    import sciaudit.ingestion.pdf_parser as pdf_parser

    def _boom(*args, **kwargs):
        raise RuntimeError("synthetic pymupdf failure")

    monkeypatch.setattr(pdf_parser.pymupdf, "open", _boom)
    result = parse_pdf(PAPER_03 / "paper.pdf")
    assert result.used_fallback
    assert result.parser == "pdftotext"
    assert result.fallback_reason and "synthetic pymupdf failure" in result.fallback_reason
    assert result.pages


def test_ingest_unsupported_file_is_recorded(tmp_path: Path) -> None:
    paper_dir = tmp_path / "papers" / "99_Test_Paper"
    paper_dir.mkdir(parents=True)
    (paper_dir / "notes.bin").write_bytes(b"\x00\x01\x02")
    (paper_dir / "README.md").write_text("# Notes\n\nSome text.\n", encoding="utf-8")

    result = ingest_paper(paper_dir, tmp_path / "out")
    by_name = {entry.relative_path: entry for entry in result.inventory}
    assert by_name["notes.bin"].status == "unsupported"
    assert by_name["README.md"].status == "parsed"
    assert by_name["README.md"].evidence_locations
    assert any(item.element_type == "markdown" for item in result.evidence)
