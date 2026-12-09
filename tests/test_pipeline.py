"""Pipeline tests: cached inputs are reused, and failures still leave output.

No network is used: the LLM client is faked. The failure test pins the
guarantee that a paper never ends with zero output -- a fallback dossier with
zero claims and a Major-revision recommendation is written instead.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sciaudit.analysis.claim_extractor import ClaimExtractionResult
from sciaudit.analysis.llm_client import LLMError, LLMResult
from sciaudit.ingestion.evidence_store import EvidenceStore, make_evidence
from sciaudit.models.schemas import (
    Claim,
    CitationRef,
    Dossier,
    EvidenceCheck,
    PaperRef,
    Recommendation,
    RunInfo,
    ValidationReport,
)
from sciaudit.pipeline import FALLBACK_JUSTIFICATION, run_collection, run_paper
from sciaudit.reporting.dossier_generator import save_dossier

SOURCE_ID = "paper_a/paper.pdf#p1:b0"
CONTENT = "The treatment reduced tumor volume by 42 percent in all cohorts."


def _make_paper(papers_dir: Path, name: str = "paper_a") -> Path:
    paper = papers_dir / name
    paper.mkdir(parents=True)
    (paper / "README.md").write_text(
        "# Paper A\n\nA short abstract about tumor volume and treatment effects.\n",
        encoding="utf-8",
    )
    return paper


def _seed_cached_inputs(out: Path) -> None:
    paper_out = out / "paper_a"
    EvidenceStore(
        [
            make_evidence(
                paper_id="paper_a",
                source_file="paper.pdf",
                file_type="pdf",
                element_type="page_text",
                locator={"page": 1, "block": 0},
                locator_suffix="p1:b0",
                content=CONTENT,
            )
        ]
    ).save_jsonl(paper_out / "evidence.jsonl")
    ClaimExtractionResult(
        paper_id="paper_a",
        claims=[
            Claim(
                claim_id="C1",
                text="Treatment reduced tumor volume by 42 percent.",
                source=CitationRef(evidence_id=SOURCE_ID),
            )
        ],
    ).save(paper_out / "claims.json")


class _FailingClient:
    offline = False
    settings = SimpleNamespace(
        llm_model_strong="fake/strong",
        model_ids=lambda: {"strong": "fake/strong"},
    )

    def complete(self, messages: Any, **kwargs: Any) -> LLMResult:
        raise LLMError("synthetic model failure")

    def complete_json(self, messages: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResult]:
        raise LLMError("synthetic model failure")


class _ScriptedClient:
    offline = False
    settings = SimpleNamespace(
        llm_model_strong="fake/strong",
        model_ids=lambda: {"strong": "fake/strong"},
    )

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, messages: Any, **kwargs: Any) -> LLMResult:
        self.prompts.append(str(messages[-1]["content"]))
        return LLMResult(
            content="One claim was verified against the evidence.",
            model_requested="fake/strong",
            model_used="fake/strong",
        )

    def complete_json(self, messages: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResult]:
        prompt = str(messages[-1]["content"])
        self.prompts.append(prompt)
        if "Decision (fixed)" in prompt:
            payload: dict[str, Any] = {
                "questions": [],
                "gaps": [],
                "justification": "C1 is supported by the quoted evidence.",
            }
        else:
            payload = {
                "verdict": "Verified",
                "confidence": 0.9,
                "rationale": "The quoted numbers match the evidence.",
                "citations": [
                    {"evidence_id": SOURCE_ID, "quote": "reduced tumor volume by 42 percent"}
                ],
            }
        return payload, LLMResult(
            content=json.dumps(payload),
            model_requested="fake/strong",
            model_used="fake/strong",
        )


def test_failed_paper_still_writes_fallback_dossier(tmp_path: Path) -> None:
    papers_dir = tmp_path / "papers"
    out = tmp_path / "out"
    _make_paper(papers_dir)

    results = run_collection(papers_dir, out, client=_FailingClient())  # type: ignore[arg-type]

    assert len(results) == 1
    result = results[0]
    assert result.error is not None
    assert "synthetic model failure" in result.error

    dossier_path = out / "paper_a" / "dossier.json"
    assert dossier_path.exists()
    assert (out / "paper_a" / "dossier.md").exists()
    dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
    assert dossier["main_claims"] == []
    assert dossier["evidence_checks"] == []
    assert dossier["recommendation"] == {
        "decision": "Major revision",
        "confidence": 0.0,
        "justification": FALLBACK_JUSTIFICATION,
    }
    assert "could not be completed" in dossier["summary"]
    assert len(dossier["summary"].split()) <= 150

    summary = (out / "collection_summary.md").read_text(encoding="utf-8")
    assert "| Paper | Claims | Verified | Contradicted | Cannot be assessed | Recommendation | Confidence |" in summary
    assert "No conflicting findings were detected across papers." in summary


def test_run_paper_reuses_cached_evidence_and_claims(tmp_path: Path) -> None:
    papers_dir = tmp_path / "papers"
    out = tmp_path / "out"
    _make_paper(papers_dir)
    _seed_cached_inputs(out)
    client = _ScriptedClient()

    dossier = run_paper("paper_a", papers_dir, out, client)  # type: ignore[arg-type]

    assert dossier.paper.paper_id == "paper_a"
    assert [claim.claim_id for claim in dossier.main_claims] == ["C1"]
    assert [check.verdict for check in dossier.evidence_checks] == ["Verified"]
    assert dossier.validation.citations_total == 1
    assert dossier.validation.citations_valid == 1
    assert dossier.run.finished_at is not None
    # Claim extraction was never called: no prompt contains the paper outline.
    assert not any("Evidence outline" in prompt for prompt in client.prompts)
    assert (out / "paper_a" / "dossier.json").exists()


def test_run_paper_reports_progress_lines(tmp_path: Path) -> None:
    papers_dir = tmp_path / "papers"
    out = tmp_path / "out"
    _make_paper(papers_dir)
    _seed_cached_inputs(out)
    lines: list[str] = []

    run_paper("paper_a", papers_dir, out, _ScriptedClient(), progress=lines.append)  # type: ignore[arg-type]

    assert lines[0] == "paper paper_a: 1 claims"
    assert lines[1] == "paper paper_a: verifying C1/1"
    assert lines[2] == "paper paper_a: writing dossier"
    assert lines[3].startswith("paper paper_a: done (")
    assert lines[3].endswith("s)")


def test_run_collection_reports_ingestion_and_forwards_progress(tmp_path: Path) -> None:
    papers_dir = tmp_path / "papers"
    out = tmp_path / "out"
    _make_paper(papers_dir)
    lines: list[str] = []

    run_collection(papers_dir, out, client=_FailingClient(), progress=lines.append)  # type: ignore[arg-type]

    assert lines[0] == "paper paper_a: ingesting"


def _seed_saved_dossier(
    out: Path, paper_id: str, claim_text: str, verdict: str = "Verified"
) -> None:
    """Write a dossier for ``paper_id`` as if an earlier run had produced it."""
    now = datetime.now(timezone.utc)
    claim = Claim(
        claim_id="C1",
        text=claim_text,
        source=CitationRef(evidence_id=f"{paper_id}/paper.pdf#p1:b0"),
    )
    dossier = Dossier(
        paper=PaperRef(paper_id=paper_id),
        summary=f"Saved dossier for {paper_id}.",
        main_claims=[claim],
        evidence_checks=[
            EvidenceCheck(
                claim_id="C1", verdict=verdict, confidence=0.8, rationale="seeded"
            )
        ],
        recommendation=Recommendation(
            decision="Minor revision", confidence=0.8, justification="seeded"
        ),
        validation=ValidationReport(citations_total=0, citations_valid=0),
        run=RunInfo(started_at=now, finished_at=now),
    )
    save_dossier(dossier, out / paper_id)


def test_collection_summary_aggregates_all_saved_dossiers(tmp_path: Path) -> None:
    papers_dir = tmp_path / "papers"
    out = tmp_path / "out"
    _make_paper(papers_dir)
    _seed_cached_inputs(out)
    # An earlier run left this dossier on disk; this invocation only runs paper_a.
    _seed_saved_dossier(
        out,
        "paper_b",
        "Treatment reduced tumor volume by 43 percent.",
        verdict="Contradicted",
    )

    results = run_collection(papers_dir, out, client=_ScriptedClient())  # type: ignore[arg-type]

    assert [result.paper_id for result in results] == ["paper_a"]
    summary = (out / "collection_summary.md").read_text(encoding="utf-8")
    assert "| paper_a |" in summary
    assert "| paper_b |" in summary
    # Conflicts are computed over the full set, not just the current run.
    assert "`paper_a C1` [Verified] vs `paper_b C1` [Contradicted]" in summary
