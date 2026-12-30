# gj — effort tracker for coding agents

A local board for the work your Claude, Codex, and Grok sessions are doing,
so no PR gets forgotten. It has one SQLite file, one Python script (stdlib only), and a
dashboard served on localhost.

## Setup

```sh
./install.sh          # symlinks gj into ~/.local/bin
gj install            # tells Claude, Codex, and Grok to use gj (idempotent)
gj service install    # dashboard always on at http://gj.localhost:7777
```

`gj service install` registers a macOS LaunchAgent (`~/Library/LaunchAgents/co.wetstone.gj.plist`)
that runs `gj serve` at login and restarts it if it exits. It captures your current `PATH`
so the service can find `gh`. Logs go to `~/.local/share/gj/serve.log`. Use
`gj service status` to check on it and `gj service uninstall` to remove it. To run the
dashboard in the foreground instead, use `gj serve --open`.

`gj install` adds a short marked block to `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`,
`~/.grok/AGENTS.md`, and `~/.gemini/config/GEMINI.md`, and registers the `gj mcp` stdio server in
each agent's MCP config (`~/.claude.json`, `~/.codex/config.toml`, `~/.grok/config.toml`,
`~/.gemini/config/mcp_config.json`) so agents can query and store data in `gj.db` directly outside
shell sandboxes. For Codex it also adds `~/.local/share/gj` to `[sandbox_workspace_write]
writable_roots` in `~/.codex/config.toml` and installs `~/.codex/rules/gj.rules` so escalated `gj`
CLI calls auto-approve. `gj install --uninstall` removes everything cleanly.

## How it works

1. **The agent registers its work.** When a task will produce a PR, the agent runs
   `gj start "title" --prompt "<request>"`. gj figures out the rest itself:
   - **Agent and session ID.** Claude reads `$CLAUDE_CODE_SESSION_ID`. Codex reads the
     newest user thread for the cwd in `~/.codex/state_*.sqlite`. Grok matches the parent
     pid in `~/.grok/active_sessions.json`.
   - **Repo and branch.** These come from git in the cwd.
   - **Initial prompt.** If `--prompt` is omitted, gj reads it from the agent's own session logs.

   Running `gj start` again in the same session updates the effort instead of creating a
   duplicate.
2. **The agent links its PR.** After opening a PR, the agent runs `gj pr <url>`, which sets
   the status to `review`.
3. **gj syncs with GitHub.** `gj sync` runs every 10 minutes while the dashboard is up, and
   you can also run it by hand. It pulls PR state, checks, review decision, and
   mergeability through `gh`. It also:
   - **Finds unlinked PRs.** If an agent forgot `gj pr`, it finds PRs created on the
     effort's branch.
   - **Closes finished efforts.** When all of an effort's PRs are merged, the effort is
     marked `done`. If they were all closed unmerged, it is marked `dropped`.
4. **The dashboard shows what needs you.** Efforts with problems are sorted first and marked
   with an orange edge:
   - stale PR (no activity for `GJ_STALE_DAYS`, 3 by default)
   - failing checks
   - merge conflict
   - changes requested
   - approved but not merged
   - blocked
   - no PR and idle

   Each card has:
   - PR links with their status
   - a **Copy** button for the resume command, e.g.
     `cd ~/src/app && claude --resume <id>`, `codex resume <id>`, or `grok --resume <id>`
   - the initial prompt
   - buttons for status, note, and adding a PR
- **Daily** and **Weekly** buttons in the top bar open a summary written by Claude (Opus 5.5):
  an executive summary in prose, what got done, and what is still open. Nothing calls Claude
  until you click. Daily covers the previous workday (Friday through Sunday on a Monday) and
  runs at most once a day; later clicks show that day's copy. Weekly covers the last 7 days
  and runs again whenever you click **Run again**. The calls go through `claude -p` with no
  tools and no settings, so they use your Claude Code login and need no API key.
