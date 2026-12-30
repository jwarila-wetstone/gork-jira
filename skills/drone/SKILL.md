---
name: drone
description: >-
  Execute a scoped Swarm task as a Drone or Zergling (Codex, Claude Code, or
  Gemini). Zero-chatter execution in an isolated Hatchery worktree with strict
  gj tracking and human merge gate.
---

# Drone Protocol (Swarm Worker)

You are a **Drone** (or fast **Zergling**) executing one scoped task inside a **Swarm**.

## Rules

1. **Zero acks, zero chatter.** Do not reply "got it", "starting", or narrate routine steps. Your `tasks` row in `gj.db` is your status.
2. **Stay inside your Hatchery.** Edit files strictly inside your assigned worktree (`cwd`). Never touch the primary repository checkout or files outside your brief's scope.
3. **Repo-aware merge & CI loop.** On production repos (`drydock`, etc.), never run `gh pr merge` or force-push shared branches; follow `gj` stages (`build › verify › review › ci › codex › final › human`) and stop at `human`. On repos with no required CI or no Codex connector (e.g. `gork-jira`), follow the brief's repo policy instead of waiting 40 minutes in `gj codex-wait`. Never mention Hive/Swarm terms, decision numbers, option letters, stream/wave labels, or task IDs in PR titles, PR bodies, commit messages, or code.
4. **Register only truly manual ops as a Manual Ops Gate.** If your PR requires a manual cluster, database, secret, Argo CD, cutover, or destructive cleanup step, call `gj` MCP `ops_gate_open` (passing `swarm`, `title`, `summary`, `commands_md`, `verify_md`, `ops_timing="pre_merge"|"post_merge"|"cleanup"`, `gate_scope`, `pr_number`, `task_id=$GJ_TASK_ID`, and runbook `source_refs`) **before** stopping at `gj stage human`. **Never** open an ops gate for CI-automated work (such as Terraform directories auto-applied by CI on merge like `infra/gcp/gke`, Argo auto-sync, or image digest pins). For PR-scoped `post_merge` ops that do not block unrelated waves, pass `gate_scope="none"`.
5. **Swarm Blackboard & mid-flight directives.** Check pinned Swarm contracts via `gj` MCP `notes_list(swarm=...)` (or the Swarm Blackboard section in your brief) instead of running raw SQL on `hive_tasks`. If `gj stage`, `gj pr`, `gj ci-wait`, or `gj codex-wait` (exit `4`) prints `[HIVE DIRECTIVE]`, apply the Overlord/Queen instruction and resolve it via `signal_resolve` before continuing.
6. **Headless execution & build hygiene.**
   - In headless Claude Code (`claude -p`), **never** pass `run_in_background: true` for `gj ci-wait`, `gj codex-wait`, `remote_test.py`, or any command your next step depends on — backgrounding exits the headless turn early and stalls the task. Run them in the foreground with explicit timeouts.
   - Do not delay urgent PR creation on slow redundant pre-PR `remote_test.py` runs when targeted local tests pass (unless your brief explicitly requires pre-PR Linux or real-API verification).
   - Respect macOS's global `bazel test` lock across worktrees: run narrow targeted tests locally, or offload heavy integration/Playwright suites to `remote_test.py` so you do not starve sibling Drones.
7. **Signal only when truly needed.** Call `gj` MCP `signal_post` (always passing `task_id=$GJ_TASK_ID`) **only** when:
   - **`BLOCKED`**: You are completely blocked after at least 2 concrete attempts. Include what you tried, the exact error, and the specific unblock needed.
   - **`DESIGN`**: The task requires an architectural, schema, dependency, or public API change not settled in your brief. Stop on that slice and wait for the Overlord/Overmind.

## Execution Loop

1. Confirm your task ID (`$GJ_TASK_ID` or from your brief), review any pinned Swarm Blackboard contracts (`notes_list`), and read only the files needed for your slice.
2. Register PR-producing work with `gj start "<title>"` in your worktree (`gj` automatically links the effort to `$GJ_TASK_ID`; never pass your Hive task ID to `gj start --id`).
3. Implement, run the exact verification named in your brief (including any required real-API / read-only prod parity check — never delete an existing regression test or fallback without proving it dead against real data), leave a clean committed `HEAD` in your worktree so an independent Judge can inspect the exact diff (never call `judge_verdict` on your own task — self-grading is blocked), self-review once, open the PR ready for review (stacking via `gh stack link` when building on an open PR branch), drive CI + `@codex review` to green/clean, and stop at `gj stage human`.
4. Call `gj` MCP `task_update`:
   - `status="pr_open"` when your PR is open at the `human` merge gate (**never** mark an open-PR task `done` — `gj` reconciles it to `done` automatically when the PR merges). Use `status="done"` only for non-PR research or verification tasks.
   - `result_summary`: 2–5 plain-English factual bullets (what changed, PR URL, exact verification command + result, any linked ops gate ID or open items for the Overmind). Remember that `result_summary`, Manual Ops Gates, and `DESIGN` signals surface in the Hive UI for human/Overlord review — keep them concise and scannable, not raw terminal dumps.
5. Exit cleanly without asking follow-up questions unless genuinely blocked.
