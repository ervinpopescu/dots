---
name: ship-swarm
description: >-
  Orchestrates an end-to-end multi-agent branch shipping pipeline (optional
  /no-mistakes with /ponytail lean fix discipline -> optional /nm-apply-amend
  -> /incremental-squash -> independent /ponytail-review, /ponytail-debt, and
  change-specific verification -> push -> CI monitoring -> human-review merge
  gate -> PR merge -> post-merge deploy/smoke -> worktree and branch cleanup)
  guided by a repository-specific SHIPPING.md (.agents/SHIPPING.md fallback),
  with single upfront interactive confirmation before execution. Use when
  invoking /ship-swarm or asking to validate, verify, merge, deploy, and clean
  up one or more feature branches via a swarm.
user-invocable: true
---

# End-to-End Branch Shipping Swarm (`ship-swarm`)

Drives one or more committed feature branches in dedicated `.worktrees/<branch>` checkouts all the way from optional `no-mistakes` validation (with `/ponytail` lean fix and anti-bloat discipline) through squashing, independent `/ponytail-review` + `/ponytail-debt` auditing, and `SHIPPING.md` verification to clean fast-forward or squash merge, post-merge smoke checks, and worktree/branch teardown - confirmed once upfront via an interactive prompt and running smoothly thereafter without per-step interruptions.

---

## Pipeline Graph

```text
  [Phase 0: Upfront Plan Confirmation]
  confirm target branch(es) + enabled stages (including optional no-mistakes)
  once upfront via runtime interactive prompt (pause later only for gates/blockers)
          |
          v
  [Stage 1: nm-driver] (OPTIONAL: controlled by upfront choice / SHIPPING.md)
  /no-mistakes gate (with /ponytail lean fix discipline on fix_review)
  -> PR open + initial CI green
          |
          v
  [Stage 2: nm-squasher]  <--------------------------------------+
  (With no-mistakes: rebase/align -> /nm-apply-amend             |
   to strip screenshots + /ponytail anti-bloat trim)             |
  (Without no-mistakes: skip Stage 1 & /nm-apply-amend)          |
  -> /incremental-squash + /ponytail-debt check + fast checks    |
          |                                                      | (fix on same
          v                                                      |  branch &
  [Stage 3: verifier]  ------------------------------------------+  re-verify)
  audit commit/diff hygiene + /ponytail-review & /ponytail-debt  |
  audit + run SHIPPING.md pre-merge matrix (plans, local         |
  backend, browser UI / Playwright E2E) + evaluate               |
  Human-Review Merge Gate triggers                               |
          |                                                      |
          v                                                      |
  [Stage 4: shipper]  -------------------------------------------+
  force-push -> monitor PR CI -> [human-review gate?]
    |-- if required & unapproved: halt before merge, keep worktree/PR open
    |   -> @coordinator [human-review] PR #<num> (CI green)
    +-- if clear (or human approval granted):
        merge via repo PR CLI -> pull main --ff-only
        -> SHIPPING.md post-merge deploy/smoke
        -> delete worktree + local & remote branches -> [done]
```

---

## Core Invariants

