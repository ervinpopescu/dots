# Authoring with a swarm

Read this only when a condition in "When to use a swarm" of
[SKILL.md](../SKILL.md) is true. The rules are in `SKILL.md` and in the
`shipping` skill. This file only says who does which step and how the workers
communicate.

## Roles

| Worker                              | Work                                                                                                                              | Next worker           |
| :---------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------- | :-------------------- |
| coordinator                         | Step 1 of `authoring` for all tracks, partition, all contact with the user                                                        | -                     |
| `author-<slug>`                     | Step 2 of `authoring`, then `shipping` steps 2 and 3, and all fixes                                                               | `pre-verifier-<slug>` |
| `pre-verifier-<slug>` (independent) | `shipping` step 4 with the E2E gate and the matrix of `AUTHORING.md`, the path check of `authoring` step 3, then push and open PR | coordinator           |

- Use different models for the author and the pre-verifier of a track, unless the
  user named the models. The pre-verifier never edits source files.
- The pre-verifier always runs the E2E gate. The full pre-merge matrix, `no-mistakes`, the wait
  for CI, and the merge belong to `shipping`.
- **Fix limit:** the pre-verifier can return a track to its author 2 times. On
  the third failure it posts `[blocker]` with the open findings and waits.

## Partition the work

1. Put the issues into tracks that share as few files as possible. Give each
   track a `<slug>` of at most 11 characters from `[a-z0-9_-]`. Then
   `pre-verifier-<slug>` stays in a 24-character limit. The branch name can be
   longer.
2. For each track, list its owned paths. For each hot file that tracks must share
   (routers, registries, schemas, generated SQL or OpenAPI files), give each
   track a separate part, or set the merge order now.
3. If the user did not give the partition, show the tracks, branches, owned paths
   and the end point (open PR, or `--ship`) in one prompt with the question tool
   before you start workers.
4. Make one worktree for each track, and record all tracks in the tracker.

## Coordinator

1. Check quota, then start the tracks at the same time with the brief below.
2. Relay each `[state]` line to the user in short form (`implementing`,
   `pre-verifying`, `fixing`, `pr-ready`). Answer `[gate]` and `[blocker]` with
   the user's decision.
3. On `[pr-ready]`, save the PR URL, update the tracker, and stop the two workers
   of that track.
4. **Default:** when all tracks have a PR, show one table: track, PR, SHA, issues,
   ponytail result, `Not checked:`, and the merge order. Offer `shipping` with the
   question tool.
5. **`--ship`, or the user asked to author and ship:** do not wait for the slow
   tracks. Give each PR to the `shipping` skill as soon as it is ready. Use its
   `references/swarm.md` when more than one PR is active. Merge one PR at a time.
6. When no track is active, post `[done] <summary>` without an `@`.

## Messages

```text
[state] <branch>: <status>
@pre-verifier-<slug> <branch> at <sha> (<n> commits): <changes>. Passed: <commands and counts>. Not checked: <gaps | none>.
@author-<slug> <branch>: <findings with file:line and reproduction>
@coordinator [gate] <branch>: <options>
@coordinator [blocker] <branch>: <open findings>
@coordinator [pr-ready] <track> PR #<num> (<url>) at <sha>, issues <ids>, e2e=<check and result | none: reason>, ponytail=<Ship | Lean | shortcut count and Not checked>
```

Use `[state]` for each normal change of state. `[gate]` means that the user must
decide.

## Worker brief

A worker starts with no history. Replace all placeholders with absolute paths and
exact values.

```text
You are <ROLE>-<SLUG> for track <TRACK> on branch <BRANCH> in worktree <WORKTREE>.
Do not edit the primary checkout <PRIMARY_REPO> (default branch <DEFAULT_BRANCH>).
Read first: <SKILLS>/authoring/SKILL.md, <SKILLS>/authoring/references/swarm.md
("Roles" and "Messages"), <SKILLS>/shipping/SKILL.md, and the playbooks <PLAYBOOKS>.
Issues and acceptance criteria: <ISSUES>.
Owned paths: <PATHS>. Shared hot files and your part: <HOT_FILES or none>.
Freezes and repository rules: <FREEZES>.
Checks: <COMMANDS>. PR command: <PR_COMMAND>.
Ponytail: <PONYTAIL_DIR>, level <full | lite | ultra>.
Do only the steps of your role in the "Roles" table, with all their rules. You
are a worker: do not start other workers and do not ask the user directly.
A pre-verifier waits until a message names it.
Post [state] when you start and when the status changes. Then hand off to the
next worker with the message format.
```

## Runtimes

- **Pi:** start the `author-<slug>` workers in parallel (`pi-subagents`), each in
  its own worktree. When one finishes, start its `pre-verifier-<slug>`.
- **Runtime with a message board:** set the run title, register one task for each
  track, and let workers hand off directly to each other.
- **Other runtimes:** use the native subagent tool with the same brief.
