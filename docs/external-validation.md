# External validation

> Template. Every field below is **Pending - to be filled after the real
> validation run**. Nothing here is a result: do not fill it in from memory or
> from an earlier run.

## Article identification

- Paper ID: Pending - to be filled after the real validation run.
- Title: Pending - to be filled after the real validation run.
- Authors: Pending - to be filled after the real validation run.
- Year and venue: Pending - to be filled after the real validation run.
- DOI: Pending - to be filled after the real validation run.

## Research field

Pending - to be filled after the real validation run.

## Source URL

Pending - to be filled after the real validation run.

## Available files

Pending - to be filled after the real validation run.

## Ingestion status

Pending - to be filled after the real validation run.

## Claim extraction results

Pending - to be filled after the real validation run.

## Citation validation results

Pending - to be filled after the real validation run.

## Verdict assessment

Pending - to be filled after the real validation run.

## Data/code audit results

Pending - to be filled after the real validation run.

## Runtime and API cost

Pending - to be filled after the real validation run.

## Known limitations

Pending - to be filled after the real validation run.

## How to fill this document

Run the audit for exactly one paper (LLM stages need a configured provider;
`--offline` reuses cached responses and never touches the network):

```bash
uv run sciaudit run ./papers --paper <paper_id> --out output
# or, from the disk cache only:
uv run sciaudit run ./papers --paper <paper_id> --out output --offline
```

Then read each value from the generated artifacts:

- **Article identification**: `output/<paper_id>/dossier.json` ->
  `paper.paper_id` and `paper.title`; authors, year, venue and DOI from
  `output/<paper_id>/inventory.json` (file list) and the paper itself.
- **Research field**: the paper's own abstract/keywords; not stored separately.
- **Source URL**: where the paper was obtained (publisher page, DOI link);
  not stored in the dossier.
- **Available files**: `output/<paper_id>/inventory.json` (one entry per file:
  `relative_path`, `format`, `size_bytes`, `status`, `error`).
- **Ingestion status**: the same `inventory.json` entries (`status` is
  `parsed`, `failed` or `unsupported`) plus the evidence count: line count of
  `output/<paper_id>/evidence.jsonl`.
- **Claim extraction results**: `output/<paper_id>/claims.json` -> `claims`,
  `stats` (`returned`/`kept`/`rejected`), `model_used`, `usage`; the kept
  claims also appear in `dossier.json` -> `main_claims`.
- **Citation validation results**: `dossier.json` -> `validation.citations_total`,
  `validation.citations_valid`, `validation.rejected`.
- **Verdict assessment**: `dossier.json` -> `evidence_checks[]`
  (`claim_id`, `verdict`, `confidence`, `rationale`, `citations`) and
  `recommendation` (`decision`, `confidence`, `justification`).
- **Data/code audit results**: `dossier.json` -> `data_and_code_check`
  (`executed`, `failed`, `not_executable`) and `reporting_gaps`;
  `output/<paper_id>/corrections.json` when a correction document exists.
- **Runtime and API cost**: `dossier.json` -> `run.started_at`,
  `run.finished_at`, `run.models`; token usage and latency per call in
  `output/run_usage.jsonl` (`usage`, `latency_ms`, `cached`); cost follows from
  the provider's prices for `model_used`.
- **Known limitations**: `dossier.json` -> `reporting_gaps.missing_information`
  plus anything the run could not execute or parse.

Never paste API keys or raw credentials into this document; only the values
listed above.
