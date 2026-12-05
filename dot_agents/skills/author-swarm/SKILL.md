---
name: author-swarm
description: >-
  Orchestrates a multi-agent parallel authoring swarm across isolated git
  worktrees under .worktrees/: triages and partitions backlog or release issues
  into disjoint file-ownership tracks, runs a 2-stage per-track pipeline
  (author with /ponytail full discipline and native tests -> independent
  pre-verifier with /ponytail-review, /ponytail-debt, and repo policy/freeze
  checks), opens clean PRs with tracker/issue updates, and optionally
  auto-chains finished PRs directly into /ship-swarm. Use when invoking
  /author-swarm or asking to implement multiple issues, tracks, or features in
  parallel via a swarm.
user-invocable: true
---

# Parallel Multi-Track Authoring Swarm (`author-swarm`)

Drives one or more scoped issues or feature tracks concurrently in dedicated `.worktrees/<slug>` checkouts from backlog triage and file-ownership partitioning through lean `/ponytail full` implementation, independent pre-PR review, and clean PR opening - stopping at PR open by default or auto-chaining each finished PR straight into `/ship-swarm`.

---

## Pipeline Graph

```text
  [Phase 0: Coordinator Triage, Partition & Worktree Setup]
  resolve issues/scope + read AUTHORING.md / SHIPPING.md / AGENTS.md / SESSION.md
  -> partition into disjoint file-ownership tracks + hot-file merge order
  -> confirm track plan (interactive prompt) + mark issues in-progress + update tracker
  -> provision isolated .worktrees/<slug> + feature branch per track
          |
          v  (concurrent across tracks: <role>-<slug>)
  [Stage 1: author-<slug>]  <-------------------------------------+
  implement scoped issues with /ponytail full discipline          |
  -> write & run native unit/race/lint/build/read-only plan       | (fix on same
  -> atomic Conventional Commits (zero bloat, zero screenshots)   |  branch &
          |                                                       |  re-check)
          v                                                       |
  [Stage 2: pre-verifier-<slug>]  --------------------------------+
  independent fast /ponytail-review + /ponytail-debt + repo
  freeze/policy/file-ownership audit + targeted test re-run
          |
          v
  [Stage 3: PR Open & Handoff]
  push branch + open PR (NEVER merge) + update tracker (if configured)
    |-- default: stop at PR open -> report ready for /ship-swarm
    +-- --ship / auto-chain: immediately onboard PR into /ship-swarm
        while remaining authoring tracks continue running
```

---

## Core Invariants

0. **Prerequisites (check before spawning anything):**
   - `<SKILLS_DIR>` is the directory containing this skill's folder (and companion `ship-swarm`). Substitute its absolute path into every worker brief.
   - **ponytail is installed at user level:** Verify `<PONYTAIL_DIR>` (`${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}`) holds `ponytail/SKILL.md`, `ponytail-review/SKILL.md`, and `ponytail-debt/SKILL.md` (run `bash <SKILLS_DIR>/ship-swarm/scripts/ensure_ponytail_skill.sh` if `ship-swarm` is present). Never vendor external skills into a repo.
   - **Model selection:** Assign independent models across `author-<slug>` (implementation) and `pre-verifier-<slug>` (independent verifier) unless the user requested specific models.
   - **PR CLI availability:** Confirm the repository PR CLI named in the resolved playbook (`AUTHORING.md` or fallback `SHIPPING.md`, e.g. `gh`) exists before Stage 3 pushes/opens PRs.

1. **Playbook Resolution (`AUTHORING.md` -> `SHIPPING.md` / `AGENTS.md` / `SESSION.md`):**
   Resolve authoring rules in this exact order before partitioning tracks (also reading `AGENTS.md` and `SESSION.md` if present, plus `SHIPPING.md` when `--ship` is enabled):
   1. `<primary-checkout>/AUTHORING.md`
   2. `<primary-checkout>/.agents/AUTHORING.md`
   3. `~/.agents/author-swarm-repos/<repo-name>.md`
   4. Fallback: read `<primary-checkout>/SHIPPING.md` (or `.agents/SHIPPING.md`).

   If the repo needs durable authoring guardrails (freezes, hot files, test parity policy), draft `AUTHORING.md` from [AUTHORING.template.md](resources/AUTHORING.template.md).

