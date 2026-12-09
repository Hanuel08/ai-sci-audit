# Scientific Paper Auditing System

## SciAudit AI

SciAudit AI is a deterministic pipeline that audits scientific papers: it
ingests every file shipped with a paper (PDF, CSV/TSV, XLSX, legacy XLS, RDA,
code, Markdown), normalises the content into addressable evidence items, and
verifies every citation a later analysis step makes against that evidence
store. The full audit pipeline is implemented: claim extraction, deterministic
candidate retrieval and tabular auditing, per-claim verdicts with citation
validation, and a per-paper dossier plus a collection summary.

Every piece of evidence keeps its exact source location in its id:

```
{paper_id}/{relative_file}#{locator}

03_Strittmatter_1993_APOE_Alzheimers/paper.pdf#p3:b12
03_Strittmatter_1993_APOE_Alzheimers/data/table_1_allele_frequencies.csv#r2:c4
05_Mathys_2019_Alzheimers_Single_Cell/data/supplementary_table_08.xls#sheet:Sheet1:r3:c2
```

### Architecture

The pipeline runs in one direction, with deterministic code around every LLM
step: ingest (file inventory -> normalised evidence store) -> claims ->
matching (candidate retrieval) -> data/code audit (tabular recomputation,
editorial corrections) -> verdicts -> validation gate (every citation is
checked against the evidence store) -> dossier (JSON + Markdown) and collection
summary.

### Setup

