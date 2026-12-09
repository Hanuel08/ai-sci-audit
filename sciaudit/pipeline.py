"""End-to-end audit pipeline: paper -> evidence -> claims -> verdicts -> dossier.

:func:`run_paper` performs the full audit of one paper and persists its
dossier; :func:`run_collection` loops over a collection, guarantees that a
paper never ends without output (a failure produces a fallback dossier), and
writes a collection summary with shared-source and conflicting-finding
detection.

All LLM access goes through an injected :class:`~sciaudit.analysis.llm_client.LLMClient`,
so the pipeline is fully testable offline with a fake client.
"""

from __future__ import annotations

import difflib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from sciaudit.analysis.claim_extractor import ClaimExtractionResult, extract_claims
from sciaudit.analysis.corrections import (
    CorrectionReport,
    cross_check_corrections,
    extract_correction_notes,
    tie_corrections_to_claims,
)
from sciaudit.analysis.data_auditor import audit_claim_data
from sciaudit.analysis.evidence_matcher import retrieve_candidates
from sciaudit.analysis.llm_client import LLMClient
from sciaudit.analysis.verdict_engine import verify_claim
from sciaudit.config import get_settings
from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.ingestion.inventory import discover_papers, ingest_paper
from sciaudit.models.schemas import (
    Dossier,
    EvidenceCheck,
    PaperRef,
    Recommendation,
    RunInfo,
    ValidationReport,
)
from sciaudit.reporting.dossier_generator import (
    generate_dossier,
    save_dossier,
    truncate_summary,
)

#: Number of candidate evidence items retrieved per claim.
PIPELINE_CANDIDATES_K = 28
#: Minimum text similarity for two claims to count as near-duplicates.
CONFLICT_TEXT_THRESHOLD = 0.8
#: Justification of a dossier produced when the automated analysis failed.
FALLBACK_JUSTIFICATION = "Automated analysis could not be completed; manual review required."

_VERDICT_ORDER = ("Verified", "Contradicted", "Cannot be assessed")
_VERDICT_POLARITY = {"Verified": 1, "Contradicted": -1}


@dataclass
class PaperRunResult:
    """Outcome of auditing one paper (a fallback dossier counts as output)."""

    paper_id: str
    dossier: Dossier
    dossier_json: Path | None = None
    dossier_markdown: Path | None = None
    error: str | None = None

    @property
    def elapsed_seconds(self) -> float:
        """Wall time recorded in the dossier's :class:`RunInfo`."""
        run = self.dossier.run
        if run.finished_at is None:
            return 0.0
        return max(0.0, (run.finished_at - run.started_at).total_seconds())

    @property
    def verdict_counts(self) -> dict[str, int]:
        counts = Counter(check.verdict for check in self.dossier.evidence_checks)
        return {verdict: counts.get(verdict, 0) for verdict in _VERDICT_ORDER}


# ------------------------------------------------------------------- one paper
def _paper_title(paper_dir: Path) -> str | None:
    """First non-empty line of the paper's README, if any (never raises)."""
    try:
        for line in (paper_dir / "README.md").read_text(encoding="utf-8").splitlines():
            title = line.strip().lstrip("#").strip()
            if title:
                return title[:200]
    except OSError:
        return None
    return None


def _load_or_extract_claims(
    paper_id: str,
    store: EvidenceStore,
    claims_path: Path,
    client: LLMClient,
) -> ClaimExtractionResult:
    """Reuse ``claims.json`` when present, otherwise extract (and cache) claims."""
    if claims_path.exists():
        try:
            return ClaimExtractionResult.model_validate_json(
                claims_path.read_text(encoding="utf-8")
            )
        except ValueError:
            pass  # corrupt cache: fall through and re-extract
    result = extract_claims(store, client, paper_id)
    result.save(claims_path)
    return result


def _load_or_extract_corrections(
    paper_id: str,
    store: EvidenceStore,
    corrections_path: Path,
    client: LLMClient,
    paper_dir: Path,
) -> CorrectionReport:
    """Reuse ``corrections.json`` when present, otherwise extract and check.

    A report is only cached when the paper actually has correction documents
    and the extraction did not fail, so a transient LLM error is retried on the
    next run while a successful extraction (one LLM call) is never repeated.
    """
    if corrections_path.exists():
        try:
            return CorrectionReport.model_validate_json(
                corrections_path.read_text(encoding="utf-8")
            )
        except ValueError:
            pass  # corrupt cache: fall through and re-extract
    report = extract_correction_notes(store, client, paper_id)
    report.checks = cross_check_corrections(report.notes, store, paper_dir=paper_dir)
    if report.correction_documents and not report.error:
        report.save(corrections_path)
    return report


