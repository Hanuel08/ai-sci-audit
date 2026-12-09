"""Extraction of a paper's main claims, grounded in the evidence store.

Two steps:

1. :func:`build_paper_outline` renders a compact, bounded outline of the paper
   (sections, relevant page text, figure captions, table rows and Markdown
   files), every line prefixed with its evidence id. It never serialises the
   whole store -- paper 05 alone has 370k table cells.
2. :func:`extract_claims` asks the LLM for 5-10 main claims as JSON and then
   validates every returned citation deterministically. Claims whose quote
   cannot be grounded are dropped and recorded in ``rejected``; quotes are
   first remapped to another evidence item when the quote exists elsewhere.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from pydantic import Field

from sciaudit.analysis.llm_client import LLMClient
from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.models.schemas import (
    Claim,
    CitationRef,
    RejectedCitation,
    SciAuditModel,
)
from sciaudit.verification.citation_validator import (
    normalize_evidence_id,
    normalize_whitespace,
    validate_citation,
)

DEFAULT_OUTLINE_CHARS = 24000
MAX_ITEM_CHARS = 1200
MAX_REMAP_SCAN = 5000
MIN_REMAP_QUOTE_CHARS = 8

_SECTION_KEYWORDS = ("abstract", "introduction", "results", "discussion")
_FIRST_PAGES = 2

# Element types that make sense when looking for the source of a quote.
_REMAP_ELEMENT_TYPES = frozenset(
    {"page_text", "section", "table_row", "figure_caption", "markdown", "code_block", "other"}
)
_ALLOWED_CLAIM_TYPES = frozenset(
    {"statistical", "causal", "mechanistic", "descriptive", "methodological"}
)


class ClaimExtractionResult(SciAuditModel):
    """Claims kept/rejected for one paper, with model provenance."""

    paper_id: str
    claims: list[Claim] = Field(default_factory=list)
    rejected: list[RejectedCitation] = Field(default_factory=list)
    stats: dict[str, int] = Field(default_factory=dict)
    model_used: str = ""
    usage: dict[str, int] = Field(default_factory=dict)

    def save(self, path: Path) -> None:
        """Write the result as ``claims.json`` (UTF-8, pretty-printed)."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2) + "\n", encoding="utf-8")


# --------------------------------------------------------------------- outline
def _first_page_numbers(store: EvidenceStore, count: int) -> set[int]:
    pages = sorted(
        {
            int(item.locator["page"])
            for item in store
            if item.element_type == "page_text" and isinstance(item.locator.get("page"), int)
        }
    )
    return set(pages[:count])


def _keyword_pages(store: EvidenceStore) -> set[int]:
    pages: set[int] = set()
    for item in store:
        page = item.locator.get("page")
        if not isinstance(page, int):
            continue
        section = str(item.locator.get("section") or "").lower()
        head = item.content[:400].lower()
        if item.element_type == "section":
            if any(keyword in section or keyword in head for keyword in _SECTION_KEYWORDS):
                pages.add(page)
        elif item.element_type == "page_text" and any(
            keyword in section for keyword in _SECTION_KEYWORDS
        ):
            pages.add(page)
    return pages


def _select_outline_items(store: EvidenceStore) -> list[Any]:
    """Pick the representative items for the outline (never all evidence)."""
    wanted_pages = _first_page_numbers(store, _FIRST_PAGES) | _keyword_pages(store)
    selected = []
    for item in store:
        if item.element_type in {"section", "figure_caption", "table_row", "markdown"}:
            selected.append(item)
        elif item.element_type == "page_text":
            page = item.locator.get("page")
            if isinstance(page, int) and page in wanted_pages:
                selected.append(item)
    selected.sort(key=_outline_sort_key)
    return selected


def _outline_sort_key(item: Any) -> tuple:
    """PDF content first, then document order; full pages after their blocks."""
    locator = item.locator
    page = locator.get("page") if isinstance(locator.get("page"), int) else 0
    block = locator.get("block")
    block_key = block if isinstance(block, int) else 10**6
    row = locator.get("row") if isinstance(locator.get("row"), int) else 0
    line = locator.get("line_start") if isinstance(locator.get("line_start"), int) else 0
    type_order = {
        "section": 0,
        "page_text": 1,
        "figure_caption": 2,
        "table_row": 3,
        "markdown": 4,
    }.get(item.element_type, 5)
    is_pdf = 0 if item.file_type == "pdf" else 1
    return (is_pdf, item.source_file, page, block_key, row, line, type_order)


def build_paper_outline(
    store: EvidenceStore,
    max_chars: int = DEFAULT_OUTLINE_CHARS,
    per_item_chars: int = MAX_ITEM_CHARS,
) -> str:
    """Compact, bounded outline of the paper for the claim-extraction prompt.

    Every emitted line starts with ``[evidence_id]``. Each item is truncated to
    ``per_item_chars`` and the whole outline never exceeds ``max_chars``.
    """
    if max_chars <= 0:
        return ""
    lines: list[str] = []
    total = 0
    for item in _select_outline_items(store):
        content = normalize_whitespace(item.content)
        if not content:
            continue
        if len(content) > per_item_chars:
            content = content[:per_item_chars].rstrip() + " …[truncated]"
        line = f"[{item.evidence_id}] {content}"
        remaining = max_chars - total
        if remaining <= 0:
            break
        if len(line) + 1 > remaining:
            marker = " …[truncated]"
            if remaining > len(marker) + 60:
                lines.append(line[: remaining - len(marker)].rstrip() + marker)
            break
        lines.append(line)
        total += len(line) + 1  # + newline
    return "\n".join(lines)


