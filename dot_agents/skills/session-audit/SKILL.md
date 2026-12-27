---
name: session-audit
description: >-
  Audits local agent session transcripts (full corpus or incremental delta of
  new sessions and continuations) across Gemini, Pi, and Claude Code to
  extract recurring errors, user corrections, drifted skills, and missing
  AGENTS.md or SESSION.md rules. Use when the user asks to audit sessions, mine
  transcripts, run another audit pass, or find recurring agent traps.
user-invocable: true
---

# Cross-Harness Session Audit (`session-audit`)

Scans 100% of matching local agent transcripts (zero sampling) across
`~/.gemini/*/brain`, `~/.t3/userdata/providers/antigravity/*/antigravity-acp/brain`,
`~/.pi/agent/sessions`, `~/.claude/projects`, and `~/.codex/sessions`, filters
findings against live instruction files, and proposes minimal, durable updates
to global rules, skills, and repository `AGENTS.md` / `SESSION.md` files.

## Workflow

1. **Run the scanner** (`scripts/scan_sessions.py`, Python 3 stdlib only):
   - **Incremental pass** (new sessions + post-cutoff steps of continued
     sessions since the saved watermark):

     ```bash
     python3 ~/.agents/skills/session-audit/scripts/scan_sessions.py \
       --since auto \
       --out-dir <scratch-or-tmp-dir>
     ```

   - **Full-corpus pass** (or explicit cutoff):

     ```bash
     python3 ~/.agents/skills/session-audit/scripts/scan_sessions.py \
       --full \
       --out-dir <scratch-or-tmp-dir>
     # or: --since 2026-12-12T10:00:00Z
     ```

   - Pass `--save-watermark` only after an audit pass completes cleanly
     (updates `${XDG_STATE_HOME:-~/.local/state}/session-audit/watermark.json`).

2. **Inspect extracted outputs** in `<out-dir>`:
   - `summary.txt`: session/step coverage per store (`root` vs `subagent`,
     `new` vs `continuation`), most-read skills, top session-deduplicated tool
     errors, and non-zero command failures.
   - `root_user_inputs.txt`: candidate human prompts after filtering known
     automation notices. Prioritize corrections, overrides, repeated frustrations,
     and workflow rules.
   - `gotchas_by_project.txt`: assistant root-cause/workaround/trap lines
     grouped by inferred project.
   - `sessions_inventory.json`: machine-readable per-file manifest. Claude
     remote-control copies omit events with matching primary UUIDs. Distinct
     files can still describe the same activity across stores. Check parent
     sessions before treating repeated child errors as independent incidents.

3. **Verify root causes before reporting:**
   - Drill into raw transcripts for top error clusters rather than guessing
     from truncated lines (for example, distinguish host PATH/env issues from
     code bugs).
   - Inspect live hooks, scripts, `AGENTS.md`, `GEMINI.md`, `SESSION.md`, and
     `SKILL.md` files on disk so already-fixed issues and already-documented
     rules are excluded.
   - Check for skill drift between canonical source repos and
     `~/.agents/skills/`, and for active repos missing `AGENTS.md` /
     `GEMINI.md` symlinks.

4. **Present a concise, deduplicated audit report & solicit approval:**
   - Group net-new findings into **(1) Global Rules**, **(2) Skills Sync &
     Updates**, and **(3) Repo-Level `AGENTS.md` / `SESSION.md`**.
   - Never mutate files before user approval. Surface apply choices via the
     runtime's interactive question tool.

5. **Apply approved changes safely:**
   - Edit git repositories in dedicated worktrees under `.worktrees/<branch>`
     (never hand-edit Nix/Home-Manager-rendered `$HOME` files; update the
     dotfiles repo and preview with `just plan` / `hm-plan`).
   - Run each repo's tests, linters, and public-hygiene checks before
     committing/pushing/opening PRs, then save the new audit watermark.
