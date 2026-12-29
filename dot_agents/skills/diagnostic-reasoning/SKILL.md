---
name: diagnostic-reasoning
description: >-
  Find the real cause of a bug before scoping a fix or trusting a diagnostic
  report. Use before you write a fix plan, brief an investigation, or approve
  changes for a reported defect.
user-invocable: true
---

# Diagnostic reasoning (`diagnostic-reasoning`)

Use this procedure before you scope a bug fix or act on a diagnosis report. Keep
it separate from editing: a diagnosis gives evidence, not permission to change
code.

## 1. Separate trigger, mask, and symptom

Start from the real user path, not an internal error label or a guess. Confirm
expected behavior, observed behavior, inputs, and repeatability. If you cannot
reproduce faithfully, state the gap and do not present a substitute check as
equal proof.

Write down three separate facts:

- **Initiating trigger:** the input, event, or state transition that starts the
  defect.
- **Masking condition:** the unrelated state, timing, cache, environment, or
  config difference that hides or exposes it.
- **Visible symptom:** what the user or operator sees.

Do not merge these three into one label. A mask explains why a bug is
intermittent, not what broke; a symptom can sit far downstream of both.

## 2. Compare failing and proven paths

Trace the failing path next to a known working path. Compare inputs, control
flow, state, dependencies, and timing to locate the first point where they
diverge. Check git history when it clarifies which invariant changed, but never
assume the newest nearby commit caused the defect.

## 3. Test one counterfactual

Pick the smallest single-variable change that should flip the result if your
leading cause is right. Change one condition at a time and record whether the
symptom appears, clears, or stays the same.

State in advance what observation would disprove your cause, run that check
when possible, and keep conflicting results instead of explaining them away.

## 4. State the smallest fix at the cause

Confirm the cause explains both the failure and the proven path without an
untested mask. If a load-bearing fact is missing, run a narrow follow-up check
instead of filling the gap with confidence.

When the evidence holds, state the smallest change at the causal boundary and
separate observed facts from remaining uncertainty. Turn the reproduction into
the regression test once a fix is approved.

Idea adapted from kunchenguid/firstmate (MIT), Copyright (c) 2026 Kun Chen.
