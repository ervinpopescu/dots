---
name: session-audit
description: >-
  Audits local agent session transcripts (full corpus or incremental delta of
  new sessions and continuations) across Gemini, Pi, Claude Code, and Codex to
  extract recurring errors, user corrections, drifted skills, and missing
  AGENTS.md or SESSION.md rules. Use when the user asks to audit sessions, mine
  transcripts, run another audit pass, or find recurring agent traps.
user-invocable: true
---

# Cross-Harness Session Audit (`session-audit`)

Scans 100% of matching local agent transcripts (zero sampling) across:

- `~/.gemini/*/brain` (Antigravity brain transcripts)
- `~/.gemini/tmp/*/chats/**/*.{json,jsonl}` and `~/.gemini/tmp/*/logs.json`
  (Gemini CLI chat snapshots and nested subagent logs, replaying `$set`,
  `$patch`, and `$rewindTo` control records and grouping by session ID and
  unique message IDs)
- `~/.t3/userdata/providers/antigravity/*/antigravity-acp/brain`
- `~/.pi/agent/sessions`
- `~/.claude/projects`
- `~/.codex/sessions` and `~/.codex/archived_sessions` (plain `.jsonl` and
  compressed `.jsonl.{gz,zst,bz2,xz}` rollouts)

Filters findings against live instruction files, reconciles alternate exports,
and proposes minimal, durable updates to global rules, skills, and repository
`AGENTS.md` / `SESSION.md` files.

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

   - **Cross-machine SSH scan (staged-file launch):**
     Do not pipe `scan_sessions.py` to `python3 -` over SSH. On Python 3.14
     (`forkserver` on Linux, `spawn` on macOS), worker processes cannot import
     `<stdin>` and fail during `ProcessPoolExecutor` startup. Stage the script
     in a private unique directory (`umask 077 && mktemp -d`) on each remote
     host, write outputs into a unique local run directory (`mktemp -d`), clean
     up remote temp directories on exit or error, and fail closed before
     merging:

     ```bash
     set -euo pipefail
     run_dir="$(mktemp -d)"
     hosts=(host-a host-b)

     for host in "${hosts[@]}"; do
       remote_dir="$(ssh "${host}" 'umask 077 && mktemp -d')"
       if ! (
         scp -q ~/.agents/skills/session-audit/scripts/scan_sessions.py \
           "${host}:${remote_dir}/scan_sessions.py" &&
         ssh "${host}" \
           "umask 077 && python3 '${remote_dir}/scan_sessions.py' --full --host '${host}' --out-dir '${remote_dir}/out' && python3 -c 'import json, sys; r = json.load(open(sys.argv[1])); sys.exit(0 if r.get(\"status\") == \"ok\" and r.get(\"counts\", {}).get(\"failed\", 1) == 0 else 1)' '${remote_dir}/out/host_report.json'" &&
         mkdir -p "${run_dir}/${host}" &&
         scp -rq "${host}:${remote_dir}/out/." "${run_dir}/${host}/"
       ); then
         ssh "${host}" "rm -rf -- '${remote_dir}'" || true
         echo "error: remote scan failed or reported partial_failure on ${host}; aborting before merge" >&2
         exit 1
       fi
       ssh "${host}" "rm -rf -- '${remote_dir}'"
     done
     ```

   - **Merge per-host outputs and guard cross-machine watermarks:**
     Merge collected host directories from `${run_dir}` into one report and
     pass `--expected-hosts` with `--save-watermark` only after review
     completes. The scanner rejects duplicate host reports and refuses to
     update `${XDG_STATE_HOME:-~/.local/state}/session-audit/watermark.json`
     if any host is missing, unreadable, incomplete, or has `failed > 0`:

     ```bash
     python3 ~/.agents/skills/session-audit/scripts/scan_sessions.py \
       --merge-hosts "${run_dir}/host-a" "${run_dir}/host-b" \
       --expected-hosts host-a host-b \
       --out-dir "${run_dir}/merged" \
       --save-watermark
     ```

2. **Inspect extracted outputs** in `<out-dir>`:
   - `summary.txt`: per-host and per-store `discovered`, `read`, `skipped`,
     `failed`, and `reconciled` counts, any host failures, session/step
     coverage per store (`root` vs `subagent`, `new` vs `continuation`),
     most-read skills, top session-deduplicated tool errors, and non-zero
     command failures.
   - `host_report.json`: machine-readable per-host counts, store breakdown,
     errors, and status (`ok` vs `partial_failure`).
   - `root_user_inputs.txt`: candidate human prompts after filtering known
     automation notices. Prioritize corrections, overrides, repeated
     frustrations, and workflow rules.
   - `gotchas_by_project.txt`: assistant root-cause/workaround/trap lines
     grouped by inferred project.
   - `sessions_inventory.json`: machine-readable per-session manifest with
     `host`, `store`, `sid`, and step counts. Alternate exports (Gemini CLI
     multi-snapshot + `logs.json`, active vs archived/compressed Codex
     rollouts, and Claude `remote-control` copies) are reconciled per session.
     Distinct stores can still describe the same activity; check parent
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
