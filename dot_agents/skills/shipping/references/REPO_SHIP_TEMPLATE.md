# Repository Shipping & PR Hygiene Playbook Template

> Copy this template to `<repo-root>/SHIPPING.md`, `<repo-root>/.agents/SHIPPING.md`, or `~/.agents/shipping-repos/<repo-name>.md` and fill in the repository-specific commands and rules.

## 1. Repository Layout & Environment

- **Primary checkout:** `<absolute-path-to-repo>` (keep clean on `main`)
- **Worktrees directory:** `<absolute-path-to-repo>/.worktrees/<branch-name>`
- **Base branch:** `main`
- **Required PATH / environment setup:**

  ```bash
  export PATH="$HOME/.local/bin:$HOME/bin:$HOME/.no-mistakes/bin:$PATH"
  ```

- **User-level agent skills:**
  - **no-mistakes (optional):** Mode: `<enabled | disabled | ask>` (default: `ask`). When enabled, verify `no-mistakes` (`check_no_mistakes_version.sh`). When disabled, `/nm-apply-amend` is also skipped. `/incremental-squash` always runs.
  - **ponytail (mandatory):** Verify user-level `DietrichGebert/ponytail` (`ensure_ponytail_skill.sh` -> `~/.agents/skills/ponytail/SKILL.md`, `ponytail-review/SKILL.md`, `ponytail-debt/SKILL.md`), never vendored into `.agents/skills/`.
- **Secrets & `.env` policy:**
  - Never read or copy `.env` into worktrees or commits; source `<primary-checkout>/.env` in subshells only when needed by CLI tools.

## 2. PR & Commit Hygiene Checklist

- **Commit format:** Conventional Commits (`feat`, `fix`, `chore`, `docs`, `test`, `refactor`, `perf`).
- **Commit prose wrapping:** Title <= 50 chars; body wrapped at <= 72 chars explaining non-obvious trade-offs.
- **Forbidden characters & trailers:**
  - No em dashes (`U+2014`) or en dashes (`U+2013`) in commit messages, code, comments, or docs; use plain hyphens (`-`).
  - No `Co-authored-by:` trailers.
- **Forbidden artifacts:**
  - Strip all screenshot files (`*.png`, `*.jpg`, `*.webp`, `.no-mistakes/evidence/`) and screenshot-capturing code before squashing.
  - Never manually edit generated files (e.g. `CHANGELOG.md`, `docs/openapi.json`).
- **Fast local checks:**
  - Lint / pre-commit: `just lint`
  - Fast unit tests: `just test-fast`

## 3. Git Host, PR CLI & CI Pipeline

- **Git Host & PR CLI:** GitHub (`gh`)
- **PR Merge Command:**

  ```bash
  gh pr merge <id> --merge
  ```

- **Human-Review Stamp Args (`<STAMP_ARGS>` for `shipping/scripts/stamp_human_review.py`):** `<e.g. --cli-arg=--repo=OWNER/REPO or empty when default gh repo context suffices>`
- **Interactive confirmation policy:** Confirm target branch(es) and planned stages (including whether optional `no-mistakes` is enabled) once upfront via the runtime's native interactive prompt; after upfront confirmation, execute confirmed stages smoothly without per-step interruptions, stopping only for genuine blockers or the Human-Review Merge Gate.
- **Required CI checks:** `<list-of-required-check-names>`
- **Fast-forward / rebase rule:** Check `git fetch origin main` before merging; if `origin/main` advanced, rebase cleanly, verify `git range-diff`, force-push, and re-verify CI.
- **Webhook / trigger quirks:** `<any repo-specific CI trigger notes>`

## 4. Pre-Merge Change Verification Matrix

Match `git diff --name-only origin/main..HEAD` against the table below and run every applicable check before the PR is ready:

| Touched Paths                                      | Pre-Merge Verification Process                                                                                                                                                                                          |
| :------------------------------------------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `**/*` (all branches)                              | Run lint/pre-commit, `/ponytail-review` (`0` `Must fix` / `Should fix` findings across `origin/main..HEAD` and connected callers/tests), and `/ponytail-debt` (`0` `no-trigger` `shortcut:` comments on touched files). |
| Runtime behavior (any path)                        | E2E gate of the `shipping` skill: `<web: start command, URL, test account and flows for the live browser; other: how to use the real CLI, API or package>`. Mandatory.                                                  |
| `backend/**`                                       | Run affected unit/integration tests; regenerate/check OpenAPI spec if routes/schemas changed; smoke-test local backend if runtime behavior changed.                                                                     |
| `frontend/**` / `ui/**`                            | Compile production targets, run unit tests, and verify UI changes in Chrome or Playwright E2E, fixing any pixel/UI defects.                                                                                             |
| `terraform/**` / `deploy/**`                       | Run `terraform fmt -check` and read-only `terraform plan -lock=false -input=false -no-color` (plus manifest/pipeline infra tests).                                                                                      |
| `scripts/**` / `justfile` / `.github/workflows/**` | Run infra/pipeline tests and script unit tests.                                                                                                                                                                         |

## 5. Post-Merge Deployment & Live Smoke Matrix

Run from `<primary-checkout>` after `git pull --ff-only origin main` and **before** deleting the worktree or branch:

- **Multi-session lock check:** Check `ps -ef | grep -E 'terraform|deploy'` and coordinate with peer sessions before merging or running post-merge deploys.
- **Post-merge deploy commands (by touched path):**
  - `<path-pattern>`: `<deploy-command>`
- **Live end-to-end verification checks:**
  - `<live-verification-commands>`

## 6. Human-Review & Release-Scope Merge Gate Triggers

Push the squashed commit and verify green PR CI, then **halt before `pr merge`** and report `[human-review]`, run `stamp_human_review.py` with `<STAMP_ARGS>` (prefixes `[HUMAN REVIEW]` on the PR title, adds `human-review` label on GitHub, appends `## Human Review Required` in the PR body via `--body-file`, and sets `git config branch.<branch>.description`), and keep `.worktrees/<branch>` intact whenever ANY of these hold and no human approved that exact green `HEAD` SHA:

- **Future-release / out-of-scope (applies even when `LGTM` / merge is pre-approved):** PR targets a future release or backlog rather than the active/current release milestone; hold it open on its branch until the current release cuts or a human explicitly pulls it into the current release.
- `no-mistakes` used `test_override_reason`, skipped a check, or needed `> 2` disputed review/fix cycles; or no E2E check exercised the changed path end-to-end.
- Touched sensitive paths/surfaces: `<e.g. terraform/**, .github/workflows/**, deploy/**, security/**, Dockerfile*, nginx/**, auth/OAuth/CSP/CORS/secrets, extension host_permissions, SQL/command sandboxes, binary self-updaters, startup DDL/migrations, global LLM prompts/model routing/telemetry semantics, major lockfile bumps>`.
- Commit body records a non-obvious scope, trust-boundary, or policy trade-off.