def run_paper(
    paper_id: str,
    papers_dir: Path,
    out: Path,
    client: LLMClient,
    offline: bool = False,
    progress: Callable[[str], None] | None = None,
) -> Dossier:
    """Run the complete audit of one paper and save its dossier.

    ``paper_id`` may be an exact folder name, a unique prefix, or a paper
    directory name. ``offline`` mirrors the client's cache-only mode; the
    injected client is authoritative for whether network access happens.
    Ingestion is skipped when ``{out}/{paper_id}/evidence.jsonl`` already
    exists, and claim extraction is skipped when ``claims.json`` exists.
    ``progress`` receives one short status line per pipeline event; the
    default (``None``) reports nothing.
    """
    def report(message: str) -> None:
        if progress is not None:
            progress(message)

    started_at = datetime.now(timezone.utc)
    papers_dir = Path(papers_dir)
    out = Path(out)
    paper_dir = discover_papers(papers_dir, [paper_id])[0]
    paper_id = paper_dir.name
    paper_out = out / paper_id

    evidence_path = paper_out / "evidence.jsonl"
    if not evidence_path.exists():
        report(f"paper {paper_id}: ingesting")
        ingest_paper(paper_dir, out)
    store = EvidenceStore.load_jsonl(evidence_path)

    claims_result = _load_or_extract_claims(
        paper_id, store, paper_out / "claims.json", client
    )
    total_claims = len(claims_result.claims)
    report(f"paper {paper_id}: {total_claims} claims")

    checks: list[EvidenceCheck] = []
    for claim in claims_result.claims:
        report(f"paper {paper_id}: verifying {claim.claim_id}/{total_claims}")
        candidates = retrieve_candidates(store, claim, k=PIPELINE_CANDIDATES_K)
        computation = audit_claim_data(claim, candidates)
        checks.append(verify_claim(claim, candidates, client, computation))

    # Editorial corrections: extract (once, cached) and cross-check against the
    # paper evidence, then tie not-applied findings to the checked claims.
    correction_report = _load_or_extract_corrections(
        paper_id, store, paper_out / "corrections.json", client, paper_dir
    )
    correction_missing = tie_corrections_to_claims(
        correction_report, claims_result.claims, checks
    )
    correction_gaps = correction_report.to_gaps()
    correction_gaps.missing_information.extend(correction_missing)
    has_correction_gaps = bool(
        correction_gaps.documented_problems or correction_gaps.missing_information
    )

    report(f"paper {paper_id}: writing dossier")
    dossier = generate_dossier(
        paper_id,
        _paper_title(paper_dir),
        claims_result.claims,
        checks,
        store,
        client,
        correction_gaps=correction_gaps if has_correction_gaps else None,
    )
    correction_entries = correction_report.to_data_code_entries()
    dossier.data_and_code_check.executed.extend(correction_entries.executed)
    dossier.data_and_code_check.failed.extend(correction_entries.failed)
    dossier.data_and_code_check.not_executable.extend(correction_entries.not_executable)
    # RunInfo should describe the whole paper run, not just the reporting step.
    dossier.run.started_at = started_at
    dossier.run.finished_at = datetime.now(timezone.utc)
    dossier.run.offline = bool(offline or getattr(client, "offline", False))
    save_dossier(dossier, paper_out)
    elapsed = (datetime.now(timezone.utc) - started_at).total_seconds()
    report(
        f"paper {paper_id}: done ({dossier.recommendation.decision}, {elapsed:.1f}s)"
    )
    return dossier


