"""Per-claim evidence verification with deterministic citation validation.

The LLM only *proposes* a verdict and citations; every citation is then
validated against the candidate evidence (which is the only evidence the
model was allowed to see). Invalid citations are dropped. A Verified or
Contradicted verdict that loses all of its citations is downgraded to
"Cannot be assessed", because an unsupported verdict is worse than none.

The client is injected, so tests run without network access.
"""

from __future__ import annotations

import json

from pydantic import ValidationError

from sciaudit.analysis.evidence_matcher import render_candidates
from sciaudit.analysis.llm_client import LLMClient, LLMError
from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.models.schemas import (
    Claim,
    CitationRef,
    ComputationRecord,
    EvidenceCheck,
    EvidenceItem,
)
from sciaudit.verification.citation_validator import normalize_evidence_id, validate_citation

VERDICT_MAX_TOKENS = 1200
VERDICT_TEMPERATURE = 0.1
MAX_RATIONALE_WORDS = 120

_VERDICTS = ("Verified", "Contradicted", "Cannot be assessed")
_COMPUTATION_RESULTS = ("match", "mismatch", "not_computable")

_SYSTEM_PROMPT = (
    "You are a rigorous scientific fact-checker. You decide whether a claim made "
    "by a paper is supported, contradicted or cannot be assessed using ONLY the "
    "candidate evidence supplied. You never use outside knowledge and you quote "
    "evidence verbatim."
)

_USER_TEMPLATE = """Claim {claim_id} ({claim_type}):
{claim_text}

Candidate evidence (each line: [evidence_id] (type; locator) content):
{candidates}
{computation_block}
Decide the verdict for this claim using ONLY the candidate evidence above.

Rules:
- "Verified": the candidate evidence directly supports the claim.
- "Contradicted": the candidate evidence directly contradicts the claim.
- "Cannot be assessed": the evidence is insufficient, indirect or ambiguous.
- Every citation must use an evidence_id from the candidate list and a quote copied verbatim from that evidence item.
- Never cite evidence that is not in the candidate list.
- If a deterministic computation is supplied, take it into account.

Reply with a JSON object of this exact shape:
{{"verdict": "Verified|Contradicted|Cannot be assessed", "confidence": 0.0, "rationale": "<= 120 words", "citations": [{{"evidence_id": "...", "quote": "..."}}], "computation": {{"method": "...", "reported": 0.0, "recomputed": 0.0, "tolerance": 0.01, "result": "match|mismatch|not_computable"}} or null}}
"""


def _computation_block(computation: ComputationRecord | None) -> str:
    if computation is None:
        return ""
    reported = computation.reported if computation.reported is not None else "?"
    recomputed = computation.recomputed if computation.recomputed is not None else "?"
    return (
        "\nDeterministic computation (already performed, do not redo it):\n"
        f"- method: {computation.method}\n"
        f"- reported: {reported}; recomputed: {recomputed}; "
        f"tolerance: {computation.tolerance}; result: {computation.result}\n"
    )


def _messages(
    claim: Claim,
    candidates: list[EvidenceItem],
    computation: ComputationRecord | None,
) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": _USER_TEMPLATE.format(
                claim_id=claim.claim_id,
                claim_type=claim.claim_type,
                claim_text=claim.text,
                candidates=render_candidates(candidates),
                computation_block=_computation_block(computation),
            ),
        },
    ]


def _canonical_verdict(value: object) -> str | None:
    text = str(value or "").strip()
    for verdict in _VERDICTS:
        if text.casefold() == verdict.casefold():
            return verdict
    return None


def _truncate_words(text: str, limit: int) -> str:
    words = text.split()
    if len(words) <= limit:
        return text
    return " ".join(words[:limit]).rstrip(" ,;:.") + " …"


def _parse_computation(value: object, fallback: ComputationRecord | None) -> ComputationRecord | None:
    if not isinstance(value, dict):
        return fallback
    result = str(value.get("result") or "not_computable").strip().lower()
    if result not in _COMPUTATION_RESULTS:
        result = "not_computable"
    try:
        return ComputationRecord(
            method=str(value.get("method") or "model computation"),
            reported=value.get("reported"),
            recomputed=value.get("recomputed"),
            tolerance=value.get("tolerance"),
            result=result,
        )
    except ValidationError:
        return fallback


