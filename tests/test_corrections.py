"""Tests for the corrections stage: extraction, grounding and cross-checks.

Everything runs offline: the LLM client is faked and the evidence comes from
the real ingested papers (or a real ingestion into a temporary directory when
the checked-in output is absent). The Meigs correction PDF and the Mathys
workbook are read-only inputs.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sciaudit.analysis.corrections import (
    CorrectionCheck,
    CorrectionNote,
    CorrectionReport,
    cross_check_corrections,
    extract_correction_notes,
    find_correction_documents,
    mathys_column_swap_check,
    tie_corrections_to_claims,
    value_tokens,
)
from sciaudit.analysis.llm_client import LLMResult
from sciaudit.ingestion.evidence_store import EvidenceStore, make_evidence
from sciaudit.ingestion.inventory import ingest_paper
from sciaudit.models.schemas import (
    CitationRef,
    Claim,
    Dossier,
    EvidenceCheck,
    FileInventoryEntry,
)
from sciaudit.reporting.dossier_generator import generate_dossier
from sciaudit.verification.citation_validator import validate_citation

REPO_ROOT = Path(__file__).resolve().parents[1]
PAPERS_DIR = REPO_ROOT / "papers"
PAPER_01 = PAPERS_DIR / "01_Meigs_2008_Type_2_Diabetes"
PAPER_05 = PAPERS_DIR / "05_Mathys_2019_Alzheimers_Single_Cell"


def _store_for(paper_dir: Path, tmp_path: Path) -> EvidenceStore:
    """Evidence of a paper: checked-in output if present, else a real ingestion."""
    prefix = paper_dir.name.split("_", 1)[0]
    ingested = sorted(REPO_ROOT.glob(f"output/{prefix}_*/evidence.jsonl"))
    if ingested:
        return EvidenceStore.load_jsonl(ingested[0])
    if not paper_dir.is_dir():
        pytest.skip(f"{paper_dir.name} is not available in this checkout")
    ingest_paper(paper_dir, tmp_path / "output")
    return EvidenceStore.load_jsonl(tmp_path / "output" / paper_dir.name / "evidence.jsonl")


def _correction_page(store: EvidenceStore, paper_id: str) -> Any:
    return next(
        item
        for item in store
        if item.source_file.endswith("supplements/correction.pdf")
        and item.element_type == "page_text"
        and item.locator.get("block") is None
        and item.paper_id == paper_id
    )


class _FakeCorrectionClient:
    """Stand-in for LLMClient.complete_json with a scripted payload."""

    offline = False
    settings = SimpleNamespace(llm_model_fast="fake/fast")

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[list[dict[str, str]]] = []

    def complete_json(self, messages: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResult]:
        self.calls.append(list(messages))
        return self.payload, LLMResult(
            content=json.dumps(self.payload),
            model_requested="fake/fast",
            model_used="fake/fast",
            usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            latency_ms=1.0,
            cached=False,
        )


def _inventory_entry(relative_path: str, fmt: str = "pdf") -> FileInventoryEntry:
    return FileInventoryEntry(
        relative_path=relative_path,
        format=fmt,
        size_bytes=1,
        sha256="0" * 64,
        capabilities=["pdf_text"] if fmt == "pdf" else ["tabular_data"],
        status="parsed",
    )


# ----------------------------------------------------------------------- Meigs
@pytest.mark.requires_papers
def test_meigs_correction_note_is_extracted_and_grounded(tmp_path: Path) -> None:
    store = _store_for(PAPER_01, tmp_path)
    paper_id = PAPER_01.name
    page = _correction_page(store, paper_id)
    quote = (
        "in the data for rs864745, the value under Published P Value should read 4.6×10−5"
    )
    assert quote in " ".join(page.content.split())
    fabricated = "The authors retract the entire paper because every number was invented."
    table_cell = f"{paper_id}/paper.pdf#p3:table4:r0:c0"

    client = _FakeCorrectionClient(
        {
            "notes": [
                {
                    "description": "rs864745 Published P Value should read 4.6×10−5",
                    "affected_element": "Table 2, Published P Value column, rs864745",
                    "original_value": None,
                    "corrected_value": "4.6×10−5",
                    "source_evidence_id": page.evidence_id,
                    "quote": quote,
                },
                {
                    "description": "fabricated correction",
                    "affected_element": "Table 2",
                    "source_evidence_id": page.evidence_id,
                    "quote": fabricated,
                },
                {
                    "description": "note citing the paper instead of the correction",
                    "affected_element": "Table 2, rs864745",
                    "source_evidence_id": table_cell,
                    "quote": "rs864745",
                },
            ]
        }
    )

    result = extract_correction_notes(store, client, paper_id)  # type: ignore[arg-type]

    assert len(result.notes) == 1
    note = result.notes[0]
    assert note.corrected_value == "4.6×10−5"
    assert note.source_evidence_id.startswith(f"{paper_id}/supplements/correction.pdf#")
    assert validate_citation(
        CitationRef(evidence_id=note.source_evidence_id, quote_or_value=note.quote), store
    ).valid

    reasons = [rejected.reason for rejected in result.rejected]
    assert len(reasons) == 2
    assert any("quote not found" in reason for reason in reasons)
    assert any("does not belong to a correction document" in reason for reason in reasons)
    assert result.model_used == "fake/fast"
    assert result.usage["total_tokens"] == 150
    assert result.stats == {"returned": 3, "kept": 1, "rejected": 2}

    # The prompt only carries correction-document evidence.
    prompt = client.calls[0][-1]["content"]
    assert "correction.pdf#" in prompt
    assert "paper.pdf#" not in prompt


def test_find_correction_documents_matches_names_and_page_notices() -> None:
    inventory = [
        _inventory_entry("paper.pdf"),
        _inventory_entry("supplements/correction.pdf"),
        _inventory_entry("data/table.csv", fmt="csv"),
    ]
    found = find_correction_documents(inventory)
    assert [entry.relative_path for entry in found] == ["supplements/correction.pdf"]

    notice_store = EvidenceStore(
        [
            make_evidence(
                paper_id="p",
                source_file="supplements/notice.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 0},
                locator_suffix="p1:b0",
                content="Erratum: Table 2 of the article lists a wrong P value.",
            )
        ]
    )
    found = find_correction_documents(
        [_inventory_entry("paper.pdf"), _inventory_entry("supplements/notice.pdf")],
        notice_store,
    )
    assert [entry.relative_path for entry in found] == ["supplements/notice.pdf"]


# ----------------------------------------------------------------- cross-check
@pytest.mark.requires_papers
def test_cross_check_locates_rs864745_in_the_meigs_paper(tmp_path: Path) -> None:
    store = _store_for(PAPER_01, tmp_path)
    paper_id = PAPER_01.name
    page = _correction_page(store, paper_id)
    note = CorrectionNote(
        description="rs864745 Published P Value should read 4.6×10−5",
        affected_element="Table 2, Published P Value column, rs864745",
        original_value=None,
        corrected_value="4.6×10−5",
        source_evidence_id=page.evidence_id,
        quote="the value under Published P Value should read 4.6×10−5",
    )

    checks = cross_check_corrections([note], store)

    assert len(checks) == 1
    check = checks[0]
    # The paper we ship already shows the corrected value next to rs864745.
    assert check.classification == "applied"
    assert check.corrected_value_found
    assert check.matched_evidence_ids
    for evidence_id in check.matched_evidence_ids:
        assert evidence_id in store
    assert any(
        "rs864745" in store.get(evidence_id).content for evidence_id in check.matched_evidence_ids
    )
    assert any(
        "4.6×10−5" in store.get(evidence_id).content for evidence_id in check.matched_evidence_ids
    )


def test_cross_check_flags_an_unapplied_correction() -> None:
    store = EvidenceStore(
        [
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 0},
                locator_suffix="p1:b0",
                content="The P value for rs123 was 0.05 in the discovery cohort.",
            ),
            make_evidence(
                paper_id="p",
                source_file="supplements/correction.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 0},
                locator_suffix="p1:b0",
                content="Correction: the P value for rs123 should read 4.6×10−5.",
            ),
        ]
    )
    note = CorrectionNote(
        description="rs123 P value was wrong",
        affected_element="Table 1, rs123 P value",
        original_value="0.05",
        corrected_value="4.6×10−5",
        source_evidence_id="p/supplements/correction.pdf#p1:b0",
        quote="the P value for rs123 should read 4.6×10−5",
    )

    check = cross_check_corrections([note], store)[0]

    assert check.classification == "not_applied"
    assert check.original_value_found
    assert check.matched_evidence_ids == ["p/paper.pdf#p1:b0"]
    gaps = CorrectionReport(paper_id="p", checks=[check]).to_gaps()
    assert gaps.documented_problems
    assert "p/paper.pdf#p1:b0" in gaps.documented_problems[0]
    entries = CorrectionReport(paper_id="p", checks=[check]).to_data_code_entries()
    assert entries.failed


def test_cross_check_is_not_computable_when_the_identifier_is_absent() -> None:
    store = EvidenceStore(
        [
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 0},
                locator_suffix="p1:b0",
                content="A completely unrelated paragraph about cohort recruitment.",
            )
        ]
    )
    note = CorrectionNote(
        description="rs999 P value",
        affected_element="Table 3, rs999",
        corrected_value="1e-8",
        source_evidence_id="p/supplements/correction.pdf#p1:b0",
        quote="rs999",
    )

    check = cross_check_corrections([note], store)[0]

    assert check.classification == "not_computable"
    assert "not found" in check.reason
    assert CorrectionReport(paper_id="p", checks=[check]).to_gaps().missing_information


# ---------------------------------------------------------------------- Mathys
@pytest.mark.requires_papers
def test_mathys_column_swap_check_reads_the_real_workbook(tmp_path: Path) -> None:
    store = _store_for(PAPER_05, tmp_path)

    check = mathys_column_swap_check(store, paper_dir=PAPER_05)

    assert check is not None
    assert check.classification == "not_applied"
    assert check.determined_by == "mathys-header"
    assert "swapped" in check.reason
    assert "Ex" in check.reason
    assert check.matched_evidence_ids
    for evidence_id in check.matched_evidence_ids:
        assert evidence_id in store
    contents = {store.get(evidence_id).content for evidence_id in check.matched_evidence_ids}
    assert contents == {"early.pathology.mean", "late.pathology.mean"}

    table = f"{PAPER_05.name}/data/supplementary_table_02.xlsx"
    assert store.get(f"{table}#sheet:Ex:r1:c24").content == "late.pathology.mean"
    assert store.get(f"{table}#sheet:Ex:r1:c25").content == "early.pathology.mean"


@pytest.mark.requires_papers
def test_cross_check_includes_the_mathys_swap_from_the_correction_text(tmp_path: Path) -> None:
    store = _store_for(PAPER_05, tmp_path)

    checks = cross_check_corrections([], store, paper_dir=PAPER_05)

    swap = [check for check in checks if check.determined_by == "mathys-header"]
    assert len(swap) == 1
    assert swap[0].classification == "not_applied"
    assert swap[0].check_id == "CC1"


# --------------------------------------------------------------- dossier glue
class _FakeReportingClient:
    offline = False
    settings = SimpleNamespace(
        llm_model_strong="fake/strong",
        model_ids=lambda: {"strong": "fake/strong"},
    )

    def complete(self, messages: Any, **kwargs: Any) -> LLMResult:
        return LLMResult(
            content="One claim was verified against the evidence.",
            model_requested="fake/strong",
            model_used="fake/strong",
        )

    def complete_json(self, messages: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResult]:
        payload: dict[str, Any] = {"questions": [], "gaps": [], "justification": "C1 is evidence-backed."}
        return payload, LLMResult(
            content=json.dumps(payload),
            model_requested="fake/strong",
            model_used="fake/strong",
        )


def _dossier_inputs() -> tuple[EvidenceStore, list[Claim], list[EvidenceCheck], CorrectionReport]:
    source_id = "p/paper.pdf#p1:b0"
    store = EvidenceStore(
        [
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 0},
                locator_suffix="p1:b0",
                content="The P value for rs123 was 0.05 in the discovery cohort.",
            )
        ]
    )
    claims = [
        Claim(
            claim_id="C1",
            text="The P value for rs123 was 0.05.",
            source=CitationRef(evidence_id=source_id),
        )
    ]
    checks = [
        EvidenceCheck(
            claim_id="C1",
            verdict="Verified",
            confidence=0.9,
            rationale="The quoted P value matches the evidence.",
            citations=[CitationRef(evidence_id=source_id, quote_or_value="P value for rs123 was 0.05")],
        )
    ]
    report = CorrectionReport(
        paper_id="p",
        checks=[
            CorrectionCheck(
                check_id="CC1",
                description="rs123 P value should read 4.6×10−5",
                affected_element="Table 1, rs123",
                identifiers=["rs123"],
                classification="not_applied",
                reason="the paper evidence still contains the original value '0.05' next to rs123",
                matched_evidence_ids=[source_id],
                original_value="0.05",
                corrected_value="4.6×10−5",
                original_value_found=True,
            )
        ],
    )
    return store, claims, checks, report


def test_correction_gaps_and_mismatch_reach_the_dossier() -> None:
    store, claims, checks, report = _dossier_inputs()

    missing = tie_corrections_to_claims(report, claims, checks)

    assert missing == []
    assert report.checks[0].claim_ids == ["C1"]
    assert checks[0].computation is not None
    assert checks[0].computation.result == "mismatch"

    dossier = generate_dossier(
        "p",
        "Paper P",
        claims,
        checks,
        store,
        _FakeReportingClient(),  # type: ignore[arg-type]
        correction_gaps=report.to_gaps(),
    )

    assert any(
        "CC1" in entry and "p/paper.pdf#p1:b0" in entry
        for entry in dossier.reporting_gaps.documented_problems
    )
    assert dossier.recommendation.decision == "Major revision"
    Dossier.model_validate(dossier.model_dump())


def test_dossier_without_correction_gaps_is_unchanged() -> None:
    store, claims, checks, _ = _dossier_inputs()

    dossier = generate_dossier(
        "p", "Paper P", claims, checks, store, _FakeReportingClient()  # type: ignore[arg-type]
    )

    assert not any("CORRECTION" in entry for entry in dossier.reporting_gaps.documented_problems)
    assert dossier.recommendation.decision == "Accept"


def test_tie_reports_missing_information_when_mismatch_is_not_demonstrable() -> None:
    _, claims, checks, report = _dossier_inputs()
    report.checks[0].original_value_found = False
    report.checks[0].original_value = None

    missing = tie_corrections_to_claims(report, claims, checks)

    assert len(missing) == 1
    assert "cannot be computed" in missing[0]


def test_value_tokens_normalize_pdf_notation() -> None:
    assert value_tokens("4.6×10−5") == value_tokens("4.6e-5")
    assert value_tokens("0.050") == value_tokens("0.05")
    assert value_tokens("no numbers here") == set()
