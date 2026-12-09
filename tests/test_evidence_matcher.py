"""Unit tests for deterministic candidate retrieval.

The paper-03 test reuses the ingested evidence when available; it never calls
an LLM (retrieval is purely heuristic).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sciaudit.analysis.evidence_matcher import (
    canonical_numbers,
    retrieve_candidates,
    tokenize,
)
from sciaudit.ingestion.evidence_store import EvidenceStore, make_evidence
from sciaudit.ingestion.inventory import ingest_paper
from sciaudit.models.schemas import Claim, CitationRef

REPO_ROOT = Path(__file__).resolve().parents[1]
PAPERS_DIR = REPO_ROOT / "ai-robotix-hackathon" / "AI_Robotix_Hackathon_Papers"
PAPER_03 = PAPERS_DIR / "03_Strittmatter_1993_APOE_Alzheimers"


def _paper_03_store(tmp_path: Path) -> EvidenceStore:
    ingested = sorted(REPO_ROOT.glob("output/03_*/evidence.jsonl"))
    if ingested:
        return EvidenceStore.load_jsonl(ingested[0])
    if not PAPER_03.is_dir():
        pytest.skip("paper 03 is not available in this checkout")
    ingest_paper(PAPER_03, tmp_path / "output")
    return EvidenceStore.load_jsonl(tmp_path / "output" / PAPER_03.name / "evidence.jsonl")


def _paper_03_claims() -> list[Claim]:
    cached = sorted(REPO_ROOT.glob("output/03_*/claims.json"))
    if not cached:
        pytest.skip("paper 03 claims cache is not available")
    payload = json.loads(cached[0].read_text(encoding="utf-8"))
    return [Claim.model_validate(entry) for entry in payload["claims"]]


def test_paper_03_c5_retrieves_cells_from_both_csvs(tmp_path: Path) -> None:
    store = _paper_03_store(tmp_path)
    claim = next(claim for claim in _paper_03_claims() if claim.claim_id == "C5")

    candidates = retrieve_candidates(store, claim, k=28)

    assert claim.source.evidence_id == candidates[0].evidence_id
    csv_files = {
        item.source_file.rsplit("/", 1)[-1]
        for item in candidates
        if item.element_type == "csv_cell"
    }
    assert {
        "table_1_allele_frequencies.csv",
        "reported_e4_frequency_one_patient_per_family.csv",
    } <= csv_files


def test_source_evidence_is_first_and_k_is_respected() -> None:
    source = make_evidence(
        paper_id="p",
        source_file="paper.pdf",
        file_type="pdf",
        element_type="page_text",
        locator={"page": 1, "block": 0},
        locator_suffix="p1:b0",
        content="The treatment reduced tumor volume by 42 percent.",
    )
    others = [
        make_evidence(
            paper_id="p",
            source_file="paper.pdf",
            file_type="pdf",
            element_type="page_text",
            locator={"page": page, "block": 0},
            locator_suffix=f"p{page}:b0",
            content=text,
        )
        for page, text in (
            (2, "Tumor volume was measured in every cohort."),
            (3, "The treatment reduced tumor volume in mice."),
            (4, "Unrelated methodology discussion."),
        )
    ]
    store = EvidenceStore([source, *others])
    claim = Claim(
        claim_id="C1",
        text="Treatment reduced tumor volume by 42 percent.",
        source=CitationRef(evidence_id=source.evidence_id),
    )

    candidates = retrieve_candidates(store, claim, k=2)

    assert len(candidates) == 2
    assert candidates[0].evidence_id == source.evidence_id


def test_tokenize_keeps_numbers_and_drops_stopwords() -> None:
    tokens = tokenize("The frequency was 0.50 in the affected group")
    assert "0.50" in tokens
    assert "frequency" in tokens
    assert "the" not in tokens


def test_canonical_numbers_normalizes_formats() -> None:
    assert canonical_numbers("0.50 and 0.5 and 1,000") == {"0.5", "1000"}
