"""Unit tests for the per-claim verdict engine.

The LLM client is faked: no network and no API key are needed. The tests pin
the deterministic guarantees around the model output: invalid citations are
dropped, unsupported Verified/Contradicted verdicts are downgraded, and no
LLM call happens when there is no candidate evidence.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sciaudit.analysis.llm_client import LLMError, LLMResult
from sciaudit.analysis.verdict_engine import verify_claim
from sciaudit.ingestion.evidence_store import EvidenceStore, make_evidence
from sciaudit.ingestion.inventory import ingest_paper
from sciaudit.models.schemas import Claim, CitationRef, ComputationRecord
from sciaudit.verification.citation_validator import normalize_evidence_id

CONTENT = "The APOE4 allele frequency was 0.52 in familial cases and 0.16 in controls."
REPO_ROOT = Path(__file__).resolve().parents[1]
PAPER_03 = (
    REPO_ROOT
    / "ai-robotix-hackathon"
    / "AI_Robotix_Hackathon_Papers"
    / "03_Strittmatter_1993_APOE_Alzheimers"
)


def _store() -> EvidenceStore:
    return EvidenceStore(
        [
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 0},
                locator_suffix="p1:b0",
                content=CONTENT,
            )
        ]
    )


def _source_id(store: EvidenceStore) -> str:
    return next(iter(store)).evidence_id


def _paper_03_store(tmp_path: Path) -> EvidenceStore:
    """The real ingested store for paper 03, when the checkout has it."""
    ingested = sorted(REPO_ROOT.glob("output/03_*/evidence.jsonl"))
    if ingested:
        return EvidenceStore.load_jsonl(ingested[0])
    if not PAPER_03.is_dir():
        pytest.skip("paper 03 is not available in this checkout")
    ingest_paper(PAPER_03, tmp_path / "output")
    return EvidenceStore.load_jsonl(tmp_path / "output" / PAPER_03.name / "evidence.jsonl")


def _claim(store: EvidenceStore) -> Claim:
    return Claim(
        claim_id="C1",
        text="APOE4 frequency was 0.52 in familial cases.",
        source=CitationRef(evidence_id=_source_id(store)),
    )


class _FakeClient:
    def __init__(self, payload: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.payload = payload or {}
        self.error = error
        self.calls = 0

    def complete_json(self, messages: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResult]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.payload, LLMResult(
            content=json.dumps(self.payload),
            model_requested="fake/strong",
            model_used="fake/strong",
        )


def test_fabricated_citation_is_dropped_and_verdict_downgraded() -> None:
    store = _store()
    client = _FakeClient(
        {
            "verdict": "Verified",
            "confidence": 0.9,
            "rationale": "The evidence supports the claim.",
            "citations": [
                {
                    "evidence_id": _source_id(store),
                    "quote": "Unicorns dominate the moon and cure every disease.",
                }
            ],
        }
    )

    check = verify_claim(_claim(store), list(store), client)  # type: ignore[arg-type]

    assert check.verdict == "Cannot be assessed"
    assert check.citations == []
    assert check.confidence <= 0.3
    assert "Downgraded" in check.rationale


def test_unknown_evidence_id_is_dropped_and_verdict_downgraded() -> None:
    store = _store()
    client = _FakeClient(
        {
            "verdict": "Contradicted",
            "confidence": 0.8,
            "rationale": "The numbers disagree.",
            "citations": [
                {"evidence_id": "p/paper.pdf#p9:b99", "quote": "anything"}
            ],
        }
    )

    check = verify_claim(_claim(store), list(store), client)  # type: ignore[arg-type]

    assert check.verdict == "Cannot be assessed"
    assert check.citations == []


def test_valid_citation_keeps_the_verdict() -> None:
    store = _store()
    client = _FakeClient(
        {
            "verdict": "Verified",
            "confidence": 0.9,
            "rationale": "The quoted frequency matches.",
            "citations": [
                {"evidence_id": _source_id(store), "quote": "0.52 in familial cases"}
            ],
        }
    )

    check = verify_claim(_claim(store), list(store), client)  # type: ignore[arg-type]

    assert check.verdict == "Verified"
    assert len(check.citations) == 1


def test_bracketed_evidence_id_is_normalized_and_verdict_kept(tmp_path: Path) -> None:
    """Regression: the model copies the prompt's ``[evidence_id]`` brackets."""
    store = _paper_03_store(tmp_path)
    item = next(
        evidence
        for evidence in store
        if evidence.element_type == "page_text" and len(evidence.content) > 300
    )
    quote = next(line.strip() for line in item.content.splitlines() if len(line.strip()) > 40)
    client = _FakeClient(
        {
            "verdict": "Verified",
            "confidence": 0.9,
            "rationale": "The quoted text supports the claim.",
            "citations": [{"evidence_id": f"[{item.evidence_id}]", "quote": quote}],
        }
    )
    claim = Claim(
        claim_id="C1",
        text="A claim supported by the paper.",
        source=CitationRef(evidence_id=item.evidence_id),
    )

    check = verify_claim(claim, list(store), client)  # type: ignore[arg-type]

    assert check.verdict == "Verified"
    assert [citation.evidence_id for citation in check.citations] == [item.evidence_id]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("paper_x/paper.pdf#p1:b5", "paper_x/paper.pdf#p1:b5"),
        ("[paper_x/paper.pdf#p1:b5]", "paper_x/paper.pdf#p1:b5"),
        ("`paper_x/paper.pdf#p1:b5`", "paper_x/paper.pdf#p1:b5"),
        ('"paper_x/paper.pdf#p1:b5"', "paper_x/paper.pdf#p1:b5"),
        ("[paper_x/paper.pdf#p1:b5].", "paper_x/paper.pdf#p1:b5"),
        ("  [ paper_x/paper.pdf#p1:b5 ] ; ", "paper_x/paper.pdf#p1:b5"),
        ("[Paper_X/Paper.PDF#P1:B5]", "Paper_X/Paper.PDF#P1:B5"),
    ],
)
def test_normalize_evidence_id(raw: str, expected: str) -> None:
    assert normalize_evidence_id(raw) == expected


def test_no_candidates_means_no_llm_call() -> None:
    store = _store()
    client = _FakeClient(error=AssertionError("the LLM must not be called"))

    check = verify_claim(_claim(store), [], client)  # type: ignore[arg-type]

    assert client.calls == 0
    assert check.verdict == "Cannot be assessed"
    assert check.confidence == 0.0
    assert "No candidate evidence" in check.rationale


def test_llm_error_yields_cannot_be_assessed() -> None:
    store = _store()
    client = _FakeClient(error=LLMError("synthetic model failure"))

    check = verify_claim(_claim(store), list(store), client)  # type: ignore[arg-type]

    assert check.verdict == "Cannot be assessed"
    assert check.citations == []
    assert "synthetic model failure" in check.rationale


def test_supplied_computation_is_preserved() -> None:
    store = _store()
    computation = ComputationRecord(
        method="frequency column sums to 0.9",
        reported=1.0,
        recomputed=0.9,
        tolerance=0.01,
        result="mismatch",
    )
    client = _FakeClient(
        {
            "verdict": "Cannot be assessed",
            "confidence": 0.2,
            "rationale": "The table is inconsistent.",
            "citations": [],
        }
    )

    check = verify_claim(_claim(store), list(store), client, computation)  # type: ignore[arg-type]

    assert check.computation is not None
    assert check.computation.result == "mismatch"