Python 3.12 is required (managed with [uv](https://docs.astral.sh/uv/)):

```bash
git clone <repository-url> ai-sci-audit
cd ai-sci-audit
uv sync
cp .env.example .env   # then fill in OPENROUTER_API_KEY (only needed for LLM stages)
uv run sciaudit --help
uv run pytest -q -rs
```

`uv sync` installs the runtime dependencies plus the `dev` dependency group
(pytest) by default.

### Paper input layout

`sciaudit` reads one folder per paper; the folder name becomes the paper id.
Only the paper document itself is required. Everything else is optional and is
audited when present:

```
papers/
├── 01_Meigs_2008_Type_2_Diabetes/
│   ├── paper.pdf            # the article (PDF or other supported document)
│   ├── README.md            # optional: notes shipped with the paper
│   ├── data/                # optional: CSV/TSV/XLSX/XLS/RDA tables
│   │   └── table_1_allele_frequencies.csv
│   ├── supplements/         # optional: correction PDFs, supplementary files
│   │   └── correction.pdf
│   └── code/                # optional: analysis code
│       └── analysis.R
└── 02_Example_Paper/
    └── paper.pdf
```

`papers/` is user-provided input and is ignored by git.

The competition collection used for the measured runs below
(`papers/`) is **not included or
redistributed** with this repository. Tests that need it skip with an explicit
reason when it is absent; any directory laid out as above can be audited
instead.

### Usage

```bash
# Ingest a collection of paper folders (one folder per paper)
uv run sciaudit ingest ./papers --out output

# Ingest a single paper (exact id or unique prefix)
uv run sciaudit ingest ./papers --out output --paper 01

# Extract and ground the main claims of a paper (LLM; uses OPENROUTER_API_KEY)
uv run sciaudit claims ./papers --paper 01 --out output
# Same, served from the disk cache only (no network):
uv run sciaudit claims ./papers --paper 01 --out output --offline

# Full audit: ingest if needed, extract/reuse claims, verify every claim,
# and write a dossier per paper plus a collection summary (LLM)
uv run sciaudit run ./papers --out output
# One paper only (exact id or unique prefix)
uv run sciaudit run ./papers --paper 01 --out output
# Same, but only use cached LLM responses (no network):
uv run sciaudit run ./papers --paper 01 --out output --offline
# Hide the per-paper progress lines on stderr:
uv run sciaudit run ./papers --out output --quiet
# Ingest only and exit with code 2:
uv run sciaudit run ./papers --out output --no-llm

# List configured LLM providers (base URL, key presence, default model)
uv run sciaudit providers
```

`run` exits 0 when every requested paper produced a dossier (a fallback
dossier counts) and 1 otherwise. A paper whose analysis fails still gets a
fallback dossier: zero claims, recommendation "Major revision" with
confidence 0.0, and a summary explaining the failure.

Output per paper:

```
output/<paper_id>/
├── inventory.json   # file format, size, sha256, capabilities, status, parser metadata
├── evidence.jsonl   # one EvidenceItem per line, keyed by evidence_id
├── claims.json      # grounded main claims, rejected citations, model and token usage
├── corrections.json # extracted editorial corrections and their cross-checks (when correction documents exist)
├── dossier.json     # validated Dossier: claims, verdicts, gaps, recommendation, validation
└── dossier.md       # human-readable dossier rendered from the JSON
output/collection_summary.md  # per-paper table (all dossiers on disk), shared sources, conflicting findings
output/run_usage.jsonl        # one line per LLM call (model, tokens, latency, cached)
output/cache/                 # raw LLM responses on disk; --offline reuses them without network
```

### LLM providers

Any OpenAI-compatible provider can be used; the registry lives in
`sciaudit/analysis/providers.py`. `uv run sciaudit providers` prints every
provider with its resolved base URL, whether a key is configured (never the key
itself) and its default model.

Configuration, from `.env` or the environment (all optional):

| Variable | Meaning |
| --- | --- |
| `LLM_PROVIDER` | Provider to use (default `openrouter`). |
| `LLM_MODEL` | Use one model for every call; it also becomes the fast and strong model. |
| `LLM_BASE_URL` | Overrides the provider's base URL. |
| `LLM_API_KEY` | Overrides the selected provider's own key variable. |
| `LLM_FALLBACK_PROVIDER` | Extra provider appended to the fallback chain. |
| `LLM_FALLBACK_MODEL` | Model for the fallback provider (defaults to its registry default). |

Provider status (last verified 2026-12-07 with `uv run sciaudit providers
--check`, one minimal text and JSON call per provider):

| Provider | Key env var | Base URL | Verified model | Status |
| --- | --- | --- | --- | --- |
| openrouter | `OPENROUTER_API_KEY` | `https://openrouter.ai/api/v1` | `recursive/flint-v1.1:free` | verified 2026-12-07 |
| cohere | `COHERE` | `https://api.cohere.ai/compatibility/v1` | `command-a-03-2025` | verified 2026-12-07 |
| requesty | `REQUESTY_API_KEY` | `https://router.requesty.ai/v1` | - | not verified: 402, organization balance too low |
| google | `GOOGLE_AI_STUDIO_API_KEY` | `https://generativelanguage.googleapis.com/v1beta/openai/` | `gemini-flash-latest` | verified 2026-12-08 |
| nvidia | `NVIDIA_NIM_API_KEY` | `https://integrate.api.nvidia.com/v1` | - | not verified: 403 permission denied |
| groq | `GROQ_CLOUD_API_KEY` | `https://api.groq.com/openai/v1` | `openai/gpt-oss-20b` | verified 2026-12-07 |
| huggingface | `HUGGING_FACE_API_KEY` | `https://router.huggingface.co/v1` | - | not verified: 402, payment required |
| vercel | `VERCEL_GATEWAY_API_KEY` | `https://ai-gateway.vercel.sh/v1` | `alibaba/qwen-3-14b` | verified 2026-12-07 |
| mistral | `MISTRAL` | `https://api.mistral.ai/v1` | - | not verified: 402, subscription required |
| cloudflare | `CLOUDFLARE_WORKERS_AI_API_KEY` | `https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1` | - | not verified: `CLOUDFLARE_ACCOUNT_ID` not configured |

`providers --check` exercises the real configuration path per provider
(`--provider NAME` repeatable, `--model NAME` override), with a temporary cache
under `/tmp/opencode` so `output/` is never touched. It prints the text and JSON
outcome plus latency for each provider and keeps going when one fails.

Notes:

- **JSON mode fallback.** When a provider rejects `response_format`, the client
  retries the same model once without it, so JSON calls still work; the check
  reports `OK-without-json-mode` in that case.
- **Reasoning models.** They may return empty content when `max_tokens` is very
  small, so `providers --check` uses a 256-token budget.
- **Fallback model ownership.** `LLM_MODEL_FALLBACK` is an OpenRouter router id,
  so it only joins the chain when the primary provider is OpenRouter and no
  explicit fallback provider is configured; `LLM_FALLBACK_PROVIDER` /
  `LLM_FALLBACK_MODEL` are appended exactly as given.
- **No automatic paid model.** The client never discovers or switches models at
  runtime: it uses exactly the configured chain. Registry defaults are only set
  for models that were verified with a real request (small/free models where
  possible).
- **Retry-After.** On HTTP 429 the client honours `Retry-After` (or
  `x-ratelimit-reset-*`) for at most one wait of up to 60 s per target; a longer
  hint moves on to the next target. Other retriable errors use bounded
  exponential backoff (2/5/10/30 s).

### Measured runs

Wall time of the full audit per paper, as measured on the example collection
(these are observations, not a benchmark):

| Paper | Provider | Wall time | Notes |
| --- | --- | --- | --- |
| 01_Meigs_2008_Type_2_Diabetes | google | 312 s | |
| 02_Cohen_2018_CancerSEEK | groq | 109 s | |
| 03_Strittmatter_1993_APOE_Alzheimers | mixed providers, with retries | ~21 min | full run; the bracket-citation failure is documented in [docs/failure.md](docs/failure.md) |
| 03_Strittmatter_1993_APOE_Alzheimers (offline rebuild) | disk cache | 0.1 s | no network calls |
| 04_Parsons_2008_Glioblastoma | cohere | 65 s | |
| 05_Mathys_2019_Alzheimers_Single_Cell | google | 661 s | |

Free tiers are rate-limited and slow, so wall time varies with the provider,
the model and the number of retries.

### Tests

```bash
uv run pytest -q -rs
```

`-rs` prints the reason for every skipped test: tests that need the
competition paper corpus skip when it is not available.

### Data note

The competition papers and their data files used for the measured runs are
competition material and are **not redistributed** with this repository.
User-provided papers go in `papers/` (see the layout above); tests that need
the competition corpus skip cleanly when it is absent.
