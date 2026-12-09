"""Deterministic citation validation (no LLM).

A citation is valid only when:

1. its ``evidence_id`` resolves to an item in the paper's evidence store;
2. if a quote is supplied, the quote is found in the stored content after
   whitespace normalisation, or matches it fuzzily with a difflib ratio of at
   least :data:`FUZZY_THRESHOLD`;
3. every numeric value mentioned in the quote also appears in the content.

Invalid citations are never considered confirmed evidence; callers must check
``ValidationResult.valid`` before using ``matched_content``.
"""

from __future__ import annotations

import difflib
import re
from decimal import Decimal, InvalidOperation

from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.models.schemas import CitationRef, ValidationResult

FUZZY_THRESHOLD = 0.85

_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


def normalize_whitespace(text: str) -> str:
    """Collapse all whitespace runs into single spaces and strip the ends."""
    return " ".join(text.split())


# Decoration a model may copy around an evidence id: prompts render ids as
# ``[evidence_id]``, and models also wrap ids in backticks or quotes.
_DECORATION_PAIRS = (("[", "]"), ("`", "`"), ('"', '"'), ("'", "'"))
_TRAILING_PUNCTUATION = ".,;:"


def normalize_evidence_id(value: str) -> str:
    """Strip the decoration a model may copy around an evidence id.

    Only the surrounding decoration is removed -- whitespace, matching
    brackets/backticks/quotes and trailing sentence punctuation. The inner id
    is preserved exactly, including its case, because evidence ids are
    case-sensitive.
    """
    text = str(value or "").strip()
    changed = True
    while changed:
        changed = False
        for opener, closer in _DECORATION_PAIRS:
            if len(text) >= 2 and text.startswith(opener) and text.endswith(closer):
                text = text[1:-1].strip()
                changed = True
        trimmed = text.rstrip(_TRAILING_PUNCTUATION).rstrip()
        if trimmed != text:
            text = trimmed
            changed = True
    return text


def _canonical_numbers(text: str) -> set[str]:
    """Numeric tokens as canonical decimal strings (``0.50`` == ``0.5``)."""
    values: set[str] = set()
    for match in _NUMBER_RE.finditer(text):
        raw = match.group(0).replace(",", "")
        try:
            values.add(format(Decimal(raw).normalize(), "f"))
        except InvalidOperation:  # pragma: no cover - regex yields valid numbers
            values.add(raw)
    return values


def _best_window_ratio(quote: str, content: str) -> float:
    """Difflib ratio of the quote against the best-aligned content window.

    Comparing a short quote to a whole page would almost always score near
    zero, so the longest common block is located first and the quote is
    compared with the equally-sized content window around it.
    """
    matcher = difflib.SequenceMatcher(None, quote, content, autojunk=False)
    match = matcher.find_longest_match(0, len(quote), 0, len(content))
    if match.size == 0:
        return 0.0
    start = max(0, match.b - match.a)
    end = min(len(content), start + len(quote))
    start = max(0, end - len(quote))
    window = content[start:end]
    return difflib.SequenceMatcher(None, quote, window, autojunk=False).ratio()


def validate_citation(
    citation: CitationRef,
    store: EvidenceStore,
    fuzzy_threshold: float = FUZZY_THRESHOLD,
) -> ValidationResult:
    """Validate one citation against the evidence store of its paper."""
    item = store.get(citation.evidence_id)
    if item is None:
        return ValidationResult(
            valid=False,
            reason=f"evidence_id does not exist: {citation.evidence_id}",
        )

    quote = (citation.quote_or_value or "").strip()
    if not quote:
        return ValidationResult(
            valid=True,
            reason="evidence_id exists; no quote supplied",
            matched_content=item.content,
        )

    normalized_quote = normalize_whitespace(quote)
    normalized_content = normalize_whitespace(item.content)

    if normalized_quote in normalized_content:
        valid = True
        reason = "quote is a substring of the evidence content"
    else:
        ratio = _best_window_ratio(normalized_quote, normalized_content)
        if ratio >= fuzzy_threshold:
            valid = True
            reason = f"quote fuzzily matches the evidence content (difflib ratio={ratio:.3f})"
        else:
            valid = False
            reason = f"quote not found in the evidence content (best difflib ratio={ratio:.3f})"

    if valid:
        missing = sorted(
            _canonical_numbers(normalized_quote) - _canonical_numbers(normalized_content)
        )
        if missing:
            valid = False
            reason = f"numeric value(s) {missing} in the quote do not appear in the evidence content"

    return ValidationResult(
        valid=valid,
        reason=reason,
        matched_content=item.content if valid else None,
    )


__all__ = [
    "FUZZY_THRESHOLD",
    "normalize_evidence_id",
    "normalize_whitespace",
    "validate_citation",
]
