# Authoring Playbook (`AUTHORING.md`)

> Copy this file to `<repo-root>/AUTHORING.md` (committed), `<repo-root>/.agents/AUTHORING.md` (local/git-excluded), or `~/.agents/authoring-repos/<repo-name>.md` (user-level, outside the repo) and fill in the repository-specific rules read by the `authoring` skill. If omitted, the skill falls back to `SHIPPING.md`, `AGENTS.md`, and `SESSION.md`.

## 1. Repository & Branch Conventions

- **Primary Checkout:** `<absolute-path-or-repo-root>` (must stay clean on `<main|master>`)
- **Worktree Layout:** `.worktrees/<slug>` (`<= 11` lowercase `[a-z0-9_-]` chars so swarm names like `pre-verifier-<slug>` stay `<= 24` chars)
- **Branch Naming:** `<user>/<type>/<release-or-slug>` (e.g. `jdoe/feat/v141-topic`)
- **Default Handoff Mode:** `<stop-at-pr-open | continue-with-shipping>`
- **Branch Tracker / Issue Sync:** `<optional path to BRANCH_TRACKER.md + sync command>`
- **Non-Interactive PATH (optional):** `<toolchain PATH exports if required by non-interactive shells>`

---

## 2. Active Freezes & Hard Guardrails

- **Frozen Paths (ZERO edits permitted):**
  - `<e.g. backend/legacy_app/**/*.py (pure .sql migrations only)>`
- **Read-Only Infra / Deploy Rule:**
  - Never run cloud resource mutations, `terraform apply`, or deploy commands while authoring; read-only `terraform validate` and `terraform plan -lock=false -input=false` only.
- **Dependency & Generated-File Policy:**
  - `<e.g. Avoid new go.mod / package.json dependencies without explicit approval; regenerate sqlc/OpenAPI via repo recipes instead of hand-editing>`

---

## 3. Shared Hot-File Ownership & Merge Order

List files commonly touched by multiple tracks so a swarm can split them cleanly and set the serial merge order:

| Hot File / Surface                | Partitioning Rule                                                                                 |
| :-------------------------------- | :------------------------------------------------------------------------------------------------ |
| `<e.g. ui/public/background.js>`  | Keep separate tracks to disjoint message handlers; land smaller diff first and rebase the second. |
| `<e.g. backend/internal/redact/>` | Coordinate shared option signatures up front; avoid competing refactors in parallel.              |
| `<e.g. schemas/usage_logs.json>`  | Additive columns only; keep views and schemas in sync.                                            |

---

## 4. Verification Matrix Before PR Open

| Touched Paths       | Required Local Verification Before PR Open                                                                        |
| :------------------ | :---------------------------------------------------------------------------------------------------------------- |
| `**/*` (all tracks) | `<e.g. just lint>`, `/ponytail-review` (`0` Must fix / Should fix), `/ponytail-debt` (`0` `no-trigger` shortcuts) |
| Runtime behavior    | E2E gate of the `shipping` skill: `<how to start and use the changed flow locally; web: URL and browser steps>`   |
| `<backend/**>`      | `<e.g. cd backend && go vet ./... && staticcheck ./... && go test -race -count=1 ./...>`                          |
| `<bridge/**>`       | `<e.g. just test-bridge-go && just lint-bridge-go && just check-bridge-goldens && just build-bridge-go>`          |
| `<ui/**>`           | `<e.g. npm run lint && npm test && npx ng build>`                                                                 |
| `<terraform/**>`    | `<e.g. pytest tests/infra/test_infra_terraform.py -q && terraform validate>`                                      |

---

## 5. Native Test-Translation & PR Template

- **Test Parity Policy:** `<e.g. Every ported module must add native table-driven tests covering the retired suite's behavior; avoid raw source-grep tests>`
- **PR Creation Command:** `<e.g. gh pr create --base main ...>`
- **Required PR Body Sections:**
  - Linked issue(s) (`#<id>` or issue tracker URL)
  - Concise architecture & change summary
  - Exact verification commands + pass counts
  - `Not checked:` caveats & any `shortcut:` debt limits