2. **Disjoint File-Ownership Partitioning & Shared Hot-File Map:**
   - Group issues/tasks into parallel tracks that minimize overlapping edits, assigning each track a lowercase `<slug>` (`[a-z0-9_-]+`, `<= 11` chars) so multi-agent worker names (`pre-verifier-<slug>` at 13+11=24 chars and `--ship` `nm-squasher-<slug>` at 12+11=23 chars) stay within the 24-character limit.
   - Explicitly list each track's **owned paths** and any **unavoidable shared hot files** (for example `background.js`, shared redaction/router registries, or generated SQL/OpenAPI files), assigning non-overlapping edit slices or documenting the planned serial merge order up front.
   - When starting from a backlog, iteration, or multi-issue prompt without an explicit user partition, present the proposed tracks, branch names, file-ownership map, and handoff mode (`PR open` vs `--ship` auto-chain) via the runtime's native interactive prompt (or a concise structured prompt if no interactive UI exists) before spawning workers.

3. **Strict Worktree Isolation & Clean Primary Checkout:**
   - Keep `<PRIMARY_REPO>` clean on `<DEFAULT_BRANCH>` (`main`/`master`). Never switch branches or edit tracked source files directly in `<PRIMARY_REPO>`.
   - Provision one isolated worktree per track using its `<= 11`-char lowercase track `<SLUG>` (distinct from longer `<BRANCH>` names):

     ```bash
     unset GIT_DIR GIT_WORK_TREE
     git -C <PRIMARY_REPO> fetch origin <DEFAULT_BRANCH>
     git -C <PRIMARY_REPO> worktree add -b <BRANCH> <PRIMARY_REPO>/.worktrees/<SLUG> origin/<DEFAULT_BRANCH>
     ```

   - Never touch, rebase, or delete sibling `.worktrees/` owned by concurrent sessions or held future-release PRs. Never push to peer branches. Never set `TMPDIR` inside a git worktree.

4. **Hard Repo Policy, Freeze & Read-Only Infra Guardrails:**
   - Embed every active repository constraint explicitly into both `author-<slug>` and `pre-verifier-<slug>` briefs:
     - Active directory/language freezes (for example zero `.py` edits under a frozen legacy backend).
     - Read-only infrastructure rules: authoring workers may run `terraform validate` and read-only `terraform plan -lock=false -input=false`, and must **NEVER** run `terraform apply`, cloud deployment commands, or mutate prod/staging cloud resources.
     - Dependency & generated-file hygiene: never hand-edit generated files (`CHANGELOG.md`, `sqlc`/OpenAPI outputs); regenerate via repo commands; avoid adding new external dependencies unless explicitly required.
     - Native test-translation parity: port or add native unit/race/black-box tests covering every new behavior or bug fix rather than relying on legacy suites or source-grep tests.

5. **`/ponytail full` Authoring Discipline & Independent `pre-verifier` Gate:**
   - **Stage 1 (`author-<slug>`):** Load `<PONYTAIL_DIR>/ponytail/SKILL.md` (`full` default unless user specifies `lite` or `ultra`). Grep every caller before changing signatures, fix root causes once in shared code, reuse existing repo helpers/patterns, add zero speculative wrappers/options/abstractions, preserve trust-boundary validation and error handling, mark deliberate bounded shortcuts as `shortcut: <ceiling>, <when to upgrade>`, and write failing-when-broken tests.
   - **Stage 2 (`pre-verifier-<slug>`):** Runs independently (do NOT edit source files concurrently with `author-<slug>`) on `origin/<DEFAULT_BRANCH>..HEAD` plus connected callers, callees, and tests:
     - Verifies clean working tree (`git status --porcelain` empty), commit hygiene (Conventional Commits, 72-col body wrap, plain ASCII hyphens `-` only, zero em dashes, zero `Co-authored-by:`, zero screenshot files or screenshot-capturing code).
     - Enforces repo freezes, file-ownership boundaries, and read-only infra rules.
     - Runs `/ponytail-review` (`<PONYTAIL_DIR>/ponytail-review/SKILL.md`: `correct -> safe -> holds under load -> tested -> fast -> lean`) requiring `0` **Must fix** or **Should fix** findings.
     - Runs `/ponytail-debt` (`<PONYTAIL_DIR>/ponytail-debt/SKILL.md`) requiring `0` `no-trigger` `shortcut:` / `ponytail:` markers.
     - Re-runs the track's targeted verification commands (`lint`, unit/race tests, builds, read-only plans).
     - Bounces failures with concrete file:line reproductions to `@author-<slug>` on the same branch. Cap at **2** `pre-verifier -> author` bounce loops per track; on a 3rd failure, post `@coordinator [blocker]` with exact details and wait for the user.