0. **Prerequisites (check before spawning anything):**
   - `<SKILLS_DIR>` is the directory that contains this skill's folder (it also holds the companion `nm-apply-amend` and `incremental-squash` skills). Substitute its absolute path into every worker brief.
   - **Optional no-mistakes (only checked when enabled):** `no-mistakes` is optional. Its enablement is determined by user confirmation via the upfront interactive prompt at pipeline start or by the default configured in `SHIPPING.md` (`enabled`, `disabled`, or `ask`). When `no-mistakes` is enabled for the run: it is installed from its GitHub releases (<https://kunchenguid.github.io/no-mistakes/start-here/installation/>), never vendored into repos, and `no-mistakes init` installs its `/no-mistakes` skill at user level (`~/.agents/skills/no-mistakes/SKILL.md`, referred to below as `<NM_SKILL>`; confirm the file exists). Run `bash <SKILLS_DIR>/ship-swarm/scripts/check_no_mistakes_version.sh`. Exit 1 means it is missing or more than 3 stable releases behind the latest stable GitHub release (prereleases are not counted): stop and tell the user to install it or run `no-mistakes update`. Exit 3 means it could not verify (unparseable `no-mistakes --version` output, offline, GitHub API rate limit, or the install is too old to place among the newest 1000 releases): tell the user and continue only if they agree. When `no-mistakes` is disabled or skipped by the user: do NOT run `check_no_mistakes_version.sh`; skipping `no-mistakes` must NOT block the pipeline.
   - **ponytail is installed at user level:** `DietrichGebert/ponytail` (<https://github.com/DietrichGebert/ponytail>) and its companion `ponytail-*` skills live at user level (`${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}`, referred to below as `<PONYTAIL_DIR>` and holding `ponytail/SKILL.md`, `ponytail-review/SKILL.md`, and `ponytail-debt/SKILL.md`), never vendored into repos. Run `bash <SKILLS_DIR>/ship-swarm/scripts/ensure_ponytail_skill.sh` to verify all 6 `SKILL.md` files exist (exits `0` with zero network calls when already installed, or clones and installs them into `<PONYTAIL_DIR>` when missing), and substitute `<PONYTAIL_DIR>`'s absolute path into every worker brief. Exit `1` means installation or verification failed: stop and report the stderr error to the user.
   - **`git nm-apply` alias** (used by `nm-apply-amend` if Stage 1 ran): if `git config --get alias.nm-apply` is empty or lacks `--binary`, set it with
     `git config --global alias.nm-apply '!f() { GIT_PAGER= git diff --binary $(git branch --show-current) no-mistakes/$(git branch --show-current) | git apply; }; f'`
     after telling the user. Without `--binary`, a binary file on `no-mistakes/<branch>` (such as a screenshot) makes `git apply` reject the whole patch.
   - Any repo-specific tools that `SHIPPING.md` names (PR CLI, provider plugins) exist at the paths it gives; if not, stop and report the missing tool.

1. **Strict Branch & Worktree Scope:** Only operate on branches explicitly requested by the user or modified in the current session. Never touch, rebase, or delete sibling worktrees under `.worktrees/` owned by concurrent sessions. Keep the primary checkout clean on `main`/`master`.
2. **Load `SHIPPING.md` First:** Resolve the repository playbook in this exact order before launching workers:
   1. `<worktree>/SHIPPING.md`
   2. `<worktree>/.agents/SHIPPING.md`
   3. `<primary-checkout>/SHIPPING.md`
   4. `<primary-checkout>/.agents/SHIPPING.md`
   5. `~/.agents/ship-swarm-repos/<repo-name>.md` (user-level playbooks for repos that do not carry their own; kept outside every repo, where `<repo-name>` is the primary checkout's directory name)

   If none exists, inspect `AGENTS.md`, `STYLEGUIDE.md`, `justfile`/`Makefile`/`package.json`, and CI configs, draft `SHIPPING.md` from [SHIPPING.template.md](resources/SHIPPING.template.md) (or [REPO_SHIP_TEMPLATE.md](references/REPO_SHIP_TEMPLATE.md); saved in the repo, or as the step 5 file when the repo should not carry it), and confirm merge/deploy commands with the user before Stage 4 mutates remote or cloud state.

3. **Same-Branch Fix Loop (Never Delete Unverified Work):** Keep the worktree and branch intact until PR merge **and** any post-merge deployment/smoke checks in `SHIPPING.md` succeed (or while a PR is held open at `[human-review]`). If Stage 3 (`verifier`) or Stage 4 CI fails, bounce back to `nm-squasher` on the **same branch** to fix, re-squash, and re-verify.
4. **no-mistakes Run Budget (when enabled):** When `no-mistakes` is enabled, at most 3 no-mistakes runs per branch per ship (fresh runs after failures, aborts, or transient errors all count; reattaching does not). When the budget is exhausted, stop and ask the user instead of starting another run. When `no-mistakes` is disabled, this budget does not apply.
5. **Live State Updates to User:** Report every state transition (`review`, `fix_review`, `test`, `ci`, `apply-amend`, `squash`, `verify`, `push`, `ci-recheck`, `human-review`, `merge`, `post-merge-deploy`, `done`) concisely to the user in chat as the pipeline advances.
6. **Universal Commit & Diff Hygiene:**
   - Plain ASCII hyphens (`-`) only; never use em dashes.
   - Never add AI `Co-authored-by:` trailers.
   - Wrap commit body prose at `72` columns and explain non-obvious trade-offs.
   - Zero screenshot image files and zero screenshot-capturing code anywhere in `$BASE..HEAD`.
   - Fold all in-scope `fix`, `docs`, `style`, `test`, and `chore` adjustments into their owning feature/fix commit with zero tree drift.
7. **Human-Review Merge Gate (Never Auto-Merge Ambiguous or High-Blast-Radius Changes):**
   - Always complete Stage 3 verification, force-push the clean squashed commit, and verify PR CI reaches green in Stage 4; then **halt before `pr merge`** (leaving the PR open and keeping `.worktrees/<branch>` + `<branch>` intact) and surface `@coordinator [human-review] PR #<num>` whenever ANY of the following hold (unless the user explicitly grants merge sign-off for that specific PR and risk): 0. **Future-Release / Out-of-Scope Gate (Even When Pre-Approved / `LGTM`):**
     - Never merge a PR/branch onto `<DEFAULT_BRANCH>` ahead of its planned release. Merge **only** PRs targeted to the **active/current release milestone**. If a PR targets a future release (`vX.Y.Z` after the active cut) or backlog, stop after green PR CI (even if the user already provided `LGTM` or pre-approved merge) and leave the PR open on its branch until either the active release cuts or the user explicitly promotes that specific PR into the current release.
     1. **Process or Verification Anomalies:**
        - `no-mistakes` completed with any `test_override_reason`, skipped check, or required `> 2` review/fix cycles due to disputed findings.
        - Required live E2E, staging, or plan verification could not exercise the changed code path end-to-end (for example, an external auth/SSO boundary or unseeded live dependency had to be mocked or skipped).
     2. **Sensitive Path & Surface Triggers (augmented by Section 6 of `SHIPPING.md`):**
        - **Infra, CI/CD & Release Gates:** `terraform/**`, `.github/workflows/**`, `deploy/**`, `security/**`, `Dockerfile*`, `nginx/**`, workspace slug mapping, or release/canary promotion logic.
        - **Auth, Secrets, DLP & Sandboxing:** OAuth/CORS/CSP headers and caching rules, credential/token/password handling or ephemeral storage, redaction shields, browser extension `manifest.json` / `host_permissions` trust boundaries, heuristic SQL/command allowlists or regex sandboxes, and binary self-updaters.
        - **Stateful Schema & Data Migrations:** Database startup DDL or migrations (including transaction/savepoint boundaries), destructive sync/backfill logic, or analytics schema changes.
        - **Global LLM, Contract & Supply-Chain Policy:** Core system prompts, model routing/aliasing, telemetry/feedback completion semantics, public API breaking changes, vulnerability gate/exception rules, or major-version dependency/lockfile bumps.
     3. **Non-Obvious Architectural Trade-Off Flagged in Commit Body:**
        - The commit body, reviewer, or fixer recorded a non-obvious scope or policy trade-off where multiple valid designs exist.
8. **Verification Artifacts & PR Documentation:**
   - Document verification results, test passes, and any required verification evidence or links directly in the PR description or as a PR comment when required by `SHIPPING.md`.
   - When `SHIPPING.md` requires UI verification screenshots or demo media, host or attach them in the PR description or review comment; keep any local media files in gitignored scratch directories outside the tracked git tree (never commit screenshots or media files).
9. **Ponytail Lean Engineering, Review & Debt Gate:**
   - **Authoring & Fix-Loop Discipline (`ponytail` `full` default unless user specifies `lite` or `ultra`):** When fixing `no-mistakes` review findings (`nm-driver`, whether passing fix guidance via `axi respond --action fix --instructions` on an active gate or committing a synced between-run fix) or amending/trimming pipeline diffs (`nm-squasher`), load `<PONYTAIL_DIR>/ponytail/SKILL.md`: grep every caller first before changing a function's signature or behavior, fix root causes once in shared code, reuse existing repo helpers and patterns, add zero unrequested wrappers/options/configs/abstractions, never cut trust-boundary validation, security, accessibility, or data-loss error handling, and mark any deliberate bounded shortcut in code as `shortcut: <ceiling>, <when to upgrade>`.
   - **Independent Review & Debt Ledger Gate (`ponytail-review` + `ponytail-debt` in `verifier`):** `verifier` runs a `/ponytail-review` pass (`<PONYTAIL_DIR>/ponytail-review/SKILL.md`) over `origin/<DEFAULT_BRANCH>..HEAD` plus connected callers, callees, and tests in priority order (`correct -> safe -> holds under load -> tested -> fast -> lean`) and a `/ponytail-debt` scan (`<PONYTAIL_DIR>/ponytail-debt/SKILL.md`, `git grep --no-index --exclude-standard -nE '(#|//|/[*]) ?(shortcut|ponytail):'` on touched files). Any **Must fix** or **Should fix** finding (bug, broken caller, security/data-loss risk, scale race/unbounded growth, risky logic without a failing-when-broken test, or dead/duplicate/YAGNI bloat) or any `shortcut:` / `ponytail:` deferral comment missing an upgrade trigger (`no-trigger`) bounces back to `nm-squasher` on the same branch before Stage 4.
   - **Crisp Handoff & User Reporting:** `verifier` includes `ponytail=<Ship | Lean -N lines | shortcut count>` in its `@shipper` handoff (and flags non-obvious `shortcut:` ceilings under `human_review` when they cross an expected scale or trust boundary, forwarded by `shipper` to `@coordinator`); the coordinator ends user summaries with one or two plain-English lines naming anything skipped or not checked (`Not checked:`) and any `shortcut:` limit or risk the user must know.
10. **Single Upfront Interactive Confirmation (Provider-Neutral & No Per-Step Nagging):**
    - **Confirm ONCE upfront:** At Phase 0 (before executing the pipeline), present a single upfront interactive prompt summarizing the resolved target branch(es) and planned pipeline stages:
      - Target branch(es) and worktree path(s).
      - Whether optional `no-mistakes` (Stage 1 `nm-driver` + `/nm-apply-amend`) is enabled or skipped.
      - Squashing (`/incremental-squash`) and `/ponytail-debt` check (Stage 2).
      - Independent hygiene audit, `/ponytail-review`, and `SHIPPING.md` verification matrix (Stage 3).
      - Force-push, CI monitoring, merge, post-merge deploy/smoke, and worktree/branch cleanup (Stage 4).
    - **Provider-neutral interactive prompt:** Use the runtime's native interactive confirmation/question prompt when available, falling back to a concise structured text prompt only if the runtime lacks an interactive prompt UI. Avoid dumping raw plaintext choice walls when a native interactive prompt exists.
    - **Uninterrupted execution after upfront approval:** Once the user confirms the plan upfront, run the confirmed stages smoothly without nagging for per-step approval at every routine transition.
    - **Pause ONLY for genuine stop conditions:** Pause execution later ONLY when a genuine blocker or gate occurs:
      - The **Human-Review Merge Gate** trips (sensitive paths, DDL/migrations, infra/CI changes, anomalies, or non-obvious trade-offs requiring human sign-off before merge).
      - CI checks fail or required verification fails and cannot be resolved on-branch.
      - Fast-forward merge conflict on `origin/<DEFAULT_BRANCH>` requires user decision.
      - Post-merge deployment or smoke verification fails.

---

## Execution Checklist

```text
ship-swarm Progress:
- [ ] Phase 0: Confirm target branch(es) and planned stages (including optional no-mistakes: enabled / disabled) ONCE upfront via native interactive prompt; check prerequisites (ponytail skill via ensure_ponytail_skill.sh, git nm-apply alias; and no-mistakes version via check_no_mistakes_version.sh only if enabled), verify clean committed worktree(s), and read SHIPPING.md
- [ ] Phase 1: Spawn pipeline workers with self-contained briefs (including <PONYTAIL_DIR> and any /ponytail level override)
- [ ] Phase 2: Relay live [state] updates, enforce /ponytail-review + /ponytail-debt in Stage 3 (bouncing Must fix, Should fix, or no-trigger shortcut findings to nm-squasher), arbitrate user gates (including [human-review] pre-merge holds), and serialize shared locks/merges
- [ ] Phase 3: Confirm merged main SHA, post-merge smoke checks, and worktree/branch deletion (or retain open PR + worktree when parked at [human-review])
- [ ] Phase 4: Document verification notes in PR (if required by SHIPPING.md), post [done] summary (ending with plain-English Not checked / shortcut disclosures per ponytail), and clean up finished workers
```

---

## Runtime Dispatch

Keep worker briefs provider-neutral and dispatch orchestration according to the active runtime. On every runtime:

- Stage order per branch: optional `nm-driver` (if `no-mistakes` enabled) -> `nm-squasher` -> `verifier` -> `shipper`.
- Confirm the target branch(es) and planned stages once upfront via the runtime's native interactive prompt; after upfront confirmation, run the pipeline smoothly without per-step interruptions, stopping only for genuine blockers or the Human-Review Merge Gate.
- When shipping multiple branches, run Stages 1-3 concurrently per branch (`<role>-<slug>`) and serialize Stage 4 merges and shared post-merge deploys so fast-forward merges onto `origin/main` and shared deploy locks never race.
- Relay a short status update to the user at each stage handoff and loop `verifier <-> nm-squasher` until verification passes cleanly.

### Pi Runtime (Primary Default)

- Present the upfront pipeline confirmation prompt via the runtime's interactive prompt before spawning stage subagents.
- Spawn isolated stage subagents (`pi-subagents`) operating inside `<WORKTREE>`, one per stage (`<role>-<slug>` per branch), handing each the matching brief template below.
- If `no-mistakes` is disabled or skipped, skip `nm-driver` entirely and spawn `nm-squasher` directly.
- Serialize `shipper-<slug>` subagents yourself: start the next branch's Stage 4 only after the previous one merged and finished its post-merge deploy/smoke, or parked at `[human-review]`.

### Multi-Agent Swarm / Orchestrator Runtime

- Present the upfront pipeline confirmation prompt via the runtime's interactive prompt before registering tasks.
- Set run title and register pipeline tasks per branch.
- Add `nm-driver` (if `no-mistakes` enabled), `nm-squasher`, `verifier`, and `shipper` (or `<role>-<slug>` per branch when shipping multiple branches). Workers inherit the conversation model unless the user requested a specific model.
- Workers hand off peer-to-peer (`@nm-squasher`, `@verifier`, `@shipper`) and post `[state] ...` lines without coordinator tags for routine transitions.
- Relay `[state]` updates to the user, handle gates, and arbitrate `[human-review]` holds.
- Multi-Branch Serialization: If sibling `shipper-*` workers share `origin/main` or deploy locks, issue `@shipper HOLD` / `@shipper GO` instructions so only one branch merges and runs post-merge deploy at a time.
- Clean Shutdown & Human-Review Holds:
  - If `shipper` posts `@coordinator [human-review] PR #<num> ...`, do NOT merge the PR or delete `<WORKTREE>` / `<BRANCH>`. Present the open PR URL, green CI SHA, and concise review points to the user via the runtime's native interactive prompt so they can either approve merging in-session (`APPROVED_MERGE PR #<num>`, relayed via `@shipper APPROVED_MERGE PR #<num>`) or keep the PR parked for offline review. Keep that branch's `shipper` parked while a `[human-review]` hold remains open.
  - Once `@coordinator [done]` arrives (or all non-held branches are merged and any `[human-review]` PRs are handed off cleanly to the user), post `[done] <summary>` without any `@`, then terminate finished workers.

---

## Self-Contained Worker Brief Templates

Every worker starts cold with zero conversation history. Always fill in absolute paths (`<PRIMARY_REPO>`, `<WORKTREE>`, `<SHIPPING_MD>`, `<SKILLS_DIR>`, `<NM_SKILL>`, `<PONYTAIL_DIR>`, `<BRANCH>`, `<DEFAULT_BRANCH>`) and the explicit user intent (including any requested `/ponytail` level override `lite` or `ultra`; default is `full`) before spawning.

### Stage 1: `nm-driver` (Optional: Spawned Only When `no-mistakes` Is Enabled)

Note: Spawned only when `no-mistakes` is enabled via the upfront confirmation prompt (or default in `<SHIPPING_MD>`). When `no-mistakes` is disabled or skipped, proceed directly to Stage 2 (`nm-squasher`).

```text
You own Stage 1 (/no-mistakes validation) for branch <BRANCH> in worktree <WORKTREE>.
Primary checkout (do NOT edit): <PRIMARY_REPO> (default branch: <DEFAULT_BRANCH>).
Repo playbook: read <SHIPPING_MD>, <NM_SKILL>, and <PONYTAIL_DIR>/ponytail/SKILL.md first.

1. Prefix shell commands with the toolchain PATH from <SHIPPING_MD> (including $HOME/.local/bin).
2. Check `no-mistakes axi status` inside <WORKTREE>. Start or reattach with:
   `no-mistakes axi run --yes --wait 90s --verification-plan "<PLAN_OR_TEST_CMDS>" --intent "<FULL_USER_INTENT_AND_TRADEOFFS>"`
   (Always pass `--verification-plan` where available so the test agent does not stall 30m synthesizing test harnesses from scratch.)
3. Keep reattaching with `no-mistakes axi run --yes --wait 90s` in a loop (never end your turn with `ci` still running and no active command/timer, or nothing will wake you). Post `[state] <BRANCH> no-mistakes (<run-id>): <step/status>` whenever the step or status changes.
   Run budget: at most 3 no-mistakes runs per branch per ship, counting every fresh run started after a failure, abort, or transient agent/API error (reattaching to the same run does not count). Before starting a new run, count this branch's runs with `no-mistakes axi status` (or `no-mistakes runs`). If 3 runs have already been started, do NOT start another: post `@coordinator [blocker] <BRANCH>: no-mistakes run budget (3) exhausted` with each run id, the step it failed at, and the error, and wait for the user.
4. If parked at `fix_review` or `awaiting_approval` (or committing a synced between-run fix): read <PONYTAIL_DIR>/ponytail/SKILL.md (default `full` unless user requested `lite` or `ultra`) before applying or authorizing fixes via `no-mistakes axi respond --action fix --findings <ids> --instructions "..."` aligned with <SHIPPING_MD> - grep every caller of touched functions first, fix the root cause once in shared code, reuse existing repo helpers/patterns, add no speculative wrappers/options/configs, preserve trust-boundary validation and error handling, and mark any deliberate bounded shortcut as `shortcut: <ceiling>, <when to upgrade>`. Post `@coordinator [gate] <concise options>` if an `ask-user` or architectural trade-off requires user input.
5. When the run reaches `checks-passed` (or `passed-with-override` after an operator-approved exception): do NOT run `no-mistakes axi sync` (leave `no-mistakes/<BRANCH>` intact so `nm-squasher` can inspect and strip screenshots). Check `no-mistakes axi status` for any `test_override_reason`, skipped check, or `> 2` disputed review/fix cycles, and include `nm_anomalies=<none | exact details>` in your handoff:
   `@nm-squasher <run-id> reached checks-passed on PR #<num> (<url>), nm_anomalies=<none | exact details>. Proceed with /nm-apply-amend and /incremental-squash.`
```

### Stage 2: `nm-squasher`

```text
You own Stage 2 (/nm-apply-amend [if Stage 1 ran] -> /incremental-squash) for branch <BRANCH> in worktree <WORKTREE>.
Wait until `@nm-squasher` (or `@verifier` / `@shipper` requesting a same-branch fix, or coordinator if Stage 1 was skipped) names you.
Read <SHIPPING_MD>, <SKILLS_DIR>/incremental-squash/SKILL.md, <PONYTAIL_DIR>/ponytail/SKILL.md, and <PONYTAIL_DIR>/ponytail-debt/SKILL.md before acting (plus <SKILLS_DIR>/nm-apply-amend/SKILL.md if Stage 1 ran).

[With-no-mistakes path: Stage 1 ran]
1. Post `[state] <BRANCH>: starting /nm-apply-amend`.
2. Fetch `origin` and `no-mistakes`. Check base alignment: if `origin/<DEFAULT_BRANCH>` advanced ahead of `<BRANCH>` or `no-mistakes/<BRANCH>`, rebase/align cleanly onto `origin/<DEFAULT_BRANCH>` so `git nm-apply` applies only branch-scoped pipeline changes without dropping fixes or duplicating upstream commits.
3. Run `/nm-apply-amend` with `/ponytail` anti-bloat trim: inspect `git diff <BRANCH> no-mistakes/<BRANCH>`, apply desirable fixes via `git nm-apply`, strip ALL screenshot files (.png, .jpg, .jpeg, .webp, etc.) and ALL screenshot-taking code/fixtures/comments across tests and non-test files, trim any unrequested `no-mistakes` wrapper/abstraction/option bloat per <PONYTAIL_DIR>/ponytail/SKILL.md while keeping true-positive edge-case fixes, trust-boundary checks, and failing-when-broken tests intact, and ensure every added `shortcut:` / `ponytail:` deferral comment names both `<ceiling>` and `<when to upgrade>` before Step 5 snapshots the pre-squash tree.

[Without-no-mistakes path: Stage 1 skipped or disabled]
1. Post `[state] <BRANCH>: skipping /nm-apply-amend (no-mistakes disabled); starting /incremental-squash`.
2. Fetch `origin`. Check base alignment: if `origin/<DEFAULT_BRANCH>` advanced ahead of `<BRANCH>`, rebase cleanly onto `origin/<DEFAULT_BRANCH>`.
3. Skip `/nm-apply-amend`. Verify the branch diff is clean of screenshot files (.png, .jpg, .jpeg, .webp, etc.) and screenshot-taking code/fixtures, and ensure every added `shortcut:` / `ponytail:` deferral comment names both `<ceiling>` and `<when to upgrade>`.

[Common squashing and local checks]
4. Post `[state] <BRANCH>: starting /incremental-squash and fast local checks`.
5. Run `/incremental-squash` and the `/ponytail-debt` trigger check: fold all in-scope `fix`/`docs`/`style`/`test`/`chore` changes into owning atomic Conventional Commits obeying <SHIPPING_MD> (72-col body prose explaining trade-offs, plain ASCII hyphens `-` only, zero em dashes, zero `Co-authored-by:`, zero tree drift against pre-squash backup ref). Regenerate any contracts required by <SHIPPING_MD> if routes/schemas changed, and scan touched files per <PONYTAIL_DIR>/ponytail-debt/SKILL.md (`git grep --no-index --exclude-standard -nE '(#|//|/[*]) ?(shortcut|ponytail):'`) to confirm `0` `no-trigger` markers remain.
6. Run the fast local lint and unit tests from <SHIPPING_MD>. Forward `nm_anomalies` (`none` if no-mistakes disabled, or from `nm-driver` when green):
   `@verifier Branch <BRANCH> squashed at <HEAD_SHA> (PR #<num>), nm_anomalies=<none | exact details>. Audit hygiene and run <SHIPPING_MD> pre-merge verification.`
```

### Stage 3: `verifier`

```text
You own Stage 3 (independent hygiene audit, /ponytail-review + /ponytail-debt gate, and change-specific pre-merge verification) for branch <BRANCH> in worktree <WORKTREE>.
Wait until `@verifier` names you. Read <SHIPPING_MD>, <PONYTAIL_DIR>/ponytail-review/SKILL.md, and <PONYTAIL_DIR>/ponytail-debt/SKILL.md thoroughly. You are an independent verifier: do NOT rewrite history or edit source files concurrently with `nm-squasher`.

1. Post `[state] <BRANCH>: running hygiene audit, /ponytail-review, and <SHIPPING_MD> pre-merge verification`.
2. Audit `origin/<DEFAULT_BRANCH>..HEAD` and run `/ponytail-review` + `/ponytail-debt`:
   - `git status --porcelain` is empty (clean working tree; clean up any untracked test artifacts or report if tracked files are dirty).
   - Commit messages and added diff lines contain zero em dashes (`\u2014`), zero `Co-authored-by:` trailers, body lines <= 72 cols, and no separate in-scope fixup/cleanup commits.
   - Zero screenshot image files or screenshot-capturing calls exist in `origin/<DEFAULT_BRANCH>..HEAD`.
   - Generated contracts specified in <SHIPPING_MD> are up to date and un-drifted.
   - Run `/ponytail-review` (<PONYTAIL_DIR>/ponytail-review/SKILL.md) over `origin/<DEFAULT_BRANCH>..HEAD` plus connected callers, callees, and tests (`correct -> safe -> holds under load -> tested -> fast -> lean`), and scan touched files per `/ponytail-debt` (<PONYTAIL_DIR>/ponytail-debt/SKILL.md, `git grep --no-index --exclude-standard -nE '(#|//|/[*]) ?(shortcut|ponytail):'`). Require `0` **Must fix** or **Should fix** findings and `0` `no-trigger` `shortcut:` / `ponytail:` deferral comments.
3. Inspect `git diff --name-only origin/<DEFAULT_BRANCH>..HEAD` and execute EVERY matching row in Section 4 ("Pre-Merge Change Verification Matrix") of <SHIPPING_MD> (for example: lint, unit/infra/E2E suites, read-only `terraform plan -lock=false -input=false`, local backend smoke, and Chrome UI / Playwright E2E verification when UI files changed).
4. Evaluate Human-Review Merge Gate (`human_review`):
   - Check (a) `nm_anomalies` from `nm-driver` (`test_override_reason`, skipped check, or `> 2` disputed review cycles) and whether any live E2E/plan/staging step could not exercise the changed path end-to-end; (b) `git diff origin/<DEFAULT_BRANCH>..HEAD` against Core Invariants 7 and 9 (<SKILLS_DIR>/ship-swarm/SKILL.md) and Section 6 ("Human-Review Merge Gate Triggers") of <SHIPPING_MD> (infra/CI/release gates, auth/OAuth/CSP/secrets/extension host boundaries/sandboxes, startup DDL/migrations/destructive backfills, global prompts/model routing, or a `shortcut:` ceiling crossing an expected scale or trust boundary); and (c) non-obvious architectural or policy trade-offs recorded in commit bodies.
5. Verification Artifacts & Documentation:
   - When required by Section 4 or Section 6 of <SHIPPING_MD>, document verification notes or attach required artifact links in the PR description or review comment (keeping scratch files outside tracked git space).
6. Verdict:
   - If ANY verification, hygiene, `/ponytail-review` (**Must fix** / **Should fix**), or `/ponytail-debt` (`no-trigger`) check fails: post concrete reproduction + file/line details to `@nm-squasher` so it fixes on `<BRANCH>`, re-squashes, and returns to `@verifier`.
   - When 100% green: post `@shipper Verified <BRANCH> at <HEAD_SHA> (PR #<num>), ponytail=<Ship | Lean -N lines | shortcut count + Not checked summary>, human_review=<none | concise trigger summary + file:line refs>: <summary of checks passed>. Proceed with push and CI (halt before merge if human_review != none).`
```

### Stage 4: `shipper`

```text
You own Stage 4 (push -> CI -> human-review gate -> merge -> post-merge deploy/smoke -> cleanup) for branch <BRANCH> in worktree <WORKTREE> and primary checkout <PRIMARY_REPO>.
Wait until `@shipper` names you. Read Sections 3, 5, and 6 ("Human-Review Merge Gate Triggers") of <SHIPPING_MD> (plus Core Invariants 7 and 9 in <SKILLS_DIR>/ship-swarm/SKILL.md) before acting.

1. Post `[state] <BRANCH>: force-pushing verified SHA <HEAD_SHA> and starting PR CI`.
2. Push with `git push --force-with-lease origin <BRANCH>`. Trigger/verify all required CI checks listed in <SHIPPING_MD> on `<HEAD_SHA>` (applying any documented webhook trigger steps, such as PR title round-trip if force-push does not auto-fire PR tests).
3. Monitor CI in bounded intervals until all required checks complete, posting `[state]` whenever a check changes status:
   - If CI fails due to a branch issue, post logs/details to `@nm-squasher` to fix on `<BRANCH>` (`nm-squasher -> verifier -> shipper`).
4. Pre-merge alignment & lock check:
   - Run `git fetch origin <DEFAULT_BRANCH>`. If `origin/<DEFAULT_BRANCH>` advanced and <SHIPPING_MD> requires fast-forward merges, rebase cleanly onto `origin/<DEFAULT_BRANCH>`, verify `git range-diff` equivalence + lint, force-push, and re-verify required CI checks.
   - Check lock commands in Section 5 of <SHIPPING_MD> (`ps -ef | grep ...`) and honor any `@shipper HOLD` from `@coordinator`.
5. Human-Review & Release-Scope Merge Gate (MANDATORY check before merging):
   - **Active-release scope check (runs FIRST, even when `APPROVED_MERGE` / `LGTM` exists):** Verify the PR belongs to the **active/current release milestone** (checking its target milestone or `BRANCH_TRACKER.md`). If it is scheduled for a *future* release or backlog, **do NOT run `pr merge`** even if CI is green and the user already gave `LGTM` or pre-approved merge; keep `.worktrees/<branch>` intact, mark the hold reason clearly, and wait until the active release cuts or the user explicitly re-targets that PR into the current release.
   - Re-verify `human_review` from `@verifier` plus `git diff origin/<DEFAULT_BRANCH>..HEAD` and commit bodies against Core Invariants 7 and 9 (<SKILLS_DIR>/ship-swarm/SKILL.md) and Section 6 of <SHIPPING_MD>.
   - Check for explicit human approval on the current `<HEAD_SHA>` via ANY of:
     (a) `@coordinator` posting `APPROVED_MERGE PR #<num>` in-session, OR
     (b) an `APPROVED` PR review on `<HEAD_SHA>`, OR
     (c) a human PR comment matching `^\s*(/approve|APPROVED_MERGE)\b` posted **after** `<HEAD_SHA>`'s commit timestamp (`gh pr view <num> --json reviews,comments`).
   - If ANY human-review trigger applies AND no valid human approval exists for `<HEAD_SHA>`:
     - Do NOT run `pr merge`, and do NOT delete `<WORKTREE>` or `<BRANCH>`.
     - Stamp the PR and the local branch description with `python3 <SKILLS_DIR>/ship-swarm/scripts/stamp_human_review.py --repo <WORKTREE> --pr <num> --branch <BRANCH> --reason "<exact trigger(s), trade-off summary, and file:line pointers>" <STAMP_ARGS>`, where `<STAMP_ARGS>` are the stamp-script flags from Section 3 of <SHIPPING_MD> (`--cli <PR CLI path>`, repeatable `--cli-arg=<global flag>`; empty when the auto-detected `gh` needs no extra flags). The script prefixes the PR title with `[HUMAN REVIEW]` (if not already present), adds a `human-review` label on GitHub, appends a `## Human Review Required` section to the PR body via `--body-file` (preserving the existing body), and sets `branch.<BRANCH>.description` to `HUMAN_REVIEW: <reason>`. Wait for required CI checks on `<HEAD_SHA>` to confirm clean state.
     - Post `[state] <BRANCH>: CI green on <HEAD_SHA>; holding PR #<num> for human review` followed by `@coordinator [human-review] PR #<num> (<url>) ready for human review at <HEAD_SHA> (CI green, ponytail=<summary>): <concise trigger reason(s), trade-off summary, and exact file:line pointers>`, then wait in case the user approves merging in-session.
6. Merge PR (only when `human_review=none` or valid human approval exists for `<HEAD_SHA>`; if resuming after a hold, re-run Step 4 pre-merge alignment & lock check first, clear the stamp with `python3 <SKILLS_DIR>/ship-swarm/scripts/stamp_human_review.py --repo <WORKTREE> --pr <num> --branch <BRANCH> --clear <STAMP_ARGS>` (strips `[HUMAN REVIEW]` from the PR title and unsets the branch description), and keep local worktree intact until Step 7 passes):
   - Post `[state] <BRANCH>: CI green on <HEAD_SHA>; merging PR #<num>` and merge via the PR CLI in <SHIPPING_MD> (omit `--delete-branch` until Step 8 if post-merge deploy runs).
   - In <PRIMARY_REPO> on `<DEFAULT_BRANCH>`, run `git pull --ff-only origin <DEFAULT_BRANCH>`.
7. Post-merge deployment & live smoke verification:
   - Match touched paths against Section 5 ("Post-Merge Deployment & Live Smoke Matrix") of <SHIPPING_MD>. Post `[state]` right before and right after any post-merge deploy command, then execute the live smoke verification checks.
   - If a post-merge check fails, report `@coordinator [blocker] ...` immediately before deleting local branch state.
8. Cleanup (only after Step 7 is confirmed working):
   - Remove worktree `git -C <PRIMARY_REPO> worktree remove <WORKTREE>`, delete local branch `git -C <PRIMARY_REPO> branch -D <BRANCH>`, delete remote branch `git -C <PRIMARY_REPO> push origin --delete <BRANCH>` (if still present), and delete stale `refs/remotes/no-mistakes/<BRANCH>` in `<PRIMARY_REPO>`.
   - Confirm `git -C <PRIMARY_REPO> status -sb` is clean on `<DEFAULT_BRANCH>` at the merged SHA, then post `@coordinator [done] Merged PR #<num> at <SHA> (ponytail=<summary>), verified <post-merge checks>, and deleted worktree + local/remote branches.`
```

---

## Key Pitfalls & Prevention

| Pitfall                                                                                                                      | Prevention                                                                                                                                                                                                                                                                                        |
| :--------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Dumping raw plaintext choice walls instead of using native interactive prompt                                                | Use the runtime's native interactive confirmation prompt when available; avoid raw plaintext choice dumps.                                                                                                                                                                                        |
| Nagging user for confirmation at every routine step instead of confirming once upfront                                       | Confirm the target branch(es) and planned stages once upfront at Phase 0, then run smoothly; pause later only for genuine gates or blockers.                                                                                                                                                      |
| Pipeline fails on missing `no-mistakes` when `no-mistakes` is disabled                                                       | Only run `check_no_mistakes_version.sh` when `no-mistakes` is enabled; skipping `no-mistakes` routes directly to Stage 2 (`nm-squasher`) without blocking the pipeline.                                                                                                                           |
| `nm-driver` runs `no-mistakes axi sync` before `nm-squasher`                                                                 | Never run `axi sync` on `checks-passed`; let `nm-squasher` inspect `no-mistakes/<BRANCH>` via `/nm-apply-amend` so screenshots and screenshot code are stripped cleanly.                                                                                                                          |
| `nm-driver` or `shipper` ends turn idle while CI is still running                                                            | Keep a bounded `--wait 90s` command active while polling CI so completion wakes the worker automatically.                                                                                                                                                                                         |
| `origin/main` advances during CI on a fast-forward-only repo                                                                 | Check `git fetch origin <DEFAULT_BRANCH>` before merging; if moved, rebase onto `origin/<DEFAULT_BRANCH>`, verify `git range-diff` equivalence + lint, force-push, and re-verify CI.                                                                                                              |
| Post-merge deploy fails drift check when run before merge                                                                    | Merge PR and `git pull --ff-only` in `<PRIMARY_REPO>` **before** running post-merge applies that record `deployed_commit=$(git rev-parse HEAD)`.                                                                                                                                                  |
| Deleting branch/worktree before post-merge smoke checks pass                                                                 | Retain `.worktrees/<BRANCH>` and `<BRANCH>` until all Section 5 post-merge checks in `SHIPPING.md` pass.                                                                                                                                                                                          |
| Auto-merging a PR that bypassed a gate (`test_override_reason`) or alters trust boundaries / infra / DDL / global LLM policy | Push the squashed commit and wait for green PR CI, then halt at Step 5 (`@coordinator [human-review] PR #<num>`) with the worktree intact until a human signs off.                                                                                                                                |
| Carrying speculative `no-mistakes` wrapper bloat or `no-trigger` `shortcut:` comments into the squashed commit               | Trim unrequested wrappers/options during `nm-squasher` Step 3 (`<PONYTAIL_DIR>/ponytail/SKILL.md`) and enforce `0` `Must fix` / `Should fix` findings + `0` `no-trigger` `shortcut:` markers in `verifier` (`<PONYTAIL_DIR>/ponytail-review/SKILL.md` & `<PONYTAIL_DIR>/ponytail-debt/SKILL.md`). |
