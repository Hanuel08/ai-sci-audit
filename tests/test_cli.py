"""CLI UX tests for the ``ingest`` next-step hint.

``ingest`` intentionally only writes inventory and evidence; the hint tells the
user to run the full pipeline. ``run --no-llm`` reuses ingestion but already has
its own message, so it must not print the hint.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from sciaudit.cli import app

runner = CliRunner()

HINT = "Ingestion only: run `sciaudit run` to extract claims, verify them and write dossiers."
PROGRESS_LINES = (
    "paper 01_Demo_Paper: 2 claims",
    "paper 01_Demo_Paper: verifying C1/2",
)


def _make_papers(tmp_path: Path) -> Path:
    papers = tmp_path / "papers"
    paper = papers / "01_Demo_Paper"
    paper.mkdir(parents=True)
    (paper / "README.md").write_text("# Demo\n\nA result was reported.\n", encoding="utf-8")
    return papers


def test_ingest_prints_next_step_hint(tmp_path: Path) -> None:
    papers = _make_papers(tmp_path)
    result = runner.invoke(app, ["ingest", str(papers), "--out", str(tmp_path / "out")])
    assert result.exit_code == 0, result.output
    # Existing per-paper output is kept and the hint follows it.
    assert "01_Demo_Paper:" in result.output
    assert HINT in result.output


def test_ingest_hint_is_not_printed_by_run_no_llm(tmp_path: Path) -> None:
    papers = _make_papers(tmp_path)
    result = runner.invoke(
        app, ["run", str(papers), "--out", str(tmp_path / "out"), "--no-llm"]
    )
    assert result.exit_code == 2, result.output
    assert HINT not in result.output
    assert "LLM analysis disabled" in result.output


def _stub_run_collection(monkeypatch: Any) -> dict[str, Any]:
    """Replace the pipeline with a fake that reports two progress lines."""
    captured: dict[str, Any] = {}

    def fake_run_collection(
        papers_dir: Path,
        out: Path,
        paper_filter: Any = None,
        offline: bool = False,
        progress: Any = None,
    ) -> list[Any]:
        captured["progress"] = progress
        if progress is not None:
            for line in PROGRESS_LINES:
                progress(line)
        return []

    monkeypatch.setattr("sciaudit.cli.run_collection", fake_run_collection)
    return captured


def test_run_prints_progress_on_stderr(tmp_path: Path, monkeypatch: Any) -> None:
    papers = _make_papers(tmp_path)
    captured = _stub_run_collection(monkeypatch)

    result = runner.invoke(app, ["run", str(papers), "--out", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    assert captured["progress"] is not None
    for line in PROGRESS_LINES:
        assert line in result.stderr
        assert line not in result.stdout
    # stdout keeps its existing summary output.
    assert "Collection summary:" in result.stdout


def test_run_quiet_suppresses_progress(tmp_path: Path, monkeypatch: Any) -> None:
    papers = _make_papers(tmp_path)
    captured = _stub_run_collection(monkeypatch)

    result = runner.invoke(
        app, ["run", str(papers), "--out", str(tmp_path / "out"), "--quiet"]
    )

    assert result.exit_code == 0, result.output
    assert captured["progress"] is None
    assert result.stderr == ""
    assert "Collection summary:" in result.stdout
