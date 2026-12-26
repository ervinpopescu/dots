# Shipping & Verification Playbook (`SHIPPING.md`)

> Copy this file to `<repo-root>/SHIPPING.md` (committed), `<repo-root>/.agents/SHIPPING.md` (local/git-excluded), or `~/.agents/shipping-repos/<repo-name>.md` (user-level, outside the repo) and fill in the repository-specific commands and rules read by the `shipping` skill.

## 1. Repository & Worktree Topology

- **Primary Checkout:** `<absolute-path-or-repo-root>` (must stay clean on `<main|master>`)
- **Feature Worktrees:** `.worktrees/<branch-name>`
- **Scratch / Comparison Artifacts:** `tmp/` (gitignored; never `/tmp`)
- **Required `PATH` / Toolchain Setup:**

  ```bash
  export PATH="$HOME/.local/bin:$PATH"
  ```

- **User-Level Agent Skills (`no-mistakes` & `ponytail`):**
  - Keep external agent skills installed at user level (`~/.agents/skills/`), never vendored into the repo.
  - **no-mistakes (optional):** Mode: `<enabled | disabled | ask>` (default: `ask`). When enabled, verify `no-mistakes` (`check_no_mistakes_version.sh`) and user-level skill (`~/.agents/skills/no-mistakes/SKILL.md`). When disabled, `/nm-apply-amend` is also skipped. `/incremental-squash` always runs.
  - **ponytail (mandatory):** Verify user-level `DietrichGebert/ponytail` (`ensure_ponytail_skill.sh` -> `~/.agents/skills/ponytail/SKILL.md`, `ponytail-review/SKILL.md`, `ponytail-debt/SKILL.md`).
- **Secrets & Test Data Guardrails:**
  - Never read or copy `.env` into worktrees; load environment variables via repository recipes or `load_dotenv`.
  - Never use live customer data, real emails, or production secrets in tests or prompts.

---

## 2. PR & Commit Hygiene

- **Commit Format:** Conventional Commits (`feat`, `fix`, `chore`, `docs`, `test`, `refactor`, `perf`).
- **Prose & Trailers:**
  - Wrap commit body prose at `72` columns and explain non-obvious trade-offs.
  - Use plain ASCII hyphens (`-`) only; never use em dashes.
  - Never add AI `Co-authored-by:` trailers.
- **Squash Discipline:**
  - No separate in-scope `fix`, `docs`, `style`, `test`, or `chore` fixup commits; fold them into the owning feature/fix commit with zero tree drift.
  - Strip all screenshot files (`.png`, `.jpg`, `.jpeg`, `.webp`, etc.) and all screenshot-taking code/fixtures before squashing.
- **Generated Files & Contracts:**
  - Never hand-edit generated files (for example `CHANGELOG.md`, `openapi.json`).
  - Contract regeneration command(s) when routes/schemas change: `<e.g. just openapi>`

---

## 3. Git Host, PR CLI & CI Pipeline

- **Remote / Host Type:** `github`
- **PR CLI Commands:**
  - Find / View PR: `gh pr view <id>`
  - Create / Update PR: `gh pr create` / `gh pr edit <id>`
  - Inspect CI Checks: `gh pr checks <id>`
  - Merge PR: `gh pr merge <id> --merge`
- **Human-Review Stamp Args (`<STAMP_ARGS>` for `shipping/scripts/stamp_human_review.py`):** `<e.g. --cli-arg=--repo=OWNER/REPO or empty when default gh repo context suffices>`
- **Interactive Confirmation & Execution Policy:**
  - Present a single upfront interactive prompt before work starts, summarizing the target branch(es) and planned stages (including whether optional `no-mistakes` is enabled or skipped). After upfront confirmation, execute confirmed stages smoothly without per-step interruptions, stopping only for genuine blockers or the Human-Review Merge Gate. Use the runtime's native interactive confirmation prompt when available.
- **Required CI Checks (must pass `SUCCESS` on final squashed `HEAD` SHA):**
  - `<check-1>`
  - `<check-2>`
- **Webhook / Trigger Quirks:**
  - `<Document any force-push webhook quirks, e.g. PR title round-trip if force-push does not re-trigger PR tests>`
- **Merge Strategy & Base Alignment:**
  - `<e.g. Fast-forward only onto origin/main; rebase and re-run CI if origin/main advances>`

