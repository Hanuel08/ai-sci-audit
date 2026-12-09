"""Reporting stage: assemble, validate and persist a paper's dossier.

The dossier combines the deterministic findings (verdicts, computations,
citation validation, recommendation rules) with a small amount of LLM prose
(summary, questions, justification). Every LLM output is bounded and validated:

* the summary is capped at 150 words and truncated at a sentence boundary;
  a short or cut-off answer is retried once with a stricter instruction,
* questions must be tied to a claim id,
* LLM-suggested reporting gaps are kept only when they cite a claim or
  evidence id,
* the recommendation itself is always computed deterministically.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from sciaudit.analysis.llm_client import LLMClient, LLMError
from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.models.schemas import (
    Claim,
    DataCodeCheck,
    Dossier,
    EvidenceCheck,
    PaperRef,
    Recommendation,
    RejectedCitation,
    ReportingGaps,
    RunInfo,
    ValidationReport,
)
from sciaudit.verification.citation_validator import validate_citation

SUMMARY_MAX_WORDS = 150
#: A summary shorter than this is treated as an incomplete answer and retried.
SUMMARY_MIN_WORDS = 60
#: Lower bound requested by the stricter retry instruction.
SUMMARY_RETRY_MIN_WORDS = 80
SUMMARY_MAX_TOKENS = 1200
QUESTIONS_MAX_TOKENS = 600
JUSTIFICATION_MAX_WORDS = 80
MAX_QUESTIONS = 5

TEMPLATE_DIR = Path(__file__).parent / "templates"
TEMPLATE_NAME = "dossier.md.j2"

_CLAIM_ID_RE = re.compile(r"\bC\d+\b")


# --------------------------------------------------------------------- summary
def truncate_summary(text: str, max_words: int = SUMMARY_MAX_WORDS) -> tuple[str, bool]:
    """Return ``(summary, truncated)`` capped at ``max_words`` words.

    Over-long summaries are cut at the last complete sentence that fits; the
    marker ``…[truncated]`` records that truncation happened.
    """
    words = text.split()
    if len(words) <= max_words:
        return text.strip(), False
    marker = "…[truncated]"
    sentences = [sentence for sentence in re.split(r"(?<=[.!?])\s+", text.strip()) if sentence]
    kept: list[str] = []
    count = 0
    for sentence in sentences:
        size = len(sentence.split())
        if count + size + 1 > max_words:
            break
        kept.append(sentence)
        count += size
    if not kept:
        kept = [" ".join(words[: max_words - 1])]
    return " ".join(kept).rstrip() + " " + marker, True


def _fallback_summary(paper_id: str, claims: list[Claim], checks: list[EvidenceCheck]) -> str:
    counts = Counter(check.verdict for check in checks)
    return (
        f"Automated review of {paper_id}: {len(claims)} main claims were checked. "
        f"{counts.get('Verified', 0)} verified, {counts.get('Contradicted', 0)} contradicted and "
        f"{counts.get('Cannot be assessed', 0)} could not be assessed. "
        "See the evidence checks for details."
    )


def _summary_messages(paper_id: str, claims: list[Claim], checks: list[EvidenceCheck]) -> list[dict[str, str]]:
    lines = []
    verdict_by_claim = {check.claim_id: check for check in checks}
    for claim in claims:
        check = verdict_by_claim.get(claim.claim_id)
        verdict = check.verdict if check else "Cannot be assessed"
        lines.append(f"- {claim.claim_id} [{verdict}] {claim.text}")
    return [
        {
            "role": "system",
            "content": (
                "You are a scientific reviewer writing a concise, neutral dossier summary. "
                "Use only the supplied claims and verdicts; do not invent findings."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Paper: {paper_id}\n\nClaims and verdicts:\n"
                + "\n".join(lines)
                + "\n\nWrite a summary of at most 150 words in English. Mention the number of "
                "claims, how many were verified/contradicted/cannot be assessed, and the most "
                "important finding. Plain text only, no headings, no JSON."
            ),
        },
    ]


def _summary_is_acceptable(text: str) -> bool:
    """Whether a summary is substantive and ends with sentence punctuation.

    Short answers (often caused by a reasoning model spending the token budget
    internally) and mid-sentence cut-offs are not acceptable.
    """
    stripped = text.strip()
    if len(stripped.split()) < SUMMARY_MIN_WORDS:
        return False
    return stripped.rstrip("\"')]").endswith((".", "!", "?"))


def _summary_retry_messages(
    paper_id: str, claims: list[Claim], checks: list[EvidenceCheck], previous: str
) -> list[dict[str, str]]:
    """The summary prompt plus the rejected answer and a stricter instruction."""
    return [
        *_summary_messages(paper_id, claims, checks),
        {"role": "assistant", "content": previous},
        {
            "role": "user",
            "content": (
                "The summary above is too short or incomplete. Rewrite it as between "
                f"{SUMMARY_RETRY_MIN_WORDS} and {SUMMARY_MAX_WORDS} words using complete "
                "sentences, and end it with a period. Plain text only, no headings, no JSON."
            ),
        },
    ]


# --------------------------------------------------------------- gaps/questions
def _deterministic_gaps(claims: list[Claim], checks: list[EvidenceCheck]) -> ReportingGaps:
    claim_by_id = {claim.claim_id: claim for claim in claims}
    gaps = ReportingGaps()
    for check in checks:
        claim = claim_by_id.get(check.claim_id)
        label = f"{check.claim_id}: {claim.text if claim else 'claim'}"
        citation_ids = ", ".join(citation.evidence_id for citation in check.citations) or "none"
        if check.verdict == "Contradicted":
            gaps.documented_problems.append(
                f"{label} -- contradicted by evidence (citations: {citation_ids}): {check.rationale}"
            )
        elif check.verdict == "Cannot be assessed":
            gaps.missing_information.append(
                f"{label} -- cannot be assessed from the available evidence: {check.rationale}"
            )
    return gaps


def _cites_identifier(text: str, claim_ids: set[str]) -> bool:
    if _CLAIM_ID_RE.search(text):
        return True
    return bool(re.search(r"\S+#\S+", text))


def _synthesis_messages(
    paper_id: str,
    gaps: ReportingGaps,
    decision: str,
    claims: list[Claim],
    checks: list[EvidenceCheck],
) -> list[dict[str, str]]:
    verdicts = Counter(check.verdict for check in checks)
    claim_lines = "\n".join(f"- {claim.claim_id}: {claim.text[:200]}" for claim in claims)
    gap_lines = "\n".join(
        f"- documented: {entry}" for entry in gaps.documented_problems
    ) + "\n" + "\n".join(f"- missing: {entry}" for entry in gaps.missing_information)
    return [
        {
            "role": "system",
            "content": (
                "You are a scientific editor. You write short, specific questions for the "
                "authors and a one-paragraph justification of an already-decided recommendation. "
                "You never change the decision."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Paper: {paper_id}\nDecision (fixed): {decision}\n"
                f"Verdict counts: verified={verdicts.get('Verified', 0)}, "
                f"contradicted={verdicts.get('Contradicted', 0)}, "
                f"cannot={verdicts.get('Cannot be assessed', 0)}\n\n"
                f"Claims:\n{claim_lines}\n\nKnown reporting gaps:\n{gap_lines}\n\n"
                "Reply with JSON only, exactly this shape:\n"
                '{"questions": ["C1: ..."], "gaps": ["C2: ... or <evidence id> ..."], '
                '"justification": "<= 80 words referencing claim ids"}\n'
                f"- questions: at most {MAX_QUESTIONS}, each starting with the claim id it is about.\n"
                "- gaps: at most 3, each must cite a claim id (C1) or an evidence id.\n"
                "- justification: at most 80 words, referencing the claim ids that drove the decision."
            ),
        },
    ]


# --------------------------------------------------------------- recommendation
def _has_gaps(gaps: ReportingGaps) -> bool:
    return bool(gaps.documented_problems or gaps.missing_information)


def decide_recommendation(
    claims: list[Claim],
    checks: list[EvidenceCheck],
    gaps: ReportingGaps,
) -> Recommendation:
    """Apply the deterministic recommendation rules."""
    total = len(checks)
    verdicts = Counter(check.verdict for check in checks)
    contradicted = verdicts.get("Contradicted", 0)
    cannot = verdicts.get("Cannot be assessed", 0)
    verified = verdicts.get("Verified", 0)
    data_mismatch = any(
        check.computation is not None and check.computation.result == "mismatch"
        for check in checks
    )

    if total == 0:
        decision, confidence = "Major revision", 0.0
    elif contradicted * 2 >= total:
        decision, confidence = "Reject", 0.8
    elif cannot * 2 > total:
        decision, confidence = "Major revision", 0.25
    elif contradicted > 0 or data_mismatch:
        decision, confidence = "Major revision", 0.75
    elif verified == total and not _has_gaps(gaps):
        decision, confidence = "Accept", 0.9
    else:
        decision, confidence = "Minor revision", 0.7

    justification = _deterministic_justification(decision, checks, gaps)
    return Recommendation(decision=decision, confidence=confidence, justification=justification)


def _deterministic_justification(
    decision: str, checks: list[EvidenceCheck], gaps: ReportingGaps
) -> str:
    counts = Counter(check.verdict for check in checks)
    contradicted_ids = [check.claim_id for check in checks if check.verdict == "Contradicted"]
    cannot_ids = [check.claim_id for check in checks if check.verdict == "Cannot be assessed"]
    if decision == "Major revision" and contradicted_ids:
        return (
            f"Major revision: claim(s) {', '.join(contradicted_ids)} are contradicted by the "
            "available evidence" + (" and a data mismatch was detected" if any(
                check.computation and check.computation.result == "mismatch" for check in checks
            ) else "") + "."
        )
    if decision == "Reject":
        return (
            f"Reject: {counts.get('Contradicted', 0)} of {len(checks)} checked claims are "
            f"contradicted ({', '.join(contradicted_ids)})."
        )
    if cannot_ids:
        return (
            f"Major revision: {len(cannot_ids)} of {len(checks)} claims could not be assessed "
            f"({', '.join(cannot_ids)}); more evidence is needed."
        )
    if decision == "Accept":
        return f"Accept: all {len(checks)} checked claims are verified and no reporting gaps were found."
    return f"Minor revision: {counts.get('Verified', 0)} of {len(checks)} claims are verified; some gaps remain."


# --------------------------------------------------------------------- assembly
def _validation_report(checks: list[EvidenceCheck], store: EvidenceStore) -> ValidationReport:
    total = 0
    valid = 0
    rejected: list[RejectedCitation] = []
    for check in checks:
        for citation in check.citations:
            total += 1
            result = validate_citation(citation, store)
            if result.valid:
                valid += 1
            else:
                rejected.append(
                    RejectedCitation(
                        evidence_id=citation.evidence_id,
                        quote_or_value=citation.quote_or_value,
                        reason=result.reason,
                    )
                )
    return ValidationReport(citations_total=total, citations_valid=valid, rejected=rejected)


def _data_code_check(checks: list[EvidenceCheck]) -> DataCodeCheck:
    result = DataCodeCheck()
    for check in checks:
        computation = check.computation
        if computation is None:
            continue
        entry = (
            f"{check.claim_id}: {computation.method} "
            f"(reported={computation.reported}, recomputed={computation.recomputed}, "
            f"tolerance={computation.tolerance}, result={computation.result})"
        )
        if computation.result == "match":
            result.executed.append(entry)
        elif computation.result == "mismatch":
            result.failed.append(entry)
        else:
            result.not_executable.append(entry)
    return result


def _models(client: LLMClient) -> dict[str, str]:
    settings = getattr(client, "settings", None)
    model_ids = getattr(settings, "model_ids", None)
    if callable(model_ids):
        try:
            return dict(model_ids())
        except Exception:  # pragma: no cover - defensive
            return {}
    return {}


def _strong_model(client: LLMClient) -> str | None:
    settings = getattr(client, "settings", None)
    return getattr(settings, "llm_model_strong", None)


def _offline(client: LLMClient) -> bool:
    return bool(getattr(client, "offline", False))


def generate_dossier(
    paper_id: str,
    title: str | None,
    claims: list[Claim],
    checks: list[EvidenceCheck],
    store: EvidenceStore,
    client: LLMClient,
    correction_gaps: ReportingGaps | None = None,
) -> Dossier:
    """Build a validated :class:`Dossier` for one paper.

    ``correction_gaps`` carries the findings of the corrections stage
    (documented problems and missing information); it is optional so callers
    without corrections keep the previous behaviour.
    """
    started_at = datetime.now(timezone.utc)
    claim_ids = {claim.claim_id for claim in claims}
    model = _strong_model(client)

    # Summary (LLM, bounded): one retry with a stricter instruction when the
    # answer is too short or cut off mid-sentence, then deterministic fallback
    # and hard truncation.
    summary = ""
    complete = getattr(client, "complete", None)
    if callable(complete):
        try:
            result = complete(
                _summary_messages(paper_id, claims, checks),
                model=model,
                max_tokens=SUMMARY_MAX_TOKENS,
                temperature=0.1,
            )
            summary = str(getattr(result, "content", "") or "").strip()
        except LLMError:
            summary = ""
        if summary and not _summary_is_acceptable(summary):
            try:
                retry = complete(
                    _summary_retry_messages(paper_id, claims, checks, summary),
                    model=model,
                    max_tokens=SUMMARY_MAX_TOKENS,
                    temperature=0.1,
                )
                candidate = str(getattr(retry, "content", "") or "").strip()
            except LLMError:
                candidate = ""
            # Keep the retry only when it is valid; two bad answers mean the
            # deterministic fallback is more trustworthy than either of them.
            summary = candidate if _summary_is_acceptable(candidate) else ""
    if not summary:
        summary = _fallback_summary(paper_id, claims, checks)
    summary, _truncated = truncate_summary(summary)

    # Deterministic gaps (including corrections), then LLM-suggested gaps only
    # with an identifier.
    gaps = _deterministic_gaps(claims, checks)
    if correction_gaps is not None:
        gaps.documented_problems.extend(correction_gaps.documented_problems)
        gaps.missing_information.extend(correction_gaps.missing_information)
    recommendation = decide_recommendation(claims, checks, gaps)
    questions: list[str] = []
    justification = recommendation.justification

    try:
        payload, _ = client.complete_json(
            _synthesis_messages(paper_id, gaps, recommendation.decision, claims, checks),
            model=model,
            max_tokens=QUESTIONS_MAX_TOKENS,
            temperature=0.1,
        )
    except LLMError:
        payload = {}

    raw_questions = payload.get("questions")
    if isinstance(raw_questions, list):
        for entry in raw_questions:
            question = str(entry).strip()
            if not question or len(questions) >= MAX_QUESTIONS:
                continue
            if claim_ids and not any(claim_id in question for claim_id in claim_ids):
                continue
            questions.append(question)

    raw_gaps = payload.get("gaps")
    if isinstance(raw_gaps, list):
        for entry in raw_gaps:
            gap = str(entry).strip()
            if not gap or not _cites_identifier(gap, claim_ids):
                continue
            if gap not in gaps.documented_problems and gap not in gaps.missing_information:
                gaps.missing_information.append(gap)

    llm_justification = str(payload.get("justification") or "").strip()
    if llm_justification and (not claim_ids or any(cid in llm_justification for cid in claim_ids)):
        words = llm_justification.split()
        justification = " ".join(words[:JUSTIFICATION_MAX_WORDS])

    recommendation = Recommendation(
        decision=recommendation.decision,
        confidence=recommendation.confidence,
        justification=justification,
    )

    return Dossier(
        paper=PaperRef(paper_id=paper_id, title=title),
        summary=summary,
        main_claims=list(claims),
        evidence_checks=list(checks),
        data_and_code_check=_data_code_check(checks),
        reporting_gaps=gaps,
        questions_for_authors=questions,
        recommendation=recommendation,
        validation=_validation_report(checks, store),
        run=RunInfo(
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            offline=_offline(client),
            llm_enabled=True,
            models=_models(client),
        ),
    )


# -------------------------------------------------------------------- rendering
def render_dossier_markdown(dossier: Dossier) -> str:
    """Render ``dossier`` through ``templates/dossier.md.j2``."""
    environment = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(default=False),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    template = environment.get_template(TEMPLATE_NAME)
    return template.render(dossier=dossier)


def save_dossier(dossier: Dossier, out_dir: Path) -> tuple[Path, Path]:
    """Write ``dossier.json`` and ``dossier.md`` under ``out_dir``."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "dossier.json"
    markdown_path = out_dir / "dossier.md"
    json_path.write_text(dossier.model_dump_json(indent=2) + "\n", encoding="utf-8")
    markdown_path.write_text(render_dossier_markdown(dossier), encoding="utf-8")
    return json_path, markdown_path


__all__ = [
    "JUSTIFICATION_MAX_WORDS",
    "MAX_QUESTIONS",
    "QUESTIONS_MAX_TOKENS",
    "SUMMARY_MAX_TOKENS",
    "SUMMARY_MAX_WORDS",
    "decide_recommendation",
    "generate_dossier",
    "render_dossier_markdown",
    "save_dossier",
    "truncate_summary",
]