- **History, for retros.** gj keeps an append-only record of each effort, which
  `gj history` prints:
  - every stage, status, and note change, so time per stage, trips back to `build`, and block
    reasons survive later updates;
  - each Codex round (its findings, with file, line, and priority) and each CI result (the
    failed jobs and how long it waited).

  It also reads the agents' transcripts with plain parsing and no model calls. The dashboard
  service does this every 10 minutes for sessions that have been quiet for 10 minutes, and
  `gj scan` does it on demand. From each transcript it keeps:
  - tokens per effort;
  - tool errors, interrupts, and refused tool calls;
  - what you typed, flagged when it looks like pushback ("no", "don't", "actually", a refused
    tool call with feedback).

  The data stays in the local DB. Claude Code deletes transcripts after 30 days by default, so
  set `"cleanupPeriodDays": 365` in `~/.claude/settings.json` to keep them for digging into
  later.
- **Persistent SQLite memory for coordinating long-running efforts (`gj mcp` / `gj sql`).** `gj.db`
  acts as a shared persistent memory system across sessions, subagents, and agents. Agents can run
  arbitrary SQL to store and query checkpoints, decisions, lessons, incidents, metrics, FTS5 search
  indexes, and views, and join them directly against `gj`'s own tables (`efforts`, `prs`, `events`,
  `usage`, `said`, `summaries`, `scans`). A SQLite authorizer keeps `gj`'s core tables read-only
  while giving agents full DDL/DML freedom on custom tables. `gj mcp` exposes `schema`, `query`
  (read-only), and `sql` over stdio MCP so sandboxed agents (including read-only subagents) don't
  hit filesystem sandbox failures; `gj sql --schema` provides the same discovery from the CLI.

