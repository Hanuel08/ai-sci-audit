"""Command line interface for SciAudit AI.

``ingest`` and ``claims`` cover the ingestion and claim-extraction stages;
``run`` executes the full audit pipeline (ingest if needed, claims, evidence
verification, dossier and collection summary). ``run --no-llm`` keeps the
ingest-only behaviour.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

import typer

from sciaudit.analysis.claim_extractor import extract_claims
from sciaudit.analysis.llm_client import LLMClient, LLMError, strip_code_fences
from sciaudit.analysis.providers import (
    PROVIDERS,
    ProviderSpec,
    available_providers,
    get_provider,
    resolve_api_key,
    resolve_base_url,
)
from sciaudit.config import get_settings, load_env
from sciaudit.ingestion.evidence_store import EvidenceStore
from sciaudit.ingestion.inventory import (
    PaperIngestResult,
    discover_papers,
    ingest_collection,
    ingest_paper,
)
from sciaudit.pipeline import run_collection

app = typer.Typer(
    help="SciAudit AI - deterministic scientific paper auditing.",
    no_args_is_help=True,
    add_completion=False,
)


#: Shown after ``ingest`` so users know the audit pipeline is a separate step.
_INGEST_ONLY_HINT = (
    "Ingestion only: run `sciaudit run` to extract claims, verify them and write dossiers."
)


def _print_result(result: PaperIngestResult) -> None:
    counts = result.counts_by_element_type
    top_types = ", ".join(f"{name}={count}" for name, count in counts.items()) or "none"
    typer.echo(
        f"{result.paper_id}: {len(result.inventory)} files "
        f"({result.files_parsed} parsed, {result.files_failed} failed, "
        f"{result.files_unsupported} unsupported), {len(result.evidence)} evidence items"
    )
    typer.echo(f"  element types: {top_types}")
    typer.echo(f"  output: {result.output_dir}")


def _progress_to_stderr(message: str) -> None:
    """One concise progress line on stderr, flushed so it appears immediately."""
    print(message, file=sys.stderr, flush=True)


def _ingest(papers_dir: Path, out: Path, paper: Optional[list[str]]) -> list[PaperIngestResult]:
    try:
        results = ingest_collection(papers_dir, out, paper_filter=paper)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    for result in results:
        _print_result(result)
    return results


@app.command()
def ingest(
    papers_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        readable=True,
        help="Directory containing one folder per paper.",
    ),
    out: Path = typer.Option(
        Path("output"),
        "--out",
        "-o",
        help="Output directory for inventory and evidence files.",
    ),
    paper: Optional[list[str]] = typer.Option(
        None,
        "--paper",
        help="Only ingest this paper id (or unique prefix). Repeatable.",
    ),
) -> None:
    """Ingest papers into a normalised evidence store (no LLM calls)."""
    _ingest(papers_dir, out, paper)
    typer.echo(_INGEST_ONLY_HINT)


@app.command()
def claims(
    papers_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        readable=True,
        help="Directory containing one folder per paper.",
    ),
    out: Path = typer.Option(
        ...,
        "--out",
        "-o",
        help="Output directory (ingested evidence is reused or created here).",
    ),
    paper: Optional[list[str]] = typer.Option(
        None,
        "--paper",
        help="Only process this paper id (or unique prefix). Repeatable.",
    ),
    offline: bool = typer.Option(
        False,
        "--offline",
        help="Use cached LLM responses only; never call the network.",
    ),
) -> None:
    """Extract and ground the main claims of each selected paper (LLM)."""
    settings = get_settings()
    try:
        paper_dirs = discover_papers(papers_dir, paper)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if not paper_dirs:
        typer.echo(f"Error: no paper folders found in {papers_dir}", err=True)
        raise typer.Exit(code=1)

    client = LLMClient(settings, cache_dir=out / "cache", offline=offline)
    for paper_dir in paper_dirs:
        paper_id = paper_dir.name
        evidence_path = out / paper_id / "evidence.jsonl"
        if not evidence_path.exists():
            typer.echo(f"{paper_id}: no evidence yet, ingesting first...")
            _print_result(ingest_paper(paper_dir, out))
        store = EvidenceStore.load_jsonl(evidence_path)
        try:
            result = extract_claims(store, client, paper_id)
        except LLMError as exc:
            typer.echo(f"Error: {paper_id}: {exc}", err=True)
            raise typer.Exit(code=1) from exc

        claims_path = out / paper_id / "claims.json"
        result.save(claims_path)
        typer.echo(
            f"{paper_id}: {result.stats.get('kept', 0)} kept, "
            f"{result.stats.get('rejected', 0)} rejected "
            f"(model: {result.model_used or 'n/a'})"
        )
        for claim in result.claims:
            item = store.get(claim.source.evidence_id)
            page = item.locator.get("page") if item is not None else None
            location = f"p.{page}" if page is not None else claim.source.evidence_id
            typer.echo(f"  {claim.claim_id} [{location}] {claim.text}")
        if result.usage:
            typer.echo(
                "  tokens: "
                f"prompt={result.usage.get('prompt_tokens', 0)} "
                f"completion={result.usage.get('completion_tokens', 0)} "
                f"total={result.usage.get('total_tokens', 0)}"
            )
        typer.echo(f"  output: {claims_path}")


@app.command()
def run(
    papers_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        readable=True,
        help="Directory containing one folder per paper.",
    ),
    out: Path = typer.Option(
        Path("output"),
        "--out",
        "-o",
        help="Output directory for evidence and dossiers.",
    ),
    paper: Optional[list[str]] = typer.Option(
        None,
        "--paper",
        help="Only process this paper id (or unique prefix). Repeatable.",
    ),
    offline: bool = typer.Option(
        False,
        "--offline",
        help="Use cached LLM responses only; never call the network.",
    ),
    no_llm: bool = typer.Option(
        False,
        "--no-llm",
        help="Ingest only and exit with code 2 (no LLM analysis).",
    ),
    quiet: bool = typer.Option(
        False,
        "--quiet",
        help="Suppress progress lines on stderr.",
    ),
) -> None:
    """Ingest, analyse and write a dossier for every selected paper."""
    if no_llm:
        _ingest(papers_dir, out, paper)
        typer.echo("")
        typer.echo("LLM analysis disabled (--no-llm): ingestion only.")
        raise typer.Exit(code=2)

    try:
        results = run_collection(
            papers_dir,
            out,
            paper_filter=paper,
            offline=offline,
            progress=None if quiet else _progress_to_stderr,
        )
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    all_written = True
    for result in results:
        counts = result.verdict_counts
        recommendation = result.dossier.recommendation
        typer.echo(
            f"{result.paper_id}: verified={counts['Verified']} "
            f"contradicted={counts['Contradicted']} cannot={counts['Cannot be assessed']} "
            f"recommendation={recommendation.decision} "
            f"confidence={recommendation.confidence:.2f} "
            f"elapsed={result.elapsed_seconds:.1f}s"
        )
        if result.error:
            typer.echo(f"  fallback dossier: {result.error}", err=True)
        if result.dossier_json is None or not result.dossier_json.exists():
            all_written = False
    typer.echo(f"Collection summary: {Path(out) / 'collection_summary.md'}")
    raise typer.Exit(code=0 if all_written else 1)


# --------------------------------------------------------------------- providers
#: Temporary cache root for ``providers --check`` (never touches output/).
_CHECK_CACHE_ROOT = Path("/tmp/opencode")
_CHECK_TIMEOUT_SECONDS = 30.0
_CHECK_TEXT_PROMPT = "Reply with exactly: OK"
_CHECK_JSON_PROMPT = 'Reply with only this JSON object: {"ok": true}'
_CHECK_ENV_VARS = (
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_MODEL_FALLBACK",
    "LLM_FALLBACK_PROVIDER",
    "LLM_FALLBACK_MODEL",
    "LLM_BASE_URL",
    "LLM_API_KEY",
)


def _redact(text: str, secret: str | None) -> str:
    """Replace an API key value in ``text`` so it can never be printed."""
    if secret:
        return text.replace(secret, "***")
    return text


def _short_error(exc: BaseException, limit: int = 200) -> str:
    text = " ".join(str(exc).split()) or type(exc).__name__
    return text if len(text) <= limit else text[:limit] + "..."


def _base_url_display(spec: ProviderSpec) -> str:
    """Resolved base URL for the table, or the missing variable names."""
    missing = [name for name in spec.requires if not os.environ.get(name)]
    if missing:
        return " ".join(f"<missing: {name}>" for name in missing)
    try:
        return resolve_base_url(spec, None, os.environ)
    except ValueError as exc:
        return f"<unavailable: {_short_error(exc)}>"


def _print_provider_table(names: list[str]) -> None:
    rows: list[tuple[str, str, str, str]] = []
    for name in names:
        spec = PROVIDERS[name]
        key = resolve_api_key(spec, os.environ.get("LLM_API_KEY"), os.environ)
        rows.append(
            (name, _base_url_display(spec), "yes" if key else "no", spec.default_model or "-")
        )
    headers = ("provider", "base URL", "key", "default model")
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    typer.echo("  ".join(header.ljust(widths[i]) for i, header in enumerate(headers)).rstrip())
    for row in rows:
        typer.echo("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())


def _check_text(client: LLMClient, key: str) -> str:
    try:
        result = client.complete(
            [{"role": "user", "content": _CHECK_TEXT_PROMPT}], max_tokens=256
        )
    except Exception as exc:  # one provider must never abort the whole run
        return f"FAIL({_redact(_short_error(exc), key)})"
    answer = result.content.strip()
    if answer.upper().startswith("OK"):
        return f"OK ({result.latency_ms:.0f} ms)"
    snippet = _redact(repr(answer[:60]), key)
    return f"OK ({result.latency_ms:.0f} ms, unexpected content: {snippet})"


def _check_json(client: LLMClient, key: str) -> str:
    try:
        result = client.complete(
            [{"role": "user", "content": _CHECK_JSON_PROMPT}],
            response_format={"type": "json_object"},
            max_tokens=256,
        )
    except Exception as exc:  # one provider must never abort the whole run
        return f"FAIL({_redact(_short_error(exc), key)})"
    status = "OK-without-json-mode" if result.response_format_dropped else "OK"
    try:
        data = json.loads(strip_code_fences(result.content))
    except ValueError:
        snippet = _redact(repr(result.content[:80]), key)
        return f"FAIL(invalid JSON: {snippet})"
    if not isinstance(data, dict) or data.get("ok") is not True:
        return f"{status} (unexpected payload: {_redact(_short_error(repr(data)), key)})"
    return f"{status} ({result.latency_ms:.0f} ms)"


def _check_provider(spec: ProviderSpec, model_override: str | None) -> None:
    name = spec.name
    try:
        resolve_base_url(spec, None, os.environ)
    except ValueError as exc:
        typer.echo(f"{name}: not checked (base URL unavailable: {_short_error(exc)})")
        return
    key = resolve_api_key(spec, os.environ.get("LLM_API_KEY"), os.environ)
    if not key:
        typer.echo(f"{name}: not checked (no key; set {spec.api_key_env})")
        return
    model = model_override or spec.default_model
    if not model:
        typer.echo(f"{name}: not checked (no default model; pass --model)")
        return

    saved = {var: os.environ.get(var) for var in _CHECK_ENV_VARS}
    cache_root: Path | None = None
    try:
        # Exercise the real get_settings() path for exactly one provider/model.
        os.environ["LLM_PROVIDER"] = name
        os.environ["LLM_MODEL"] = model
        os.environ["LLM_MODEL_FALLBACK"] = ""
        os.environ["LLM_FALLBACK_PROVIDER"] = ""
        os.environ["LLM_FALLBACK_MODEL"] = ""
        os.environ.pop("LLM_BASE_URL", None)
        os.environ.pop("LLM_API_KEY", None)
        settings = get_settings()

        base = _CHECK_CACHE_ROOT if _CHECK_CACHE_ROOT.is_dir() else None
        cache_root = Path(tempfile.mkdtemp(prefix=f"sciaudit-check-{name}-", dir=base))
        client = LLMClient(
            settings,
            cache_dir=cache_root / "cache",
            timeout=_CHECK_TIMEOUT_SECONDS,
        )

        started = time.monotonic()
        text_status = _check_text(client, key)
        json_status = _check_json(client, key)
        elapsed_ms = (time.monotonic() - started) * 1000.0

        typer.echo(f"{name}: model={model}")
        typer.echo(f"  text: {text_status}")
        typer.echo(f"  json: {json_status}")
        typer.echo(f"  latency: {elapsed_ms:.0f} ms")
    except Exception as exc:  # e.g. get_settings() failure; keep checking the rest
        typer.echo(f"{name}: FAIL({_redact(_short_error(exc), key)})")
    finally:
        for var, value in saved.items():
            if value is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = value
        if cache_root is not None:
            shutil.rmtree(cache_root, ignore_errors=True)


@app.command()
def providers(
    check: bool = typer.Option(
        False,
        "--check",
        help="Send one minimal real text and JSON request per provider.",
    ),
    provider: Optional[list[str]] = typer.Option(
        None,
        "--provider",
        help="Only this provider (repeatable).",
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model",
        help="Model to use for --check instead of the provider default.",
    ),
) -> None:
    """List configured LLM providers (base URL, key presence, default model).

    With ``--check`` each selected provider is exercised for real through
    ``get_settings()``: a short text call and a JSON-mode call. Key values are
    never printed, and one provider's failure never stops the others.
    """
    load_env()
    selected: list[str] = []
    for name in provider or available_providers():
        try:
            selected.append(get_provider(name).name)
        except ValueError as exc:
            typer.echo(f"Error: {_short_error(exc)}", err=True)
    if not selected:
        raise typer.Exit(code=1)

    if not check:
        _print_provider_table(selected)
        return
    for name in selected:
        _check_provider(PROVIDERS[name], model)


if __name__ == "__main__":  # pragma: no cover
    app()