6. **PR Open Only (Never Merge) & Tracker / Issue Synchronization:**
   - Authoring workers **NEVER** merge PRs, **NEVER** run post-merge deploys, and **NEVER** delete worktrees.
   - At Phase 0: if an issue tracker or branch tracker (such as `BRANCH_TRACKER.md` or a sync command in `AUTHORING.md` / `SESSION.md`) is configured, mark scoped issues in-progress and record the tracks there.
   - At Stage 3 (`PR open`): push the verified branch (`git push -u origin <BRANCH>`), open the PR via the repo PR CLI with a crisp summary, test results, and `Not checked:` caveats, bookmark the PR URL, and update any configured branch tracker.

7. **Configurable `/ship-swarm` Auto-Chain Handoff:**
   - **Default (`stop at PR open`):** When all tracks open clean PRs, present a single consolidated table (Track, PR link, Head SHA, Issues, `ponytail` summary, `Not checked:` caveats, recommended serial merge order) and offer to launch `/ship-swarm` via an interactive prompt.
   - **Auto-chain (`--ship` or user asked to author and ship):** Do NOT wait for slower tracks before shipping completed ones. As soon as any track posts `@coordinator [pr-ready]`, immediately onboard that PR into `/ship-swarm` (spawning `nm-driver-<slug>`, `nm-squasher-<slug>`, `verifier-<slug>`, `shipper-<slug>` per `<SKILLS_DIR>/ship-swarm/SKILL.md`) while remaining authoring tracks continue running concurrently, and serialize Stage 4 merges strictly one at a time.

---

## Execution Checklist

```text
author-swarm Progress:
- [ ] Phase 0: Check prerequisites (ponytail, PR CLI), resolve AUTHORING.md / SHIPPING.md / AGENTS.md / SESSION.md, partition work into disjoint file-ownership tracks (<= 11-char <slug> + hot-file merge order), confirm plan with user if ambiguous, mark issues in-progress and update branch tracker (if configured), and create isolated .worktrees/<slug> worktrees
- [ ] Phase 1: Spawn concurrent per-track workers (author-<slug> + pre-verifier-<slug>) with self-contained briefs
- [ ] Phase 2: Relay live [state] updates, arbitrate [gate] / [blocker] escalations, enforce <= 2 pre-verifier bounce loops per track
- [ ] Phase 3: On each [pr-ready], bookmark PR URL, update branch tracker (if configured), tear down finished authoring workers for that track, and either hold for final summary (default) or immediately onboard into /ship-swarm (--ship)
- [ ] Phase 4: Present consolidated PR summary (ending with plain-English Not checked / shortcut disclosures and recommended merge order) and offer /ship-swarm if not auto-chained
```

---

## Runtime Dispatch

Keep worker briefs provider-neutral and dispatch orchestration according to the active runtime. On every runtime:

- Stage order per track: `author-<slug>` -> `pre-verifier-<slug>` -> PR open -> (optional `/ship-swarm`).
- Run tracks concurrently; keep each track strictly inside its own `.worktrees/<slug>` checkout.
- Relay concise `[state]` updates to the user as tracks move between `implementing`, `pre-verifying`, `fixing`, and `pr-ready`.

### Pi Runtime (Primary Default)

- Spawn isolated `author-<slug>` subagents (`pi-subagents`) in parallel inside each track's `<WORKTREE>`.
- As each `author-<slug>` finishes, spawn an independent `pre-verifier-<slug>` subagent against `<WORKTREE>` (bouncing back to `author-<slug>` on findings, max 2 loops), then push/open the PR and hand off to `/ship-swarm` if `--ship` is enabled.

### Multi-Agent Swarm / Orchestrator Runtime

