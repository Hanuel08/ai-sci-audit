"""Pydantic v2 schemas shared across the SciAudit AI pipeline.

The schemas in this module are the stable contract between the ingestion,
verification, analysis and reporting stages. Field values that later stages
fill in (claims, verdicts, recommendations) are defined here already so that
every stage can be developed and validated independently.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Capabilities a file can expose to the pipeline.
Capability = Literal[
    "pdf_text",
    "tabular_data",
    "multi_sheet",
    "legacy_excel",
    "rda",
    "code",
    "markdown",
]

# Element granularity of an evidence item.
ElementType = Literal[
    "page_text",
    "section",
    "table_cell",
    "table_row",
    "figure_caption",
    "csv_cell",
    "xlsx_cell",
    "code_block",
    "rda_object",
    "markdown",
    "other",
]

FileStatus = Literal["parsed", "failed", "unsupported"]
Verdict = Literal["Verified", "Contradicted", "Cannot be assessed"]
Decision = Literal["Accept", "Minor revision", "Major revision", "Reject"]
ComputationResult = Literal["match", "mismatch", "not_computable"]


class SciAuditModel(BaseModel):
    """Base model with the shared configuration for all schemas."""

    model_config = ConfigDict(extra="ignore")


class FileInventoryEntry(SciAuditModel):
    """One file found inside a paper folder.

    ``metadata`` is an additive extension used by the ingestion stage to keep
    parser details (page counts, sheet shapes, fallback information, ...)
    next to the file they describe.
    """

    relative_path: str
    format: str
    size_bytes: int = Field(ge=0)
    sha256: str
    capabilities: list[Capability] = Field(default_factory=list)
    status: FileStatus
    evidence_locations: bool = False
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceItem(SciAuditModel):
    """A single addressable piece of evidence extracted from a paper file.

    ``evidence_id`` follows ``{paper_id}/{relative_file}#{locator}``. The
    locator suffix is format specific (page/block, sheet/row/column,
    line range, ...). ``content_hash`` is the SHA-256 of ``content`` and is
    filled automatically when omitted.
    """

    evidence_id: str
    paper_id: str
    source_file: str
    file_type: str
    element_type: ElementType
    locator: dict[str, Any] = Field(default_factory=dict)
    content: str
    content_hash: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ensure_content_hash(self) -> "EvidenceItem":
        if not self.content_hash:
            self.content_hash = hashlib.sha256(self.content.encode("utf-8")).hexdigest()
        return self


class CitationRef(SciAuditModel):
    """A reference to an evidence item, optionally with the quoted value."""

    evidence_id: str
    quote_or_value: str | None = None


class ValidationResult(SciAuditModel):
    """Outcome of deterministically validating a citation."""

    valid: bool
    reason: str
    matched_content: str | None = None


class RejectedCitation(SciAuditModel):
    """A citation that failed validation, kept with the rejection reason."""

    evidence_id: str
    quote_or_value: str | None = None
    reason: str


class Claim(SciAuditModel):
    """A verifiable claim made by the paper under review."""

    claim_id: str
    text: str
    claim_type: str = "other"
    source: CitationRef


class ComputationRecord(SciAuditModel):
    """A reported value and its deterministic recomputation."""

    method: str
    reported: float | str | None = None
    recomputed: float | str | None = None
    tolerance: float | None = None
    result: ComputationResult = "not_computable"


class EvidenceCheck(SciAuditModel):
    """Per-claim evidence verdict, with the citations that support it."""

    claim_id: str
    verdict: Verdict
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    citations: list[CitationRef] = Field(default_factory=list)
    computation: ComputationRecord | None = None


class DataCodeCheck(SciAuditModel):
    """What was executed, what failed, and what could not be executed.

    Entries are human-readable descriptions that include the corresponding
    evidence ids so the dossier stays traceable.
    """

    executed: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)
    not_executable: list[str] = Field(default_factory=list)


class ReportingGaps(SciAuditModel):
    """Documented problems are demonstrable; missing information is not."""

    documented_problems: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class Recommendation(SciAuditModel):
    """Final editorial recommendation for the paper."""

    decision: Decision
    confidence: float = Field(ge=0.0, le=1.0)
    justification: str


class ValidationReport(SciAuditModel):
    """Deterministic citation-validation summary for a dossier."""

    citations_total: int = Field(ge=0)
    citations_valid: int = Field(ge=0)
    rejected: list[RejectedCitation] = Field(default_factory=list)

    @model_validator(mode="after")
    def _valid_cannot_exceed_total(self) -> "ValidationReport":
        if self.citations_valid > self.citations_total:
            raise ValueError("citations_valid cannot exceed citations_total")
        return self


class PaperRef(SciAuditModel):
    """Identity of the paper a dossier belongs to."""

    paper_id: str
    title: str | None = None


class RunInfo(SciAuditModel):
    """Provenance of the run that produced a dossier.

    Never stores credentials: only model identifiers and flags.
    """

    started_at: datetime
    finished_at: datetime | None = None
    offline: bool = False
    llm_enabled: bool = True
    models: dict[str, str] = Field(default_factory=dict)
    tool_version: str = "0.1.0"


class Dossier(SciAuditModel):
    """The complete review dossier for one paper."""

    schema_version: str = "1.0"
    paper: PaperRef
    summary: str
    main_claims: list[Claim] = Field(default_factory=list)
    evidence_checks: list[EvidenceCheck] = Field(default_factory=list)
    data_and_code_check: DataCodeCheck = Field(default_factory=DataCodeCheck)
    reporting_gaps: ReportingGaps = Field(default_factory=ReportingGaps)
    questions_for_authors: list[str] = Field(default_factory=list)
    recommendation: Recommendation
    validation: ValidationReport
    run: RunInfo

    @field_validator("summary")
    @classmethod
    def _summary_word_limit(cls, value: str) -> str:
        word_count = len(value.split())
        if word_count > 150:
            raise ValueError(f"summary must be at most 150 words, got {word_count}")
        return value
