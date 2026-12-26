# Optional `no-mistakes` stage

Read this only when `no-mistakes` is on for this run. It comes after step 1 of
[SKILL.md](../SKILL.md) and before step 2.

## 1. Check the tools

- `no-mistakes` comes from its GitHub releases
  (<https://kunchenguid.github.io/no-mistakes/start-here/installation/>). Never
  copy it into a repository. `no-mistakes init` installs its skill at
  `~/.agents/skills/no-mistakes/SKILL.md`. Make sure that this file exists and
  read it.
- Run `bash SKILLS/shipping/scripts/check_no_mistakes_version.sh`.
  - Exit 1: it is missing, or more than 3 stable releases old. Stop, and tell the
    user to install it or to run `no-mistakes update`.
  - Exit 3: the version could not be checked (offline, API rate limit, output
    that cannot be parsed, or a very old install). Tell the user, and continue
    only if they agree.
- `git config --get alias.nm-apply` must exist and contain `--binary`. Without
  it, one binary file makes `git apply` reject the full patch. If necessary, tell
  the user, then set it:

  ```bash
  git config --global alias.nm-apply '!f() { GIT_PAGER= git diff --binary $(git branch --show-current) no-mistakes/$(git branch --show-current) | git apply; }; f'
  ```

## 2. Run the gate

1. In the worktree, with the toolchain `PATH` from the playbook, look at
   `no-mistakes axi status`. Then start or reattach:

   ```bash
   no-mistakes axi run --yes --wait 90s --verification-plan "<test commands>" --intent "<full user intent and trade-offs>"
   ```

   Always give `--verification-plan` where it is available. Without it, the test
   agent can use 30 minutes to make its own test harness.

2. Reattach with `no-mistakes axi run --yes --wait 90s` until the run ends. Do
   not end your turn while the `ci` step runs with no active command.
3. **Budget: at most 3 runs for each branch and ship.** Each fresh run counts,
   also after a failure, an abort or a transient error. A reattach does not
   count. Count with `no-mistakes axi status` or `no-mistakes runs` before each
   new run. When the budget is used, stop and give the user each run id, the step
   that failed, and the error.
4. At `fix_review` or `awaiting_approval`, apply the code rules of the
   `authoring` skill to each fix, and respond with
   `no-mistakes axi respond --action fix --findings <ids> --instructions "..."`.
   Ask the user about an `ask-user` finding or an architectural trade-off.
5. At `checks-passed` (or `passed-with-override` after an approved exception), do
   **not** run `no-mistakes axi sync`. The next part needs
   `no-mistakes/<branch>` as it is.
6. Write down each anomaly for the human-review gate: a `test_override_reason`, a
   skipped check, or more than 2 disputed fix cycles.

## 3. Take the useful changes

1. Fetch `origin` and `no-mistakes`. If `BASE` moved ahead of the branch or of
   `no-mistakes/<branch>`, align both first. Then `git nm-apply` applies only the
   changes of this branch, and it loses no fix and copies no upstream commit.
2. Run `/nm-apply-amend` (`SKILLS/nm-apply-amend/SKILL.md`). Look at
   `git diff <branch> no-mistakes/<branch>` and take the good fixes. Remove all
   screenshots and screenshot code. Remove wrappers, options and abstractions
   that nobody asked for. Keep real edge-case fixes, trust-boundary checks, and
   tests that fail when the code is broken.
3. Continue with step 2 of [SKILL.md](../SKILL.md).