- **Hive multi-agent coordination (Zerg roles).** `gj` coordinates Swarms (1 hands-on Overlord +
  up to 10 Drones/Zerglings), Evolution Chamber design RFCs, hourly/2-hour reports, and headless
  `codex` / `claude` Drone execution in isolated git worktrees:
  - **Spawning split:** `spawn_drone` / `gj spawn` hatches `codex` and `claude` Drones in dedicated
    worktrees (`../<repo>-worktrees/<slug>`) under a detached supervisor, enforcing the 10-supply
    cap and stripping parent session env vars. `gj` never spawns `gemini` (Gemini Overlords use
    Antigravity's native subagents and track them via `task_create`/`task_update`).
  - **No-acks Creep bus:** `hive_signals` enforces `BLOCKED | DESIGN | ESCALATE | META_REDIRECT | QUEEN_FIX`
    at the SQLite schema level — task row updates replace chatter.
  - **Evolution Chamber, Manual Ops Gates & zero-token waits:** Overlords open design RFCs with
    `decision_open` and manual cluster/DB/cutover gates with `ops_gate_open` (also callable by Drones
    for `pre_merge`/`post_merge` PR ops). Active ops gates pin above Evolution Chamber, badge linked
    PRs (`PRE-MERGE OPS` / `POST-MERGE OPS`), trigger macOS notifications, and hard-block `spawn_drone`
    / active task launches per `gate_scope` (`swarm` | `task` | `none`) until the Overmind marks them
    Done, Skips them, or Authorizes the Overlord to verify (`ops_gate_verify`), execute the verified
    snapshot, and record evidence (`ops_gate_complete`).
    Park on `gj decision-wait <id>` or `gj swarm-wait <swarm> --since-rev <rev>` to wake immediately
    when the human replies in the **Hive** tab (`http://gj.localhost:7777/#hive`) or via `gj decide`.
  - **Independent fresh-context Judges:** `spawn_judge` / `gj spawn-judge` hatches a read-only
    `codex` or `claude` Judge in an isolated detached worktree pinned to the subject task's committed
    `HEAD` (withholding the builder's rationale and enforcing anti-rubber-stamp + self-grading guards
    in `judge_verdict`). Pass `--judge-harness` (`judge_harness` in `spawn_drone`) for opt-in
    auto-judging on clean builder exit, or record standalone verdicts via `judge_verdict(task_id=...)`
    from native fresh Gemini subagents. Verdicts wake `gj swarm-wait`, flag stale verdicts when `HEAD`
    advances, and render in the Hive Spawning Pool and Drone Inspector.
  - **Skills:** `gj install` symlinks `skills/{overlord,drone,judge,queen,defiler}` into Claude, Codex,
    and Gemini's global `skills/` directories.

## CLI

```
gj start "title" [--prompt ..] [--epic ..] [--pr URL] [--new]
gj pr URL... [--id N]
gj status active|review|blocked|done|dropped [--note ..] [--id N]
gj note text... [--id N]          gj edit --id N [--title|--epic|--prompt]
gj ls [-a] [-s] [--json]          gj resume N          gj rm N
gj sync [--all]                   gj serve [--port 7777] [--open]
gj service install|uninstall|status [--port 7777] [--open]
gj codex-wait [PR] [--request] [--timeout 40]   # wait for Codex's next review and print it
gj ci-wait [PR] [--timeout 60]                 # wait for required checks; print failures and logs
gj merge-wait [PR] [--timeout 4320]            # watch a PR until it merges or hands off to a human
gj hive [SWARM] [--json]                       # show Swarms, supply, Drones, signals, and decisions
gj spawn --swarm S --title T --spec .. --harness codex|claude [--assignee ..] [--model ..] [--judge-harness codex|claude]
gj spawn-judge TASK_ID --harness codex|claude [--model ..] [--rubric ..] [--base-ref ..] [--head-sha ..] [--keep-worktree]
gj judge-verdict [--judgement-id ID | --task-id ID] --verdict pass|fail|inconclusive --summary TEXT [--evidence TEXT] [--findings JSON] [--checks JSON]
gj judgements [--swarm S] [--task-id N] [--json]
gj resume-drone TASK_ID PROMPT [--model ..]    # continue a finished codex/claude Drone session
gj kill-drone TASK_ID [--reason ..]            # stop a running codex/claude Drone process group
gj decide DECISION_ID STATUS [--reply ..] [--ops-action authorize|complete|skip|discuss]  # Overmind reply
gj ops-verify DECISION_ID --auth-seq SEQ [--json]           # pre-execution hash check & verified snapshot
gj ops-complete DECISION_ID --auth-seq SEQ --evidence TEXT  # complete verified authorized ops gate
gj decision-wait DECISION_ID [--timeout 1440]  # zero-token wait for Overmind decision reply
gj swarm-wait SWARM [--since-rev REV] [--sync-interval 60] [--timeout 120]  # zero-token wait for Drone/PR/signal/decision event
gj hive-note SWARM KEY [BODY|-|--delete]       # pin, update, or clear a Swarm Blackboard contract/fact
gj hive-notes SWARM [--json]                   # list pinned Swarm Blackboard notes
gj hive-inbox [--task-id N] [--json]           # check pending Overlord/Queen directives for a Drone task
gj summary daily|weekly [--digest]   # --digest prints Claude's input without calling it
gj history [--id N]                  # stages, Codex/CI rounds, tokens, and pushback for an effort
gj scan [--force]                    # read transcripts now (--force: even sessions still running)
gj sql [SQL|-] [-f FILE] [-p VAL] [--params JSON] [--format json|jsonl|table|csv|tsv] [--ro] [--schema] [--path]
gj mcp                               # stdio MCP server exposing SQL + Hive coordination tools
```

Commands with no `--id` act on the effort registered by the calling agent session.

Stages are plan › build › verify › review › ci › codex › final › human › merge. A PR opens ready
for review so Codex runs while CI goes green (`ci`), then `codex` handles any findings and CI
goes green again after review commits (`final`). `gj ci-wait` treats `review-gate` `ACTION_REQUIRED`
as human approval needed rather than a CI failure. In `human` the agent runs `gj merge-wait` in
the background. It polls GitHub without using tokens while checks or `review-gate` are pending or
auto-merge is enabled, wakes the agent for feedback, merge conflicts, or failing CI checks, and
exits cleanly to hand off to the user once the PR needs human approval (`review-gate`
`ACTION_REQUIRED` or `REVIEW_REQUIRED`) or is ready to merge with auto-merge off. The board doesn't
count the watch as the agent working. `gj install` writes the full rules.

Statuses are `active`, `review`, `blocked`, `done`, and `dropped`. Epics are free text, and
the dashboard groups efforts by epic.

## Config

| env | default | |
|---|---|---|
| `GJ_DB` | `~/.local/share/gj/gj.db` | database path |
| `GJ_STALE_DAYS` | `3` | days without activity before a PR counts as stale |
| `GJ_PORT` | `7777` | dashboard port |

## Tests

```sh
python3 test_gj.py
```
