---
name: learn
description: Distills recent corrections, overrides, failed attempts, and pivotal fixes into durable Rules (AGENTS.md) or Skills (reusable workflows). Use when capturing lessons from session mistakes or teaching the agent a lasting pattern.
user-invocable: true
---

# Learn (`learn`)

Extracts hard-won lessons from recent session interactions—corrections, overrides, failed attempts, and pivotal fixes—and distills them into durable, minimal, and easily discoverable **Rules** or **Skills**.

---

## Core Principles

1. **Explicit Approval First:** Never mutate agent instructions, repository rules, or skill files without explicit user review and approval. Always present a proposal first.
2. **Classify Accurately:** Distinguish between universal behavioral constraints (**Rules**) and multi-step reusable workflows (**Skills**). Never overload one with the other.
3. **Root Cause Over Symptoms:** Address the underlying misconception, missing context, or missing constraint that permitted the mistake—not just the surface error.
4. **Minimal & Durable:** Write the smallest possible instruction that prevents the failure mode. Avoid narrative prose, conversational padding, or reactive bloat.
5. **Runtime Agnostic:** Formulate rules and skills portably across any standard agent environment (Pi, Claude Code, Codex, Gemini CLI).

---

## Classification: Rule vs. Skill

Before drafting any change, determine the appropriate artifact:

| Attribute    | Rule (`AGENTS.md` / Instructions)             | Skill (`SKILL.md`)                                | Neither (One-Off / Code Fix)                         |
| :----------- | :-------------------------------------------- | :------------------------------------------------ | :--------------------------------------------------- |
| **Purpose**  | Universal behavioral constraint or invariant  | Reusable multi-step workflow or procedure         | Transient bug fix or repository-specific code change |
| **Scope**    | Cross-cutting; applies across many tasks      | Scoped; invoked when executing a specific process | Scoped to a single task or localized file            |
| **Trigger**  | Always active or tied to tool/file triggers   | Explicit task invocation or pattern match         | Single incident, unique environment quirk            |
| **Location** | Repository `AGENTS.md` or global instructions | `~/.agents/skills/<name>/` or repo `skills/`      | Source code, test case, or commit message            |
| **Format**   | Concise directive ("Always X", "Never Y")     | Full workflow with checklist, steps, and examples | Standard code commit or issue comment                |

### Rule Criteria

A lesson belongs as a **Rule** if:

- It defines a universal constraint (for example: "Never push directly to main; use worktrees under `.worktrees/`").
- It prevents a recurring agent failure mode (for example: "Check exit codes after background commands").
- It enforces a project-wide convention or safety policy.

### Skill Criteria

A lesson belongs as a **Skill** if:

- It involves an ordered sequence of 3 or more distinct steps.
- It requires specific checklists, script invocations, or specialized templates.
- It represents a distinct, invocable capability (for example: database migration, systematic debugging, release packaging).

### When Neither Applies

Do NOT create a rule or skill if:

- The issue was a simple syntax error or typo easily caught by standard linters.
- The correction was a unique one-time preference specific to a single commit.
- An existing rule or skill already covers the scenario, but was ignored (the fix is adherence, not more rules).

---

## Execution Workflow

Follow this 5-step process when learning from session events:

```text
Learning Progress:
- [ ] Step 1: Retrospective & Root Cause Analysis
- [ ] Step 2: Classify Target Artifact (Rule vs. Skill vs. Neither)
- [ ] Step 3: Draft Structured Proposal (in tmp/ or inline)
- [ ] Step 4: Solicit Explicit User Approval
- [ ] Step 5: Implement Approved Changes & Verify
```

### Step 1: Retrospective & Root Cause Analysis

Analyze the session history and identify:

1. **The Trigger Event:** What failed? (e.g., user override, test failure loop, broken assumption).
2. **The Agent Misconception:** What did the agent assume or attempt that was incorrect?
3. **The Prevention Gap:** Why was the existing instruction set or skill documentation insufficient to prevent this mistake?

### Step 2: Classify Target Artifact

Apply the classification criteria above:

- **Rule:** Plan an edit to the relevant `AGENTS.md` or system instructions.
- **Skill:** Plan a new skill directory (`skills/<name>/SKILL.md`) or an update to an existing skill.
- **Neither:** Explain why no persistent instruction change is recommended.

### Step 3: Draft Structured Proposal

Create a structured proposal. If complex, write it to `tmp/learning_proposal.md`; if concise, present it directly in chat.

The proposal MUST contain:

- **Context & Incident:** Brief summary of the triggering mistake or correction.
- **Root Cause:** Why the mistake occurred.
- **Proposed Target File:** Exact path of the file to modify or create.
- **Exact Diff / Content:** The exact wording to add or replace.
- **Rationale & Guardrails:** Why this wording is durable, and proof that it does not introduce unintended side effects or contradict existing rules.

#### Example Proposal Format

````markdown
### Learning Proposal

**Incident:** Agent attempted to commit directly to `main` instead of using a dedicated feature branch.
**Root Cause:** Agent lacked explicit instruction on branch management policy for this repository.
**Target File:** `AGENTS.md`
**Classification:** Rule

**Proposed Addition:**

```markdown
- Branch isolation: Always create feature branches in dedicated worktrees under `.worktrees/<branch-name>`. Never commit directly to `main`.
```

**Trade-offs & Rationale:** Single-line addition, high enforcement value, aligns with git safety best practices.
````

### Step 4: Solicit Explicit User Approval

Present the proposal to the user and pause for their response:

- Ask: "Would you like me to apply this rule/skill proposal, modify the wording, or discard it?"
- **CRITICAL:** Do NOT write or edit the target file until the user provides clear consent.

### Step 5: Implement Approved Changes & Verify

Once approved:

1. Apply the edits cleanly using file editing tools.
2. Run formatters and linters (`markdownlint`, `prettier`, pre-commit hooks).
3. If creating a skill, verify valid YAML frontmatter (`name`, `description`).
4. Clean up any temporary proposal files in `tmp/`.
