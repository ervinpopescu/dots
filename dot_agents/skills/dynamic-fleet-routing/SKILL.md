---
name: dynamic-fleet-routing
description: >-
  Dynamically inspect live quota across all five model pools (Claude, Codex,
  Antigravity Gemini, Antigravity Claude/GPT, and Pi Google) and route queued
  tasks to the best healthy provider and model per host and task class. Use
  when dispatching fleet workers, updating scheduled watchdogs, or rebalancing
  threads after quota stops or resets.
---

# Dynamic Fleet Routing

Use live quota signals to assign models to tasks instead of hardcoding model
names or static project queues in scheduled automations.

## 1. Check All Five Pools Before Dispatch

Run `quota-watch --once` and `quota-axi --json` (or your fleet monitor script)
and read every pool's remaining headroom, reset time, and staleness:

| Pool          | Stop Limit                                           | Start / Concurrency Rules                                                              |
| ------------- | ---------------------------------------------------- | -------------------------------------------------------------------------------------- |
| `claude`      | `five_hour <= 30%` or `seven_day <= 40%`             | Max 1 worker; prioritize fixes and pinned threads                                      |
| `codex`       | `five_hour <= 30%` or `weekly <= 30%`                | Max 1 worker; start reviews at `>= 60%` 5h, or `>= 35%` 5h when `< 90` min to 5h reset |
| `agy_gemini`  | `gemini_5h <= 20%` or `gemini_weekly <= 20%`         | Max 2 workers; demote behind `google` if weekly `<= 25%`                               |
| `agy_claude`  | `claude_gpt_5h <= 30%` or `claude_gpt_weekly <= 30%` | Max 1 single-thread worker only; never spawn subagents                                 |
| `google` (Pi) | `pct <= 20%` or recent 429                           | Up to fleet cap; tracks daily spend, requests, and cache hit rate                      |

## 2. Dynamic Priority Rules

1. **Use expiring 5-hour windows first:** if a healthy pool has at least 5
   points above its stop limit and its 5-hour window resets within 90 minutes,
   route eligible work to it before idle quota expires.
2. **Demote tight pools:** if a pool is within 5 points of its stop limit,
   prefer a healthier pool with wider headroom.
3. **Never switch a running worker mid-turn:** when a pool breaches its stop
   limit, steer the running worker to commit, push, and pause cleanly. Switch
   its model with `t3_thread_configure` only after the turn stops.
4. **Respect host capabilities:** inspect `orchestrator_capabilities` per host.
   If a remote host disables native `antigravity` or omits a model from `pi`,
   adapt the provider instance (`pi` for `antigravity/*` and `google/*`,
   `claudeAgent` for Claude models when Pi omits them).

## 3. Task-Class Candidate Order

Classify every queued task before selecting a model:

- **`review` (read-only PR review / re-check):**
  1. `codex` `gpt-6.2-sol` (`reasoningEffort: "high"`)
  2. `pi` `google/gemini-4-neon` (`thinking: "high"`)
  3. `pi` `antigravity/gemini-4-neon` (`thinking: "high"`)
- **`hard_code` (architecture, performance, systems, complex fixes):**
  1. `pi` `antigravity/gemini-4-neon` (`thinking: "high"`)
  2. `pi` `google/gemini-4-neon` (`thinking: "high"`)
  3. `antigravity` or `pi` `claude-opus-5-5` (`medium`, single-thread only)
  4. `claudeAgent` or `pi` `claude-opus-5-6` (`medium`)
  5. `codex` `gpt-6.2-sol` (`reasoningEffort: "medium"`, only if no PR waits for review)
- **`easy_code` (routine fixes, config, docs, small tests):**
  1. `pi` `antigravity/gemini-helium` (`thinking: "high"`)
  2. `pi` `google/gemini-helium` (`thinking: "high"`)
  3. `claudeAgent` or `pi` `claude-sonnet-5-6` (`low`)
  4. `codex` `gpt-6.2-sol` (`reasoningEffort: "low"`, only if no PR waits for review)
- **`audit` (read-only multi-repo audits with subagent fan-out):**
  - Coordinator: `pi` `google/gemini-4-neon` (`medium`) or `pi` `antigravity/gemini-4-neon` (`medium`).
  - Subagents (max 4 concurrent): `pi` `google/gemini-helium` (`high`) or `pi` `antigravity/gemini-helium` (`high`).
  - Never run subagent fan-out on `agy_claude` or low-headroom Claude.
- **`pinned` (user-directed threads or provider-specific benchmarks):**
  - Keep the pinned provider and model; wait for that pool's reset instead of switching.

## 4. Verification

Before dispatching workers or updating scheduled automations:

- Confirm live quota is above stop limits for the selected pool.
- Confirm host concurrency caps and benchmark quiet-host constraints.
- Confirm every model ID and option key matches `orchestrator_capabilities` on the target host.
