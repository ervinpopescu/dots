---
name: selective-amend
description: "Selectively applies and amends working-tree, staged, or cross-ref file and hunk changes into earlier feature-branch commits in a dedicated .worktrees/<branch> worktree using --fixup / --fixup=amend: and --autosquash rebase. Enforces Conventional Commits, SSH signing as ervinpopescu <ervin.popescu10@gmail.com>, <= 72 char lines, plain ASCII hyphens, and zero tree drift."
user-invocable: true
---

# Selective Amend (`selective-amend`)

Selectively applies working-tree, staged, or cross-ref changes (whole files or individual hunks) and folds them into the owning earlier commits on the active feature branch via `--fixup` / `--fixup=amend:` and `--autosquash` rebase, preserving Conventional Commits, SSH signatures, strict formatting, and zero tree drift.

---

## Core Principles

1. **Worktree & Feature-Branch Scope Only:** Operate inside a dedicated `.worktrees/<branch>` worktree on an active feature branch. Never rewrite `main` or `master`, and never modify commits at or before `$BASE_COMMIT`.
2. **Zero Tree Drift:** Always snapshot pre-amend `HEAD` as `$BACKUP_REF` AND capture `$EXPECTED_TREE` of the exact post-selection tree before creating fixup commits or rebasing, using a temporary `GIT_INDEX_FILE` with `git write-tree` so the live index is never disturbed. Verify `git diff "$EXPECTED_TREE" HEAD` is empty afterward.
3. **Selective File & Hunk Attribution:** Supports both already-modified working-tree/staged changes and selectively pulling specific files or hunks from another ref, commit, or branch via `git checkout <ref> -- <paths>`, `git checkout -p`, or `git diff --binary ... | git apply`.
4. **Atomic History & No In-Scope Fixup Commits:** Fold `fix`, `docs`, `style`, `test`, `chore`, and `refactor` changes directly into the earlier branch commit that owns them (matching `incremental-squash` Core Principle 5). Never leave trailing `fixup!`, `squash!`, or `amend!` commits, and never leave in-scope cleanup commits separate from the feature commit they belong to.
5. **Strict Project Commit Hygiene:** Every commit in `$BASE_COMMIT..HEAD` must satisfy all of the following rules:
   - Semantic Conventional Commit (`feat`, `fix`, `chore`, `docs`, `test`, `refactor`, `perf`, `ci`, `build`, `style`, `revert`, optional scope, no leftover `fixup!`, `squash!`, or `amend!` prefix).
   - Authored AND committed by `ervinpopescu <ervin.popescu10@gmail.com>` (never corporate emails).
   - Signed with SSH key (`commit.gpgsign=true`, `gpg.format=ssh`, `user.signingkey=~/.ssh/id_ed25519.pub`, verified `%G? = G`).
   - Every line (subject AND body) at most `72` characters; body explains non-obvious trade-offs.
   - Plain ASCII hyphens (`-`) only; zero Unicode em dashes or en dashes.
   - Zero `Co-authored-by:` trailers.
   - Never pass `--no-verify`.
6. **Bisectability:** Every intermediate commit in `$BASE_COMMIT..HEAD` must remain self-consistent and pass its relevant tests and checks.

---

## Execution Workflow

Copy this checklist and track progress:

```text
Selective Amend Progress:
- [ ] Step 1: Pre-flight safety, worktree/identity/signing check, base detection, and backup ref
- [ ] Step 2: Selectively apply changes (optional), plan attribution, and capture $EXPECTED_TREE
- [ ] Step 3: Selectively stage and create signed fixup/amend commits
- [ ] Step 4: Run non-interactive autosquash rebase with re-signing
- [ ] Step 5: Verify zero tree drift, run verify-commit-hygiene.sh, run tests, and clean up backup ref
```

### Step 1: Pre-Flight Safety, Worktree/Identity/Signing Check, Base Detection & Backup Ref

#### 1. Verify Worktree and Feature Branch (Never Run on `main` or `master`)