# ---------------------------------------------------------------------- prompt
_SYSTEM_PROMPT = (
    "You are a meticulous scientific-paper analyst. You extract only claims that "
    "the paper itself states, and you ground every claim in the supplied evidence outline."
)

_USER_TEMPLATE = """Paper id: {paper_id}

Evidence outline (each line starts with its evidence_id in square brackets):

{outline}

Extract 5-10 MAIN claims of this paper as a JSON object with this exact shape:
{{"claims": [{{"text": "...", "claim_type": "statistical|causal|mechanistic|descriptive|methodological", "source_evidence_id": "...", "quote": "..."}}]}}

Rules:
- Only claims stated by the paper. Never add outside knowledge or your own interpretation.
- "quote" must be a verbatim substring of the content of the cited evidence item (copy it exactly, including numbers).
- "source_evidence_id" must be one of the ids shown in the outline, copied exactly.
- Prefer the paper's central findings, methods and conclusions over peripheral details.
- Reply with JSON only, no prose and no code fences.
"""


def _build_messages(paper_id: str, outline: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _USER_TEMPLATE.format(paper_id=paper_id, outline=outline)},
    ]


# ------------------------------------------------------------------- grounding
def _normalize_claim_text(text: str) -> str:
    return normalize_whitespace(text).casefold()


def _remap_quote(quote: str, store: EvidenceStore) -> str | None:
    """Find another evidence item whose content contains the quote."""
    needle = normalize_whitespace(quote).casefold()
    if len(needle) < MIN_REMAP_QUOTE_CHARS:
        return None
    scanned = 0
    for item in store:
        if item.element_type not in _REMAP_ELEMENT_TYPES:
            continue
        scanned += 1
        if scanned > MAX_REMAP_SCAN:
            break
        if needle in normalize_whitespace(item.content).casefold():
            return item.evidence_id
    return None


def _ground_claims(
    entries: Iterable[Any], store: EvidenceStore
) -> tuple[list[Claim], list[RejectedCitation]]:
    claims: list[Claim] = []
    rejected: list[RejectedCitation] = []
    kept_texts: set[str] = set()

    for entry in entries:
        if not isinstance(entry, dict):
            rejected.append(
                RejectedCitation(
                    evidence_id="",
                    quote_or_value=None,
                    reason="malformed claim entry (expected an object)",
                )
            )
            continue

        text = str(entry.get("text") or "").strip()
        quote = str(entry.get("quote") or "").strip()
        evidence_id = normalize_evidence_id(str(entry.get("source_evidence_id") or ""))
        claim_type = str(entry.get("claim_type") or "descriptive").strip().lower()
        if claim_type not in _ALLOWED_CLAIM_TYPES:
            claim_type = "descriptive"

        if not text:
            rejected.append(
                RejectedCitation(
                    evidence_id=evidence_id,
                    quote_or_value=quote or None,
                    reason="claim has no text",
                )
            )
            continue

        normalized_text = _normalize_claim_text(text)
        if normalized_text in kept_texts:
            rejected.append(
                RejectedCitation(
                    evidence_id=evidence_id,
                    quote_or_value=quote or None,
                    reason="duplicate claim text",
                )
            )
            continue

        citation = CitationRef(evidence_id=evidence_id, quote_or_value=quote or None)
        validation = validate_citation(citation, store)
        if not validation.valid and quote:
            remapped_id = _remap_quote(quote, store)
            if remapped_id is not None and remapped_id != evidence_id:
                remapped = CitationRef(evidence_id=remapped_id, quote_or_value=quote)
                remapped_validation = validate_citation(remapped, store)
                if remapped_validation.valid:
                    citation = remapped
                    validation = remapped_validation

        if not validation.valid:
            rejected.append(
                RejectedCitation(
                    evidence_id=evidence_id,
                    quote_or_value=quote or None,
                    reason=validation.reason,
                )
            )
            continue

        kept_texts.add(normalized_text)
        claims.append(
            Claim(
                claim_id=f"C{len(claims) + 1}",
                text=text,
                claim_type=claim_type,
                source=citation,
            )
        )

    return claims, rejected


# --------------------------------------------------------------------- public
def extract_claims(
    store: EvidenceStore,
    client: LLMClient,
    paper_id: str,
    max_chars: int = DEFAULT_OUTLINE_CHARS,
) -> ClaimExtractionResult:
    """Ask the LLM for the paper's main claims and keep the grounded ones."""
    outline = build_paper_outline(store, max_chars=max_chars)
    if not outline:
        return ClaimExtractionResult(
            paper_id=paper_id,
            stats={"returned": 0, "kept": 0, "rejected": 0},
        )

    data, llm_result = client.complete_json(_build_messages(paper_id, outline))
    raw_claims = data.get("claims")
    entries = raw_claims if isinstance(raw_claims, list) else []
    claims, rejected = _ground_claims(entries, store)
    return ClaimExtractionResult(
        paper_id=paper_id,
        claims=claims,
        rejected=rejected,
        stats={"returned": len(entries), "kept": len(claims), "rejected": len(rejected)},
        model_used=llm_result.model_used,
        usage=llm_result.usage,
    )


__all__ = [
    "ClaimExtractionResult",
    "DEFAULT_OUTLINE_CHARS",
    "MAX_ITEM_CHARS",
    "MAX_REMAP_SCAN",
    "build_paper_outline",
    "extract_claims",
]