- Set run title and register tasks/threads per track.
- Add `author-<slug>` and `pre-verifier-<slug>` for every track, keeping `<slug>` to `<= 11` lowercase `[a-z0-9_-]` chars (`pre-verifier-<slug>` is `<= 24` chars and `--ship` `nm-squasher-<slug>` is `<= 23` chars).
- Workers hand off peer-to-peer (`@pre-verifier-<slug>` / `@author-<slug>`) and post `[state] ...` lines without coordinator tags for routine state transitions.
- Monitor event streams, relay `[state]` updates to the user, and arbitrate `[gate]` or `[blocker]` escalations.
- Clean per-track teardown & auto-chain:
  - When `pre-verifier-<slug>` posts `@coordinator [pr-ready] PR #<num> ...`, bookmark the PR URL artifact, update any configured branch tracker (such as `BRANCH_TRACKER.md`), and terminate that track's finished `author-<slug>` and `pre-verifier-<slug>` workers.
  - If `--ship` / auto-chain is enabled, immediately spawn `nm-driver-<slug>`, `nm-squasher-<slug>`, `verifier-<slug>`, and `shipper-<slug>` on the same board (per `<SKILLS_DIR>/ship-swarm/SKILL.md`).
  - Once all tracks finish (and no `/ship-swarm` tracks remain active), post `[done] <summary>` without any `@`.

---

## Self-Contained Worker Brief Templates

Every worker starts cold with zero conversation history. Substitute all `<PLACEHOLDERS>` (`<slug>` `<= 11` lowercase `[a-z0-9_-]` chars matching the spawned worker names, `<RESOLVED_PLAYBOOKS>` from Core Invariant 1, `<PR_CLI_CREATE_CMD>` from the resolved playbook, absolute paths, exact issue IDs, owned paths, forbidden paths/freezes, and verification commands) before spawning.

### Stage 1: `author-<slug>`

```text
You own Stage 1 (implementation + local tests + atomic commits) for Track <TRACK_ID> on branch <BRANCH> in worktree <WORKTREE>.
Primary checkout (do NOT edit): <PRIMARY_REPO> (default branch: <DEFAULT_BRANCH>).
Repo playbooks: read <RESOLVED_PLAYBOOKS> and <PONYTAIL_DIR>/ponytail/SKILL.md first.

Scope & Issues:
- Issues: <ISSUE_IDS_AND_ACCEPTANCE_CRITERIA>
- Owned paths (stay strictly within scope): <OWNED_PATHS>
- Shared hot-file boundaries (do NOT touch outside your slice): <HOT_FILE_RULES_OR_NONE>
- Hard guardrails & freezes: <FREEZES_AND_POLICY_RULES> (NEVER run cloud resource mutation commands, terraform apply, deploy, or pr merge; NEVER touch sibling worktrees or <PRIMARY_REPO>).

1. Post `[state] <BRANCH>: starting implementation (<ISSUE_IDS>)`.
2. Prefix shell commands with any non-interactive toolchain PATH specified in <RESOLVED_PLAYBOOKS> (if configured), unset GIT_DIR GIT_WORK_TREE, and never set TMPDIR inside a git worktree.
3. Inspect existing code and grep every caller of any function you plan to change before editing. Apply `/ponytail <LEVEL>` (`full` default): fix root causes once in shared code, reuse existing helpers/patterns, add zero speculative wrappers/options/configs, preserve trust-boundary validation and error handling, and mark any deliberate bounded shortcut as `shortcut: <ceiling>, <when to upgrade>`.
4. Implement all scoped requirements and write failing-when-broken native tests (unit, race, integration, or black-box tests matching repo conventions; zero screenshot files or screenshot-capturing code).
5. Run the required local verification commands:
   `<VERIFICATION_COMMANDS>`
6. Commit cleanly with atomic Conventional Commits (`feat`, `fix`, `refactor`, `test`, `docs`, `chore`):
   - Wrap commit body prose at 72 columns and explain non-obvious trade-offs.
   - Plain ASCII hyphens (`-`) only; zero em dashes; zero `Co-authored-by:` trailers; never `--no-verify`.
   - Confirm `git status --porcelain` is empty.
7. If you hit an ambiguous architectural or product trade-off that requires a human decision, post `@coordinator [gate] <BRANCH>: <concise options>` and wait.
8. When green, hand off to Stage 2:
   `@pre-verifier-<slug> Branch <BRANCH> ready for pre-PR audit at <HEAD_SHA> (<N> commits). Summary: <concise changes>. Verification passed: <commands + counts>. Not checked: <caveats or none>.`
```

### Stage 2: `pre-verifier-<slug>`

