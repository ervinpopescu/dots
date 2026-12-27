---
name: shipping
description: >-
  Rules and procedure to make a branch or PR ready and land it. Use when you
  prepare, squash, verify, push, merge, deploy or clean up a branch or PR, or
  check if a PR is ready, also when you work alone. Covers the mandatory
  incremental squash, commit hygiene, checks, and the human-review merge gate.
user-invocable: true
---

# Shipping (`shipping`)

One agent can do this procedure from start to end. Do the steps in order, up to
the last step that the request includes:

- "Is this PR ready?": `git fetch origin`, read the playbook, do points 2 and 3 of
  step 1 (tools and a worktree of the PR branch), do step 4 there, and read the CI
  state. Do not run `no-mistakes`, write a file in the repository, or change the
  branch or PR. Report what is missing, also a missing squash.
- An author who opens a PR: do steps 1 to 5 and stop.
- "Merge", "ship" or "deploy": do all steps.

Terms: `BASE` is `origin/<default-branch>`. `SKILLS` is the directory that holds
this skill's folder. `PONYTAIL` is `${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}`.
"Playbook" is the repository's `SHIPPING.md`, found in step 1.

## Rules for every step

- **Scope:** work only on branches that the user named or that this session
  changed. Do not touch, rebase or delete the worktree or branch of another
  session. Keep the primary checkout clean on the default branch.
- **Nothing is deleted early:** keep the worktree and the branch until the merge
  and all post-merge checks pass, and while a PR waits for human review.
- **Fix loop:** if a check fails in steps 4 to 6, fix it on the same branch with
  the code rules of the `authoring` skill, then go back to step 2. Squash and
  verify again. If the same problem fails two times, get a fresh reviewer or
  read "When to use a swarm". After the third failure, stop and tell the user.
  For review rounds, follow "Review budget" below.
- **Report** each change of state to the user in one line (squash, verify, push,
  CI, human review, merge, deploy, done).

### Commit and diff hygiene

`/incremental-squash` owns the commit rules: atomic Conventional Commits, body
wrapped at 72 columns that explains non-obvious trade-offs, plain hyphens, no
agent co-author, no separate commit that fixes in-scope work, zero tree drift.
These rules are added to them:

- The em dash ban also applies to added diff lines.
- No screenshot file (`.png`, `.jpg`, `.jpeg`, `.webp` and similar) and no code
  that takes screenshots, anywhere in `BASE..HEAD`. If the playbook asks for UI
  evidence, attach it to the PR and keep the local files in a gitignored scratch
  directory.
- Never edit generated files by hand. Regenerate them with the repository
  command when routes or schemas change.
- Never use `--no-verify`.

### Review budget

- **Rounds:** at most 3 review rounds per PR; 5 for auth, secrets, permissions,
  money, data loss, migrations or concurrency. At budget end, do not treat it
  as approval: show each open point (2-3 lines per side) and ask the user.
- **Severity:** `blocker` (`Must fix`: breaks purpose or risks data/secrets),
  `should` (`Should fix`: real fault a user or caller meets), `nit` (all else).
  Give a realistic case. Rare edge cases, old issues outside the diff, or only
  "add a test" are `nit`s, whatever their label.
- **Triage:** check each finding and severity in the code first. Fix `blocker`
  and `should` with the smallest change (prefer delete or narrow). Refuse a
  `nit` in one line under `Not checked:` or as follow-up; refuse any with proof.
- **Next round:** only if a `blocker`/`should` stayed open or behavior changed.
  Check only open findings and changed code. Stop early on `nit`s only.
- **Growth limit:** record `git diff --shortstat BASE` before round 1. If fixes
  add over ~30% and >150 lines, stop and ask: go on, narrow, or split.

## Procedure

### 1. Set up

