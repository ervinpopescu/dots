---
name: authoring
description: >-
  Rules and procedure to write a change that ends in a PR. Use before the first
  edit when you implement an issue, feature, refactor or bug fix, also when you
  work alone, or when you implement many issues in parallel. Covers playbook,
  worktree, lean code, tests, and the open PR.
user-invocable: true
---

# Authoring (`authoring`)

One agent can do this procedure from start to end. It stops at an open PR. The
`shipping` skill owns squash, commit hygiene, review, push, CI and merge.

Terms: `BASE` is `origin/<default-branch>`. `PONYTAIL` is
`${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}`. "Playbook" is the repository's
`AUTHORING.md`, found in step 1.

## Rules for every step

- **An author never merges, deploys or deletes a worktree.** Go further only when
  the user asked to author and ship; then continue with `shipping`.
- **Isolation:** one worktree and branch for each change. Never edit tracked files
  or change branches in the primary checkout. Do not touch, rebase or delete the
  worktree of another session or a PR that is held for a future release. Never
  push to the branch of another person or session.
- **Infrastructure is read-only:** `terraform validate` and
  `terraform plan -lock=false -input=false` are permitted. Never run
  `terraform apply`, a deploy command, or a command that changes cloud resources.
- **Freezes:** make no edit in a path that the playbook freezes. Do not add an
  external dependency unless the task explicitly needs it.
- **Safe cleanup:** stop only processes that you started, by recorded PID,
  task ID or container name, after you check the command line. Never stop by
  name pattern (`pkill -f`, `killall`) or by port: it can match your shell or
  another session. Delete temporary folders and databases by recorded path.

### Code rules

Load `PONYTAIL/ponytail/SKILL.md` and use level `full`, unless the user asks for
`lite` or `ultra`. These rules also apply to each fix during shipping:

- Search for every caller before you change a signature or behavior.
- Fix the root cause one time, in shared code. Use existing helpers and patterns.
- Add no wrapper, option, configuration or abstraction that nobody asked for.
  For boundary placement and splits inside the current task, follow the
  architecture rules in `AGENTS.md`.
- Never remove trust-boundary validation, security, accessibility, or error
  handling that prevents data loss.
- Mark an intentional limit as `shortcut: <ceiling>, <when to upgrade>`.
- Prove each change directly (show the fault before, and that it is gone
  after). Keep a permanent test only if it catches a realistic regression that
  present tests miss; a changed parser, money, security, data write or bug fix
  normally does. Keep one good test per risk, not per case. Delete temporary
  tests before the PR. If no test stays, write `Tests kept: none` with proof.
  When you port code, port its tests.

## Procedure

### 1. Set up

1. Read `AGENTS.md` and `SESSION.md` if they exist, and the playbook. Use the
   first file that exists:
   1. `<primary-checkout>/AUTHORING.md`
   2. `<primary-checkout>/.agents/AUTHORING.md`
   3. `~/.agents/authoring-repos/<repo>.md`
   4. `~/.agents/author-swarm-repos/<repo>.md` (old location)
   5. the `SHIPPING.md` playbook, as `shipping` finds it

   If the repository needs permanent rules for authors (freezes, hot files, test
   policy), draft an `AUTHORING.md` from
   [AUTHORING.template.md](resources/AUTHORING.template.md).

2. Make sure that the `ponytail` skills and the PR command of the playbook exist.
   `shipping` step 1 has the install script.
3. Write down the acceptance criteria and the paths that you will change. If the
   scope or an important design choice is not clear, ask the user before you edit.
4. If the playbook or `SESSION.md` has an issue or branch tracker, mark the issue
   as in progress and record the branch.
5. If you are not already in a separate worktree, make one. Never set `TMPDIR`
   inside a worktree.

   ```bash
   unset GIT_DIR GIT_WORK_TREE
   git -C <primary-checkout> fetch origin <default-branch>
   git -C <primary-checkout> worktree add -b <branch> \
     <primary-checkout>/.worktrees/<slug> origin/<default-branch>
   ```

### 2. Implement and test

1. Set the toolchain `PATH` from the playbook. Read the code and its callers, then
   write the change and its tests with the code rules.
   For a bug, reproduce it first through the real interface, and use
   `diagnostic-reasoning` before you scope the fix.
2. Run the checks of the playbook that match the touched paths (lint, tests,
   build, read-only plan). Then use the change as a user does; the "E2E gate" of
   `shipping` says how, and it must pass before the PR is ready.
3. Commit as you work. `shipping` makes the final commits.

### 3. Make the PR ready

1. Check that `git diff --name-only BASE..HEAD` has only the paths of this change
   and no frozen path.
2. Load the `shipping` skill and do its steps 1 to 5. This includes the mandatory
   `/incremental-squash`, the review, the E2E gate, the push and the PR.
3. Update the tracker with the PR.
4. Report the PR URL, the SHA, the checks, `Not checked:`, and each `shortcut:`
   limit. Offer to continue with `shipping`, unless the user already asked for it.

## When to use a swarm

Default: one agent. Use [references/swarm.md](references/swarm.md) only when at
least one of these is true, and say in one line which one:

- two or more independent tracks have separate files, and parallel work saves
  real time;
- the work is too large for one context, or its stages need different skills;
- the change is high risk (auth, secrets, migration, infrastructure, data loss),
  so its author must not be its only verifier;
- one agent failed two times on the same problem;
- the user asks for a swarm.

Do not use a swarm for a small or single-file change, for tracks that share hot
files, when quota is below the stop limits, or when you are yourself a worker.
For a normal change that needs an independent check, use one separate reviewer.
