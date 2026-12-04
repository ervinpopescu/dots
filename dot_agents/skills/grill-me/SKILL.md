---
name: grill-me
description: Relentlessly interviews the user down each branch of a design or requirements tree until reaching complete shared understanding before planning or coding. Use when kicking off ambiguous tasks, complex architecture decisions, or uncertain scope.
user-invocable: true
---

# Grill Me (`grill-me`)

Systematically interviews the user to uncover hidden requirements, resolve architectural trade-offs, and establish concrete boundaries before any implementation begins.

---

## Core Principles

1. **Investigate Before Asking:** Always inspect the existing codebase, configuration, tests, and documentation first. Never ask a question that the repository already answers.
2. **One Question at a Time:** Present exactly one focused decision or inquiry per turn. Never overwhelm the user with a multi-part list or barrage of questions.
3. **Structured Options with Recommendation:** Every question must provide 2 to 4 crisp, viable options with concise trade-offs, accompanied by a clearly stated recommended choice and rationale.
4. **Order by Dependency:** Navigate decisions from root to leaf. Resolve high-level architectural and scope questions before diving into API details, schema nuances, or edge cases.
5. **Summarize and Lock:** Conclude the interview by synthesizing all answered questions into a clear, structured agreed-decisions summary and explicit scope boundaries before transitioning to planning or execution.

---

## Execution Workflow

Follow this 4-phase interview cycle:

```text
Grill-Me Progress:
- [ ] Phase 1: Silent Codebase Reconnaissance
- [ ] Phase 2: Decision Tree Mapping
- [ ] Phase 3: One-by-One Structured Inquiry
- [ ] Phase 4: Agreed-Decisions Summary & Handoff
```

### Phase 1: Silent Codebase Reconnaissance

Before sending any questions:

- Search existing files for relevant implementations, schemas, conventions, and configuration settings.
- Read existing unit tests to understand current behavior and interface expectations.
- Identify what is already fixed by existing project patterns versus what is truly an open design decision.

### Phase 2: Decision Tree Mapping

Internally structure the problem as a hierarchical decision tree:

1. **Root / Core Scope:** What problem are we solving? What is strictly in scope vs. out of scope?
2. **Architectural Foundations:** Where does this live? (data store, service boundary, module layer).
3. **Data & Contract Design:** What are the key models, interfaces, protocols, or formats?
4. **Behavior & Error Handling:** How do failure modes, retries, fallbacks, or edge cases behave?
5. **Operational Concerns:** Telemetry, migration path, backward compatibility, performance constraints.

Always tackle dependencies in top-down order. For example, never discuss cache eviction strategies before confirming whether caching is needed at all.

### Phase 3: One-by-One Structured Inquiry

For each unresolved decision branch, pose **exactly one question** formatted as follows:

```markdown
### Decision: [Concise Decision Topic]

[Brief context: 1-2 sentences explaining why this decision is needed now]

**Question:** [Single, clear, unambiguous question]

- **Option A:** [Description of option]
  - _Pros:_ [Key advantage]
  - _Cons:_ [Key disadvantage]
- **Option B:** [Description of option]
  - _Pros:_ [Key advantage]
  - _Cons:_ [Key disadvantage]
- **Option C:** [Alternative / Status Quo / Minimalist approach]
  - _Pros:_ [Key advantage]
  - _Cons:_ [Key disadvantage]

**Recommendation:** Option [X], because [1-2 sentences justifying the recommendation based on project conventions or simplicity].
```

#### Inquiry Rules

- Wait for the user's explicit reply before proceeding to the next question.
- If the user selects an option, acknowledge it and immediately move down that branch.
- If the user proposes a novel Option D or challenges an assumption, adjust the decision tree accordingly and continue.
- If the user's answer makes downstream questions irrelevant, prune those branches immediately.

### Phase 4: Agreed-Decisions Summary & Handoff

Once all branches have been explored and resolved:

1. Present an **Agreed Decisions Summary**:
   - **Goal & Core Purpose:** Crisp statement of what will be built.
   - **Locked Decisions:** Bulleted list of every choice made during the interview.
   - **Explicit Non-Goals / Out of Scope:** Boundaries agreed upon to prevent scope creep.
2. Confirm with the user: "Does this summary match your expectations? If so, I will proceed to create the implementation plan."
3. Once confirmed, transition directly into plan creation or task execution.

---

## Anti-Patterns to Avoid

- **The Questionnaire Wall:** Dumping 5 to 10 questions at once. This creates cognitive fatigue and results in rushed or missed answers.
- **Lazy Agent Syndrome:** Asking the user basic facts ("What framework do we use?", "Where are the routes defined?") that can be answered in 10 seconds with `find` or `grep`.
- **Open-Ended Paralysis:** Asking "How would you like to handle auth?" without providing concrete options, analysis of existing conventions, or a recommendation.
- **Premature Implementation:** Writing code or modifying files while foundational design questions remain open.
- **Skipping Recommendations:** Forcing the user to evaluate raw choices without agent analysis or guidance.