1. Read the playbook. Use the first file that exists:
   1. `<worktree>/SHIPPING.md`
   2. `<worktree>/.agents/SHIPPING.md`
   3. `<primary-checkout>/SHIPPING.md`
   4. `<primary-checkout>/.agents/SHIPPING.md`
   5. `~/.agents/shipping-repos/<repo>.md`, where `<repo>` is the directory name
      of the primary checkout
   6. `~/.agents/ship-swarm-repos/<repo>.md` (old location)

   If none exists, all steps below still apply. Take the commands from
   `AGENTS.md`, `STYLEGUIDE.md`, the `justfile`, `Makefile` or `package.json`,
   and the CI configuration. Before a merge, draft a playbook from
   [SHIPPING.template.md](resources/SHIPPING.template.md) or
   [REPO_SHIP_TEMPLATE.md](references/REPO_SHIP_TEMPLATE.md), in the repository
   or at location 5, with an E2E row. The user must confirm its merge and deploy
   commands before you change remote or cloud state with them.

2. Run `bash SKILLS/shipping/scripts/ensure_ponytail_skill.sh`. It installs the
   `ponytail` skills at user level if they are missing. If it exits with 1, stop
   and report the error. Never copy external skills into a repository.
3. Set the toolchain `PATH` from the playbook. Make sure that each tool that the
   playbook names exists at its path. If one is missing, stop and report it.
   Work in a worktree of the existing branch. If there is none, do not make a new
   branch from `BASE`:

   ```bash
   git -C <primary-checkout> fetch origin
   # The branch exists locally:
   git -C <primary-checkout> worktree add <path> <branch>
   # The branch exists only on the remote:
   git -C <primary-checkout> worktree add -b <branch> <path> origin/<branch>
   ```

4. **Confirm one time.** If the work goes further than an open PR, show one
   prompt with the runtime's question tool (a short structured text prompt only
   if there is no such tool): the branches and worktrees, `no-mistakes` on or
   off, squash and debt check, review and verification, and push, CI, merge,
   deploy and cleanup. A brief from a coordinator that names the last step is
   already this confirmation. After it, do not ask again for each step. Stop only
   for: the human-review gate, a CI or verification failure that you cannot fix
   on the branch, a rebase conflict that needs a decision, or a failed deploy or
   smoke check.
5. `no-mistakes` is off for each run that stops at an open PR, unless the user
   asks for it. For other runs the playbook sets it to `enabled`, `disabled` or
   `ask`. Only if it is on, follow
   [references/no-mistakes.md](references/no-mistakes.md) now. If it is off, do
   not check its version. Its absence blocks nothing.

### 2. Align with the base

Commit all work, then `git fetch origin`. If `origin/<branch>` has commits that
the local branch does not have, take them first, or ask if the two diverged. If
the PR is over a week old or `BASE` changed much, load `still-needed` first. If
`BASE` moved, rebase onto it. Never merge the base into the branch.

### 3. Squash (mandatory)

1. Run `/incremental-squash` (`SKILLS/incremental-squash/SKILL.md`): backup ref,
   atomic commits, and an empty diff against the backup. Do this before each
   review and merge, and again after each fix. If the commits are already atomic
   and correct, also when there is only one, change nothing and keep the SHA.
2. Run the fast lint and unit tests from the playbook.

### 4. Verify

Do this as a separate pass, and do not edit during it. For a normal change that
needs an independent check, use one separate reviewer.

1. `git status --porcelain` is empty (remove untracked test output), and
   `BASE..HEAD` obeys "Commit and diff hygiene". Generated contracts have no
   drift.
2. Run `/ponytail-review` (`PONYTAIL/ponytail-review/SKILL.md`) on `BASE..HEAD`
   and connected callers, callees and tests, with
   [reviewer-brief.md](references/reviewer-brief.md) and "Review budget". Stop
   on zero open `blocker` (`Must fix`) and `should` (`Should fix`), or at
   budget end.
3. Run `/ponytail-debt` (`PONYTAIL/ponytail-debt/SKILL.md`) on the touched files:
   `git grep -nE '(#|//|/[*]) ?(shortcut|ponytail):' -- $(git diff --name-only --diff-filter=d BASE..HEAD)`.
   Each marker must name its limit and when to upgrade (zero `no-trigger`).
4. Pass the "E2E gate" below. A playbook without an E2E row does not remove it.
5. Compare `git diff --name-only BASE..HEAD` with Section 4 of the playbook and
   run every row that matches. An author who stops at an open PR can run the
   smaller matrix of `AUTHORING.md` and list the other rows as not checked. This
   never excuses a missing E2E check.