```bash
WORKTREE_ROOT=$(git rev-parse --show-toplevel)
CURRENT_BRANCH=$(git branch --show-current)

if [ -z "$CURRENT_BRANCH" ] || [ "$CURRENT_BRANCH" = "main" ] || [ "$CURRENT_BRANCH" = "master" ]; then
  echo "Error: Must be on a named feature branch, not '${CURRENT_BRANCH:-detached HEAD}'."
  exit 1
fi

case "$WORKTREE_ROOT" in
  */.worktrees/*) ;;
  *)
    echo "Warning: $WORKTREE_ROOT is outside .worktrees/<branch>; confirm before rewriting history."
    ;;
esac
```

#### 2. Verify Git Identity and SSH Signing Configuration

```bash
git config --get user.name
git config --get user.email
git config --get commit.gpgsign
git config --get gpg.format
git config --get user.signingkey
git config --get gpg.ssh.allowedSignersFile

test -f "$HOME/.ssh/id_ed25519.pub"
test -f "$(git config --path --get gpg.ssh.allowedSignersFile)"
```

Confirm `user.name` is `ervinpopescu`, `user.email` is `ervin.popescu10@gmail.com`, `commit.gpgsign` is `true`, `gpg.format` is `ssh`, and both the public key and `allowed_signers` file exist so `%G?` resolves to `G`.

#### 3. Detect Base Commit and Create Backup Ref

```bash
BASE_COMMIT=$(git merge-base origin/main HEAD 2>/dev/null || git merge-base main HEAD)
git log --oneline "$BASE_COMMIT..HEAD"

BACKUP_REF="backup/${CURRENT_BRANCH}-selective-amend-$(date +%s)"
git branch "$BACKUP_REF" HEAD
echo "Created backup ref: $BACKUP_REF"
```

#### 4. Handle Unrelated Dirty Changes Cleanly

Inspect `git status --porcelain` before modifying history:

- If all modified/untracked files belong to this selective-amend pass, leave them in place and proceed to Step 2.
- If unrelated dirty changes exist in the working tree or index that must NOT be folded into `$BASE_COMMIT..HEAD`, stash only those unrelated paths before capturing `$EXPECTED_TREE` and rebasing, and pop them only after Step 5 tree-drift verification passes:

```bash
git status --short
# Optional: isolate unrelated dirty files before Step 2
# git stash push -u -m "selective-amend-unrelated" -- path/to/unrelated_a path/to/unrelated_b
```

---

### Step 2: Selectively Apply Changes (Optional), Plan Commit Attribution & Capture `$EXPECTED_TREE`

#### 1. Selectively Pull Files or Hunks from Another Ref (Optional)

Skip this sub-step if all target changes are already in the working tree or index. When pulling selective files or hunks from another commit, branch, or tracking ref (`$SOURCE_REF`):

```bash
# Apply whole files from another ref without switching branches:
git checkout "$SOURCE_REF" -- path/to/file1 path/to/file2

# Apply interactive hunks from another ref:
git checkout -p "$SOURCE_REF" -- path/to/shared_file

# Apply a filtered diff range (including binary files) without touching unrelated paths:
git diff --binary "${SOURCE_BASE}..${SOURCE_REF}" -- path/to/file1 path/to/file2 | git apply
```

#### 2. Inspect Branch History and Map Changes to Target Commits

Examine the pending working-tree/staged changes alongside `$BASE_COMMIT..HEAD`:

```bash
git status --short
git log --format="%h %s" "$BASE_COMMIT..HEAD"
```

For each modified, staged, or newly added file, check which commits in `$BASE_COMMIT..HEAD` touched it:

```bash
git log "$BASE_COMMIT..HEAD" --format="%h %s" -- "$FILE"
git log -p "$BASE_COMMIT..HEAD" -- "$FILE"
```

Choose the right fixup mode for each target commit `$TARGET_SHA`:

- **`--fixup="$TARGET_SHA"`:** Folds the staged diff into `$TARGET_SHA` and keeps `$TARGET_SHA`'s existing commit message. Use this when the existing subject and body already cover the added change and satisfy all hygiene rules.
- **`--fixup=amend:"$TARGET_SHA"`:** Folds the staged diff into `$TARGET_SHA` AND replaces `$TARGET_SHA`'s commit message. Use this when the folded change expands the scope described in the message or when `$TARGET_SHA`'s existing message needs line-length, hyphen, or Conventional Commit fixes.
- **`--fixup=reword:"$TARGET_SHA"`:** Updates `$TARGET_SHA`'s commit message with no diff change. Use this when an earlier commit in `$BASE_COMMIT..HEAD` only needs message hygiene fixes.

#### 3. Capture `$EXPECTED_TREE` via Temporary `GIT_INDEX_FILE`

Before creating any fixup commits or running rebase, record the exact tree hash of the current working tree (post-selection, with any unrelated dirty files already stashed) without modifying the live `.git/index`:

```bash
mkdir -p tmp && TMP_INDEX=$(mktemp tmp/selective-amend-index.XXXXXX)
trap 'rm -f "$TMP_INDEX"' EXIT
cp "$(git rev-parse --git-path index)" "$TMP_INDEX"
GIT_INDEX_FILE="$TMP_INDEX" git add -A
EXPECTED_TREE=$(GIT_INDEX_FILE="$TMP_INDEX" git write-tree)
rm -f "$TMP_INDEX"
trap - EXIT
echo "Captured EXPECTED_TREE: $EXPECTED_TREE"
```

---

### Step 3: Selectively Stage & Create Signed Fixup/Amend Commits

Reset the live staging index so each fixup/amend commit receives only its attributed files or hunks:

```bash
git reset
```

#### 1. Stage Target Files or Hunks

```bash
# Stage whole files attributed to the same target commit:
git add -- path/to/file1 path/to/file2

# Or stage specific hunks when one file spans multiple commits:
git add -p -- path/to/shared_file
```

#### 2. Create Signed Fixup or Amend Commits

Always pass explicit author, committer, and signing config, and never pass `--no-verify`.

For `--fixup=<sha>` (keep target commit message):

```bash
git -c user.name="ervinpopescu" \
  -c user.email="ervin.popescu10@gmail.com" \
  -c commit.gpgsign=true \
  commit --fixup="$TARGET_SHA" -S
```

For `--fixup=amend:<sha>` (fold diff and rewrite target commit message):

Note that `git commit --fixup=amend:<sha>` rejects `-m` and `-F`. Edit the message in `$EDITOR` (keeping the first `amend! <original subject>` line intact and writing the replacement Conventional Commit message below the blank line), or supply `GIT_EDITOR` non-interactively while preserving line 1:

```bash
# Keep line 1 ("amend! <original subject>") so --autosquash matches $TARGET_SHA,
# and replace lines 3+ with the new <= 72 char Conventional Commit message.
mkdir -p tmp && NEW_MSG_FILE=$(mktemp tmp/selective-amend-msg.XXXXXX)
cat <<'EOF' >"$NEW_MSG_FILE"
feat(nix): configure zsh and wrapper completions

Install Nix wrapper completions for zsh, bash, and fish. Keep shell
init idempotent across Linux and macOS profiles.
EOF

GIT_EDITOR="python3 -c 'import sys; p=sys.argv[1]; head=open(p).read().splitlines()[0]; body=open(\"$NEW_MSG_FILE\").read(); open(p, \"w\").write(head + \"\\n\\n\" + body)'" \
  git -c user.name="ervinpopescu" \
      -c user.email="ervin.popescu10@gmail.com" \
      -c commit.gpgsign=true \
      commit --fixup=amend:"$TARGET_SHA" -S
rm -f "$NEW_MSG_FILE"
```

Conventional Commit message rules and examples (all lines `<= 72` chars, plain ASCII `-` hyphens only, zero `Co-authored-by:` trailers):

```text
fix(macbook): enable Touch ID sudo via pam_reattach

Preserve Touch ID authentication inside tmux sessions by adding
pam_reattach ahead of pam_tid in the nix-darwin PAM configuration.
```

