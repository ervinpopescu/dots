---
name: dynamic-fleet-routing
description: >-
  Route queued fleet tasks across quota pools using live `fleet-monitor.py`
  output instead of hardcoded model assignments. Use when dispatching fleet
  workers, updating scheduled watchdogs, or rebalancing threads after quota
  stops or resets.
---

# Dynamic Fleet Routing

Use `fleet-monitor.py` as the single source of truth for pool health, model
order, and concurrency limits.

1. Run `fleet-monitor.py` and parse its JSON output.
2. Check `stopLimitBreaches` first. Do not switch a running worker mid-turn;
   ask it to commit, push, and stop cleanly, then change its model after the
   turn ends.
3. For each queued task, pick the first eligible entry from
   `routing[host][task_class]`. Respect `max_concurrent` in each entry,
   `single_thread_only`, and `only_if_no_reviews_waiting`.
4. Confirm each selected model ID and option key matches
   `orchestrator_capabilities` on the target host. Keep pinned threads on
   their assigned provider and wait for reset instead of switching.
5. If `fleet-monitor.py` is not installed or fails, run `quota-watch --once`
   (or `quota-axi`) and apply the stop limits, concurrency caps, and model
   tiers in `AGENTS.md` ("Runtime & Quota").