6. Read "Human-review merge gate" below and write down each trigger that applies,
   with `file:line`.

### 5. Push and open the PR

1. Push with `git push -u origin <branch>`, or `--force-with-lease` after a
   rewrite. Never push to the branch of another person or session.
2. Open or update the PR with the playbook's PR command. Title says the result,
   not the mechanism (example: "cut websocket frames by 70% with gzip", not
   "negotiate permessage-deflate"). Start the body with the problem in 1-3
   simple sentences from the user's view, then the short solution (no function
   list first). Add linked issues, checks and results, E2E evidence, and
   `Not checked:` with gaps and `shortcut:` limits. Keep it under 2,500 chars;
   put long measurements in a file or comment. Keep draft until step 4 passes.
3. Start and watch all CI checks that the playbook requires, on the exact `HEAD`
   SHA. Use the playbook's trigger steps if a force-push does not start them. Use
   waits with a time limit. Do not end your turn while CI runs, unless the
   runtime wakes you when it completes.

### 6. Pass the human-review merge gate

Do this only when CI is green on the squashed `HEAD`.

1. **Make the SHA final first.** Fetch. If `BASE` moved and the merge needs a
   rebase, go back to step 2. All that follows is for this one SHA.
2. **Release scope; `LGTM` does not override it.** Hold the PR if its milestone,
   label, title, body or branch, the branch tracker, or `SESSION.md` puts it in a
   future release or the backlog. If the repository uses milestones or a tracker
   and this PR has none, ask the user. The PR passes only if it is in the active
   release, if no release plan exists anywhere, or if the user explicitly moves
   this PR into the current release. If you hold it, keep the PR and worktree, and
   tell the user why.
3. Check the triggers again on the final diff and commit bodies. If none applies,
   the confirmation of step 1 permits the merge of this SHA.
4. If a trigger applies, a human must approve **this exact green SHA**, after you
   show each trigger with `file:line`. The confirmation of step 1 does not count.
   Never write an approval yourself. One of these is enough:
   - the user approves the merge of this SHA in the session;
   - an `APPROVED` review whose `commit.oid` is this SHA;
   - a PR comment `/approve <sha>` or `APPROVED_MERGE <sha>`.

   A review or comment counts only from a person with write access. On a public
   repository anyone can write one, so check the author:
   `gh api repos/<owner>/<repo>/collaborators/<login>/permission --jq .permission`
   must give `admin` or `write`. List them with
   `gh pr view <num> --json reviews,comments`.

5. **A new SHA needs a new approval.** This includes a rebase and a squash with
   zero drift. For these, show the `git range-diff` or the empty
   `git diff <approved-sha> HEAD`, and ask one time.
6. If there is no approval, stop before the merge. Keep the worktree and branch.
   Stamp the PR, with `<STAMP_ARGS>` from Section 3 of the playbook:

   ```bash
   python3 SKILLS/shipping/scripts/stamp_human_review.py --repo <worktree> \
     --pr <num> --branch <branch> --reason "<triggers, trade-off, file:line>" \
     <STAMP_ARGS>
   ```

   Report `[human-review]`, the PR URL, the green SHA, and the points to review.

### 7. Merge

1. Run the lock check from Section 5 of the playbook. Merge one branch at a time.
2. Fetch again. The head of the PR must be the SHA that passed step 6. If `BASE`
   moved and the merge needs a rebase, go back to step 6.
3. If the PR has a stamp, run the stamp command with `--clear` in place of
   `--reason "..."`.
4. Merge immediately with the playbook's command. With `gh`, add
   `--match-head-commit <sha>`. Do not use `--delete-branch` if a post-merge
   deploy follows.
5. In the primary checkout: `git pull --ff-only origin <default-branch>`.

### 8. Deploy and smoke test

Always deploy after the merge and the pull, never before. Run each row that
matches in Section 5 of the playbook, then its live smoke check. Do the flow of
the E2E gate one time on the live system, read-only or with test data. If a check
fails, stop, report it, and keep the branch and worktree.

### 9. Clean up and report

1. Only when step 8 passes: remove the worktree, the local branch, the remote
   branch if it still exists, a stale `refs/remotes/no-mistakes/<branch>`, and
   the `backup/<branch>-*` refs of the squash. Check that the primary checkout is clean on the merged SHA.
