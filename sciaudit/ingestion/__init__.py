"""Ingestion stage: file inventory, document parsing and normalised evidence.

Submodules
----------
inventory
    Walks a paper folder, dispatches each file to the right reader and writes
    ``inventory.json`` plus ``evidence.jsonl``.
pdf_parser
    PyMuPDF text/blocks/sections/captions with a ``pdftotext -layout`` fallback,
    and pdfplumber table extraction.
tabular
    CSV/TSV, XLSX, legacy XLS and RDA readers with bounded cell indexing.
code_indexer
    Line-numbered indexing of source and documentation text files.
evidence_store
    JSONL persistence and lookup of evidence items.
"""
