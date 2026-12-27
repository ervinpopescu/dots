# Reviewer brief

Review only. Do not edit files, commit, or push.

- **Repo / base:** `<path>`, `<base>` (`BASE..HEAD`)
- **Purpose:** `<problem and result>`
- **Out of scope:** `<paths or topics not to review>`
- **Checks done:** `<commands and results>`

Read the diff, then the callers of every changed function and its tests.
Use the severity rules from "Review budget" in `SKILL.md`: `blocker`, `should`,
or `nit` (each with a realistic case; rare edge cases, old issues outside the
diff, and "add a test" alone are `nit`s). Also name unneeded code and
low-value tests to delete.

Answer in this format:

```text
VERDICT: APPROVE | CHANGES
S1 [blocker|should|nit] file:line fault. Fix: ...
```
