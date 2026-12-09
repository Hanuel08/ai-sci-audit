"""Unit tests for deterministic citation validation."""

from __future__ import annotations

import pytest

from sciaudit.ingestion.evidence_store import EvidenceStore, make_evidence
from sciaudit.models.schemas import CitationRef
from sciaudit.verification.citation_validator import normalize_whitespace, validate_citation


def _item(content: str, suffix: str = "p1:b0"):
    return make_evidence(
        paper_id="paper_x",
        source_file="paper.pdf",
        file_type="pdf",
        element_type="page_text",
        locator={"page": 1, "block": 0},
        locator_suffix=suffix,
        content=content,
    )


@pytest.fixture()
def store() -> EvidenceStore:
    return EvidenceStore(
        [
            _item(
                "The APOE4 allele frequency was 0.52 in familial cases and 0.16 in controls."
            ),
            _item(
                "Table 1 reports 30 affected people with a mean age of 65.2 years.",
                suffix="p2:b1",
            ),
        ]
    )


def test_exact_quote_is_valid(store: EvidenceStore) -> None:
    result = validate_citation(
        CitationRef(
            evidence_id="paper_x/paper.pdf#p1:b0",
            quote_or_value="allele frequency was 0.52 in familial cases",
        ),
        store,
    )
    assert result.valid, result.reason
    assert result.matched_content


def test_whitespace_is_normalized(store: EvidenceStore) -> None:
    quote = "The APOE4 allele\nfrequency   was 0.52 in familial cases"
    result = validate_citation(
        CitationRef(evidence_id="paper_x/paper.pdf#p1:b0", quote_or_value=quote), store
    )
    assert normalize_whitespace(quote) == "The APOE4 allele frequency was 0.52 in familial cases"
    assert result.valid, result.reason


def test_fuzzy_quote_is_valid(store: EvidenceStore) -> None:
    # Small typo ("control" instead of "controls") still matches with ratio >= 0.85.
    quote = "The APOE4 allele frequency was 0.52 in familial cases and 0.16 in control."
    result = validate_citation(
        CitationRef(evidence_id="paper_x/paper.pdf#p1:b0", quote_or_value=quote), store
    )
    assert result.valid, result.reason
    assert "difflib" in result.reason


def test_fabricated_quote_is_rejected(store: EvidenceStore) -> None:
    result = validate_citation(
        CitationRef(
            evidence_id="paper_x/paper.pdf#p1:b0",
            quote_or_value="Unicorns dominate the moon and cause all disease.",
        ),
        store,
    )
    assert not result.valid
    assert result.matched_content is None


def test_numeric_mismatch_is_rejected_even_when_text_is_similar(store: EvidenceStore) -> None:
    # Text is nearly identical, but 0.99 never appears in the evidence content.
    quote = "The APOE4 allele frequency was 0.99 in familial cases and 0.16 in controls."
    result = validate_citation(
        CitationRef(evidence_id="paper_x/paper.pdf#p1:b0", quote_or_value=quote), store
    )
    assert not result.valid
    assert "numeric" in result.reason
    assert result.matched_content is None


def test_equivalent_number_formatting_is_accepted(store: EvidenceStore) -> None:
    # 0.520 is numerically the same as 0.52.
    quote = "The APOE4 allele frequency was 0.520 in familial cases"
    result = validate_citation(
        CitationRef(evidence_id="paper_x/paper.pdf#p1:b0", quote_or_value=quote), store
    )
    assert result.valid, result.reason


def test_unknown_evidence_id_is_rejected(store: EvidenceStore) -> None:
    result = validate_citation(
        CitationRef(evidence_id="paper_x/paper.pdf#p9:b99", quote_or_value="anything"),
        store,
    )
    assert not result.valid
    assert "does not exist" in result.reason


def test_no_quote_is_valid_when_evidence_exists(store: EvidenceStore) -> None:
    result = validate_citation(CitationRef(evidence_id="paper_x/paper.pdf#p1:b0"), store)
    assert result.valid
    assert result.matched_content


def test_duplicate_evidence_ids_are_rejected() -> None:
    item = _item("duplicate content")
    with pytest.raises(ValueError, match="duplicate evidence_id"):
        EvidenceStore([item, item])
