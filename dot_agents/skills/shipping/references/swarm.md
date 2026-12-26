# Shipping with a swarm

Read this only when a condition in "When to use a swarm" of
[SKILL.md](../SKILL.md) is true. The rules and steps are in `SKILL.md`. This file
only says who does which step and how the workers communicate.

## Roles

| Worker                   | Work                                                                                                                                                     | Next worker   |
| :----------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------ |
| coordinator              | Step 1 (for step 1.5 only part 1 of [no-mistakes.md](no-mistakes.md)), the one confirmation, all contact with the user, order of merges                  | -             |
| `nm-driver` (optional)   | [no-mistakes.md](no-mistakes.md) part 2, only when `no-mistakes` is on                                                                                   | `nm-squasher` |
| `nm-squasher`            | [no-mistakes.md](no-mistakes.md) part 3 if part 2 ran, then steps 2 and 3, and all fixes                                                                 | `verifier`    |
| `verifier` (independent) | Step 4 with the E2E gate. Never edits files or history. Returns failures to `nm-squasher`                                                                | `shipper`     |
| `shipper`                | Steps 5 to 9. Starts step 7 only after `GO`, and stops on `HOLD`. Returns branch-related CI failures to `nm-squasher`, then `verifier` checks them again | coordinator   |

With more than one branch, add `-<slug>` to each name. `<slug>` has at most 11
characters from `[a-z0-9_-]`, so that names stay in a 24-character limit.

## Coordinator

1. Do step 1 of `SKILL.md` one time for all branches. Check quota.
2. Start the workers with the brief below. Workers use the model of the
   conversation, unless the user asked for a different model.
3. Relay each `[state]` line to the user in short form. Answer `[gate]` and
   `[blocker]` with the user's decision.
4. Run steps 2 to 4 of different branches at the same time. Let only one branch
   at a time do steps 7 and 8, with `HOLD` and `GO`. The next
   branch starts when the previous one is deployed and tested, or waits for human
   review.
5. On `[human-review]`, do not merge or delete anything. Show the PR URL, the
   green SHA and the review points with the question tool. If the user approves
   that SHA, send `APPROVED_MERGE`. If not, the PR and its `shipper` stay parked.
6. When all branches are merged or handed to the user, do the report of step 9,
   post `[done] <summary>` without an `@`, and stop the finished workers.

## Messages

- `[state] <branch>: <step and status>` for each normal change of state. No
  coordinator tag.
- `@<worker> <branch> at <sha> (PR #<num>): <result>` to hand off. Always send
  `nm_anomalies=<none | details>`, also when `no-mistakes` is off. The `verifier`
  adds `e2e=<check and result | none: reason>`, `ponytail=<Ship | Lean -N lines | shortcut count and Not checked>` and
  `human_review=<none | triggers with file:line>`.
- `@shipper HOLD` and `@shipper GO` from the coordinator: wait before step 7, or
  start it.
- `@shipper APPROVED_MERGE PR #<num> <sha>` from the coordinator: the user approved
  this SHA only.
- A returned failure has a reproduction and `file:line`.
- `@coordinator [gate] <options>`: the user must decide.
- `@coordinator [blocker] <branch>: <details>`: the budget or the fix loop is
  used, or a post-merge check failed.
- `@coordinator [human-review] PR #<num> (<url>) at <sha>: <triggers>`: CI is
  green, and the PR waits.
- `@coordinator [done] PR #<num> merged at <sha>: <checks, ponytail summary>`.

## Worker brief

A worker starts with no history. Replace all placeholders with absolute paths and
exact values.

```text
You are <ROLE> for branch <BRANCH> in worktree <WORKTREE>.
Primary checkout: <PRIMARY_REPO> (default branch <DEFAULT_BRANCH>). Only the
shipper uses it, for steps 7 to 9.
Read first: <SKILLS>/shipping/SKILL.md, <SKILLS>/shipping/references/swarm.md
("Roles" and "Messages") and the playbook <SHIPPING_MD>.
User intent: <INTENT>. Last step that the user approved: <LAST_STEP>.
no-mistakes: <on | off>. Ponytail: <PONYTAIL_DIR>, level <full | lite | ultra>.
Do only the steps of your role in the "Roles" table, with all their rules. You
are a worker: do not start other workers and do not ask the user directly.
Wait until a message names @<ROLE>, unless you are the first worker.
Post [state] when you start and when the status changes. Then hand off to the
next worker with the message format.
```

## Runtimes

- **Pi:** start one isolated `pi-subagents` worker for each stage in the
  worktree. The coordinator starts the next stage and controls the merge order.
- **Runtime with a message board:** set the run title, register one task for each
  branch and stage, and let workers hand off directly to each other.
- **Other runtimes:** use the native subagent tool with the same brief.
