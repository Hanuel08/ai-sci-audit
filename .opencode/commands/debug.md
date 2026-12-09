---
description: Investigate a failure systematically and identify its root cause.
agent: debugging
---
# /debug

Debug the following issue:

$ARGUMENTS

## Method
1. Restate observed versus expected behavior and identify the environment.
2. Gather evidence from logs, stack traces, recent changes, configuration, and relevant code.
3. Form a small set of testable hypotheses.
4. Run the smallest safe checks that distinguish those hypotheses.
5. Trace the failure to a confirmed cause where possible.
6. If the cause is not confirmed, state what remains unknown and propose the next diagnostic step.

Do not edit files unless the user explicitly asks for a fix. Do not invent logs, command output, or reproduction results.

## Output
Symptoms, evidence, hypotheses tested, confirmed or unconfirmed root cause, and next steps.