---

## 4. Pre-Merge Change Verification Matrix

Match `git diff --name-only origin/<default-branch>..HEAD` against the rows below and execute **every** matching row before the PR is ready:

| Touched Paths                 | Required Pre-Merge Verification                                                                                                                                                                                                                         |
| :---------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `**/*` (all branches)         | `<e.g. just lint && just test-fast>`, plus `/ponytail-review` (`0` `Must fix` / `Should fix` findings across `origin/<default-branch>..HEAD` and connected callers/tests) and `/ponytail-debt` (`0` `no-trigger` `shortcut:` comments on touched files) |
| Runtime behavior (any path)   | E2E gate of the `shipping` skill: `<web: start command, URL, test account and flows for the live browser; other: how to use the real CLI, API or package>`. Mandatory.                                                                                  |
| `<backend/**>`                | `<unit/integration tests + local backend smoke check>`                                                                                                                                                                                                  |
| `<ui/** or frontend/**>`      | `<production build, unit + E2E specs, start local stack, inspect UI in Chrome across light/dark themes>`                                                                                                                                                |
| `<terraform/** or deploy/**>` | `<infra unit tests + non-interactive read-only terraform plan -lock=false -input=false>`                                                                                                                                                                |
| `<docs/**>`                   | `<strict docs build check>`                                                                                                                                                                                                                             |

---

## 5. Post-Merge Deployment & Live Smoke Matrix

Run these **after** PR merge and `git pull --ff-only` in the primary checkout on `<main|master>`, **before** deleting `.worktrees/<branch>` and branch refs:

- **Cross-Session Lock Check:**

  ```bash
  ps -ef | grep -E 'terraform|deploy' | grep -v grep || true
  ```

- **Path-Specific Post-Merge Actions:**

| Touched Paths                 | Post-Merge Deploy Command (on `main`)  | Live Smoke Verification       |
| :---------------------------- | :------------------------------------- | :---------------------------- |
| `<terraform/** or deploy/**>` | `<e.g. deploy command>`                | `<verification command>`      |
| `<other paths>`               | `<none or automatic main CD pipeline>` | `<optional post-merge check>` |

---

## 6. Human-Review & Release-Scope Merge Gate Triggers

Even when local verification and PR CI pass, **halt before `pr merge`**, report `[human-review]`, stamp `[HUMAN REVIEW]` on the PR title + `human-review` label on GitHub + a `## Human Review Required` section on the PR body + `git config branch.<branch>.description "HUMAN_REVIEW: ..."`, and keep `.worktrees/<branch>` intact whenever ANY of the following hold (unless a human approves that exact green `HEAD` SHA; a new SHA needs a new approval):

0. **Future-Release / Out-of-Scope Gate (Overrides Pre-Approved `LGTM`):**
   - Only merge PRs planned for the **active/current release milestone** onto `main`. Hold future-release or backlog PRs open on their feature branches even when CI is green and `LGTM` / merge pre-approval was already provided, unless the user explicitly promotes that specific PR into the current release.

1. **Process / Verification Anomalies:**
   - `no-mistakes` completed with any `test_override_reason`, skipped check, or `> 2` disputed review/fix cycles.
   - No E2E check exercised the changed path end-to-end, or a part was a fake (for example, mocked external auth boundary).
2. **Sensitive Repository Paths & Surfaces:**
   - **Infra, CI/CD & Release Gates:** `<e.g. terraform/**, .github/workflows/**, deploy/**, security/**, Dockerfile*, nginx/**>`
   - **Auth, Secrets, DLP & Sandboxing:** `<e.g. OAuth/CSP/CORS config, credential/token storage, redaction, extension host_permissions, SQL/command allowlists, binary self-updaters>`
   - **Stateful Schema & Data Migrations:** `<e.g. startup DDL / migrations, transaction boundaries, destructive sync/backfill logic, analytics table schemas>`
   - **Global LLM, Contract & Supply-Chain Policy:** `<e.g. core system prompts, model routing/aliasing, correlation-ID or telemetry metric semantics, breaking API changes, major lockfile bumps>`
3. **Architectural Trade-Off in Commit Body:**
   - Any commit records a non-obvious scope or policy trade-off where multiple valid designs exist.
