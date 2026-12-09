"""Unit tests for claim extraction, grounding and the bounded paper outline.

The grounding test uses the real ingested output for paper 03 when available;
otherwise it ingests paper 03 into a temporary directory first. No network and
no API key are used: the LLM client is faked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sciaudit.analysis.claim_extractor import build_paper_outline, extract_claims
from sciaudit.analysis.llm_client import LLMResult
from sciaudit.ingestion.evidence_store import EvidenceStore, make_evidence
from sciaudit.ingestion.inventory import ingest_paper

REPO_ROOT = Path(__file__).resolve().parents[1]
PAPERS_DIR = REPO_ROOT / "papers"
PAPER_03 = PAPERS_DIR / "03_Strittmatter_1993_APOE_Alzheimers"


def _paper_03_store(tmp_path: Path) -> EvidenceStore:
    ingested = sorted(REPO_ROOT.glob("output/03_*/evidence.jsonl"))
    if ingested:
        return EvidenceStore.load_jsonl(ingested[0])
    if not PAPER_03.is_dir():
        pytest.skip("paper 03 is not available in this checkout")
    ingest_paper(PAPER_03, tmp_path / "output")
    return EvidenceStore.load_jsonl(tmp_path / "output" / PAPER_03.name / "evidence.jsonl")


class _FakeLLMClient:
    """Minimal stand-in for LLMClient.complete_json."""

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


@pytest.mark.requires_papers
def test_extract_claims_keeps_only_grounded_non_duplicate(tmp_path: Path) -> None:
    store = _paper_03_store(tmp_path)
    item = next(
        evidence
        for evidence in store
        if evidence.element_type == "page_text"
        and "block" in evidence.locator
        and len(evidence.content) > 300
    )
    quote = next(line.strip() for line in item.content.splitlines() if len(line.strip()) > 40)
    fabricated_quote = "Unicorns dominate the moon and cure every disease known to science."
    payload = {
        "claims": [
            {
                "text": "The paper reports a key finding.",
                "claim_type": "descriptive",
                "source_evidence_id": item.evidence_id,
                "quote": quote,
            },
            {
                "text": "A fabricated claim.",
                "claim_type": "causal",
                "source_evidence_id": item.evidence_id,
                "quote": fabricated_quote,
            },
            {
                "text": "  the paper   reports a key FINDING. ",
                "claim_type": "statistical",
                "source_evidence_id": item.evidence_id,
                "quote": quote,
            },
        ]
    }
    client = _FakeLLMClient(payload)

    result = extract_claims(store, client, PAPER_03.name)  # type: ignore[arg-type]

    assert [claim.claim_id for claim in result.claims] == ["C1"]
    assert result.claims[0].source.evidence_id == item.evidence_id
    assert result.claims[0].source.quote_or_value == quote
    assert result.stats == {"returned": 3, "kept": 1, "rejected": 2}
    assert any(rejected.quote_or_value == fabricated_quote for rejected in result.rejected)
    assert any("duplicate" in rejected.reason for rejected in result.rejected)
    assert result.model_used == "fake/fast"
    assert result.usage["total_tokens"] == 150
    # The prompt carries the outline, not the whole evidence store.
    assert len(client.calls) == 1
    prompt = client.calls[0][-1]["content"]
    assert "[03_Strittmatter_1993_APOE_Alzheimers/paper.pdf#" in prompt


def test_quote_is_remapped_to_the_evidence_that_contains_it() -> None:
    store = EvidenceStore(
        [
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 0},
                locator_suffix="p1:b0",
                content="The treatment reduced tumor volume by 42 percent in all cohorts.",
            ),
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 2, "block": 0},
                locator_suffix="p2:b0",
                content="Unrelated discussion of study methodology.",
            ),
        ]
    )
    payload = {
        "claims": [
            {
                "text": "Treatment reduced tumor volume.",
                "claim_type": "statistical",
                "source_evidence_id": "p/paper.pdf#p2:b0",
                "quote": "reduced tumor volume by 42 percent",
            }
        ]
    }
    result = extract_claims(store, _FakeLLMClient(payload), "p")  # type: ignore[arg-type]
    assert [claim.claim_id for claim in result.claims] == ["C1"]
    assert result.claims[0].source.evidence_id == "p/paper.pdf#p1:b0"
    assert result.rejected == []


def test_outline_is_bounded_prefixed_and_skips_bulk_cells() -> None:
    store = EvidenceStore(
        [
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="section",
                locator={"page": 1, "block": 0, "section": "ABSTRACT"},
                locator_suffix="p1:b0",
                content="ABSTRACT",
            ),
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 1},
                locator_suffix="p1:b1",
                content="A" * 5000,
            ),
            make_evidence(
                paper_id="p",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="table_cell",
                locator={"page": 2, "table": 0, "row": 0, "col": 0},
                locator_suffix="p2:table0:r0:c0",
                content="a table cell that must never be serialized",
            ),
        ]
    )
    outline = build_paper_outline(store, max_chars=1000, per_item_chars=100)
    assert len(outline) <= 1000
    assert "[p/paper.pdf#p1:b0]" in outline
    assert "a table cell" not in outline
    assert all(line.startswith("[") for line in outline.splitlines())


@pytest.mark.requires_papers
def test_outline_on_real_paper_is_bounded(tmp_path: Path) -> None:
    store = _paper_03_store(tmp_path)
    outline = build_paper_outline(store, max_chars=4000)
    assert outline
    assert len(outline) <= 4000
    assert all(line.startswith("[") for line in outline.splitlines())
    assert any("paper.pdf#p1" in line for line in outline.splitlines())