```text
You own Stage 2 (independent fast pre-PR audit, /ponytail-review + /ponytail-debt gate, and PR opening) for Track <TRACK_ID> on branch <BRANCH> in worktree <WORKTREE>.
Wait until `@pre-verifier-<slug>` names you.
Read <RESOLVED_PLAYBOOKS>, <PONYTAIL_DIR>/ponytail-review/SKILL.md, and <PONYTAIL_DIR>/ponytail-debt/SKILL.md.
You are an independent reviewer: do NOT edit source files concurrently with `author-<slug>`. NEVER run cloud resource mutation commands, terraform apply, deploy, or pr merge.

1. Post `[state] <BRANCH>: running pre-PR policy audit, /ponytail-review, and verification`.
2. Audit `origin/<DEFAULT_BRANCH>..HEAD`:
   - Clean working tree (`git status --porcelain` empty).
   - File-ownership & hard-policy check: verify `git diff --name-only origin/<DEFAULT_BRANCH>..HEAD` obeys `<FREEZES_AND_POLICY_RULES>` and `<HOT_FILE_RULES_OR_NONE>` with zero unintended file edits or unapproved new dependencies.
   - Commit hygiene: Conventional Commits, body lines <= 72 cols, plain ASCII hyphens (`-`) only, zero em dashes, zero `Co-authored-by:`, zero screenshot files or screenshot-capturing code.
   - Run `/ponytail-review` over `origin/<DEFAULT_BRANCH>..HEAD` plus connected callers, callees, and tests (`correct -> safe -> holds under load -> tested -> fast -> lean`). Require `0` **Must fix** or **Should fix** findings.
   - Run `/ponytail-debt` (`git grep --no-index --exclude-standard -nE '(#|//|/[*]) ?(shortcut|ponytail):'` on touched files). Require `0` `no-trigger` markers.
3. Re-run the track's targeted verification commands:
   `<VERIFICATION_COMMANDS>`
4. Verdict:
   - If ANY check fails (Must fix, Should fix, policy/freeze violation, hygiene defect, `no-trigger` shortcut, or test failure): bounce concrete file:line details back to `@author-<slug>` on `<BRANCH>`. If this is already bounce #3, escalate `@coordinator [blocker] <BRANCH>: pre-verify loop cap (2) reached - <exact unresolved findings>` instead and wait.
   - When 100% green:
     - Push branch (`git push -u origin <BRANCH>` or `--force-with-lease` if re-verified after a bounce) and open (or update) the PR via `<PR_CLI_CREATE_CMD>` targeting `<DEFAULT_BRANCH>` (include issue links, concise architecture/change summary, exact verification results, and `Not checked:` caveats). Do NOT merge.
     - Post `[state] <BRANCH>: PR #<num> opened at <HEAD_SHA>` followed by:
       `@coordinator [pr-ready] Track <TRACK_ID> PR #<num> (<PR_URL>) opened at <HEAD_SHA> (branch <BRANCH>, issues <ISSUE_IDS>), ponytail=<Ship | Lean | shortcut count + Not checked summary>. Ready for /ship-swarm.`
```

---

## Key Pitfalls & Prevention

| Pitfall                                                                        | Prevention                                                                                                                                                                                                                        |
| :----------------------------------------------------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Concurrent tracks collide on shared files (`background.js`, routers, schemas)  | Map owned paths and shared hot-file boundaries in Phase 0; split into non-overlapping slices or document serial merge order upfront.                                                                                              |
| Authoring worker accidentally violates a repo freeze or runs `terraform apply` | Embed explicit freeze paths and read-only infra rules in both `author` and `pre-verifier` briefs, and check `git diff --name-only` in Stage 2.                                                                                    |
| `pre-verifier` duplicates all of `/ship-swarm` (slow, burning resources)       | Keep `pre-verifier` fast and targeted (policy/freeze check, `/ponytail-review` + `/ponytail-debt`, fast local tests); leave optional `no-mistakes` (if enabled), full pre-merge matrix, CI polling, and merging to `/ship-swarm`. |
| Infinite `pre-verifier <-> author` ping-pong on a disputed finding             | Cap bounce loops at 2 per track; escalate `@coordinator [blocker]` on the 3rd failure for user arbitration.                                                                                                                       |
| Authoring swarm sits waiting for the slowest track before shipping ready PRs   | In `--ship` / auto-chain mode, onboard each PR into `/ship-swarm` immediately upon `[pr-ready]` while slower authoring tracks keep running.                                                                                       |
| Worktree or `$PRIMARY` gets corrupted by inherited git env vars                | Always `unset GIT_DIR GIT_WORK_TREE`, never set `TMPDIR` inside a worktree, and never edit `$PRIMARY`.                                                                                                                            |