# ------------------------------------------------------------------- fallback
def _fallback_dossier(
    paper_id: str,
    error: str,
    started_at: datetime,
    client: LLMClient | None,
    offline: bool,
) -> Dossier:
    """Valid dossier that records a failed automated analysis."""
    short_error = " ".join(error.split())[:300]
    summary = (
        f"Automated analysis of {paper_id} could not be completed: {short_error}. "
        "No claims were verified. Manual review is required."
    )
    summary, _ = truncate_summary(summary)

    models: dict[str, str] = {}
    settings = getattr(client, "settings", None)
    model_ids = getattr(settings, "model_ids", None)
    if callable(model_ids):
        try:
            models = dict(model_ids())
        except Exception:  # pragma: no cover - defensive
            models = {}

    effective_offline = bool(offline or getattr(client, "offline", False))
    return Dossier(
        paper=PaperRef(paper_id=paper_id, title=None),
        summary=summary,
        main_claims=[],
        evidence_checks=[],
        recommendation=Recommendation(
            decision="Major revision",
            confidence=0.0,
            justification=FALLBACK_JUSTIFICATION,
        ),
        validation=ValidationReport(citations_total=0, citations_valid=0, rejected=[]),
        run=RunInfo(
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            offline=effective_offline,
            llm_enabled=not effective_offline,
            models=models,
        ),
    )


