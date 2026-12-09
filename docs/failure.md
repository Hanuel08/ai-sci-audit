# Documented failure: valid citations rejected because of copied brackets

## Context

Paper 03 (Strittmatter et al., 1993, APOE and Alzheimer disease) was the first
paper audited end-to-end with the full pipeline: claim extraction, candidate
retrieval, verdict engine and deterministic citation validation.

## What was expected

For each claim, the verdict engine asks the model for a verdict plus citations.
Every citation must name an `evidence_id` that was shown to the model as
candidate evidence. The citation validator then looks that id up in the
evidence store and checks the quote against the stored content. A citation that
names a real candidate id with a matching quote should validate, and the
claim's verdict should stand.

## What was produced

In the first full paper-03 run, the verdict engine returned "Verified" for
C1-C4 and C6, but every citation was rejected with
`evidence_id does not exist`, even though the cited id did exist in the
evidence store. With no valid citation behind them, all five verdicts were
downgraded to "Cannot be assessed" and the dossier was uninformative:

- 7 of 7 claims "Cannot be assessed"
- 0 valid citations

## Why it happened

The candidate renderer prints each evidence item as

```
[evidence_id] (type; locator) content
```

The model copied the decorative square brackets into the `evidence_id` field of
its JSON answer, for example `"[03_.../paper.pdf#p1:b5]"` instead of
`"03_.../paper.pdf#p1:b5"`. The evidence store lookup is an exact string match,
so the bracketed id was treated as a different, non-existent id.

## How it was fixed

`normalize_evidence_id()` in `sciaudit/verification/citation_validator.py`
strips the decoration a model may copy around an id: whitespace, matching
brackets, backticks or quotes, and trailing sentence punctuation. The inner id
is preserved exactly, including case, because evidence ids are case-sensitive.
The function is applied wherever a model-provided id enters validation
(`verdict_engine`, `claim_extractor`, and the correction-note extractor). A
regression test feeds a bracketed real id (`[{item.evidence_id}]`) through the
verdict engine and asserts that the citation is kept.

## Remaining limitation

The prompt format still renders ids in square brackets, so it still invites the
model to copy them: the problem is mitigated in post-processing, not
eliminated. The disk cache also keeps the original raw responses, so the
bracketed ids remain visible there.

## Evidence

| Run | Verdicts | Citations |
| --- | --- | --- |
| Before the fix (first full paper-03 run) | 7/7 "Cannot be assessed" (C1-C4 and C6 had been "Verified" before the downgrade) | 0 valid; every citation rejected as `evidence_id does not exist` |
| After the fix (offline rebuild from cached responses) | 5 Verified / 2 Cannot be assessed | 13/13 valid, 0 rejected |
