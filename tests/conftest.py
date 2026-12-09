"""Shared pytest configuration for the SciAudit AI test suite.

The competition paper corpus (``papers/``) is not
redistributed with the repository, so tests that need real papers are marked
with ``@pytest.mark.requires_papers`` and skipped with an explicit reason when
the corpus is absent. In a checkout that ships the papers they run normally.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PAPERS_DIR = REPO_ROOT / "papers"
PAPERS_MISSING_REASON = "competition paper corpus not available (not redistributed)"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "requires_papers: test needs the competition paper corpus "
        "(skipped when it is absent)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if PAPERS_DIR.is_dir():
        return
    skip = pytest.mark.skip(reason=PAPERS_MISSING_REASON)
    for item in items:
        if "requires_papers" in item.keywords:
            item.add_marker(skip)
