# External validation

> Filled on 2026-12-09 with real runs on three external papers provided by the user. No result below is estimated.

## Validation 1

### Article identification

- Paper ID: 11948_2025_Article_556
- Title: Ethics Readiness of Technology: The Case for Aligning Ethical Approaches with Technological Maturity
- Authors: Eline de Jong
- Year and venue: 2025, Science and Engineering Ethics 31:30
- DOI: 10.1007/s11948-025-00556-x

### Research field

Ethics of emerging technologies (science and engineering ethics; applied to quantum technologies)

### Source URL

https://doi.org/10.1007/s11948-025-00556-x (DOI link derived from the DOI printed in the paper; original acquisition URL not recorded)

### Available files

11948_2025_Article_556.pdf

### Ingestion status

1 file, status parsed (pdf_text); 281 evidence items

### Claim extraction results

10 claims kept, 0 rejected; model command-a-03-2025; 8,418 tokens

### Citation validation results

26 citations total, 26 valid, 0 rejected

### Verdict assessment

10 Verified / 0 Contradicted / 0 Cannot be assessed; recommendation Accept, confidence 0.90

### Data/code audit results

no tabular data, code or correction document in the folder; executed/failed/not_executable all empty

### Runtime and API cost

started 2026-12-09T03:56:10Z, finished 03:57:23Z (72.6 s); 13 LLM calls; 26,810 tokens; provider Cohere, model command-a-03-2025; API cost 0 USD (free/trial tier)

### Known limitations

only the article PDF (no supplementary data or code); the dossier's paper.title is empty because the title is not propagated from the PDF; no correction document.

## Validation 2

### Article identification

- Paper ID: PIIS2214109X26002986
- Title: Effectiveness of the RTS,S/AS01E malaria vaccine under routine use in Ghana, Kenya, and Malawi: final results from the EPI-MAL-003 phase 4 cohort event-monitoring study
- Authors: Miloje Savic, Martina Oneko, Valérie Haine, et al.
- Year and venue: 2026, The Lancet Global Health
- DOI: 10.1016/j.langlo.2026.104132

### Research field

Public health / vaccinology (malaria vaccine effectiveness)

### Source URL

https://doi.org/10.1016/j.langlo.2026.104132 (DOI link derived from the DOI printed in the paper; original acquisition URL not recorded)

### Available files

PIIS2214109X26002986.pdf, mmc2.pdf

### Ingestion status

2 files, both parsed (pdf_text); 467 evidence items

### Claim extraction results

9 claims kept, 1 rejected; model command-a-03-2025; 10,038 tokens

### Citation validation results

11 citations total, 11 valid, 0 rejected

### Verdict assessment

9 Verified / 0 Contradicted / 0 Cannot be assessed; recommendation Accept, confidence 0.90

### Data/code audit results

executed 4 (C3, C4, C8, C9: tabular values consistent); failed 0; not executable 2 (C1: values 16 and 25 not found in any candidate table cell; C6: values 12 and 3 not found) - no mismatch was asserted

### Runtime and API cost

started 2026-12-09T03:57:23Z, finished 03:58:31Z (68.4 s); 12 LLM calls; 41,406 tokens; provider Cohere, model command-a-03-2025; API cost 0 USD (free/trial tier)

### Known limitations

mmc2.pdf is a supplementary PDF ingested as plain text; two claims could not be located numerically in the candidate tables; one claim was rejected during grounding.

## Validation 3

### Article identification

- Paper ID: PIIS0749379726003314
- Title: Association Between the Expiration of Supplemental Nutrition Assistance Program Emergency Allotments and Child Maltreatment
- Authors: Liwei Zhang, Yi Wang, Ruijie Ma, Derek S. Brown, Melissa Jonson-Reid
- Year and venue: 2026, American Journal of Preventive Medicine
- DOI: 10.1016/j.amepre.2026.108588

### Research field

Public health / social epidemiology (nutrition policy and child maltreatment)

### Source URL

https://doi.org/10.1016/j.amepre.2026.108588 (DOI link derived from the DOI printed in the paper; original acquisition URL not recorded)

### Available files

PIIS0749379726003314.pdf, mmc1.pdf

### Ingestion status

2 files, both parsed (pdf_text); 490 evidence items

### Claim extraction results

6 claims kept, 1 rejected; model recursive/flint-v1.1:free; 9,150 tokens

### Citation validation results

11 citations total, 11 valid, 0 rejected

### Verdict assessment

6 Verified / 0 Contradicted / 0 Cannot be assessed; recommendation Accept, confidence 0.90

### Data/code audit results

executed 1 (C6: tabular values consistent); failed 0; not executable 1 (C1: values 0, 0.01, 0.02, 0.03, 0.05, 0.09 and 95 not found in candidate table cells) - no mismatch was asserted

### Runtime and API cost

dossier run started 2026-12-09T04:33:17Z, finished 04:34:01Z (43.6 s); 8 LLM calls; 22,755 tokens; provider Cohere, model command-a-03-2025; API cost 0 USD (free/trial tier). Earlier attempts with the default OpenRouter free models were interrupted by the user after about 4 and 10 minutes because retry backoff was silent; progress output has since been added.

### Known limitations

claims were extracted with the free OpenRouter model while verdicts ran on Cohere; C1's statistics are not present in the candidate table cells; mmc1.pdf is a supplementary PDF ingested as text.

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