```text
test(hygiene): cover SSH signature and line-length checks

Verify that unsigned commits, corporate emails, lines over 72 chars,
and Unicode em/en dashes fail verify-commit-hygiene.sh.
```

#### 3. Confirm Clean Working Tree Before Rebase

Repeat Step 3.1 and Step 3.2 until every intended file and hunk is committed. Verify nothing remains unstaged or untracked before starting the rebase:

```bash
git status --porcelain
```

---

### Step 4: Non-Interactive Autosquash Rebase with Re-Signing

Run the autosquash rebase from `$BASE_COMMIT` with explicit identity and `-S` re-signing. Include `GIT_EDITOR=true` when `--fixup=amend:` or `--fixup=reword:` commits already carry their pre-formatted final message:

```bash
GIT_SEQUENCE_EDITOR=true GIT_EDITOR=true \
  git -c user.name="ervinpopescu" \
      -c user.email="ervin.popescu10@gmail.com" \
      -c commit.gpgsign=true \
      rebase -i --autosquash -S "$BASE_COMMIT"
```

> **Tip:** `-c user.name=... -c user.email=...` sets the committer during rebase,
> so if `verify-commit-hygiene.sh` flags an earlier commit with a mismatched author
> (e.g. a non-standard or corporate author), fix it with `--exec 'git commit --amend --reset-author --no-edit -S'` (or `--amend --reset-author` during edit).

#### Conflict Resolution

If a conflict occurs during rebase:

1. Inspect conflicted files with `git status --short`.
2. Resolve each file cleanly without dropping earlier work or adding unrelated edits.
3. Stage and continue with explicit identity and SSH signing:

```bash
git add -- path/to/resolved_file
GIT_EDITOR=true \
  git -c user.name="ervinpopescu" \
      -c user.email="ervin.popescu10@gmail.com" \
      -c commit.gpgsign=true \
      rebase --continue
```

#### Abort and Recovery

If anything goes wrong during rebase, abort and restore `$BACKUP_REF`:

```bash
git rebase --abort
git reset --hard "$BACKUP_REF"
```

---

### Step 5: Verification Loop (Zero Tree Drift, Hygiene Script & Tests)

#### 1. Verify Zero Tree Drift and Clean State

```bash
# Must produce empty output:
git diff "$EXPECTED_TREE" HEAD

# Must be clean before restoring any unrelated stash:
git status --porcelain
```

If `git diff "$EXPECTED_TREE" HEAD` is non-empty, inspect `git diff --stat "$EXPECTED_TREE" HEAD` and fold any missing or altered diff via another `--fixup` + `--autosquash` pass (or recover via `$BACKUP_REF`).

If unrelated dirty files were stashed in Step 1, restore them only AFTER `git diff "$EXPECTED_TREE" HEAD` is confirmed empty:

```bash
# Only if Step 1 created a selective-amend-unrelated stash:
# git stash pop
```

#### 2. Run the Commit Hygiene Verification Script

```bash
bash ~/.agents/skills/selective-amend/scripts/verify-commit-hygiene.sh "$BASE_COMMIT" "$EXPECTED_TREE"
```

Confirm every commit in `$BASE_COMMIT..HEAD` reports `PASS`, valid SSH signature `%G? = G`, author/committer `ervinpopescu <ervin.popescu10@gmail.com>`, Conventional Commit subject, lines `<= 72` chars, zero em/en dashes, zero `Co-authored-by:` trailers, and zero tree drift against `$EXPECTED_TREE`.

#### 3. Run Relevant Repository Tests and Hygiene Checks

Run the checks relevant to the touched files (for example):

```bash
pytest
[ -f tests/check_public_hygiene.py ] && python3 tests/check_public_hygiene.py
nix flake check --impure --all-systems --no-build
pre-commit run --all-files
```

#### 4. Remove Temporary Backup Ref

Delete `$BACKUP_REF` only after all verification checks pass:

```bash
git branch -D "$BACKUP_REF"
```