def _parse_check(
    claim: Claim,
    payload: dict,
    candidate_store: EvidenceStore,
    computation: ComputationRecord | None,
) -> EvidenceCheck:
    """Validate one model payload into an :class:`EvidenceCheck`."""
    verdict = _canonical_verdict(payload.get("verdict"))
    if verdict is None:
        raise ValueError(
            f"invalid verdict {payload.get('verdict')!r}; expected one of {', '.join(_VERDICTS)}"
        )
    try:
        confidence = float(payload.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(1.0, max(0.0, confidence))
    rationale = _truncate_words(str(payload.get("rationale") or "").strip(), MAX_RATIONALE_WORDS)
    if not rationale:
        rationale = "The model did not provide a rationale."

    citations: list[CitationRef] = []
    dropped: list[str] = []
    raw_citations = payload.get("citations")
    for entry in raw_citations if isinstance(raw_citations, list) else []:
        if not isinstance(entry, dict):
            dropped.append("malformed citation entry")
            continue
        evidence_id = normalize_evidence_id(str(entry.get("evidence_id") or ""))
        quote = str(entry.get("quote") or "").strip()
        citation = CitationRef(evidence_id=evidence_id, quote_or_value=quote or None)
        validation = validate_citation(citation, candidate_store)
        if validation.valid:
            citations.append(citation)
        else:
            dropped.append(f"{evidence_id or '<missing id>'}: {validation.reason}")

    if verdict in {"Verified", "Contradicted"} and not citations:
        reason = "no citation could be validated against the candidate evidence"
        if dropped:
            reason += " (" + "; ".join(dropped[:3]) + ")"
        rationale = _truncate_words(f"{rationale} Downgraded to Cannot be assessed: {reason}.", MAX_RATIONALE_WORDS)
        verdict = "Cannot be assessed"
        confidence = min(confidence, 0.3)

    return EvidenceCheck(
        claim_id=claim.claim_id,
        verdict=verdict,
        confidence=confidence,
        rationale=rationale,
        citations=citations,
        computation=_parse_computation(payload.get("computation"), computation),
    )


def _no_candidates_check(claim: Claim, computation: ComputationRecord | None) -> EvidenceCheck:
    return EvidenceCheck(
        claim_id=claim.claim_id,
        verdict="Cannot be assessed",
        confidence=0.0,
        rationale="No candidate evidence was retrieved for this claim.",
        citations=[],
        computation=computation,
    )


def _model_for(client: LLMClient) -> str | None:
    settings = getattr(client, "settings", None)
    return getattr(settings, "llm_model_strong", None)


def verify_claim(
    claim: Claim,
    candidates: list[EvidenceItem],
    client: LLMClient,
    computation: ComputationRecord | None = None,
) -> EvidenceCheck:
    """Verify one claim against its candidate evidence; never raises for LLM errors."""
    if not candidates:
        return _no_candidates_check(claim, computation)

    candidate_store = EvidenceStore(candidates)
    messages = _messages(claim, candidates, computation)
    model = _model_for(client)

    last_error = ""
    for attempt in range(2):
        try:
            payload, _ = client.complete_json(
                messages,
                model=model,
                max_tokens=VERDICT_MAX_TOKENS,
                temperature=VERDICT_TEMPERATURE,
            )
        except LLMError as exc:
            last_error = str(exc)
            break
        try:
            return _parse_check(claim, payload, candidate_store, computation)
        except ValueError as exc:
            last_error = str(exc)
            repair = [
                *messages,
                {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)},
                {
                    "role": "user",
                    "content": (
                        f"Your previous reply was invalid: {exc}. Reply again with ONLY "
                        "the corrected JSON object, no prose and no code fences."
                    ),
                },
            ]
            messages = repair

    return EvidenceCheck(
        claim_id=claim.claim_id,
        verdict="Cannot be assessed",
        confidence=0.0,
        rationale=_truncate_words(
            f"Automated verification failed: {last_error or 'unknown error'}", MAX_RATIONALE_WORDS
        ),
        citations=[],
        computation=computation,
    )


__all__ = ["MAX_RATIONALE_WORDS", "VERDICT_MAX_TOKENS", "verify_claim"]