# --------------------------------------------------------------- collection
def _shared_sources(out: Path, paper_ids: Sequence[str]) -> list[str]:
    """Files whose SHA-256 appears in more than one paper folder."""
    by_hash: dict[str, list[tuple[str, str]]] = {}
    for paper_id in paper_ids:
        try:
            entries = json.loads(
                (out / paper_id / "inventory.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            digest = entry.get("sha256")
            relative = entry.get("relative_path")
            if isinstance(digest, str) and isinstance(relative, str):
                by_hash.setdefault(digest, []).append((paper_id, relative))
    lines: list[str] = []
    for digest, occurrences in sorted(by_hash.items()):
        paper_ids_for_file = sorted({paper_id for paper_id, _ in occurrences})
        if len(paper_ids_for_file) < 2:
            continue
        files = ", ".join(f"`{paper_id}/{relative}`" for paper_id, relative in sorted(occurrences))
        lines.append(f"- SHA-256 `{digest[:16]}…` shared by {files}")
    return lines


def _collection_conflicts(results: Sequence[PaperRunResult]) -> list[str]:
    """Near-duplicate claims (difflib >= threshold) with opposite verdicts."""
    entries: list[tuple[str, str, str, str]] = []  # paper, claim id, claim text, verdict
    for result in results:
        claims_by_id = {claim.claim_id: claim for claim in result.dossier.main_claims}
        for check in result.dossier.evidence_checks:
            claim = claims_by_id.get(check.claim_id)
            if claim is not None:
                entries.append((result.paper_id, claim.claim_id, claim.text, check.verdict))

    lines: list[str] = []
    for index, first in enumerate(entries):
        for second in entries[index + 1 :]:
            first_polarity = _VERDICT_POLARITY.get(first[3], 0)
            second_polarity = _VERDICT_POLARITY.get(second[3], 0)
            if first_polarity == 0 or second_polarity == 0 or first_polarity == second_polarity:
                continue
            ratio = difflib.SequenceMatcher(
                None, first[2].casefold(), second[2].casefold()
            ).ratio()
            if ratio < CONFLICT_TEXT_THRESHOLD:
                continue
            lines.append(
                f"- `{first[0]} {first[1]}` [{first[3]}] vs `{second[0]} {second[1]}` "
                f"[{second[3]}] (text similarity {ratio:.2f}): {first[2][:160]}"
            )
    return lines


def _load_saved_result(dossier_path: Path) -> PaperRunResult | None:
    """Rebuild a :class:`PaperRunResult` from a dossier saved on disk."""
    try:
        dossier = Dossier.model_validate_json(dossier_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    paper_id = dossier.paper.paper_id or dossier_path.parent.name
    markdown_path = dossier_path.with_suffix(".md")
    return PaperRunResult(
        paper_id=paper_id,
        dossier=dossier,
        dossier_json=dossier_path,
        dossier_markdown=markdown_path if markdown_path.exists() else None,
    )


def _merge_with_saved_results(
    out: Path, results: Sequence[PaperRunResult]
) -> list[PaperRunResult]:
    """Merge this run's results with every dossier already saved under ``out``.

    The summary describes the whole collection, not only the papers processed
    by the current invocation, so older dossiers are reloaded from disk. When a
    paper appears in both, the current run's result wins. Current results keep
    their order; older papers follow sorted by paper id.
    """
    merged: dict[str, PaperRunResult] = {}
    for dossier_path in sorted(out.glob("*/dossier.json")):
        saved = _load_saved_result(dossier_path)
        if saved is not None:
            merged[saved.paper_id] = saved
    for result in results:
        merged[result.paper_id] = result

    current_ids = [result.paper_id for result in results]
    ordered = [merged[paper_id] for paper_id in current_ids]
    ordered.extend(
        merged[paper_id] for paper_id in sorted(merged) if paper_id not in current_ids
    )
    return ordered


def _write_collection_summary(out: Path, results: Sequence[PaperRunResult]) -> Path:
    """Write ``collection_summary.md`` and return its path.

    The table covers every dossier present under ``out`` (this run merged with
    saved dossiers of earlier runs), so running one paper never hides the
    others. Shared sources and conflicting findings are computed over the full
    set as well.
    """
    results = _merge_with_saved_results(out, results)
    lines = [
        "# Collection summary",
        "",
        f"Generated: {datetime.now(timezone.utc).isoformat()}",
        "",
        "| Paper | Claims | Verified | Contradicted | Cannot be assessed | Recommendation | Confidence |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for result in results:
        counts = result.verdict_counts
        recommendation = result.dossier.recommendation
        lines.append(
            f"| {result.paper_id} | {len(result.dossier.main_claims)} "
            f"| {counts['Verified']} | {counts['Contradicted']} "
            f"| {counts['Cannot be assessed']} | {recommendation.decision} "
            f"| {recommendation.confidence:.2f} |"
        )

    failures = [result for result in results if result.error]
    if failures:
        lines += ["", "## Failed analyses", ""]
        lines += [f"- {result.paper_id}: {result.error}" for result in failures]

    lines += ["", "## Shared sources", ""]
    shared = _shared_sources(out, [result.paper_id for result in results])
    lines += shared or ["No source file is shared between paper folders."]

    lines += ["", "## Conflicting findings", ""]
    conflicts = _collection_conflicts(results)
    lines += conflicts or ["No conflicting findings were detected across papers."]

    path = out / "collection_summary.md"
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path


def run_collection(
    papers_dir: Path,
    out: Path,
    paper_filter: Sequence[str] | None = None,
    offline: bool = False,
    client: LLMClient | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[PaperRunResult]:
    """Audit every selected paper; a failure still yields a fallback dossier.

    After the loop ``{out}/collection_summary.md`` is written with a per-paper
    table covering every dossier under ``out`` (this run merged with earlier
    runs), shared-source detection (file SHA-256 across paper folders) and
    near-duplicate claims with opposite verdicts. ``progress`` is forwarded to
    every :func:`run_paper` call (``None`` keeps the run silent).
    """
    papers_dir = Path(papers_dir)
    out = Path(out)
    paper_dirs = discover_papers(papers_dir, paper_filter)
    if not paper_dirs:
        raise ValueError(f"no paper folders found in {papers_dir}")
    out.mkdir(parents=True, exist_ok=True)
    if client is None:
        client = LLMClient(get_settings(), cache_dir=out / "cache", offline=offline)

    results: list[PaperRunResult] = []
    for paper_dir in paper_dirs:
        paper_id = paper_dir.name
        started_at = datetime.now(timezone.utc)
        try:
            dossier = run_paper(
                paper_id, papers_dir, out, client, offline=offline, progress=progress
            )
            results.append(
                PaperRunResult(
                    paper_id=paper_id,
                    dossier=dossier,
                    dossier_json=out / paper_id / "dossier.json",
                    dossier_markdown=out / paper_id / "dossier.md",
                )
            )
        except Exception as exc:  # one paper must never stop the collection
            error = f"{type(exc).__name__}: {exc}"
            dossier = _fallback_dossier(paper_id, error, started_at, client, offline)
            try:
                json_path, markdown_path = save_dossier(dossier, out / paper_id)
            except Exception as save_exc:  # pragma: no cover - disk failure guard
                json_path = markdown_path = None
                error += f"; could not save fallback dossier: {save_exc}"
            results.append(
                PaperRunResult(
                    paper_id=paper_id,
                    dossier=dossier,
                    dossier_json=json_path,
                    dossier_markdown=markdown_path,
                    error=error,
                )
            )

    _write_collection_summary(out, results)
    return results


__all__ = [
    "CONFLICT_TEXT_THRESHOLD",
    "FALLBACK_JUSTIFICATION",
    "PIPELINE_CANDIDATES_K",
    "PaperRunResult",
    "run_collection",
    "run_paper",
]
