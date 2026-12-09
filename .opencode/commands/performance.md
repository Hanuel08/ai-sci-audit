---
description: Measure, diagnose, and improve application performance.
agent: performance
---
# /performance

Analyze the performance of:

$ARGUMENTS

## Workflow
1. Establish a reproducible workload and baseline before optimizing.
2. Inspect existing metrics, logs, traces, and profiling tools.
3. Identify the dominant bottleneck and distinguish it from symptoms.
4. Propose the smallest change that addresses the measured cause.
5. Delegate implementation to `engineering` when code changes are required.
6. Re-measure under comparable conditions.
7. Add a regression benchmark or test where practical.

Do not claim an improvement without measurements. Include methodology, environment, sample size, and limitations.

## Output
Baseline, bottleneck evidence, proposed or implemented change, before/after measurements, and regression guard.
