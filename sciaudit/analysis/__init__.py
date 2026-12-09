"""LLM-assisted analysis stage.

Submodules
----------
llm_client
    OpenAI-compatible chat completion access with retry/fallback across the
    configured model chain, disk caching and per-call usage logging.
claim_extractor
    Builds a compact paper outline from the evidence store, asks the LLM for
    the paper's main claims and keeps only claims grounded in real evidence.
corrections
    Finds editorial correction documents, extracts grounded correction notes
    from them and cross-checks each note against the paper evidence.
"""