2. End with a short summary: the PR, the merged SHA, the checks, `Not checked:`,
   and each `shortcut:` limit or risk that the user must know.

## E2E gate

Each change with runtime behavior needs an E2E check before its PR is ready, with
or without a playbook. Use the changed behavior through its real interface, as a
user does, in the build of the squashed `HEAD`. Unit tests, mocks and green CI are
not E2E. Run the strongest check that is possible here:

| Change                            | Check                                                                                                                                         |
| :-------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------------- |
| Web app                           | Live browser with the real local backend: the changed flow, one near flow, one error case; console, failed requests, desktop and phone layout |
| CLI or TUI                        | The real binary in a terminal (PTY or `tmux`): output and exit codes                                                                          |
| API or service                    | Start it, send real requests, look at the stored data and the logs                                                                            |
| MCP server or agent tool          | A real client over the real transport                                                                                                         |
| Desktop or mobile                 | A nested or virtual display; a simulator or emulator                                                                                          |
| Library                           | A small program that uses the built package                                                                                                   |
| Infrastructure, Nix, CI, dotfiles | Build and dry run or plan, then a disposable VM, container or temporary `HOME`                                                                |
| Skill or prompt text              | A fresh agent run on a typical request. A cold read is only the nearest check                                                                 |

For a quick web-page check without screenshots, run `node SKILLS/shipping/scripts/page-check.mjs <url> [--project DIR] [--resolve HOST=IP] [--chrome PATH] [--wait MS]`.

- **Bug fix:** show the fault on `BASE` first, then show that it is gone.
- Run the E2E suite of the repository too, if it has one, and add the changed flow.
- Use temporary data, free ports and test accounts. Never use production state,
  real credentials or a live service for a change that is not merged.
- When the tree changes, run the check again. A squash with zero drift is no change.
- **Evidence in the PR:** what you ran, on which SHA, what you saw, and each part
  that was a fake.
- **No check possible:** write the exact reason and the nearest check under
  `Not checked:`. This triggers the human-review gate. "It takes long" and "no
  playbook row" are not reasons. Only text with no runtime behavior can skip the
  gate; the PR says so.

## Human-review merge gate

Stop before the merge when at least one of these is true. Section 6 of the
playbook can add triggers.

1. **Anomaly in the process or the checks**
   - `no-mistakes` finished with a `test_override_reason`, a skipped check, or
     more than 2 review and fix cycles on disputed findings.
   - The E2E gate was necessary, but no check exercised the changed path from end
     to end, or a part of it was a fake (for example, a mocked SSO boundary).
2. **Sensitive path or surface**
   - Infrastructure, CI/CD and release gates: `terraform/**`,
     `.github/workflows/**`, `deploy/**`, `security/**`, `Dockerfile*`,
     `nginx/**`, workspace slug mapping, release or canary promotion logic.
   - Auth, secrets, DLP and sandboxes: OAuth, CORS, CSP and caching headers;
     credential, token or password handling and storage; redaction; extension
     `manifest.json` and `host_permissions`; SQL or command allowlists and regex
     sandboxes; programs that update themselves.
   - State and data: startup DDL, migrations and their transaction boundaries,
     destructive sync or backfill, analytics schemas.
   - Global LLM, contract and supply chain: core system prompts, model routing or
     aliases, the meaning of telemetry or feedback completion, breaking API
     changes, vulnerability gates or exceptions, major dependency or lockfile
     updates.
3. **Trade-off:** a commit body, reviewer or fixer records a non-obvious choice of
   scope or policy where more than one design is valid, or a `shortcut:` limit
   crosses an expected scale or trust boundary.

## When to use a swarm

Default: one agent. Use [references/swarm.md](references/swarm.md) only when at
least one of these is true, and say in one line which one:

- two or more independent branches are ready, and parallel checks save real time;
- the change is high risk (auth, secrets, migration, infrastructure, data loss),
  so its author must not be its only verifier;
- the stages do not fit in one context;
- one agent failed two times on the same problem;
- the user asks for a swarm.

Do not use a swarm for one normal branch, when quota is below the stop limits, or
when you are yourself a worker.
