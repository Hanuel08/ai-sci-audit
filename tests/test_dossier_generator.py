"""Unit tests for dossier assembly, validation and Markdown rendering.

The LLM is faked; the tests pin the schema contract, the 150-word summary cap,
the required Markdown sections and the deterministic recommendation rules.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

from sciaudit.analysis.llm_client import LLMError, LLMResult
from sciaudit.ingestion.evidence_store import EvidenceStore, make_evidence
from sciaudit.models.schemas import (
    Claim,
    CitationRef,
    ComputationRecord,
    Dossier,
    EvidenceCheck,
)
from sciaudit.reporting.dossier_generator import (
    generate_dossier,
    render_dossier_markdown,
    truncate_summary,
)

SOURCE_ID = "p/paper.pdf#p1:b0"
REQUIRED_SECTIONS = (
    "Summary",
    "Main claims",
    "Evidence check",
    "Data and code check",
    "Reporting gaps",
    "Questions for the authors",
    "Recommendation",
)


class _FakeReportingClient:
    offline = False
    settings = SimpleNamespace(
        llm_model_strong="fake/strong",
        model_ids=lambda: {"strong": "fake/strong"},
    )

    def __init__(self, summary: str, payload: dict[str, Any]) -> None:
        self.summary = summary
        self.payload = payload

    def complete(self, messages: Any, **kwargs: Any) -> LLMResult:
        return LLMResult(
            content=self.summary,
            model_requested="fake/strong",
            model_used="fake/strong",
        )

    def complete_json(self, messages: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResult]:
        return self.payload, LLMResult(
            content="{}",
            model_requested="fake/strong",
            model_used="fake/strong",
        )


class _FailingReportingClient(_FakeReportingClient):
    def __init__(self) -> None:
        super().__init__("", {})

    def complete(self, messages: Any, **kwargs: Any) -> LLMResult:
        raise LLMError("synthetic summary failure")

    def complete_json(self, messages: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResult]:
        raise LLMError("synthetic synthesis failure")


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
                content="The treatment reduced tumor volume by 42 percent in all cohorts.",
            )
        ]
    )


def _claims() -> list[Claim]:
    return [
        Claim(
            claim_id="C1",
            text="Treatment reduced tumor volume by 42 percent.",
            source=CitationRef(evidence_id=SOURCE_ID),
        ),
        Claim(claim_id="C2", text="The cohort was followed for two years.", source=CitationRef(evidence_id=SOURCE_ID)),
        Claim(claim_id="C3", text="The assay was validated in three labs.", source=CitationRef(evidence_id=SOURCE_ID)),
    ]


def _checks() -> list[EvidenceCheck]:
    return [
        EvidenceCheck(
            claim_id="C1",
            verdict="Contradicted",
            confidence=0.9,
            rationale="The table reports a different reduction.",
            citations=[
                CitationRef(evidence_id=SOURCE_ID, quote_or_value="reduced tumor volume by 42 percent")
            ],
        ),
        EvidenceCheck(claim_id="C2", verdict="Verified", confidence=0.8, rationale="Follow-up is stated."),
        EvidenceCheck(claim_id="C3", verdict="Verified", confidence=0.8, rationale="Three labs are listed."),
    ]


def _client() -> _FakeReportingClient:
    return _FakeReportingClient(
        summary="The paper reports one contradicted claim. " * 40,
        payload={
            "questions": ["C1: Which denominator was used for the 42 percent?"],
            "gaps": ["C1: the denominator is missing"],
            "justification": "C1 is contradicted by the tabular evidence.",
        },
    )


def test_dossier_is_schema_valid_and_summary_is_capped() -> None:
    dossier = generate_dossier(
        "p", "Paper P", _claims(), _checks(), _store(), _client()  # type: ignore[arg-type]
    )

    assert isinstance(dossier, Dossier)
    Dossier.model_validate(dossier.model_dump())
    assert len(dossier.summary.split()) <= 150
    assert dossier.validation.citations_total == 1
    assert dossier.validation.citations_valid == 1
    assert dossier.validation.rejected == []
    assert dossier.questions_for_authors
    assert dossier.questions_for_authors[0].startswith("C1")


def test_contradicted_claim_leads_to_major_revision() -> None:
    dossier = generate_dossier(
        "p", "Paper P", _claims(), _checks(), _store(), _client()  # type: ignore[arg-type]
    )

    assert dossier.recommendation.decision == "Major revision"
    assert dossier.recommendation.confidence == 0.75
    assert dossier.reporting_gaps.documented_problems


def test_markdown_contains_all_required_sections() -> None:
    dossier = generate_dossier(
        "p", "Paper P", _claims(), _checks(), _store(), _client()  # type: ignore[arg-type]
    )

    markdown = render_dossier_markdown(dossier)

    for section in REQUIRED_SECTIONS:
        assert f"## {section}" in markdown
    assert "**Major revision**" in markdown
    assert "1/1 citations valid" in markdown


def test_llm_failure_falls_back_to_a_valid_dossier() -> None:
    dossier = generate_dossier(
        "p", "Paper P", _claims(), _checks(), _store(), _FailingReportingClient()  # type: ignore[arg-type]
    )

    assert dossier.summary
    assert len(dossier.summary.split()) <= 150
    assert dossier.recommendation.decision == "Major revision"
    assert dossier.questions_for_authors == []


class _ScriptedReportingClient(_FakeReportingClient):
    """Returns scripted summaries in order and records the messages it saw."""

    def __init__(self, summaries: list[str]) -> None:
        super().__init__("", {})
        self.summaries = list(summaries)
        self.calls: list[list[dict[str, Any]]] = []

    def complete(self, messages: Any, **kwargs: Any) -> LLMResult:
        self.calls.append([dict(message) for message in messages])
        content = self.summaries.pop(0) if self.summaries else ""
        return LLMResult(
            content=content,
            model_requested="fake/strong",
            model_used="fake/strong",
        )


GOOD_SUMMARY = (
    "The dossier checks three main claims from the paper. "
    "One claim is contradicted by the tabular evidence, while two are verified. "
    "The contradicted claim concerns the reported tumor volume reduction, and the "
    "table reports a different value. The recommendation is a major revision until "
    "the authors clarify the denominator behind the 42 percent figure. "
    "Overall the automated review finds the paper mostly supported but incomplete."
)


def test_truncate_summary_respects_the_word_limit() -> None:
    summary, truncated = truncate_summary("First sentence. " + "word " * 200)

    assert truncated
    assert len(summary.split()) <= 150
    assert summary.endswith("…[truncated]")


def test_short_summary_is_retried_once_and_the_retry_is_used() -> None:
    client = _ScriptedReportingClient(["Too short.", GOOD_SUMMARY])

    dossier = generate_dossier(
        "p", "Paper P", _claims(), _checks(), _store(), client  # type: ignore[arg-type]
    )

    assert dossier.summary == GOOD_SUMMARY
    assert len(client.calls) == 2
    retry_text = " ".join(str(message["content"]) for message in client.calls[1])
    assert "between 80 and 150 words" in retry_text


def test_summary_that_ends_mid_sentence_is_retried() -> None:
    client = _ScriptedReportingClient([GOOD_SUMMARY[:-1], GOOD_SUMMARY])

    dossier = generate_dossier(
        "p", "Paper P", _claims(), _checks(), _store(), client  # type: ignore[arg-type]
    )

    assert dossier.summary == GOOD_SUMMARY
    assert len(client.calls) == 2


def test_two_bad_summaries_fall_back_to_the_deterministic_text() -> None:
    client = _ScriptedReportingClient(["Too short.", "Still much too short."])

    dossier = generate_dossier(
        "p", "Paper P", _claims(), _checks(), _store(), client  # type: ignore[arg-type]
    )

    assert dossier.summary.startswith("Automated review of p:")
    assert len(client.calls) == 2


def test_summary_never_exceeds_the_hard_word_limit() -> None:
    long_summary = " ".join(["The finding is supported by the evidence."] * 40)
    client = _ScriptedReportingClient([long_summary])

    dossier = generate_dossier(
        "p", "Paper P", _claims(), _checks(), _store(), client  # type: ignore[arg-type]
    )

    assert len(long_summary.split()) > 150
    assert len(dossier.summary.split()) <= 150
    assert len(client.calls) == 1  # long but acceptable: no retry


def test_evidence_headings_start_a_line_after_citations_and_computations() -> None:
    checks = [
        EvidenceCheck(
            claim_id="C1",
            verdict="Verified",
            confidence=0.9,
            rationale="Supported by the abstract.",
            citations=[
                CitationRef(evidence_id=SOURCE_ID, quote_or_value="first quote"),
                CitationRef(evidence_id=SOURCE_ID, quote_or_value="second quote"),
            ],
        ),
        EvidenceCheck(
            claim_id="C2",
            verdict="Contradicted",
            confidence=0.8,
            rationale="The table disagrees.",
            citations=[CitationRef(evidence_id=SOURCE_ID, quote_or_value="table value")],
            computation=ComputationRecord(method="check total", result="mismatch"),
        ),
        EvidenceCheck(
            claim_id="C3",
            verdict="Cannot be assessed",
            confidence=0.5,
            rationale="No evidence was supplied.",
        ),
    ]
    dossier = generate_dossier(
        "p", "Paper P", _claims(), checks, _store(), _client()  # type: ignore[arg-type]
    )

    markdown = render_dossier_markdown(dossier)

    headings = list(re.finditer(r"(?m)^### C\d+:", markdown))
    assert [match.group(0) for match in headings] == ["### C1:", "### C2:", "### C3:"]
    for match in headings:
        assert markdown[: match.start()].endswith("\n\n"), (
            f"{match.group(0)} is not preceded by a blank line"
        )
    # No heading may be glued to the previous line (e.g. a closing quote).
    assert not re.search(r"(?m)^.*\S### C\d+:", markdown)
    # Each citation is its own bullet line, including multiple citations per check.
    citation_lines = [line for line in markdown.splitlines() if line.startswith("- `")]
    assert len(citation_lines) == 3
    assert all(re.fullmatch(r'- `[^`]+`(?:: ".*")?', line) for line in citation_lines)
