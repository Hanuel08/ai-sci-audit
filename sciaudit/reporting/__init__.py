"""Reporting stage: dossier assembly, validation and persistence.

Submodules
----------
dossier_generator
    Combines deterministic findings (verdicts, computations, citation
    validation, recommendation rules) with bounded LLM prose (summary,
    questions, justification), validates the result and writes
    ``dossier.json`` plus ``dossier.md``.
"""
