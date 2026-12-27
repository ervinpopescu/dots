---
name: still-needed
description: >-
  Decide if an old PR, branch or thread is still needed before more work goes
  into it: keep, rework or close. Use when the user says 'catch me up',
  'modernize', 'is this still needed', or before you rebase a PR that is more
  than a week old or whose base changed much.
user-invocable: true
---

# Still needed (`still-needed`)

A clean rebase does not prove that the PR is still needed. Check value before
more work.

## 1. Check against the base

1. Read the purpose, the reviews, and the diff.
2. Fetch the base and record the current head SHA.
3. Inspect commits and PRs on the base since the branch point:
   - Is the problem already solved or replaced?
   - Did an interface, schema, or owner change?
   - Was the code deleted, moved, or made simpler on purpose?
   - Would a merge bring back old behavior or make a second way to do the same
     thing?
   - Is it still worth the attention of the user?

## 2. Decide

Choose one result. If it is not clear, use `KEEP`. Never close, merge, or delete
without the word of the user.

- **KEEP:** purpose and form still fit. Rebase onto the base, inspect
  `git range-diff`, run the checks for the changed area, and push with
  `--force-with-lease` against the recorded head SHA.
- **REWORK:** purpose is good, form is wrong. Describe the smallest rewrite and
  stop before the push.
- **CLOSE:** solved, replaced, or not worth the cost. Give the proof and stop.

## 3. Report (15-second read)

No list of commits. Include four short parts:

1. What this is and why it matters.
2. Where it is (PR link and checks state).
3. What is left (1-3 points).
4. The one next step or decision, with the recommendation first.

Adapted from t3dotgg/tstack (MIT), Copyright (c) 2026 Theo Browne.
