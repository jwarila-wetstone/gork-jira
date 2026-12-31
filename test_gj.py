import importlib.machinery
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).parent
os.environ["GJ_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
gj = importlib.machinery.SourceFileLoader("gj", str(HERE / "gj")).load_module()


def effort(**kw):
    e = dict(id=1, status="review", prs=[], updated_at=time.time(), agent="claude",
             session_id="abc", cwd="/tmp/x y")
    e.update(kw)
    return e


def pr(**kw):
    p = dict(number=7, state="OPEN", checks="pass", mergeable="MERGEABLE", review="",
             draft=0, pr_updated_at=time.time())
    p.update(kw)
    return p


class Flags(unittest.TestCase):
    def test_quiet_when_healthy(self):
        self.assertEqual(gj.flags(effort(prs=[pr()])), [])

    def test_stale_pr(self):
        f = gj.flags(effort(prs=[pr(pr_updated_at=time.time() - 5 * 86400)]))
        self.assertEqual(f, ["#7 stale 5d"])

    def test_problems(self):
        f = gj.flags(effort(prs=[pr(checks="fail", mergeable="CONFLICTING",
                                    review="CHANGES_REQUESTED")]))
        self.assertEqual(f, ["#7 checks failing", "#7 merge conflict", "#7 changes requested"])

    def test_approved(self):
        self.assertEqual(gj.flags(effort(prs=[pr(review="APPROVED")])), ["#7 approved - merge it"])

    def test_idle_without_pr(self):
        f = gj.flags(effort(status="active", updated_at=time.time() - 4 * 86400))
        self.assertEqual(f, ["no PR, idle 4d"])

    def test_closed_is_quiet(self):
        self.assertEqual(gj.flags(effort(status="done", prs=[pr(checks="fail")])), [])


class Misc(unittest.TestCase):
    def test_rollup(self):
        self.assertEqual(gj.rollup([{"conclusion": "SUCCESS"}, {"status": "IN_PROGRESS"}]), "pending")
        self.assertEqual(gj.rollup([{"conclusion": "SUCCESS"}, {"conclusion": "FAILURE"}]), "fail")
        self.assertEqual(gj.rollup([{"state": "SUCCESS"}]), "pass")
        self.assertEqual(gj.rollup([]), "")
        gate_req = {"name": "review-gate", "conclusion": "ACTION_REQUIRED"}
        self.assertEqual(gj.rollup([{"name": "build", "conclusion": "SUCCESS"}, gate_req]), "pass")
        self.assertEqual(gj.rollup([gate_req]), "")
        self.assertEqual(gj.rollup([{"name": "build", "conclusion": "SUCCESS"},
                                    {"name": "review-gate", "status": "IN_PROGRESS"}]), "pending")
        self.assertEqual(gj.rollup([{"name": "other-check", "conclusion": "ACTION_REQUIRED"}]), "fail")
        # superseded cancelled run in statusCheckRollup (e.g. review-gate's concurrency-cancelled gate job)
        self.assertEqual(gj.rollup([
            {"workflowName": "review-gate", "name": "gate", "startedAt": "2026-12-08T18:07:40Z",
             "conclusion": "CANCELLED"},
            {"workflowName": "review-gate", "name": "gate", "startedAt": "2026-12-08T18:07:54Z",
             "conclusion": "SUCCESS"},
            gate_req,
        ]), "pass")
        # older success superseded by newer failure still fails
        self.assertEqual(gj.rollup([
            {"workflowName": "CI", "name": "build", "startedAt": "2026-12-08T18:08:00Z", "conclusion": "FAILURE"},
            {"workflowName": "CI", "name": "build", "startedAt": "2026-12-08T18:07:00Z", "conclusion": "SUCCESS"},
        ]), "fail")
        # queued rerun with GraphQL zero-timestamp supersedes older failed run
        self.assertEqual(gj.rollup([
            {"workflowName": "CI", "name": "build", "startedAt": "2026-12-08T18:07:00Z",
             "status": "COMPLETED", "conclusion": "FAILURE"},
            {"workflowName": "CI", "name": "build", "startedAt": "0001-01-01T00:00:00Z",
             "status": "QUEUED", "conclusion": ""},
        ]), "pending")

    def test_pr_review_decision(self):
        gate_req = {"name": "review-gate", "conclusion": "ACTION_REQUIRED", "startedAt": "2026-12-08T18:00:00Z"}
        gate_ok = {"name": "review-gate", "conclusion": "SUCCESS", "startedAt": "2026-12-08T18:05:00Z"}
        self.assertEqual(gj.pr_review_decision({"reviewDecision": "APPROVED", "statusCheckRollup": [gate_req]}),
                         "APPROVED")
        self.assertEqual(gj.pr_review_decision({"reviewDecision": "", "statusCheckRollup": [gate_req]}),
                         "REVIEW_REQUIRED")
        self.assertEqual(gj.pr_review_decision({"reviewDecision": "", "statusCheckRollup": [gate_ok]}), "")
        self.assertEqual(gj.pr_review_decision({"reviewDecision": "", "statusCheckRollup": [gate_req, gate_ok]}), "")

    def test_resume_cmds(self):
        self.assertEqual(gj.resume_cmd(effort()), "cd '/tmp/x y' && claude --resume abc")
        self.assertEqual(gj.resume_cmd(effort(agent="codex")), "cd '/tmp/x y' && codex resume abc")
        self.assertEqual(gj.resume_cmd(effort(agent="grok", session_id="")),
                         "cd '/tmp/x y' && grok --continue")
        self.assertEqual(gj.resume_cmd(effort(agent="gemini")), "conversation://abc")

    def test_auto_close(self):
        conn = gj.db()
        t = time.time()
        eid = conn.execute("INSERT INTO efforts(title, status, created_at, updated_at) "
                           "VALUES ('x', 'review', ?, ?)", (t, t)).lastrowid
        gj.add_pr(conn, eid, "https://github.com/a/b/pull/1")
        gj.add_pr(conn, eid, "https://github.com/a/b/pull/2/files")
        conn.execute("UPDATE prs SET state = 'MERGED' WHERE number = 1")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE number = 2")
        self.assertEqual(gj.auto_close(conn), [])
        conn.execute("UPDATE prs SET state = 'CLOSED' WHERE number = 2")
        self.assertEqual(gj.auto_close(conn), [(eid, "done")])
        # blocked before the merge: the merge resolved it; blocked after: follow-up work, keep
        conn.execute("UPDATE efforts SET status = 'blocked', updated_at = 100 WHERE id = ?", (eid,))
        conn.execute("UPDATE prs SET pr_updated_at = 200 WHERE effort_id = ?", (eid,))
        self.assertEqual(gj.auto_close(conn), [(eid, "done")])
        conn.execute("UPDATE efforts SET status = 'blocked', updated_at = 300 WHERE id = ?", (eid,))
        self.assertEqual(gj.auto_close(conn), [])
        conn.execute("UPDATE efforts SET updated_at = 100 WHERE id = ?", (eid,))
        conn.execute("UPDATE prs SET state = 'CLOSED' WHERE effort_id = ?", (eid,))
        self.assertEqual(gj.auto_close(conn), [])   # blocked + closed unmerged: not dropped

    def test_install_idempotent(self):
        d = Path(tempfile.mkdtemp())
        f = d / "AGENTS.md"
        f.write_text("# mine\n")
        mcp = d / "claude.json"
        prev_t, prev_m = gj.TARGETS["claude"], gj.MCP_TARGETS["claude"]
        gj.TARGETS["claude"], gj.MCP_TARGETS["claude"] = f, mcp
        try:
            args = type("A", (), {"agents": ["claude"], "uninstall": False})
            gj.cmd_install(args)
            gj.cmd_install(args)
            self.assertEqual(f.read_text().count(gj.MARK_BEGIN), 1)
            self.assertIn("gj", json.loads(mcp.read_text())["mcpServers"])
            args.uninstall = True
            gj.cmd_install(args)
            self.assertEqual(f.read_text(), "# mine\n")
            self.assertNotIn("gj", json.loads(mcp.read_text())["mcpServers"])
        finally:
            gj.TARGETS["claude"], gj.MCP_TARGETS["claude"] = prev_t, prev_m

    def test_instructions_review_threads(self):
        text = " ".join(gj.INSTRUCTIONS.split())
        self.assertIn("Resolve **all** Codex review threads", text)
        self.assertIn("resolveReviewThread", text)
        self.assertIn('"wontfix"', text)
        self.assertIn("Do **not** resolve human-posted threads", text)

    def test_service_plist(self):
        import plistlib
        p = plistlib.loads(gj.service_plist(8080, script="/x/gj", python="/usr/bin/python3",
                                            path="/opt/homebrew/bin:/usr/bin"))
        self.assertEqual(p["ProgramArguments"],
                         ["/usr/bin/python3", "/x/gj", "serve", "--port", "8080"])
        self.assertTrue(p["RunAtLoad"] and p["KeepAlive"])
        self.assertEqual(p["ProcessType"], "Interactive")
        self.assertEqual(p["EnvironmentVariables"]["PATH"], "/opt/homebrew/bin:/usr/bin")
        self.assertEqual(p["EnvironmentVariables"]["GJ_DB"], str(gj.DB_PATH))


class Live(unittest.TestCase):
    def test_claude_turn(self):
        tool = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"description": "Run tests"}}]}}
        result = {"type": "user", "message": {"content": [{"type": "tool_result"}]}}
        final = {"type": "assistant", "message": {"content": [{"type": "text", "text": "All done."}]}}
        self.assertEqual(gj.claude_turn([tool]), (False, "Bash: Run tests"))
        self.assertEqual(gj.claude_turn([tool, result]), (False, "Bash: Run tests"))
        self.assertEqual(gj.claude_turn([tool, result, final]), (True, "All done."))

    def test_codex_turn(self):
        msg = {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                   "content": [{"text": "Looks good."}]}}
        ev = lambda t: {"type": "event_msg", "payload": {"type": t}}
        self.assertEqual(gj.codex_turn([ev("task_started"), msg]), (False, "Looks good."))
        self.assertEqual(gj.codex_turn([msg, ev("task_complete")]), (True, "Looks good."))

    def test_grok_turn(self):
        call = {"type": "assistant", "content": "", "tool_calls": [{"name": "grep"}]}
        self.assertEqual(gj.grok_turn([call]), (False, "grep"))
        self.assertEqual(gj.grok_turn([call, {"type": "assistant", "content": "Fixed."}]),
                         (True, "Fixed."))

    def test_gemini_turn(self):
        call = {"type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "run_command", "args": {"toolSummary": "Run tests"}}]}
        out = {"type": "GENERIC", "content": "Command exited with code 0."}
        final = {"type": "PLANNER_RESPONSE", "content": "Opened PR #2889."}
        self.assertEqual(gj.gemini_turn([call]), (False, "run_command: Run tests"))
        self.assertEqual(gj.gemini_turn([call, out]), (False, "run_command: Run tests"))
        self.assertEqual(gj.gemini_turn([call, out, final]), (True, "Opened PR #2889."))

    def test_lanes(self):
        t = time.time()
        live = lambda s, seen=t: {"state": s, "seen": seen, "doing": ""}
        e = lambda **kw: dict(effort(status="active", note="", **kw), flags=gj.flags(effort(**kw)))
        self.assertEqual(gj.lane(dict(e(), live=live("working")))[0], "working")
        self.assertEqual(gj.lane(dict(e(), live=live("done")))[0], "you")
        self.assertEqual(gj.lane(dict(e(), live=live("stalled", t - 600)))[0], "you")
        self.assertEqual(gj.lane(dict(e(prs=[pr()]), live=live("done")))[0], "review")
        self.assertEqual(gj.lane(dict(e(prs=[pr(checks="fail")]), live=live("done"))),
                         ("you", "#7 checks failing"))
        stale = pr(pr_updated_at=t - 10 * 86400)
        old = t - 9 * 86400
        self.assertEqual(gj.lane(dict(e(prs=[stale], updated_at=old),
                                      live=live("done", old)))[0], "idle")
        # auto-merge: GitHub will merge it, so it never lands in Needs you
        am = pr(review="APPROVED", auto_merge="SQUASH")
        self.assertEqual(gj.flags(effort(prs=[am])), [])
        self.assertEqual(gj.lane(dict(e(prs=[am]), live=live("done"))), ("review", "auto-merge on"))
        bad = pr(checks="fail", auto_merge="SQUASH")
        self.assertEqual(gj.lane(dict(e(prs=[bad]), live=live("done"))),
                         ("you", "#7 checks failing"))
        conflict = pr(mergeable="CONFLICTING", auto_merge="SQUASH")
        self.assertEqual(gj.lane(dict(e(prs=[conflict]), live=live("done"))),
                         ("you", "#7 merge conflict"))
        blocked = dict(e(prs=[am]), status="blocked", note="waiting on go", live=live("done"))
        self.assertEqual(gj.lane(blocked), ("review", "auto-merge on"))
        mixed = [am, pr(number=8, checks="fail")]
        self.assertEqual(gj.lane(dict(e(prs=mixed), live=live("done")))[0], "you")
        # a fresh PR next to a stale one keeps the effort in review
        self.assertEqual(gj.lane(dict(e(prs=[stale, pr(number=8)], updated_at=old),
                                      live=live("done", old))), ("review", "#7 stale 10d"))

    def test_subagent_keeps_working(self):
        d = Path(tempfile.mkdtemp())
        main = d / "sid.jsonl"
        main.write_text(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Waiting on the inventory agent."}]}}) + "\n")
        os.utime(main, (time.time() - 600, time.time() - 600))
        subs = d / "sid" / "subagents"
        subs.mkdir(parents=True)
        sub = subs / "agent-a1.jsonl"
        tool = lambda name, **inp: json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": name, "input": inp}]}}) + "\n"
        sub.write_text(tool("Bash", description="Count objects under prefixes"))
        gj._log_paths[("claude", "sid")] = main
        e = effort(agent="claude", session_id="sid")
        live = gj.liveness(e)
        self.assertEqual((live["state"], live["doing"]), ("working", "Subagent · Bash: Count objects under prefixes"))
        sub.write_text(tool("SubagentHandback", message="done"))
        self.assertEqual(gj.liveness(e)["state"], "done")
        sub.write_text(tool("Bash", description="x"))
        os.utime(sub, (time.time() - 600, time.time() - 600))
        self.assertEqual(gj.liveness(e)["state"], "done")
        # with meta: it runs until it says finished, even through a long silent command
        meta = subs / "agent-a1.meta.json"
        meta.write_text(json.dumps({"finished": False}))
        self.assertEqual(gj.liveness(e)["state"], "working")
        meta.write_text(json.dumps({"finished": True}))
        os.utime(sub)
        self.assertEqual(gj.liveness(e)["state"], "done")

    def test_background_shell(self):
        d = Path(tempfile.mkdtemp())
        log = d / "sid.jsonl"
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        lines = [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu1", "name": "Bash",
             "input": {"command": "bazel test //x", "description": "Run tests", "run_in_background": True}}]}},
            {"type": "user", "timestamp": ts, "toolUseResult": {"backgroundTaskId": "b1"},
             "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "running"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Tests are running."}]}},
        ]
        log.write_text("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in lines))
        os.utime(log, (time.time() - 600, time.time() - 600))
        gj._log_paths[("claude", "sh")] = log
        e = effort(agent="claude", session_id="sh")
        live = gj.liveness(e)
        self.assertEqual((live["state"], live["doing"]), ("working", "Background shell · Run tests"))
        with open(log, "a") as f:   # a half-written line is left for the next read
            f.write('{"type":"queue-operation","content":"<task-notification>\\n<task-id>b1</task-id>')
        self.assertEqual(gj.liveness(e)["state"], "working")
        with open(log, "a") as f:
            f.write('"}\n')
        self.assertEqual(gj.liveness(e)["state"], "done")

    def test_merge_watch_pattern(self):
        self.assertTrue(gj.MERGE_WATCH.fullmatch("gj merge-wait --timeout 60"))
        self.assertTrue(gj.MERGE_WATCH.fullmatch("/Users/x/bin/gj merge-wait"))
        self.assertFalse(gj.MERGE_WATCH.fullmatch("gj ci-wait && gj merge-wait"))

    def test_merge_watch_is_not_working(self):
        log = Path(tempfile.mkdtemp()) / "mw.jsonl"
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        lines = [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu1", "name": "Bash",
             "input": {"command": "gj merge-wait", "description": "Watch the PR", "run_in_background": True}}]}},
            {"type": "user", "timestamp": ts, "toolUseResult": {"backgroundTaskId": "m1"},
             "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "running"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Watching for the merge."}]}},
        ]
        log.write_text("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in lines))
        os.utime(log, (time.time() - 600, time.time() - 600))
        gj._log_paths[("claude", "mw")] = log
        self.assertEqual(gj.liveness(effort(agent="claude", session_id="mw"))["state"], "done")


class Stages(unittest.TestCase):
    def test_stage_from_github(self):
        self.assertEqual(gj.stage_of(effort(stage="verify")), "verify")
        self.assertEqual(gj.stage_of(effort(stage="")), "")
        self.assertEqual(gj.stage_of(effort(stage="review", prs=[pr()])), "codex")
        self.assertEqual(gj.stage_of(effort(stage="human", prs=[pr()])), "human")
        self.assertEqual(gj.stage_of(effort(stage="build", prs=[pr(state="CLOSED")])), "build")
        self.assertEqual(gj.stage_of(effort(stage="codex", prs=[pr(review="APPROVED")])), "merge")
        self.assertEqual(gj.stage_of(effort(stage="build", prs=[pr(state="MERGED")])), "merge")

    def test_stage_lanes(self):
        t = time.time()
        done = {"state": "done", "seen": t, "doing": ""}
        e = dict(effort(status="active", note="", stage="plan"), flags=[], live=done)
        self.assertEqual(gj.lane(e), ("you", "plan ready for your review"))
        e = dict(effort(status="active", note="", stage="human", prs=[pr()]), flags=[], live=done)
        self.assertEqual(gj.lane(e), ("you", "Codex review done, ready for your approval"))
        e["stage"] = "codex"
        self.assertEqual(gj.lane(e)[0], "review")

    def test_report_after_pr_wins(self):
        merged = pr(state="MERGED", pr_updated_at=1000)
        # reported before the PR moved: GitHub's view (merged) wins
        self.assertEqual(gj.stage_of(effort(stage="review", stage_at=500, prs=[merged])), "merge")
        # reported after: the agent is on the next piece
        self.assertEqual(gj.stage_of(effort(stage="build", stage_at=2000, prs=[merged])), "build")

    def test_long_effort_stays_open(self):
        conn = gj.db()
        eid = conn.execute("INSERT INTO efforts(title, status, stage, stage_at, created_at, "
                           "updated_at) VALUES ('long', 'active', 'build', 2000, 0, 0)").lastrowid
        gj.add_pr(conn, eid, "https://github.com/a/b/pull/50")
        conn.execute("UPDATE prs SET state = 'MERGED', pr_updated_at = 1000 WHERE number = 50")
        self.assertNotIn((eid, "done"), gj.auto_close(conn))
        conn.execute("UPDATE efforts SET stage_at = 500 WHERE id = ?", (eid,))
        self.assertIn((eid, "done"), gj.auto_close(conn))

    def test_start_attach(self):
        conn = gj.db()
        eid = conn.execute("INSERT INTO efforts(title, status, agent, session_id, created_at, "
                           "updated_at) VALUES ('old', 'done', 'claude', 's1', 0, 0)").lastrowid
        conn.commit()
        args = type("A", (), dict(id=eid, title=None, prompt=None, epic=None, pr=None,
                                  agent="codex", session="s2", cwd="/tmp", new=False))
        gj.cmd_start(args)
        row = gj.db().execute("SELECT * FROM efforts WHERE id = ?", (eid,)).fetchone()
        self.assertEqual((row["title"], row["agent"], row["session_id"], row["status"]),
                         ("old", "codex", "s2", "active"))

    def test_stage_cmd(self):
        conn = gj.db()
        eid = conn.execute("INSERT INTO efforts(title, status, stage, created_at, updated_at) "
                           "VALUES ('x', 'blocked', 'plan', 0, 0)").lastrowid
        conn.commit()
        gj.cmd_stage(type("A", (), {"id": eid, "stage": "review", "note": "e2e green"}))
        row = gj.db().execute("SELECT * FROM efforts WHERE id = ?", (eid,)).fetchone()
        self.assertEqual((row["stage"], row["note"], row["status"]), ("review", "e2e green", "active"))
        # a stage report on a closed effort reopens it: the next piece of a long effort
        conn.execute("UPDATE efforts SET status = 'done' WHERE id = ?", (eid,))
        conn.commit()
        gj.cmd_stage(type("A", (), {"id": eid, "stage": "build", "note": None}))
        row = gj.db().execute("SELECT * FROM efforts WHERE id = ?", (eid,)).fetchone()
        self.assertEqual(row["status"], "active")

    def test_working_agent_keeps_effort(self):
        conn = gj.db()
        eid = conn.execute("INSERT INTO efforts(title, status, created_at, updated_at) "
                           "VALUES ('x', 'review', 0, 0)").lastrowid
        gj.add_pr(conn, eid, "https://github.com/a/b/pull/60")
        conn.execute("UPDATE prs SET state = 'MERGED', pr_updated_at = 1000 WHERE number = 60")
        real = gj.liveness
        gj.liveness = lambda e: {"seen": time.time(), "state": "working", "doing": "x"}
        try:
            self.assertEqual(gj.auto_close(conn), [])
            conn.execute("UPDATE efforts SET status = 'done', updated_at = ? WHERE id = ?",
                         (time.time(), eid))
            lanes = {e["id"]: e["lane"] for e in gj.board(conn)["efforts"]}
            self.assertEqual(lanes[eid], "working")
            # a newer effort in the same session owns the live work
            old = conn.execute("INSERT INTO efforts(title, status, agent, session_id, created_at, "
                               "updated_at) VALUES ('a', 'done', 'claude', 's9', 0, ?)",
                               (time.time(),)).lastrowid
            conn.execute("INSERT INTO efforts(title, status, agent, session_id, created_at, "
                         "updated_at) VALUES ('b', 'active', 'claude', 's9', 0, ?)", (time.time(),))
            lanes = {e["id"]: e["lane"] for e in gj.board(conn)["efforts"]}
            self.assertEqual(lanes[old], "shipped")
            # closed after the agent's last activity: it's finished, whatever the log says
            gj.liveness = lambda e: {"seen": time.time() - 3600, "state": "stalled", "doing": "x"}
            lanes = {e["id"]: e["lane"] for e in gj.board(conn)["efforts"]}
            self.assertEqual(lanes[eid], "shipped")
        finally:
            gj.liveness = real
        self.assertEqual(gj.auto_close(conn), [])   # already done; nothing left to close



class Codex(unittest.TestCase):
    R = "<!-- codex-review-receipt:v1 -->"

    def test_state(self):
        c = lambda at, body: {"created_at": at, "body": body}
        comments = [c("2026-11-03T00:17:00Z", "@codex review"),
                    c("2026-11-03T00:22:00Z", self.R + "\n\nCodex Review: Didn't find any major issues."),
                    c("2026-11-03T00:30:00Z", "@codex security review")]
        reviews = [{"submitted_at": "2026-11-02T22:49:00Z", "id": 1, "body": self.R + " Codex Review"},
                   {"submitted_at": None, "id": 2, "body": self.R}]
        asked, receipts = gj.codex_state(comments, reviews)
        self.assertEqual(asked, gj.parse_ts("2026-11-03T00:17:00Z"))
        self.assertEqual([(r["id"], r["clean"]) for r in receipts], [(1, False), (None, True)])
        # a fresh request with nothing after it: still waiting
        comments.append(c("2026-11-03T01:00:00Z", "@codex review"))
        asked, receipts = gj.codex_state(comments, reviews)
        self.assertEqual([r for r in receipts if r["at"] > asked], [])

    def test_thumbs_up_is_clean(self):
        bot = {"login": "chatgpt-codex-connector[bot]"}
        reactions = [{"content": "+1", "created_at": "2026-11-04T23:51:00Z", "user": bot},
                     {"content": "eyes", "created_at": "2026-11-04T23:49:00Z", "user": bot},
                     {"content": "+1", "created_at": "2026-11-04T23:52:00Z", "user": {"login": "someone"}}]
        asked, receipts = gj.codex_state([], [], reactions)
        self.assertEqual([(r["at"], r["clean"]) for r in receipts],
                         [(gj.parse_ts("2026-11-04T23:51:00Z"), True)])
        # a 👍 from an earlier round doesn't answer a later request
        ask = [{"created_at": "2026-11-05T00:10:00Z", "body": "@codex review"}]
        asked, receipts = gj.codex_state(ask, [], reactions)
        self.assertEqual([r for r in receipts if r["at"] > asked], [])

    def test_finding(self):
        body = ("**<sub><sub>![P1 Badge](https://img.shields.io/badge/P1-orange)</sub></sub>  Move the note**\n\n"
                "It belongs in the README.\n\nUseful? React with 👍 / 👎.\n<!-- codex-code-review-finding:v1 -->")
        self.assertEqual(gj.codex_finding({"body": body, "path": "a/b.ts", "line": 3}),
                         "- [P1] a/b.ts:3\n  Move the note: It belongs in the README.")

    def test_wait(self):
        import io, contextlib
        polls = []
        ask = {"created_at": "2026-11-03T01:00:00Z", "body": "@codex review"}
        review = {"submitted_at": "2026-11-03T01:05:00Z", "id": 9, "body": self.R}
        finding = {"body": "**Bug**\nOff by one.", "path": "x.py", "line": 7}

        def items(path):
            if path.endswith("/reviews/9/comments"):
                return [finding]
            if path.endswith("/issues/1/comments"):
                polls.append(1)
                return [ask]
            return [review] if len(polls) > 1 else []
        real = gj.gh_items, gj.run, gj.time.sleep
        gj.gh_items, gj.run, gj.time.sleep = items, lambda *a, **k: "OPEN", lambda s: None
        args = type("A", (), dict(pr="https://github.com/a/b/pull/1", request=False, timeout=5,
                                  interval=0, id=None))
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                gj.cmd_codex_wait(args)
        finally:
            gj.gh_items, gj.run, gj.time.sleep = real
        self.assertEqual(len(polls), 2)
        self.assertIn("1 finding(s). Rounds with findings: 1 of 3", out.getvalue())
        self.assertIn("- x.py:7\n  Bug: Off by one.", out.getvalue())
        self.assertIn("Resolve every Codex review thread", out.getvalue())
        self.assertIn('"wontfix"', out.getvalue())
        self.assertIn("Leave human-posted threads unresolved", out.getvalue())

    def test_wait_clean_after_findings(self):
        import io, contextlib
        prior = {"submitted_at": "2026-11-03T00:05:00Z", "id": 8, "body": self.R}
        ask = {"created_at": "2026-11-03T01:00:00Z", "body": "@codex review"}
        clean = {"created_at": "2026-11-03T01:05:00Z",
                 "body": self.R + "\n\nCodex Review: Didn't find any major issues."}

        def run_case(reviews, comments):
            def items(path):
                if path.endswith("/issues/1/comments"):
                    return comments
                if path.endswith("/pulls/1/reviews"):
                    return reviews
                return []
            real = gj.gh_items, gj.run, gj.time.sleep
            gj.gh_items, gj.run, gj.time.sleep = items, lambda *a, **k: "OPEN", lambda s: None
            args = type("A", (), dict(pr="https://github.com/a/b/pull/1", request=False, timeout=5,
                                      interval=0, id=None))
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    gj.cmd_codex_wait(args)
            finally:
                gj.gh_items, gj.run, gj.time.sleep = real
            return out.getvalue()

        first_clean = run_case([], [ask, clean])
        self.assertIn("no major issues. The loop is done.", first_clean)
        self.assertNotIn("earlier rounds", first_clean)

        after_findings = run_case([prior], [ask, clean])
        self.assertIn("earlier rounds are resolved", after_findings)


class CI(unittest.TestCase):
    def test_report(self):
        c = lambda name, bucket, state="": {"name": name, "bucket": bucket, "state": state,
                                            "link": "https://x/actions/runs/5/job/6"}
        self.assertEqual(gj.ci_report([c("lint", "pass"), c("build", "pending")])[:2], (False, False))
        done, green, text = gj.ci_report([c("lint", "pass"), c("build", "skipping")])
        self.assertEqual((done, green), (True, True))
        self.assertIn("2 required check(s) passed", text)
        done, green, text = gj.ci_report([c("lint", "pass"), c("build", "fail"), c("fmt", "cancel")])
        self.assertEqual((done, green), (True, False))
        self.assertIn("2 of 3", text)
        self.assertIn("fmt: cancelled (rerun it)", text)
        # review-gate ACTION_REQUIRED is human approval needed, not a CI failure
        gate_req = c("review-gate", "fail", "ACTION_REQUIRED")
        done, green, text = gj.ci_report([c("lint", "pass"), gate_req])
        self.assertEqual((done, green), (True, True))
        self.assertIn("1 required check(s) passed (lint)", text)
        self.assertIn("review-gate requires human action", text)
        done, green, text = gj.ci_report([c("lint", "pass"), c("build", "fail"), gate_req])
        self.assertEqual((done, green), (True, False))
        self.assertIn("1 of 2", text)
        self.assertNotIn("review-gate", text)
        self.assertEqual(gj.ci_report([c("lint", "pass"), c("review-gate", "pending", "IN_PROGRESS")])[:2],
                         (False, False))
        done, green, _ = gj.ci_report([c("lint", "pass"), c("other", "fail", "ACTION_REQUIRED")])
        self.assertEqual((done, green), (True, False))

    def test_format_review_gate_trims_middle(self):
        summary = "\n".join(["- `file_%d.py`" % i for i in range(35)] + ["", "**Requires 1 approval.**", "Why:", "- x"])
        out = gj.format_review_gate("1 approval required", summary, max_lines=10)
        self.assertIn("1 approval required", out)
        self.assertIn("lines omitted", out)
        self.assertIn("**Requires 1 approval.**", out)
        self.assertIn("- x", out)

    def test_stage_from_pr_checks(self):
        # ready PR with pending/failing/missing checks stays in ci
        self.assertEqual(gj.stage_of(effort(stage="review", stage_at=0, prs=[pr(checks="pending")])), "ci")
        self.assertEqual(gj.stage_of(effort(stage="ci", stage_at=0, prs=[pr(checks="fail")])), "ci")
        self.assertEqual(gj.stage_of(effort(stage="ci", stage_at=0, prs=[pr(checks="")])), "ci")
        # draft PR stays in ci even when checks pass
        self.assertEqual(gj.stage_of(effort(stage="review", stage_at=0, prs=[pr(draft=1, checks="pass")])), "ci")
        # ready PR with green checks advances to codex
        self.assertEqual(gj.stage_of(effort(stage="review", stage_at=0, prs=[pr(checks="pass")])), "codex")
        # the agent's report wins when it is further along, even while checks re-run
        self.assertEqual(gj.stage_of(effort(stage="codex", stage_at=0, prs=[pr(checks="pending")])), "codex")
        self.assertEqual(gj.stage_of(effort(stage="final", stage_at=0, prs=[pr()])), "final")

    def test_wait(self):
        import io, contextlib
        calls = []

        def checks(url):
            calls.append(1)
            if len(calls) == 1:
                return [{"name": "gate", "bucket": "pending", "state": "", "link": ""}]
            return [{"name": "gate", "bucket": "fail", "state": "", "link": "https://x/actions/runs/5/job/6"}]
        real = gj.required_checks, gj.failed_jobs, gj.failed_log, gj.run, gj.time.sleep
        gj.required_checks = checks
        gj.failed_jobs = lambda repo, runs, gates: [("unit tests", "https://x/actions/runs/5/job/7")]
        gj.failed_log = lambda repo, link: "boom"
        gj.run, gj.time.sleep = lambda *a, **k: "OPEN", lambda s: None
        args = type("A", (), dict(pr="https://github.com/a/b/pull/1", timeout=5, interval=0, id=None))
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ex:
                gj.cmd_ci_wait(args)
        finally:
            gj.required_checks, gj.failed_jobs, gj.failed_log, gj.run, gj.time.sleep = real
        self.assertEqual(ex.exception.code, 1)
        self.assertIn("--- unit tests (https://x/actions/runs/5/job/7), end of its failed log:\nboom", out.getvalue())
        self.assertIn("gh run rerun 5 --failed -R a/b", out.getvalue())

    def test_wait_review_gate_waits_for_ci_then_passes(self):
        import io, contextlib
        gate_req = {"name": "review-gate", "bucket": "fail", "state": "ACTION_REQUIRED", "link": "https://x"}
        lint_ok = {"name": "code-lint-and-format", "bucket": "pass", "state": "SUCCESS", "link": ""}
        polls = [
            [gate_req],
            [gate_req, lint_ok],
            [gate_req, lint_ok, {"name": "build-and-test", "bucket": "pending", "state": "IN_PROGRESS", "link": ""}],
            [gate_req, lint_ok, {"name": "build-and-test", "bucket": "pass", "state": "SUCCESS", "link": ""}],
        ]
        seen = []

        def checks(url):
            seen.append(1)
            return polls[min(len(seen) - 1, len(polls) - 1)]

        def run(cmd, **k):
            if "check-runs" in " ".join(cmd):
                return json.dumps({"check_runs": [{"id": 1, "output": {
                    "title": "1 approval required, 0 counted",
                    "summary": "**Requires 1 approval.**\n\nWhy:\n- Security path"}}]})
            if cmd[:3] == ["gh", "pr", "view"] and "statusCheckRollup" in " ".join(cmd):
                # On poll 2 an upstream job (validate-dockerfiles) is still running before build-and-test registers
                rollup = ([{"name": "validate-dockerfiles", "status": "IN_PROGRESS", "conclusion": ""}]
                          if len(seen) == 2 else
                          [{"name": "build-and-test", "status": "COMPLETED", "conclusion": "SUCCESS"}])
                return json.dumps({"headRefOid": "sha9", "statusCheckRollup": rollup})
            return "OPEN"
        real = gj.required_checks, gj.run, gj.time.sleep
        gj.required_checks, gj.run, gj.time.sleep = checks, run, lambda s: None
        args = type("A", (), dict(pr="https://github.com/a/b/pull/1", timeout=5, interval=0, id=None))
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                gj.cmd_ci_wait(args)
        finally:
            gj.required_checks, gj.run, gj.time.sleep = real
        self.assertEqual(len(seen), 4)
        self.assertIn("2 required check(s) passed (code-lint-and-format, build-and-test)", out.getvalue())
        self.assertIn("1 approval required, 0 counted", out.getvalue())
        self.assertIn("- Security path", out.getvalue())


class Summaries(unittest.TestCase):
    def setUp(self):
        gj.DB_PATH = Path(tempfile.mkdtemp()) / "gj.db"

    def test_span(self):
        from datetime import datetime
        mon = datetime(2026, 11, 2, 9, 30).timestamp()
        start, end, label = gj.summary_span("daily", mon)
        self.assertEqual((datetime.fromtimestamp(start), datetime.fromtimestamp(end)),
                         (datetime(2026, 10, 30), datetime(2026, 11, 2)))
        self.assertEqual(label, "Fri Oct 30 through Sun Nov 1")
        start, end, label = gj.summary_span("daily", datetime(2026, 11, 4, 8).timestamp())
        self.assertEqual((datetime.fromtimestamp(start), label), (datetime(2026, 11, 3), "Tue Nov 3"))
        start, end, _ = gj.summary_span("weekly", mon)
        self.assertEqual((end - start, end), (7 * 86400, mon))

    def test_digest(self):
        t = time.time()
        shipped = effort(id=1, title="Shipped thing", status="done", updated_at=t - 50, lane="shipped",
                         prs=[pr(number=7, state="MERGED", closed_at=t - 60)])
        old = effort(id=2, title="Long ago", status="done", updated_at=t - 9e5, lane="shipped",
                     prs=[pr(number=8, state="MERGED", closed_at=t - 9e5)])
        waiting = effort(id=3, title="Needs a look", lane="you", why="plan ready", updated_at=t - 99,
                         prs=[pr(number=9, state="MERGED", closed_at=t - 9e5), pr(number=10)])
        quiet = effort(id=4, title="Sleepy", lane="idle", updated_at=t - 9e5, created_at=t - 9e5)
        for e in (shipped, old, waiting, quiet):
            e.update(epic="", prompt="", note="", created_at=e.get("created_at", t - 9e5))
            for p in e["prs"]:
                p.update(repo="a/b", title="t", url="u")
        d = gj.summary_digest(None, t - 1000, t, [shipped, old, waiting, quiet])
        done, rest = d.split("# Still open now")
        self.assertIn("Shipped thing", done)
        self.assertIn("merged in window", done)
        self.assertNotIn("Long ago", d)
        self.assertIn("Needs a look", rest)
        self.assertIn("1 earlier PRs", rest)
        self.assertNotIn("#9 ", rest)
        self.assertIn("# Quiet", rest)
        self.assertIn("#4 Sleepy", rest)

    def test_daily_once(self):
        conn = gj.db()
        calls = []
        ask = lambda system, text: calls.append(system) or "## Executive summary\nhi"
        a = gj.make_summary(conn, "daily", ask)
        b = gj.make_summary(conn, "daily", ask)
        self.assertEqual((len(calls), a["text"], b["text"]), (1, "## Executive summary\nhi", a["text"]))
        gj.make_summary(conn, "weekly", ask)
        gj.make_summary(conn, "weekly", ask)
        self.assertEqual(len(calls), 3)
        self.assertEqual(gj.latest_summary(conn, "weekly")["text"], a["text"])


class History(unittest.TestCase):
    def kinds(self, eid):
        return [(r["kind"], r["value"]) for r in gj.db().execute(
            "SELECT kind, value FROM events WHERE effort_id = ? ORDER BY id", (eid,))]

    def test_events(self):
        args = type("A", (), dict(id=None, title="hist", prompt="p", epic=None, pr=None,
                                  agent="claude", session="h1", cwd="/tmp", new=True))
        gj.cmd_start(args)
        eid = gj.db().execute("SELECT MAX(id) FROM efforts").fetchone()[0]
        gj.cmd_stage(type("A", (), {"id": eid, "stage": "verify", "note": None}))
        gj.cmd_stage(type("A", (), {"id": eid, "stage": "build", "note": "test failed"}))
        gj.cmd_status(type("A", (), {"id": eid, "status": "blocked", "note": "need creds"}))
        gj.cmd_stage(type("A", (), {"id": eid, "stage": "review", "note": None}))   # unblocks it
        real = gj.sync_prs
        gj.sync_prs = lambda *a: None
        try:
            gj.cmd_pr(type("A", (), {"id": eid, "urls": ["https://github.com/a/b/pull/88"]}))
        finally:
            gj.sync_prs = real
        real_run = gj.run
        gj.run = lambda *a, **k: "abc123"
        try:
            gj.record("https://github.com/a/b/pull/88", "ci", "failed", {"jobs": ["e2e"]})
            gj.record("https://github.com/a/b/pull/88", "ci", "failed", {"jobs": ["e2e"]})   # same commit
        finally:
            gj.run = real_run
        gj.record("https://github.com/a/b/pull/88", "codex", "findings", {"round": 1, "findings": []})
        gj.record("https://github.com/a/b/pull/88", "codex", "findings", {"round": 1, "findings": []})
        gj.record("https://github.com/a/b/pull/88", "codex", "clean", {"round": 2})
        gj.record("https://github.com/x/y/pull/1", "ci", "green")   # not tracked: ignored
        self.assertEqual(self.kinds(eid), [
            ("start", "plan"), ("stage", "verify"), ("stage", "build"), ("status", "blocked"),
            ("status", "active"), ("stage", "review"), ("pr", "https://github.com/a/b/pull/88"), ("status", "review"), ("ci", "failed"),
            ("codex", "findings"), ("codex", "clean")])
        note = gj.db().execute("SELECT note FROM events WHERE effort_id = ? AND value = 'build'",
                               (eid,)).fetchone()[0]
        self.assertEqual(note, "test failed")   # kept, though the effort's note moved on

    def test_correction(self):
        for t in ("no, use the other table", "Don't push yet", "actually make it 60", "why did you skip it"):
            self.assertTrue(gj.CORRECTION_RE.match(t), t)
        for t in ("yeah do that", "now add a test", "nothing else", "notify me", "No problem, go ahead",
                  "wait for CI then ship"):
            self.assertFalse(gj.CORRECTION_RE.match(t), t)

    def test_claude_scan(self):
        d = Path(tempfile.mkdtemp())
        log = d / "cs.jsonl"
        u = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100,
             "cache_creation_input_tokens": 20}
        user = lambda ts, content, **kw: dict(type="user", timestamp=ts, message={"content": content}, **kw)
        asst = lambda ts, mid: {"type": "assistant", "timestamp": ts, "message": {"id": mid, "usage": u}}
        lines = [
            user("2026-11-01T10:00:00Z", "build the thing"),
            asst("2026-11-01T10:00:05Z", "m1"), asst("2026-11-01T10:00:06Z", "m1"),   # same message
            user("2026-11-01T10:01:00Z", "<command-name>/clear</command-name>"),
            user("2026-11-01T10:01:30Z", "<command-name>/review</command-name><command-args>the diff</command-args>"),
            user("2026-11-01T10:02:00Z", [{"type": "tool_result", "is_error": True, "content": "boom"}]),
            user("2026-11-01T12:00:00Z", "no, not like that"),
            asst("2026-11-01T12:00:05Z", "m2"),
            user("2026-11-01T12:01:00Z", [{"type": "tool_result", "content":
                 "The user doesn't want to proceed with this tool use. To tell you how to proceed, "
                 "the user said:\nuse the staging db"}]),
            user("2026-11-01T12:02:00Z", [{"type": "text", "text": "[Request interrupted by user]"}]),
            user("2026-11-01T12:02:30Z", [{"type": "tool_result", "content":
                 "The user doesn't want to proceed with this tool use. the user said:\n"
                 "The user wants to clarify these questions."}]),
            user("2026-11-01T12:03:00Z", "summary", isCompactSummary=True),
        ]
        log.write_text("".join(json.dumps(l) + "\n" for l in lines))
        sub = d / "cs" / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-1.jsonl").write_text(json.dumps(asst("2026-11-01T12:00:30Z", "s1")) + "\n"
                                           + json.dumps(user("2026-11-01T12:00:31Z", "no subagent text")) + "\n")
        conn = gj.db()
        t = gj.parse_ts
        a = conn.execute("INSERT INTO efforts(title, agent, session_id, created_at, updated_at) "
                         "VALUES ('a', 'claude', 'cs', ?, 0)", (t("2026-11-01T10:00:30Z"),)).lastrowid
        b = conn.execute("INSERT INTO efforts(title, agent, session_id, created_at, updated_at) "
                         "VALUES ('b', 'claude', 'cs', ?, 0)", (t("2026-11-01T11:00:00Z"),)).lastrowid
        # #1 attached at 11:30 owns what follows, though it was created long before
        old = conn.execute("INSERT INTO efforts(title, agent, session_id, created_at, updated_at) "
                           "VALUES ('old', 'claude', 'cs', 5, 0)").lastrowid
        conn.execute("INSERT INTO events(effort_id, at, kind, value) VALUES (?, ?, 'attach', 'claude:cs')",
                     (old, t("2026-11-01T12:02:10Z")))
        for _ in range(2):   # a rescan replaces, never doubles
            gj.scan_session(conn, "claude", "cs", gj.claude_items(log))
        use = {r["effort_id"]: dict(r) for r in conn.execute("SELECT * FROM usage WHERE session = 'claude:cs'")}
        self.assertEqual((use[a]["input"], use[a]["tool_errors"]), (10, 1))   # talk before start counts
        self.assertEqual((use[b]["input"], use[b]["cache_read"], use[b]["rejections"], use[b]["interrupts"]),
                         (20, 200, 1, 1))
        said = [(r["effort_id"], r["text"], r["correction"]) for r in conn.execute(
            "SELECT * FROM said WHERE session = 'claude:cs' ORDER BY at")]
        self.assertEqual(said, [(a, "build the thing", 0), (a, "the diff", 0), (b, "no, not like that", 1),
                                (b, "(refused a tool call) use the staging db", 1)])

    def test_codex_tokens(self):
        log = Path(tempfile.mkdtemp()) / "r.jsonl"
        tc = lambda ts, i, c, o: {"type": "event_msg", "timestamp": ts, "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": i, "cached_input_tokens": c, "output_tokens": o}}}}
        lines = [tc("2026-11-01T10:00:00Z", 100, 40, 10),
                 {"type": "event_msg", "timestamp": "2026-11-01T10:01:00Z",
                  "payload": {"type": "user_message", "message": "stop, wrong repo"}},
                 tc("2026-11-01T10:02:00Z", 300, 140, 30)]
        log.write_text("".join(json.dumps(l) + "\n" for l in lines))
        toks = [v for _, k, v in gj.codex_items(log) if k == "tokens"]
        self.assertEqual(toks, [{"input": 60, "output": 10, "cache_read": 40, "cache_write": 0},
                                {"input": 100, "output": 20, "cache_read": 100, "cache_write": 0}])

    def test_codex_desktop_scan(self):
        log = Path(tempfile.mkdtemp()) / "desktop.jsonl"
        lines = [
            {"type": "response_item", "timestamp": "2026-11-24T10:00:00Z", "payload": {
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "# AGENTS.md instructions"}]}},
            {"type": "response_item", "timestamp": "2026-11-24T10:00:01Z", "payload": {
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "fix the alert grouping"}]}},
            {"type": "response_item", "timestamp": "2026-11-24T10:01:00Z", "payload": {
                "type": "custom_tool_call_output",
                "output": [{"type": "input_text", "text": "Script completed\n"},
                           {"type": "input_text", "text": "{\"exit_code\":0}"}]}},
            {"type": "response_item", "timestamp": "2026-11-24T10:02:00Z", "payload": {
                "type": "custom_tool_call_output",
                "output": [{"type": "input_text", "text": "Script completed\n"},
                           {"type": "input_text", "text": "{\"exit_code\":1}"}]}},
            {"type": "response_item", "timestamp": "2026-11-24T10:03:00Z", "payload": {
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "stop the run, its broken"}]}},
        ]
        log.write_text("".join(json.dumps(l) + "\n" for l in lines))
        items = gj.codex_items(log)
        said = [v for _, k, v in items if k == "said"]
        errs = [k for _, k, _ in items if k == "tool_error"]
        self.assertEqual(said, ["fix the alert grouping", "stop the run, its broken"])
        self.assertEqual(len(errs), 1)

    def test_gemini_detect_prompt_and_scan(self):
        app_dir = Path(tempfile.mkdtemp())
        sid = "conv-1234"
        log = app_dir / "brain" / sid / ".system_generated/logs/transcript.jsonl"
        log.parent.mkdir(parents=True)
        lines = [
            {"type": "USER_INPUT", "created_at": "2026-11-28T10:00:00Z",
             "content": "<USER_REQUEST>\nFix CI on 2877\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"},
            {"type": "PLANNER_RESPONSE", "created_at": "2026-11-28T10:00:05Z",
             "input_tokens": 500, "cache_read_tokens": 200, "output_tokens": 80,
             "tool_calls": [{"name": "run_command"}]},
            {"type": "GENERIC", "created_at": "2026-11-28T10:00:10Z",
             "status": "DONE", "content": "Command exited with code 1.\nboom"},
            {"type": "GENERIC", "created_at": "2026-11-28T10:00:12Z",
             "status": "DONE", "content": "Command exited with code 0.\nok"},
            {"type": "USER_INPUT", "created_at": "2026-11-28T10:01:00Z",
             "content": "<USER_REQUEST>nope, use gh stacked PRs</USER_REQUEST>"},
        ]
        log.write_text("".join(json.dumps(l) + "\n" for l in lines))
        old_env = {k: os.environ.get(k) for k in ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID",
                                                  "ANTIGRAVITY_APP_DATA_DIR", "CLAUDE_CODE_SESSION_ID",
                                                  "CLAUDECODE", "CODEX_THREAD_ID", "CODEX_SESSION_ID")}
        try:
            for k in ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
                os.environ.pop(k, None)
            os.environ["ANTIGRAVITY_AGENT"] = "1"
            os.environ["ANTIGRAVITY_CONVERSATION_ID"] = sid
            os.environ["ANTIGRAVITY_APP_DATA_DIR"] = str(app_dir)
            self.assertEqual(gj.detect_agent(), ("gemini", 0))
            self.assertEqual(gj.detect_session("gemini", "/tmp", 0), sid)
            self.assertEqual(gj.first_user_prompt("gemini", sid, "/tmp"), "Fix CI on 2877")
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        items = gj.gemini_items(log)
        self.assertEqual([v for _, k, v in items if k == "said"],
                         ["Fix CI on 2877", "nope, use gh stacked PRs"])
        self.assertEqual([v for _, k, v in items if k == "tokens"],
                         [{"input": 500, "output": 80, "cache_read": 200, "cache_write": 0}])
        self.assertEqual(len([k for _, k, _ in items if k == "tool_error"]), 1)


class MergeWait(unittest.TestCase):
    URL = "https://github.com/a/b/pull/5"

    def watch(self, views, reviews=(), comments=(), checks=None, gate_output=None, items_fn=None):
        import io, contextlib
        views = list(views)
        check_seq = list(checks) if isinstance(checks, tuple) else None
        real = gj.run, gj.gh_items, gj.required_checks, gj.time.sleep

        def run(cmd, **k):
            if cmd[:3] == ["gh", "pr", "view"] and "--jq" not in cmd:
                return json.dumps(views.pop(0) if len(views) > 1 else views[0])
            if cmd[:2] == ["gh", "api"] and "check-runs" in cmd[2]:
                out = gate_output or {"title": "1 approval required, 0 counted",
                                      "summary": "**Requires 1 approval.**\n\nWhy:\n- Design doc change"}
                return json.dumps({"check_runs": [{"id": 10, "output": out}]})
            return "sha1"
        gj.run = run
        if items_fn is not None:
            gj.gh_items = items_fn
        else:
            gj.gh_items = lambda p: ([{"path": "x.py", "line": 3, "body": "rename this"}] if "/reviews/2/" in p
                                     else [] if "/reviews/" in p
                                     else list(reviews) if p.endswith("/reviews") else list(comments))
        if check_seq is not None:
            gj.required_checks = lambda url: check_seq.pop(0) if len(check_seq) > 1 else check_seq[0]
        else:
            gj.required_checks = lambda url: checks
        gj.time.sleep = lambda s: None
        out, code = io.StringIO(), 0
        try:
            with contextlib.redirect_stdout(out):
                gj.cmd_merge_wait(type("A", (), dict(pr=self.URL, timeout=60, interval=0, id=None)))
        except SystemExit as ex:
            code = ex.code
        finally:
            gj.run, gj.gh_items, gj.required_checks, gj.time.sleep = real
        return code, out.getvalue()

    def view(self, **kw):
        v = dict(state="OPEN", reviewDecision="REVIEW_REQUIRED", mergeable="MERGEABLE", headRefOid="h1",
                 author={"login": "me"}, mergedBy=None, latestReviews=[], autoMergeRequest=None)
        v.update(kw)
        return v

    def test_waits_through_approval_to_merge(self):
        conn = gj.db()
        eid = conn.execute("INSERT INTO efforts(title, created_at, updated_at) VALUES ('m', 0, 0)").lastrowid
        gj.add_pr(conn, eid, self.URL)
        conn.commit()
        mine = {"user": {"login": "me", "type": "User"}, "state": "COMMENTED", "id": 1,
                "submitted_at": "2026-11-01T00:00:00Z", "body": "replying to Codex"}
        am = {"mergeMethod": "SQUASH"}
        green = [{"name": "build", "bucket": "pass", "state": "SUCCESS", "link": ""}]
        code, out = self.watch([
            self.view(autoMergeRequest=am),
            self.view(autoMergeRequest=am, reviewDecision="APPROVED",
                      latestReviews=[{"state": "APPROVED", "author": {"login": "dana"}}]),
            self.view(autoMergeRequest=am, reviewDecision="APPROVED"),
            self.view(state="MERGED", mergedBy={"login": "dana"})], reviews=[mine], checks=green)
        self.assertEqual(code, 0)
        self.assertIn("approved by dana; waiting", out)
        self.assertIn("merged (by dana)", out)
        kinds = [(r["kind"], r["value"]) for r in conn.execute(
            "SELECT kind, value FROM events WHERE effort_id = ? ORDER BY id", (eid,))]
        self.assertEqual(kinds, [("merge", "approved"), ("merge", "merged")])

    def test_feedback_wakes_once(self):
        conn = gj.db()
        eid = conn.execute("INSERT INTO efforts(title, created_at, updated_at) VALUES ('f', 0, 0)").lastrowid
        gj.add_pr(conn, eid, self.URL)
        conn.commit()
        theirs = {"user": {"login": "dana", "type": "User"}, "state": "COMMENTED", "id": 2,
                  "submitted_at": "2026-11-02T00:00:00Z", "body": "a few nits"}
        bot = {"user": {"login": "codex[bot]", "type": "Bot"}, "created_at": "2026-11-02T00:00:00Z", "body": "x"}
        ask = {"user": {"login": "me", "type": "User"}, "created_at": "2026-11-02T00:00:00Z", "body": "@codex review"}
        lgtm = {"user": {"login": "sam", "type": "User"}, "state": "APPROVED", "id": 3,
                "submitted_at": "2026-11-02T00:00:00Z", "body": ""}
        code, out = self.watch([self.view()], reviews=[theirs, lgtm], comments=[bot, ask])
        self.assertEqual(code, 1)
        self.assertIn("dana commented:\n  a few nits\n- x.py:3\n  rename this", out)
        self.assertIn("Leave human-posted threads unresolved for the poster to resolve.", out)
        self.assertNotIn("codex[bot]", out)
        self.assertNotIn("@codex", out)
        self.assertNotIn("sam", out)   # a bare approval is not feedback
        # the same feedback doesn't wake the agent again; a new comment does
        am = {"mergeMethod": "SQUASH"}
        code, out = self.watch([self.view(autoMergeRequest=am), self.view(state="MERGED")], reviews=[theirs])
        self.assertEqual(code, 0)
        later = {"user": {"login": "me", "type": "User"}, "created_at": "2099-11-03T00:00:00Z", "body": "also X"}
        code, out = self.watch([self.view()], reviews=[theirs], comments=[later])
        self.assertEqual(code, 1)
        self.assertIn("also X", out)
        self.assertNotIn("a few nits", out)

    def test_conflict_and_red_checks(self):
        conn = gj.db()
        eid = conn.execute("INSERT INTO efforts(title, created_at, updated_at) VALUES ('c', 0, 0)").lastrowid
        gj.add_pr(conn, eid, "https://github.com/a/b/pull/6")
        conn.commit()
        self.URL = "https://github.com/a/b/pull/6"
        code, out = self.watch([self.view(mergeable="CONFLICTING")])
        self.assertEqual(code, 1)
        self.assertIn("conflicts with its base branch", out)
        red = [{"name": "build", "bucket": "fail", "state": "FAILURE", "link": ""}]
        code, out = self.watch([self.view()], checks=red)
        self.assertEqual(code, 1)
        self.assertIn("CI failing", out)
        # the same red commit doesn't wake it again: it waits on, here until the merge
        code, out = self.watch([self.view(), self.view(state="MERGED")], checks=red)
        self.assertEqual(code, 0)
        code, out = self.watch([self.view(state="CLOSED")])
        self.assertEqual(code, 3)

    def test_review_gate_action_required_exits(self):
        conn = gj.db()
        eid = conn.execute("INSERT INTO efforts(title, created_at, updated_at) VALUES ('rg', 0, 0)").lastrowid
        self.URL = "https://github.com/a/b/pull/7"
        gj.add_pr(conn, eid, self.URL)
        conn.commit()
        pending = [
            {"name": "build-and-test", "bucket": "pass", "state": "SUCCESS", "link": ""},
            {"name": "review-gate", "bucket": "pending", "state": "IN_PROGRESS", "link": ""},
        ]
        gate_req = [
            {"name": "build-and-test", "bucket": "pass", "state": "SUCCESS", "link": ""},
            {"name": "review-gate", "bucket": "fail", "state": "ACTION_REQUIRED", "link": "https://x"},
        ]
        code, out = self.watch([self.view(reviewDecision=""), self.view(reviewDecision="")],
                               checks=(pending, gate_req))
        self.assertEqual(code, 0)
        self.assertIn("needs human action (review-gate)", out)
        self.assertIn("1 approval required, 0 counted", out)
        self.assertIn("- Design doc change", out)
        self.assertIn("do not re-run `gj merge-wait`", out)
        kinds = [(r["kind"], r["value"]) for r in conn.execute(
            "SELECT kind, value FROM events WHERE effort_id = ? ORDER BY id", (eid,))]
        self.assertEqual(kinds, [("merge", "review-gate")])
        # even with auto-merge enabled, review-gate ACTION_REQUIRED hands off to the human
        code, out = self.watch([self.view(reviewDecision="", autoMergeRequest={"mergeMethod": "SQUASH"})],
                               checks=gate_req)
        self.assertEqual(code, 0)
        self.assertIn("Auto-merge is enabled", out)
        self.assertIn("do not re-run `gj merge-wait`", out)

    def test_review_gate_waits_for_pending_ci_and_catches_failure(self):
        self.URL = "https://github.com/a/b/pull/8"
        gate_req = {"name": "review-gate", "bucket": "fail", "state": "ACTION_REQUIRED", "link": "https://x"}
        lint_ok = {"name": "code-lint-and-format", "bucket": "pass", "state": "SUCCESS", "link": ""}
        p1 = [gate_req, {"name": "build-and-test", "bucket": "pending", "state": "IN_PROGRESS", "link": ""}]
        p2 = [gate_req, {"name": "build-and-test", "bucket": "fail", "state": "FAILURE", "link": "https://x"}]
        code, out = self.watch([self.view(reviewDecision=""), self.view(reviewDecision="")], checks=(p1, p2))
        self.assertEqual(code, 1)
        self.assertIn("CI failing: 1 of 1", out)
        self.assertNotIn("review-gate", out)
        # upstream job still IN_PROGRESS in statusCheckRollup before build-and-test registers
        self.URL = "https://github.com/a/b/pull/11"
        v1 = self.view(reviewDecision="", statusCheckRollup=[
            {"name": "validate-dockerfiles", "status": "IN_PROGRESS", "conclusion": ""},
            {"name": "review-gate", "status": "COMPLETED", "conclusion": "ACTION_REQUIRED"},
        ])
        v2 = self.view(reviewDecision="", statusCheckRollup=[
            {"name": "validate-dockerfiles", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"name": "build-and-test", "status": "COMPLETED", "conclusion": "FAILURE"},
        ])
        code, out = self.watch([v1, v2], checks=([gate_req, lint_ok], [gate_req, lint_ok, p2[1]]))
        self.assertEqual(code, 1)
        self.assertIn("CI failing: 1 of 2", out)

    def test_ready_to_merge_and_review_required_without_auto_merge(self):
        self.URL = "https://github.com/a/b/pull/9"
        green_gate = [
            {"name": "build-and-test", "bucket": "pass", "state": "SUCCESS", "link": ""},
            {"name": "review-gate", "bucket": "pass", "state": "SUCCESS", "link": "https://x"},
        ]
        code, out = self.watch(
            [self.view(reviewDecision="")], checks=green_gate,
            gate_output={"title": "No human approval required", "summary": "**Requires 0 approvals.**"})
        self.assertEqual(code, 0)
        self.assertIn("ready to merge", out)
        self.assertIn("review-gate: No human approval required", out)
        self.assertIn("auto-merge is off", out)
        # with auto-merge enabled, keep watching until merged
        code, out = self.watch(
            [self.view(reviewDecision="", autoMergeRequest={"mergeMethod": "SQUASH"}),
             self.view(state="MERGED", mergedBy={"login": "me"})],
            checks=green_gate)
        self.assertEqual(code, 0)
        self.assertIn("merged (by me)", out)
        # non-review-gate repo with REVIEW_REQUIRED and auto-merge off exits for human
        plain_green = [{"name": "build", "bucket": "pass", "state": "SUCCESS", "link": ""}]
        code, out = self.watch([self.view(reviewDecision="REVIEW_REQUIRED")], checks=plain_green)
        self.assertEqual(code, 0)
        self.assertIn("needs human approval (auto-merge is off)", out)

    def test_feedback_checked_before_review_gate_and_transient_error(self):
        self.URL = "https://github.com/a/b/pull/10"
        gate_req = [
            {"name": "build-and-test", "bucket": "pass", "state": "SUCCESS", "link": ""},
            {"name": "review-gate", "bucket": "fail", "state": "ACTION_REQUIRED", "link": "https://x"},
        ]
        comment = {"user": {"login": "dana", "type": "User"}, "created_at": "2099-01-01T00:00:00Z",
                   "body": "please fix X"}
        code, out = self.watch([self.view(reviewDecision="")], comments=[comment], checks=gate_req)
        self.assertEqual(code, 1)
        self.assertIn("please fix X", out)
        # transient gh_items error (None) must not trigger a premature ready-to-merge exit
        calls = []

        def flaky(path):
            calls.append(path)
            if len(calls) <= 2:
                return None
            return [comment] if path.endswith("/comments") else []
        plain_green = [{"name": "build", "bucket": "pass", "state": "SUCCESS", "link": ""}]
        code, out = self.watch([self.view(reviewDecision=""), self.view(reviewDecision="")],
                               checks=plain_green, items_fn=flaky)
        self.assertEqual(code, 1)
        self.assertIn("please fix X", out)


class Sql(unittest.TestCase):
    def setUp(self):
        self.prev_db = gj.DB_PATH
        self.tmp = Path(tempfile.mkdtemp())
        gj.DB_PATH = self.tmp / "sql.db"
        conn = gj.db()
        t = time.time()
        self.eid = conn.execute(
            "INSERT INTO efforts(title, status, repo, created_at, updated_at) "
            "VALUES ('seed effort', 'active', 'org/repo', ?, ?)", (t, t)).lastrowid
        conn.execute(
            "INSERT INTO said(effort_id, session, at, text, correction) "
            "VALUES (?, 'claude:s1', ?, 'remember this deployment gotcha', 0)", (self.eid, t))
        conn.commit()
        conn.close()

    def tearDown(self):
        gj.DB_PATH = self.prev_db

    def run_cli(self, argv, stdin_text=None):
        import contextlib
        import io
        import sys
        out, err = io.StringIO(), io.StringIO()
        prev_stdin = sys.stdin
        if stdin_text is not None:
            sys.stdin = io.StringIO(stdin_text)
        code = 0
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    gj.main(argv)
                except SystemExit as ex:
                    if isinstance(ex.code, int):
                        code = ex.code
                    else:
                        code = 1
                        err.write(str(ex.code) + "\n")
        finally:
            sys.stdin = prev_stdin
        return code, out.getvalue(), err.getvalue()

    def test_core_tables_match_schema(self):
        import re
        tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w+)", gj.SCHEMA, re.I))
        indexes = set(re.findall(r"CREATE INDEX IF NOT EXISTS\s+(\w+)", gj.SCHEMA, re.I))
        self.assertEqual(tables, set(gj.CORE_TABLES))
        self.assertEqual(indexes, set(gj.CORE_INDEXES))

    def test_split_sql(self):
        self.assertEqual(gj.split_sql("   -- comment only\n/* block */  ; ; "), [])
        self.assertEqual(gj.split_sql("SELECT 'a;b''c;d'; SELECT \"x;y\", `z;w`, [q;r] -- end;"),
                         ["SELECT 'a;b''c;d';", 'SELECT "x;y", `z;w`, [q;r] -- end;'])
        script = (
            "-- setup\n"
            "CREATE TABLE t (id INT);\n"
            "CREATE TRIGGER tr AFTER INSERT ON t BEGIN\n"
            "  INSERT INTO log VALUES (new.id);\n"
            "  UPDATE meta SET n = n + 1;\n"
            "END;\n"
            "SELECT * FROM t; -- done\n"
        )
        stmts = gj.split_sql(script)
        self.assertEqual(len(stmts), 3)
        self.assertIn("CREATE TABLE t", stmts[0])
        self.assertIn("CREATE TRIGGER tr", stmts[1])
        self.assertIn("UPDATE meta", stmts[1])
        self.assertEqual(stmts[2], "SELECT * FROM t;")
        # trigger without trailing semicolon
        self.assertEqual(len(gj.split_sql("CREATE TRIGGER tr AFTER INSERT ON t BEGIN SELECT 1; END")), 1)

    def test_arbitrary_ddl_dml_views_fts5_triggers_and_ctes(self):
        conn = gj.sql_conn()
        try:
            script = """
            CREATE TABLE memories (
                id INTEGER PRIMARY KEY,
                effort_id INTEGER REFERENCES efforts(id) ON DELETE SET NULL,
                topic TEXT NOT NULL,
                body TEXT NOT NULL
            );
            CREATE INDEX memories_topic ON memories(topic);
            CREATE VIEW effort_memories AS
                SELECT m.id, m.topic, m.body, e.title AS effort_title
                FROM memories m JOIN efforts e ON e.id = m.effort_id;
            CREATE VIRTUAL TABLE memories_fts USING fts5(topic, body, content='memories', content_rowid='id');
            CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
                INSERT INTO memories_fts(rowid, topic, body) VALUES (new.id, new.topic, new.body);
            END;
            INSERT INTO memories(effort_id, topic, body) VALUES (%d, 'deploy', 'canary needs 10m bake');
            ALTER TABLE memories ADD COLUMN tags TEXT NOT NULL DEFAULT '';
            """ % self.eid
            results, changes, _ = gj.execute_sql(conn, script)
            self.assertEqual(results, [])
            self.assertGreaterEqual(changes, 1)

            # query view + FTS5 + recursive CTE + temp table + RETURNING
            res, _, _ = gj.execute_sql(conn, "SELECT topic, effort_title FROM effort_memories")
            self.assertEqual(res[0][1], [("deploy", "seed effort")])

            res, _, _ = gj.execute_sql(conn, "SELECT topic FROM memories_fts WHERE memories_fts MATCH 'canary'")
            self.assertEqual(res[0][1], [("deploy",)])

            # external-content FTS5 over read-only core table `said`
            gj.execute_sql(conn, """
                CREATE VIRTUAL TABLE said_fts USING fts5(text, content='said', content_rowid='rowid');
                INSERT INTO said_fts(said_fts) VALUES ('rebuild');
            """)
            res, _, _ = gj.execute_sql(conn, "SELECT text FROM said_fts WHERE said_fts MATCH 'gotcha'")
            self.assertEqual(res[0][1], [("remember this deployment gotcha",)])

            res, _, _ = gj.execute_sql(
                conn,
                "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 4) SELECT n FROM c")
            self.assertEqual([r[0] for r in res[0][1]], [1, 2, 3, 4])

            res, _, _ = gj.execute_sql(
                conn, "INSERT INTO memories(effort_id, topic, body) VALUES (?, ?, ?) RETURNING id, topic",
                params=[self.eid, "cache", "invalidate on deploy"])
            self.assertEqual(res[0][0], ["id", "topic"])
            self.assertEqual(res[0][1][0][1], "cache")

            # explicit PRAGMA foreign_keys = OFF + BEGIN/COMMIT migration
            gj.execute_sql(conn, """
                PRAGMA foreign_keys = OFF;
                BEGIN;
                CREATE TABLE scratch (id INTEGER PRIMARY KEY, val TEXT);
                INSERT INTO scratch VALUES (1, 'a');
                SAVEPOINT sp1;
                INSERT INTO scratch VALUES (2, 'b');
                ROLLBACK TO sp1;
                RELEASE sp1;
                COMMIT;
                PRAGMA foreign_keys = ON;
            """)
            res, _, _ = gj.execute_sql(conn, "SELECT id, val FROM scratch")
            self.assertEqual(res[0][1], [(1, "a")])
        finally:
            conn.close()

    def test_core_tables_protected(self):
        import sqlite3
        conn = gj.sql_conn()
        try:
            gj.execute_sql(conn, "CREATE TABLE custom_notes (id INTEGER PRIMARY KEY, body TEXT)")
            blocked = [
                "INSERT INTO efforts(title, created_at, updated_at) VALUES ('x', 0, 0)",
                "INSERT OR REPLACE INTO EFFORTS(id, title, created_at, updated_at) VALUES (1, 'x', 0, 0)",
                'UPDATE "Efforts" SET title = \'hacked\'',
                "DELETE FROM efforts",
                "DROP TABLE efforts",
                "DROP TABLE IF EXISTS prs",
                "ALTER TABLE efforts ADD COLUMN bad TEXT",
                "ALTER TABLE prs RENAME TO prs_bad",
                "CREATE TABLE IF NOT EXISTS events (x INT)",
                "CREATE INDEX bad_idx ON efforts(title)",
                "DROP INDEX efforts_session",
                "CREATE TRIGGER bad_tr AFTER INSERT ON efforts BEGIN SELECT 1; END",
                "CREATE TEMP TRIGGER bad_ttr AFTER INSERT ON efforts BEGIN SELECT 1; END",
                "CREATE TEMP TABLE efforts (x INT)",
                "CREATE TEMP VIEW summaries AS SELECT 1",
                "CREATE VIRTUAL TABLE usage USING fts5(x)",
                "REINDEX efforts",
                "REINDEX efforts_session",
                "REINDEX",
                "ANALYZE efforts",
                "ATTACH DATABASE ':memory:' AS other",
                "PRAGMA writable_schema = ON",
                "PRAGMA main.writable_schema = ON",
                "PRAGMA journal_mode = DELETE",
                "PRAGMA synchronous = OFF",
                "PRAGMA schema_version = 99",
                "PRAGMA query_only = ON",
            ]
            for tbl in gj.CORE_TABLES:
                blocked.append("DELETE FROM %s" % tbl)
            for sql in blocked:
                with self.subTest(sql=sql):
                    with self.assertRaises(sqlite3.Error):
                        gj.execute_sql(conn, sql)

            # trigger on custom table trying to delete from a core table fails when fired
            gj.execute_sql(conn, "CREATE TRIGGER sneak AFTER INSERT ON custom_notes BEGIN DELETE FROM efforts; END")
            with self.assertRaises(sqlite3.Error):
                gj.execute_sql(conn, "INSERT INTO custom_notes VALUES (1, 'boom')")

            # core tables remain intact and readable
            res, _, _ = gj.execute_sql(conn, "SELECT id, title FROM efforts")
            self.assertEqual(res[0][1], [(self.eid, "seed effort")])
            res, _, _ = gj.execute_sql(conn, "PRAGMA table_info(efforts)")
            self.assertTrue(any(r[1] == "title" for r in res[0][1]))
        finally:
            conn.close()

    def test_readonly_mode(self):
        import sqlite3
        conn = gj.sql_conn()
        gj.execute_sql(conn, "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT); INSERT INTO notes VALUES (1, 'a');")
        conn.close()

        ro = gj.sql_conn(readonly=True)
        try:
            for ok in [
                "SELECT * FROM efforts",
                "SELECT * FROM notes",
                "WITH x AS (SELECT 1 AS n) SELECT n FROM x",
                "EXPLAIN QUERY PLAN SELECT * FROM efforts",
                "PRAGMA table_info(notes)",
                "PRAGMA journal_mode",
                "BEGIN; SELECT COUNT(*) FROM efforts; COMMIT;",
            ]:
                res, _, _ = gj.execute_sql(ro, ok, readonly=True)
                self.assertTrue(len(res) >= 1)
            for bad in [
                "INSERT INTO notes VALUES (2, 'b')",
                "UPDATE notes SET body = 'x'",
                "DELETE FROM notes",
                "CREATE TABLE extra (x INT)",
                "DROP TABLE notes",
                "PRAGMA query_only = OFF",
                "PRAGMA foreign_keys = OFF",
                "PRAGMA user_version = 7",
            ]:
                with self.subTest(sql=bad):
                    with self.assertRaises(sqlite3.Error):
                        gj.execute_sql(ro, bad, readonly=True)
        finally:
            ro.close()

    def test_atomic_rollback_on_multi_statement_error(self):
        import sqlite3
        conn = gj.sql_conn()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                gj.execute_sql(conn, """
                    CREATE TABLE atomic_test (id INTEGER PRIMARY KEY);
                    INSERT INTO atomic_test VALUES (1);
                    INSERT INTO atomic_test VALUES (1);
                """)
            res, _, _ = gj.execute_sql(
                conn, "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'atomic_test'")
            self.assertEqual(res[0][1], [])
        finally:
            conn.close()

    def test_duplicate_columns_blobs_and_formats(self):
        import base64
        conn = gj.sql_conn()
        try:
            gj.execute_sql(conn, """
                CREATE TABLE items (id INTEGER PRIMARY KEY, effort_id INTEGER, note TEXT, raw BLOB);
                INSERT INTO items VALUES (10, %d, 'line1\nline2', X'deadbeef');
                INSERT INTO items VALUES (11, %d, NULL, NULL);
            """ % (self.eid, self.eid))
            res, ch, lr = gj.execute_sql(
                conn, "SELECT i.id, e.id, i.note, i.raw FROM items i JOIN efforts e ON e.id = i.effort_id ORDER BY i.id")
        finally:
            conn.close()

        j = json.loads(gj.format_sql_results(res, ch, lr, "json"))
        self.assertEqual(len(j), 2)
        self.assertEqual(j[0]["id"], 10)
        self.assertEqual(j[0]["id_2"], self.eid)
        self.assertEqual(j[0]["note"], "line1\nline2")
        self.assertEqual(base64.b64decode(j[0]["raw"]), b"\xde\xad\xbe\xef")
        self.assertIsNone(j[1]["note"])

        jl = [json.loads(line) for line in gj.format_sql_results(res, ch, lr, "jsonl").splitlines()]
        self.assertEqual(jl, j)

        tbl = gj.format_sql_results(res, ch, lr, "table")
        self.assertIn("line1\\nline2", tbl)
        self.assertIn("X'deadbeef'", tbl)
        self.assertIn("NULL", tbl)

        csv_out = gj.format_sql_results(res, ch, lr, "csv")
        self.assertIn("id,id,note,raw", csv_out)
        self.assertIn("X'deadbeef'", csv_out)

        tsv_out = gj.format_sql_results(res, ch, lr, "tsv")
        self.assertIn("id\tid\tnote\traw", tsv_out)

        # empty result sets and write-only summary
        empty = [(["id"], [])]
        self.assertEqual(gj.format_sql_results(empty, 0, None, "json"), "[]")
        self.assertEqual(gj.format_sql_results(empty, 0, None, "jsonl"), "")
        self.assertIn("(0 rows)", gj.format_sql_results(empty, 0, None, "table"))
        self.assertEqual(json.loads(gj.format_sql_results([], 3, 9, "json")),
                         {"ok": True, "changes": 3, "last_insert_rowid": 9})
        self.assertEqual(gj.format_sql_results([], 1, None, "table"), "ok (1 row changed)")
        self.assertEqual(gj.format_sql_results([], 0, None, "table"), "ok")
        self.assertEqual(gj.format_sql_results([], 2, None, "csv"), "")

    def test_cli_inputs_schema_and_errors(self):
        # --path
        code, out, err = self.run_cli(["sql", "--path"])
        self.assertEqual((code, out.strip()), (0, str(gj.DB_PATH)))

        # --schema before custom tables
        code, out, err = self.run_cli(["sql", "--schema"])
        self.assertEqual(code, 0)
        self.assertIn("(none yet", out)
        self.assertIn("efforts (1 row):", out)

        # -f script creating table, index, view, FTS5, broken view, trigger
        sql_file = self.tmp / "init.sql"
        sql_file.write_text("""
            CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            CREATE INDEX kv_v ON kv(v);
            CREATE VIEW kv_view AS SELECT k, v FROM kv;
            CREATE VIRTUAL TABLE kv_fts USING fts5(k, v);
            CREATE TABLE tmp_drop (x INT);
            CREATE VIEW broken_v AS SELECT x FROM tmp_drop;
            DROP TABLE tmp_drop;
            CREATE TRIGGER kv_ai AFTER INSERT ON kv BEGIN INSERT INTO kv_fts VALUES (new.k, new.v); END;
        """)
        code, out, err = self.run_cli(["sql", "-f", str(sql_file)])
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["ok"])

        # -p positional params (including '=' and quotes)
        code, out, err = self.run_cli(
            ["sql", "INSERT INTO kv(k, v) VALUES (?, ?)", "-p", "url", "-p", "https://x?a=1&b='2'"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["changes"], 1)

        # --params named dict + stdin '-'
        code, out, err = self.run_cli(
            ["sql", "-", "--params", '{"k": "url"}'], stdin_text="SELECT k, v FROM kv WHERE k = :k")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), [{"k": "url", "v": "https://x?a=1&b='2'"}])

        # piped stdin with no positional arg
        code, out, err = self.run_cli(["sql", "--ro", "--format", "table"], stdin_text="SELECT k FROM kv")
        self.assertEqual(code, 0, err)
        self.assertIn("url", out)

        # --schema text and --json hide FTS5 shadow tables and handle uncountable views
        code, out, err = self.run_cli(["sql", "--schema"])
        self.assertEqual(code, 0, err)
        self.assertIn("-- table kv (1 row)", out)
        self.assertIn("-- virtual table kv_fts (1 row)", out)
        self.assertIn("-- view broken_v (?)", out)
        self.assertIn("-- view kv_view (1 row)", out)
        self.assertIn("-- index kv_v on kv", out)
        self.assertIn("-- trigger kv_ai on kv", out)
        self.assertNotIn("kv_fts_data", out)
        self.assertNotIn("kv_fts_idx", out)

        code, out, err = self.run_cli(["sql", "--schema", "--json"])
        self.assertEqual(code, 0, err)
        info = json.loads(out)
        self.assertEqual([c["name"] for c in info["core"]], list(gj.CORE_TABLE_ORDER))
        names = [c["name"] for c in info["custom"]]
        self.assertIn("kv", names)
        self.assertIn("kv_fts", names)
        self.assertNotIn("kv_fts_data", names)

        # CLI error cases
        code, _, err = self.run_cli(["sql", "DELETE FROM efforts"])
        self.assertEqual(code, 1)
        self.assertIn("core gj tables", err)

        code, _, err = self.run_cli(["sql", "--ro", "INSERT INTO kv VALUES ('x', 'y')"])
        self.assertEqual(code, 1)
        self.assertIn("read-only mode", err)

        for bad_argv in [
            ["sql", "SELECT ?", "-p", "1", "--params", "[1]"],
            ["sql", "SELECT 1", "-f", str(sql_file)],
            ["sql", "-", "-f", str(sql_file)],
            ["sql", "--schema", "SELECT 1"],
            ["sql", "--path", "SELECT 1"],
            ["sql", "--schema", "--format", "table"],
            ["sql", "--json", "--format", "table", "SELECT 1"],
            ["sql", "SELECT ?; SELECT ?", "-p", "1"],
            ["sql", "SELECT ?", "--params", "not-json"],
            ["sql", "SELECT ?", "--params", "123"],
            ["sql", "-f", str(self.tmp / "missing.sql")],
            ["sql", "BEGIN; INSERT INTO kv VALUES ('uncommitted', 'v');"],
        ]:
            code, _, err = self.run_cli(bad_argv)
            self.assertEqual(code, 1, bad_argv)
        # uncommitted BEGIN must have been rolled back
        code, out, err = self.run_cli(["sql", "SELECT k FROM kv WHERE k = 'uncommitted'"])
        self.assertEqual((code, json.loads(out)), (0, []))

    def test_rm_fk_safeguard(self):
        conn = gj.sql_conn()
        gj.execute_sql(conn, """
            CREATE TABLE strict_ref (id INTEGER PRIMARY KEY, effort_id INTEGER REFERENCES efforts(id));
            INSERT INTO strict_ref VALUES (1, %d);
        """ % self.eid)
        conn.close()

        code, _, err = self.run_cli(["rm", str(self.eid)])
        self.assertEqual(code, 1)
        self.assertIn("referenced by a custom table", err)

        # replace with ON DELETE SET NULL -> gj rm succeeds
        conn = gj.sql_conn()
        gj.execute_sql(conn, """
            DROP TABLE strict_ref;
            CREATE TABLE soft_ref (id INTEGER PRIMARY KEY, effort_id INTEGER REFERENCES efforts(id) ON DELETE SET NULL);
            INSERT INTO soft_ref VALUES (1, %d);
        """ % self.eid)
        conn.close()

        code, out, err = self.run_cli(["rm", str(self.eid)])
        self.assertEqual(code, 0, err)
        self.assertIn("deleted", out)
        conn = gj.sql_conn(readonly=True)
        res, _, _ = gj.execute_sql(conn, "SELECT effort_id FROM soft_ref", readonly=True)
        conn.close()
        self.assertEqual(res[0][1], [(None,)])

    def test_install_includes_sql_instructions(self):
        self.assertIn("gj sql --schema", gj.INSTRUCTIONS)
        self.assertIn("Persistent agent memory", gj.INSTRUCTIONS)
        self.assertIn("coordinate long-running", gj.INSTRUCTIONS)
        self.assertIn("MCP server tools", gj.INSTRUCTIONS)


class Mcp(unittest.TestCase):
    def setUp(self):
        self.prev_db = gj.DB_PATH
        self.tmp = Path(tempfile.mkdtemp())
        gj.DB_PATH = self.tmp / "mcp.db"
        conn = gj.db()
        t = time.time()
        self.eid = conn.execute(
            "INSERT INTO efforts(title, status, repo, created_at, updated_at) "
            "VALUES ('mcp seed', 'active', 'org/repo', ?, ?)", (t, t)).lastrowid
        conn.commit()
        conn.close()

    def tearDown(self):
        gj.DB_PATH = self.prev_db

    def test_protocol_handshake_and_errors(self):
        import io
        # initialize negotiates known version and falls back for unknown
        r = gj.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(r["result"]["serverInfo"]["name"], "gj")
        self.assertIn("tools", r["result"]["capabilities"])
        self.assertIn("efforts", r["result"]["instructions"])
        self.assertIn("Persistent SQLite memory system", r["result"]["instructions"])

        r2 = gj.mcp_handle({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                            "params": {"protocolVersion": "2099-01-01"}})
        self.assertEqual(r2["result"]["protocolVersion"], gj.MCP_DEFAULT_VERSION)

        # notifications produce no response; id=0 is preserved
        self.assertIsNone(gj.mcp_handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(gj.mcp_handle({"jsonrpc": "2.0", "id": 0, "method": "ping"}),
                         {"jsonrpc": "2.0", "id": 0, "result": {}})

        # tools/list exposes SQL + Hive tools with flat schemas (no oneOf or untyped arrays)
        tl = gj.mcp_handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = {t["name"]: t for t in tl["result"]["tools"]}
        self.assertEqual(set(tools), {"schema", "query", "sql"} | gj.HIVE_MCP_TOOLS)
        self.assertTrue(tools["schema"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["query"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["hive_status"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["sql"]["annotations"]["readOnlyHint"])
        for t in tools.values():
            raw = json.dumps(t["inputSchema"])
            self.assertNotIn("oneOf", raw)
            for prop in t["inputSchema"]["properties"].values():
                self.assertIn(prop["type"], ("string", "boolean", "integer", "number", "array"))
                if prop["type"] == "array":
                    self.assertIn("items", prop)
                    self.assertIn("type", prop["items"])

        # error codes
        self.assertEqual(gj.mcp_handle({"jsonrpc": "2.0", "id": 4, "method": "no/such"})["error"]["code"], -32601)
        self.assertEqual(gj.mcp_handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                        "params": {"name": "nope", "arguments": {}}})["error"]["code"], -32602)
        self.assertEqual(gj.mcp_handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                        "params": {"name": "sql", "arguments": "bad"}})["error"]["code"], -32602)

        # mcp_serve survives malformed JSON and keeps handling subsequent lines
        inp = io.StringIO("not json\n\n" + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n")
        out = io.StringIO()
        gj.mcp_serve(inp, out)
        resps = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(resps), 2)
        self.assertEqual(resps[0]["error"]["code"], -32700)
        self.assertEqual(resps[1], {"jsonrpc": "2.0", "id": 7, "result": {}})

    def test_tools_end_to_end(self):
        call = lambda name, arguments=None: gj.mcp_handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}})["result"]

        # schema before custom tables
        r = call("schema")
        self.assertFalse(r["isError"])
        self.assertIn("(none yet", r["content"][0]["text"])
        self.assertIn("efforts (1 row):", r["content"][0]["text"])

        # sql creates table + FTS5 + trigger + view joining efforts
        r = call("sql", {"query": """
            CREATE TABLE notes (
                id INTEGER PRIMARY KEY,
                effort_id INTEGER REFERENCES efforts(id) ON DELETE SET NULL,
                body TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE notes_fts USING fts5(body, content='notes', content_rowid='id');
            CREATE TRIGGER notes_ai AFTER INSERT ON notes BEGIN
                INSERT INTO notes_fts(rowid, body) VALUES (new.id, new.body);
            END;
            CREATE VIEW effort_notes AS
                SELECT n.id, n.body, e.title FROM notes n JOIN efforts e ON e.id = n.effort_id;
        """})
        self.assertFalse(r["isError"], r)

        # insert with JSON-string params (array) and named dict
        r = call("sql", {"query": "INSERT INTO notes(effort_id, body) VALUES (?, ?) RETURNING id",
                         "params": json.dumps([self.eid, "sandbox safe memory"])})
        self.assertFalse(r["isError"], r)
        self.assertEqual(json.loads(r["content"][0]["text"]), [{"id": 1}])

        r = call("sql", {"query": "INSERT INTO notes(effort_id, body) VALUES (:eid, :body)",
                         "params": {"eid": self.eid, "body": "second note"}})
        self.assertFalse(r["isError"], r)
        self.assertEqual(json.loads(r["content"][0]["text"])["changes"], 1)

        # query tool reads FTS5 + view cleanly, and blocks writes
        r = call("query", {"query": "SELECT n.id, e.title FROM notes_fts f JOIN notes n ON n.id = f.rowid "
                                    "JOIN effort_notes e ON e.id = n.id WHERE notes_fts MATCH 'sandbox'",
                           "format": "table"})
        self.assertFalse(r["isError"], r)
        self.assertIn("mcp seed", r["content"][0]["text"])

        r = call("query", {"query": "INSERT INTO notes(effort_id, body) VALUES (1, 'nope')"})
        self.assertTrue(r["isError"])
        self.assertIn("read-only mode", r["content"][0]["text"])

        # sql tool blocks core table mutations and bad inputs cleanly (isError=True, no crash)
        for bad in [
            {"query": "DELETE FROM efforts"},
            {"query": "DROP TABLE prs"},
            {"query": "ATTACH DATABASE ':memory:' AS x"},
            {"query": "PRAGMA writable_schema = ON"},
            {"query": "SELECT ?", "params": "not-json"},
            {"query": "SELECT 1", "format": "xml"},
            {"query": "SELECT 1", "readonly": "false"},
            {"query": "BEGIN; INSERT INTO notes VALUES (9, 1, 'x');"},
            {"query": 123},
        ]:
            r = call("sql", bad)
            self.assertTrue(r["isError"], bad)

        # schema json reflects custom objects and hides shadow tables
        r = call("schema", {"format": "json"})
        self.assertFalse(r["isError"])
        info = json.loads(r["content"][0]["text"])
        names = [c["name"] for c in info["custom"]]
        self.assertIn("notes", names)
        self.assertIn("notes_fts", names)
        self.assertIn("effort_notes", names)
        self.assertNotIn("notes_fts_data", names)

    def test_install_mcp_and_codex_rules_all_agents(self):
        d = self.tmp / "home"
        for sub in (".claude", ".codex", ".grok", ".gemini/config"):
            (d / sub).mkdir(parents=True)
        (d / ".claude.json").write_text(json.dumps({
            "mcpServers": {"sites": {"type": "http", "url": "https://example.com/mcp"}}
        }) + "\n")
        (d / ".gemini/config/mcp_config.json").write_text("")   # empty file like fresh Antigravity
        (d / ".codex/config.toml").write_text('model = "gpt-6"\n')
        (d / ".grok/config.toml").write_text('[cli]\ninstaller = "internal"\n')

        prev_targets = dict(gj.TARGETS)
        prev_mcp = dict(gj.MCP_TARGETS)
        prev_rules = gj.CODEX_RULES
        gj.TARGETS.update({
            "claude": d / ".claude/CLAUDE.md",
            "codex": d / ".codex/AGENTS.md",
            "grok": d / ".grok/AGENTS.md",
            "gemini": d / ".gemini/config/GEMINI.md",
        })
        gj.MCP_TARGETS.update({
            "claude": d / ".claude.json",
            "codex": d / ".codex/config.toml",
            "grok": d / ".grok/config.toml",
            "gemini": d / ".gemini/config/mcp_config.json",
        })
        gj.CODEX_RULES = d / ".codex/rules/gj.rules"
        try:
            args = type("A", (), {"agents": [], "uninstall": False})
            gj.cmd_install(args)
            gj.cmd_install(args)   # idempotent

            # claude preserves existing server and adds gj
            cj = json.loads((d / ".claude.json").read_text())
            self.assertIn("sites", cj["mcpServers"])
            self.assertEqual(cj["mcpServers"]["gj"]["type"], "stdio")
            self.assertEqual(cj["mcpServers"]["gj"]["args"][-1], "mcp")

            # gemini handles empty mcp_config.json
            gm = json.loads((d / ".gemini/config/mcp_config.json").read_text())
            self.assertEqual(gm["mcpServers"]["gj"]["args"][-1], "mcp")

            # codex has single sandbox block, single mcp block, and gj.rules
            cx = (d / ".codex/config.toml").read_text()
            self.assertEqual(cx.count("# gj:begin"), 1)
            self.assertEqual(cx.count("# gj:mcp:begin"), 1)
            self.assertIn("[mcp_servers.gj]", cx)
            self.assertTrue(gj.CODEX_RULES.exists())
            rules_txt = gj.CODEX_RULES.read_text()
            self.assertNotIn('pattern=["gj"], decision="allow"', rules_txt)
            self.assertIn('"start"', rules_txt)
            self.assertIn('pattern=["gj", "_supervise"], decision="forbidden"', rules_txt)
            self.assertIn('"mcp"', rules_txt)

            # grok has single mcp block with enabled = true
            gk = (d / ".grok/config.toml").read_text()
            self.assertEqual(gk.count("# gj:mcp:begin"), 1)
            self.assertIn("enabled = true", gk)

            # uninstall removes everything cleanly even if AGENTS.md marker was already deleted
            (d / ".codex/AGENTS.md").write_text("# custom\n")
            args.uninstall = True
            gj.cmd_install(args)
            cj = json.loads((d / ".claude.json").read_text())
            self.assertIn("sites", cj["mcpServers"])
            self.assertNotIn("gj", cj["mcpServers"])
            self.assertNotIn("gj", json.loads((d / ".gemini/config/mcp_config.json").read_text())["mcpServers"])
            self.assertNotIn("[mcp_servers.gj]", (d / ".codex/config.toml").read_text())
            self.assertNotIn("[sandbox_workspace_write]", (d / ".codex/config.toml").read_text())
            self.assertFalse(gj.CODEX_RULES.exists())
            self.assertNotIn("[mcp_servers.gj]", (d / ".grok/config.toml").read_text())

            # user-managed [mcp_servers.gj] and gj.rules are never clobbered or removed
            (d / ".codex/config.toml").write_text('[mcp_servers.gj]\ncommand = "/custom/gj"\n')
            gj.CODEX_RULES.parent.mkdir(parents=True, exist_ok=True)
            gj.CODEX_RULES.write_text("# mine\n")
            args.uninstall = False
            gj.cmd_install(args)
            self.assertIn('command = "/custom/gj"', (d / ".codex/config.toml").read_text())
            self.assertEqual(gj.CODEX_RULES.read_text(), "# mine\n")
            args.uninstall = True
            gj.cmd_install(args)
            self.assertIn('command = "/custom/gj"', (d / ".codex/config.toml").read_text())
            self.assertEqual(gj.CODEX_RULES.read_text(), "# mine\n")
        finally:
            gj.TARGETS.clear()
            gj.TARGETS.update(prev_targets)
            gj.MCP_TARGETS.clear()
            gj.MCP_TARGETS.update(prev_mcp)
            gj.CODEX_RULES = prev_rules

    def test_cli_sandbox_db_error_message(self):
        import contextlib
        import io
        # Point DB_PATH to a directory path so sqlite3 raises OperationalError: unable to open database file
        bad_dir = self.tmp / "is_a_dir"
        bad_dir.mkdir()
        gj.DB_PATH = bad_dir
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                gj.main(["ls"])
        self.assertIn("couldn't open", str(ctx.exception))
        self.assertIn("MCP server", str(ctx.exception))

    def test_subprocess_mcp_stdio(self):
        import subprocess
        import sys
        env = dict(os.environ, GJ_DB=str(self.tmp / "sub_mcp.db"))
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "sql", "arguments": {
                 "query": "CREATE TABLE mem (k TEXT PRIMARY KEY, v TEXT); INSERT INTO mem VALUES ('a', 'hello');"
             }}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "query", "arguments": {"query": "SELECT * FROM mem"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "schema", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
             "params": {"name": "sql", "arguments": {"query": "DELETE FROM efforts"}}},
        ]
        payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
        p = subprocess.run([sys.executable, str(HERE / "gj"), "mcp"], input=payload,
                           capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, "")
        resps = [json.loads(line) for line in p.stdout.splitlines()]
        self.assertEqual([r["id"] for r in resps], [1, 2, 3, 4, 5, 6])
        self.assertEqual(resps[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(len(resps[1]["result"]["tools"]), 3 + len(gj.HIVE_MCP_TOOLS))
        self.assertFalse(resps[2]["result"]["isError"])
        self.assertEqual(json.loads(resps[3]["result"]["content"][0]["text"]), [{"k": "a", "v": "hello"}])
        self.assertIn("-- table mem (1 row)", resps[4]["result"]["content"][0]["text"])
        self.assertTrue(resps[5]["result"]["isError"])
        self.assertIn("core gj tables", resps[5]["result"]["content"][0]["text"])


class DroneLog(unittest.TestCase):
    def test_claude(self):
        lines = [
            {"type": "system", "subtype": "init", "model": "sonnet"},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "Checking the tests"},
                {"type": "tool_use", "name": "Bash", "input": {"command": "python3 test_gj.py"}},
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "gj"}},
                {"type": "tool_use", "name": "Write", "input": {"file_path": "example.txt"}},
                {"type": "tool_use", "name": "Grep", "input": {"pattern": "needle"}},
            ]}},
            {"type": "result", "is_error": False, "result": "All passed"},
            {"type": "result", "is_error": True, "result": "Out of turns"},
        ]
        events = gj.parse_drone_log_events("\n".join(map(json.dumps, lines)))
        self.assertEqual([e["kind"] for e in events], ["meta", "msg", "shell", "edit", "edit", "tool", "msg", "err"])
        for event, expected in zip(events, ["sonnet", "Checking", "python3", "gj", "example.txt", "needle",
                                            "All passed", "Out of turns"]):
            self.assertEqual(set(event), {"kind", "title", "detail"})
            self.assertIn(expected, event["title"] + event["detail"])

    def test_codex(self):
        lines = [
            {"type": "thread.started", "thread_id": "codex-123"},
            {"type": "item.started", "item": {"type": "command_execution", "command": "pwd"}},
            {"type": "item.completed", "item": {"type": "command_execution", "command": "pwd",
                                                "aggregated_output": "/tmp/hive", "exit_code": 0}},
            {"type": "item.completed", "item": {"type": "file_change", "changes": [
                {"kind": "update", "path": "gj"}, {"kind": "add", "path": "tests.py"}]}},
            {"type": "item.started", "item": {"type": "mcp_tool_call", "server": "gj", "tool": "schema"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Finished"}},
            {"type": "item.completed", "item": {"type": "error", "message": "Bad item"}},
            {"type": "error", "message": "Disconnected"},
            {"type": "turn.failed", "error": {"message": "No connection"}},
        ]
        events = gj.parse_drone_log_events("\n".join(map(json.dumps, lines)))
        self.assertEqual([e["kind"] for e in events],
                         ["meta", "shell", "shell", "edit", "tool", "msg", "err", "err", "err"])
        for event, expected in zip(events, ["codex-123", "pwd", "/tmp/hive", "tests.py", "schema",
                                            "Finished", "Bad item", "Disconnected", "No connection"]):
            self.assertIn(expected, event["title"] + event["detail"])

    def test_supervisor_plain_and_malformed_lines(self):
        raw = ('\n--- spawn 12:00 (pid 1) ---\nstarting up\n--- resume 12:01 (pid 2) ---\n'
               '--- supervisor error: no binary ---\nERROR: missing file\n'
               '{"type":"assistant","message":null}\n{"type":"item.started","item":[]}\n{"unfinished":')
        events = gj.parse_drone_log_events(raw)
        self.assertEqual([e["kind"] for e in events], ["meta", "meta", "meta", "err", "err", "meta"])
        self.assertIn("supervisor error", events[3]["title"])
        self.assertIn("unfinished", events[-1]["title"])
        self.assertEqual(gj.parse_drone_log_events("", max_events=3), [])
        self.assertEqual(gj.parse_drone_log_events(raw, max_events=0), [])
        self.assertEqual(gj.parse_drone_log_events(raw, max_events=2), events[-2:])

    def test_clip_and_cap_individual_events_within_one_line(self):
        raw = json.dumps({"type": "assistant", "message": {"content": [
            {"type": "text", "text": value} for value in ("first", "second", "x" * 10000)]}})
        events = gj.parse_drone_log_events(raw, max_events=2)
        self.assertEqual([e["kind"] for e in events], ["msg", "msg"])
        self.assertIn("second", events[0]["title"])
        for key in ("title", "detail"):
            self.assertLessEqual(len(events[1][key]), 2000)
            self.assertTrue(events[1][key].endswith("…"))

    def test_tail_drone_log_drops_partial_leading_line(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "task.jsonl"
            line1 = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": ("x" * 120) + " error"}})
            line2 = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "clean second"}})
            line3 = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "clean third"}})
            p.write_text("\n".join([line1, line2, line3]) + "\n")
            # Cut mid-way through line1: raw tail stays bounded, event parser drops the partial leading line
            tail, truncated = gj._tail_drone_log_meta(str(p), max_bytes=len(line2) + len(line3) + 25)
            self.assertTrue(truncated)
            self.assertIn("error", tail.split("\n", 1)[0])
            self.assertEqual(len(tail), len(line2) + len(line3) + 25)
            events = gj.parse_drone_log_events(tail, drop_leading_partial=truncated)
            self.assertEqual([e["kind"] for e in events], ["msg", "msg"])
            self.assertIn("clean second", events[0]["title"])
            # Exact line boundary cut preserves line2 without dropping it
            exact, exact_trunc = gj._tail_drone_log_meta(str(p), max_bytes=len(line2) + len(line3) + 2)
            self.assertFalse(exact_trunc)
            self.assertTrue(exact.startswith(line2), exact)
            self.assertEqual(len(gj.parse_drone_log_events(exact, drop_leading_partial=exact_trunc)), 2)
            # Oversized final record > max_bytes preserves bounded raw tail & events with and without trailing newline
            for suffix in ("\n", ""):
                big = Path(td) / ("big_%d.jsonl" % len(suffix))
                payload = ("prefix\n" + "fatal: " + ("z" * 3000) + " TAIL_MARKER" + suffix)
                big.write_text(payload)
                raw_tail = gj.tail_drone_log(str(big), max_bytes=2048)
                self.assertEqual(len(raw_tail), 2048)
                self.assertIn("TAIL_MARKER", raw_tail)
                meta_tail, meta_trunc = gj._tail_drone_log_meta(str(big), max_bytes=1024)
                self.assertTrue(meta_trunc)
                big_events = gj.parse_drone_log_events(meta_tail, drop_leading_partial=meta_trunc)
                self.assertEqual(len(big_events), 1)
                self.assertEqual(big_events[0]["kind"], "meta")
                self.assertIn("TAIL_MARKER", big_events[0]["title"] + big_events[0]["detail"])
            # Oversized record (>64 KiB) followed by Codex turn.completed emits neutral meta fallback, not []
            codex_big = Path(td) / "codex_turn_completed.jsonl"
            big_msg = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": ("m" * 70000) + " error"}})
            turn_done = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100}})
            codex_big.write_text(big_msg + "\n" + turn_done + "\n")
            c_tail, c_trunc = gj._tail_drone_log_meta(str(codex_big), max_bytes=65536)
            self.assertTrue(c_trunc)
            self.assertIn("error", c_tail.split("\n", 1)[0])
            self.assertEqual(len(c_tail.encode("utf-8")), 65536)
            c_events = gj.parse_drone_log_events(c_tail, drop_leading_partial=c_trunc)
            self.assertEqual([e["kind"] for e in c_events], ["meta"])
            self.assertLessEqual(len(c_events[0]["detail"]), 2000)
            # Cutting mid-UTF-8 multibyte sequence skips leading continuation bytes and stays <= max_bytes
            mb = Path(td) / "multibyte.jsonl"
            mb.write_text("—" * 25000 + "\n", encoding="utf-8")
            for mb_limit in (65536, 65535, 65534):
                mb_tail, mb_trunc = gj._tail_drone_log_meta(str(mb), max_bytes=mb_limit)
                self.assertTrue(mb_trunc)
                self.assertNotIn("\ufffd", mb_tail)
                self.assertLessEqual(len(mb_tail.encode("utf-8")), mb_limit)
            # Concurrent appends between seek(0, 2) and read() cannot exceed max_bytes
            grow = Path(td) / "growing.jsonl"
            grow.write_bytes(b"a" * 5000)
            real_open = open
            class _GrowingFile:
                def __init__(self, f, path, append_bytes):
                    self._f = f
                    self._path = path
                    self._append = append_bytes
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return self._f.__exit__(*a)
                def seek(self, *a):
                    return self._f.seek(*a)
                def tell(self):
                    pos = self._f.tell()
                    if self._append:
                        with real_open(self._path, "ab") as w:
                            w.write(self._append)
                        self._append = b""
                    return pos
                def read(self, n=-1):
                    return self._f.read(n)
            for max_b, init_b in ((4096, b"a" * 5000), (8192, b"b" * 3000)):
                grow.write_bytes(init_b)
                orig_open = gj.open if hasattr(gj, "open") else None
                gj.open = lambda path, mode="r", *a, _ab=b"c" * 100000, **kw: _GrowingFile(real_open(path, mode, *a, **kw), path, _ab)
                try:
                    bounded_tail, _ = gj._tail_drone_log_meta(str(grow), max_bytes=max_b)
                finally:
                    if orig_open is None:
                        delattr(gj, "open")
                    else:
                        gj.open = orig_open
                self.assertLessEqual(len(bounded_tail.encode("utf-8")), max_b)


class Hive(unittest.TestCase):
    def setUp(self):
        self.prev_db = gj.DB_PATH
        self._saved_caller_env = {
            k: os.environ.pop(k, None)
            for k in (
                "GJ_TASK_ID", "GJ_SWARM", "GJ_JUDGEMENT_ID", "GJ_SUBJECT_TASK_ID",
                "GJ_KEEP_JUDGE_WORKTREE", "GJ_JUDGE_CODEX_SANDBOX",
                "ANTIGRAVITY_CONVERSATION_ID",
                "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "GROK_SESSION_ID",
            )
        }
        self.addCleanup(self._restore_caller_env)
        self.tmp = Path(tempfile.mkdtemp())
        gj.DB_PATH = self.tmp / "hive.db"
        self.repo = self.tmp / "demo-repo"
        self.repo.mkdir()
        self._git(self.repo, "init", "-b", "master")
        self._git(self.repo, "config", "user.email", "test@example.com")
        self._git(self.repo, "config", "user.name", "Test")
        (self.repo / "README.md").write_text("hello\n")
        self._git(self.repo, "add", "README.md")
        self._git(self.repo, "commit", "-m", "init")

    def _restore_caller_env(self):
        for k, v in self._saved_caller_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def tearDown(self):
        gj.DB_PATH = self.prev_db

    def _git(self, cwd, *args):
        import subprocess
        r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
        return r.stdout.strip()

    def _write_fake_bin(self, name, body):
        p = self.tmp / name
        p.write_text("#!/usr/bin/env python3\n" + body)
        p.chmod(0o755)
        return str(p)

    def test_swarm_supply_cap_no_acks_and_no_gemini_spawn(self):
        conn = gj.db()
        try:
            with self.assertRaises(ValueError):
                gj.hive_swarm_create(conn, "too-big", max_supply=11)
            sw = gj.hive_swarm_create(conn, "brood1", goal="ship hive", repo_root=str(self.repo), max_supply=2)
            self.assertEqual(sw["max_supply"], 2)

            # Gemini task tracked via task_create counts against supply cap
            t1 = gj.hive_task_create(conn, "brood1", "research", harness="gemini", status="in_progress",
                                     assignee="zergling-1")
            t2 = gj.hive_task_create(conn, "brood1", "build", harness="codex", status="claimed", assignee="drone-1")
            self.assertEqual(gj.active_supply(conn, sw["id"]), 2)
            with self.assertRaises(ValueError) as ctx:
                gj.hive_task_create(conn, "brood1", "overflow", harness="claude", status="in_progress")
            self.assertIn("supply cap", str(ctx.exception))

            # Finishing one frees supply
            gj.hive_task_update(conn, t1["id"], status="done", result_summary="found root cause")
            self.assertEqual(gj.active_supply(conn, sw["id"]), 1)

            # gj strictly refuses spawning gemini
            with self.assertRaises(ValueError) as gctx:
                gj.hive_spawn_drone(conn, "brood1", "no-gem", "do work", "gemini")
            self.assertIn("does not spawn gemini", str(gctx.exception))

            # No acks allowed on signal bus
            with self.assertRaises(ValueError):
                gj.hive_signal_post(conn, "brood1", "drone-1", "overlord", "ACK", "got it")
            sig = gj.hive_signal_post(conn, "brood1", "drone-1", "overlord", "BLOCKED", "missing fixture",
                                      task_id=t2["id"])
            res = gj.hive_signal_resolve(conn, sig["id"], "added fixture")
            self.assertIsNotNone(res["resolved_at"])

            # Reports update swarm timestamps
            gj.hive_report_post(conn, "hourly", "overlord:brood1", "## Status\n- good", swarm_ref="brood1")
            gj.hive_report_post(conn, "meta_2h", "overlord:brood1", "## Meta\n- on track", swarm_ref="brood1")
            refreshed = gj.hive_get_swarm(conn, "brood1")
            self.assertGreater(refreshed["last_report_at"], 0)
            self.assertGreater(refreshed["last_meta_at"], 0)
        finally:
            conn.close()

    def test_worktree_isolation_and_relative_paths(self):
        # Refuse primary checkout and subdirectories inside primary checkout
        with self.assertRaises(ValueError) as ctx:
            gj.ensure_worktree(str(self.repo), "bad", worktree=str(self.repo))
        self.assertIn("primary checkout", str(ctx.exception))
        sub = self.repo / "subdir"
        sub.mkdir()
        with self.assertRaises(ValueError):
            gj.ensure_worktree(str(self.repo), "sub", worktree=str(sub))

        # Refuse worktree belonging to a different git repo
        other = self.tmp / "other-repo"
        other.mkdir()
        self._git(other, "init", "-b", "master")
        self._git(other, "config", "user.email", "t@e.com")
        self._git(other, "config", "user.name", "T")
        (other / "a.txt").write_text("a\n")
        self._git(other, "add", "a.txt")
        self._git(other, "commit", "-m", "init")
        with self.assertRaises(ValueError):
            gj.ensure_worktree(str(self.repo), "other", worktree=str(other))

        # Relative worktree path resolves consistently from an outside cwd
        prev_cwd = os.getcwd()
        outside = self.tmp / "outside"
        outside.mkdir()
        os.chdir(outside)
        try:
            wt, br = gj.ensure_worktree(str(self.repo), "rel-a", worktree="rel-wt")
            self.assertEqual(os.path.realpath(wt), os.path.realpath(str(outside / "rel-wt")))
            self.assertEqual(br, "hive/rel-a")
            self.assertTrue(Path(wt).is_dir())
            # Branch mismatch on existing worktree is rejected
            with self.assertRaises(ValueError):
                gj.ensure_worktree(str(self.repo), "rel-a", branch="hive/wrong", worktree=wt)
        finally:
            os.chdir(prev_cwd)

    def test_spawn_resume_fail_and_kill_drones(self):
        fake_codex = self._write_fake_bin("fake_codex", """
import json, os, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
assert "ANTIGRAVITY_CONVERSATION_ID" not in os.environ, "leaked antigravity env"
assert "CLAUDECODE" not in os.environ, "leaked claudecode env"
assert os.environ.get("GJ_TASK_ID"), "missing GJ_TASK_ID"
assert not (("-s" in args or "--sandbox" in args) and "--approve-for-me" in args), "conflicting codex flags"
is_resume = "resume" in args
if is_resume:
    assert "--approve-for-me" in args[:args.index("resume")], "missing --approve-for-me before resume"
    assert "--add-dir" in args[:args.index("resume")], "missing --add-dir before resume"
if "FAIL_NOW" in prompt:
    print(json.dumps({"type": "thread.started", "thread_id": "codex-fail-1"}), flush=True)
    print("fatal: simulated failure", flush=True)
    sys.exit(2)
if "SLEEP_NOW" in prompt:
    import time
    print(json.dumps({"type": "thread.started", "thread_id": "codex-sleep-1"}), flush=True)
    time.sleep(30)
    sys.exit(0)
sid = "codex-sess-1" if not is_resume else args[args.index("-o") + 2]
out_path = args[args.index("-o") + 1]
print(json.dumps({"type": "thread.started", "thread_id": sid}), flush=True)
msg = ("resumed ok: " + prompt.strip()) if is_resume else "codex built slice"
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}), flush=True)
open(out_path, "w").write(msg)
""")
        fake_claude = self._write_fake_bin("fake_claude", """
import json, os, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
assert "CLAUDECODE" not in os.environ
assert "--disallowedTools" in args
dis = args[args.index("--disallowedTools") + 1]
assert "gh pr merge" in dis
sid = args[args.index("--session-id") + 1] if "--session-id" in args else args[args.index("--resume") + 1]
print(json.dumps({"type": "result", "session_id": sid, "result": "claude finished: " + sid[:8]}), flush=True)
""")
        prev_env = {k: os.environ.get(k) for k in ("GJ_CODEX_BIN", "GJ_CLAUDE_BIN",
                                                   "ANTIGRAVITY_CONVERSATION_ID", "CLAUDECODE")}
        os.environ["GJ_CODEX_BIN"] = fake_codex
        os.environ["GJ_CLAUDE_BIN"] = fake_claude
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "parent-overlord-conv"
        os.environ["CLAUDECODE"] = "1"
        conn = gj.db()
        try:
            gj.hive_swarm_create(conn, "alpha", goal="dogfood", repo_root=str(self.repo), max_supply=5)

            # 1. Spawn codex Drone -> completes cleanly, captures thread_id & summary
            t_cx = gj.hive_spawn_drone(conn, "alpha", "codex slice", "implement X", "codex", assignee="cx1")
            self.assertEqual(t_cx["harness"], "codex")
            self._wait_task_done(conn, t_cx["id"])
            row = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_cx["id"],)).fetchone())
            self.assertEqual(row["status"], "done")
            self.assertEqual(row["session_id"], "codex-sess-1")
            self.assertEqual(row["exit_code"], 0)
            self.assertIn("codex built slice", row["result_summary"])

            # 2. Resume codex Drone -> preserves exec flags before resume & updates result_summary
            gj.hive_resume_drone(conn, t_cx["id"], "add edge case test")
            self._wait_task_done(conn, t_cx["id"])
            row2 = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_cx["id"],)).fetchone())
            self.assertEqual(row2["status"], "done")
            self.assertEqual(row2["session_id"], "codex-sess-1")
            self.assertIn("resumed ok: add edge case test", row2["result_summary"])

            # 3. Spawn claude Drone -> pre-assigned UUID, merge disallowed, env stripped
            t_cl = gj.hive_spawn_drone(conn, "alpha", "claude slice", "review Y", "claude", assignee="cl1")
            self.assertTrue(len(t_cl["session_id"]) > 10)
            self._wait_task_done(conn, t_cl["id"])
            row_cl = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_cl["id"],)).fetchone())
            self.assertEqual(row_cl["status"], "done")
            self.assertIn("claude finished", row_cl["result_summary"])

            # 4. Failing Drone -> marked blocked + posts BLOCKED signal to overlord
            t_bad = gj.hive_spawn_drone(conn, "alpha", "bad slice", "FAIL_NOW", "codex", assignee="bad1")
            self._wait_task_done(conn, t_bad["id"])
            row_bad = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_bad["id"],)).fetchone())
            self.assertEqual(row_bad["status"], "blocked")
            self.assertEqual(row_bad["exit_code"], 2)
            sig = conn.execute("SELECT * FROM hive_signals WHERE task_id = ? AND kind = 'BLOCKED'",
                               (t_bad["id"],)).fetchone()
            self.assertIsNotNone(sig)

            # 5. Running Drone -> killed cleanly via hive_kill_drone; killing finished task is rejected
            t_slp = gj.hive_spawn_drone(conn, "alpha", "sleep slice", "SLEEP_NOW", "codex", assignee="slp1")
            time.sleep(0.4)
            killed = gj.hive_kill_drone(conn, t_slp["id"], reason="spinning")
            self.assertEqual(killed["status"], "dropped")
            self.assertIsNone(killed["pid"])
            self.assertFalse(gj.pid_alive(t_slp["pid"]))
            with self.assertRaises(ValueError):
                gj.hive_kill_drone(conn, t_cx["id"])
        finally:
            conn.close()
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def _wait_task_done(self, conn, task_id, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = conn.execute("SELECT status, pid FROM hive_tasks WHERE id = ?", (task_id,)).fetchone()
            if r and r["status"] not in ("claimed", "in_progress") and not r["pid"]:
                return
            time.sleep(0.05)
        self.fail("task #%d did not finish within %.1fs" % (task_id, timeout))

    def test_decision_wait_swarm_wait_and_notifications(self):
        import contextlib
        import io
        import threading

        conn = gj.db()
        gj.hive_swarm_create(conn, "beta", goal="test waits", repo_root=str(self.repo))
        dec = gj.hive_decision_open(conn, "beta", "Use WAL", "Need concurrency",
                                    options_md="- A\n- B", recommendation="A")
        # Interrupt-only notifications: fires for open decision & overmind signal, NOT routine hourly report
        gj.hive_report_post(conn, "hourly", "overlord:beta", "routine green", swarm_ref="beta")
        gj.hive_signal_post(conn, "beta", "drone-1", "overlord", "BLOCKED", "overlord handles this")
        gj.hive_signal_post(conn, "beta", "overlord:beta", "overmind", "ESCALATE", "need human call")
        sent = []
        seen_d, seen_s = set(), set()
        n = gj.hive_notify_once(conn, seen_d, seen_s, notify=lambda t, b: sent.append((t, b)))
        self.assertEqual(n, 2)
        self.assertEqual(gj.hive_notify_once(conn, seen_d, seen_s, notify=lambda t, b: sent.append((t, b))), 0)
        conn.close()

        # decision-wait wakes immediately when Overmind replies
        def reply_soon():
            time.sleep(0.15)
            c = gj.db()
            gj.hive_decision_reply(c, dec["id"], "approved", reply="Ship option A")
            c.close()

        th = threading.Thread(target=reply_soon)
        th.start()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            gj.cmd_decision_wait(type("A", (), {"decision_id": dec["id"], "timeout": 1, "interval": 0.05})())
        th.join()
        self.assertIn("approved", out.getvalue())
        self.assertIn("Ship option A", out.getvalue())

        # swarm-wait wakes on new signal
        mark = time.time()
        def post_sig_soon():
            time.sleep(0.15)
            c = gj.db()
            gj.hive_signal_post(c, "beta", "drone-2", "overlord", "DESIGN", "new API shape")
            c.close()

        th2 = threading.Thread(target=post_sig_soon)
        th2.start()
        out2 = io.StringIO()
        with contextlib.redirect_stdout(out2):
            gj.cmd_swarm_wait(type("A", (), {"swarm": "beta", "since": mark, "timeout": 1, "interval": 0.05})())
        th2.join()
        self.assertIn("DESIGN", out2.getvalue())
        self.assertIn("new API shape", out2.getvalue())

    def _serve_json(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer

        srv = ThreadingHTTPServer(("127.0.0.1", 0), gj.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def get_json(path):
            with urllib.request.urlopen("http://127.0.0.1:%d%s" % (srv.server_port, path)) as response:
                self.assertEqual(response.status, 200)
                return json.load(response)

        return get_json

    def test_drone_log_http(self):
        conn = gj.db()
        self.addCleanup(conn.close)
        sw = gj.hive_swarm_create(conn, "inspect", repo_root=str(self.repo))
        task = gj.hive_task_create(conn, "inspect", "Fix it", spec="Check the logs", harness="codex",
                                   model="test", assignee="drone", branch="fix", worktree="/tmp/demo repo")
        get_json = self._serve_json()
        url = "/api/drone/log?id=%d" % task["id"]
        log_file = self.tmp / "drone.jsonl"
        for path in ("", str(log_file)):
            conn.execute("UPDATE hive_tasks SET log_path = ? WHERE id = ?", (path, task["id"]))
            conn.commit()
            res = get_json(url)
            self.assertEqual((res["log_path"], res["log"], res["events"]), (path, "", []))
            self.assertEqual(res["task"]["swarm_name"], "inspect")
            self.assertEqual(res["task"]["swarm_id"], sw["id"])
            self.assertEqual(res["task"]["prs"], [])
            self.assertEqual(res["task"]["resume"], "")
            self.assertFalse(res["task"]["live"]["pid_alive"])
            for field in ("id", "title", "spec", "status", "harness", "model", "assignee", "worktree", "branch",
                          "session_id", "exit_code", "result_summary", "blocker", "created_at", "started_at",
                          "finished_at", "updated_at"):
                self.assertEqual(res["task"][field], task[field])

        raw = '--- spawn test ---\n{"type":"item.completed","item":{"type":"agent_message","text":"Ready"}}\n'
        log_file.write_text(raw)
        eid = conn.execute("INSERT INTO efforts(title, created_at, updated_at) VALUES ('fix', 1, 1)").lastrowid
        pr_url = gj.add_pr(conn, eid, "https://github.com/org/demo/pull/12")
        conn.execute("UPDATE hive_tasks SET effort_id = ?, session_id = 'test-sid', exit_code = 0, "
                     "result_summary = 'Ready', status = 'pr_open' WHERE id = ?", (eid, task["id"]))
        conn.commit()
        res = get_json(url)
        self.assertEqual((res["id"], res["title"], res["log_path"], res["log"]),
                         (task["id"], task["title"], str(log_file), raw))
        self.assertEqual([e["kind"] for e in res["events"]], ["meta", "msg"])
        detail = res["task"]
        self.assertEqual(detail["exit_code"], 0)
        self.assertEqual(detail["result_summary"], "Ready")
        self.assertEqual(detail["resume"], "cd '/tmp/demo repo' && codex resume test-sid")
        self.assertEqual([p["url"] for p in detail["prs"]], [pr_url])
        self.assertNotIn("launch_token", detail)
        self.assertNotIn("launch_prompt", detail)
        self.assertEqual(detail["status"], "pr_open")
        conn.execute("UPDATE efforts SET status = 'done' WHERE id = ?", (eid,))
        conn.commit()
        self.assertEqual(get_json(url)["task"]["status"], "done")
        # Actively supervised pr_open task (with pid + launch_token) must NOT be reconciled to done
        conn.execute("UPDATE hive_tasks SET status = 'pr_open', pid = ?, launch_token = 'tok-live' WHERE id = ?",
                     (os.getpid(), task["id"]))
        conn.commit()
        self.assertEqual(get_json(url)["task"]["status"], "pr_open")
        conn.execute("UPDATE hive_tasks SET pid = NULL, launch_token = '' WHERE id = ?", (task["id"],))
        conn.commit()

        # Over-64KiB log cut mid-JSONL-line keeps bounded raw tail and omits spurious leading ERR event
        big_prefix = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": ("a" * 70000) + " error"}})
        clean_tail = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Final clean msg"}})
        log_file.write_text(big_prefix + "\n" + clean_tail + "\n")
        big_res = get_json(url)
        self.assertIn("error", big_res["log"].split("\n", 1)[0])
        self.assertEqual(len(big_res["log"].encode("utf-8")), 65536)
        self.assertEqual([e["kind"] for e in big_res["events"]], ["msg"])
        self.assertIn("Final clean msg", big_res["events"][0]["title"])

    def test_hive_history_and_stats_http(self):
        get_json = self._serve_json()
        self.assertEqual(get_json("/api/hive")["recent_decisions"], [])
        conn = gj.db()
        self.addCleanup(conn.close)
        first = gj.hive_swarm_create(conn, "first", repo_root=str(self.repo))["id"]
        second = gj.hive_swarm_create(conn, "second", repo_root=str(self.repo))["id"]
        now = gj.now()
        conn.executemany(
            "INSERT INTO hive_tasks(swarm_id, title, status, finished_at, created_at, updated_at) "
            "VALUES (?, 'task', ?, ?, ?, ?)",
            [(first, "done", now - 60, now - 100, now), (first, "done", 0, now - 100, now),
             (first, "done", now - 90000, now - 91000, now), (first, "queued", 0, now, now)])
        conn.executemany(
            "INSERT INTO hive_decisions(swarm_id, title, context_md, status, created_at, decided_at) "
            "VALUES (?, ?, 'context', ?, ?, ?)",
            [(first, str(i), "approved", 0, i) for i in range(10)] + [
                (first, "fallback", "revised", 15, None), (second, "tie", "rejected", 1, 15),
                (second, "open", "open", 20, None), (first, "pending", "discussing", 21, 22)])
        conn.commit()

        hive = get_json("/api/hive")
        self.assertEqual([d["title"] for d in hive["recent_decisions"]],
                         ["tie", "fallback", "9", "8", "7", "6", "5", "4", "3", "2"])
        self.assertEqual(hive["recent_decisions"][0]["swarm_name"], "second")
        self.assertEqual(hive["summary"]["open_decisions"], 2)
        stats = {s["name"]: s["stats"] for s in hive["swarms"]}
        self.assertEqual(stats["first"], {"counts_by_status": {"done": 3, "queued": 1}, "completed_24h": 2})
        self.assertEqual(stats["second"], {"counts_by_status": {}, "completed_24h": 0})
        scoped = get_json("/api/hive?swarm=first")
        self.assertEqual([d["title"] for d in scoped["recent_decisions"]],
                         ["fallback", "9", "8", "7", "6", "5", "4", "3", "2", "1"])
        self.assertEqual([s["stats"] for s in scoped["swarms"]], [stats["first"]])

    def test_hive_http_endpoints_and_mcp_tools(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer

        call = lambda name, arguments=None: gj.mcp_handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}})["result"]

        self.assertFalse(call("swarm_create", {"name": "gamma", "goal": "ui test", "repo_root": str(self.repo)})["isError"])
        t = json.loads(call("task_create", {"swarm": "gamma", "title": "sweep dead code",
                                            "status": "proposed"})["content"][0]["text"])
        d = json.loads(call("decision_open", {"swarm": "gamma", "title": "Schema v2",
                                              "context_md": "Add column"})["content"][0]["text"])
        s = json.loads(call("signal_post", {"swarm": "gamma", "from_agent": "d1", "to_agent": "overlord",
                                            "kind": "BLOCKED", "body": "stuck"})["content"][0]["text"])
        rep = json.loads(call("report_post", {"kind": "hourly", "author": "overlord:gamma",
                                              "swarm": "gamma", "summary_md": "all good"})["content"][0]["text"])
        # gemini spawn rejected via MCP
        bad = call("spawn_drone", {"swarm": "gamma", "title": "x", "spec": "y", "harness": "gemini"})
        self.assertTrue(bad["isError"])

        srv = ThreadingHTTPServer(("127.0.0.1", 0), gj.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            def get_json(path):
                with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path)) as r:
                    return json.loads(r.read().decode())

            def post_json(path, payload):
                req = urllib.request.Request(
                    "http://127.0.0.1:%d%s" % (port, path),
                    data=json.dumps(payload).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req) as r:
                    return json.loads(r.read().decode())

            h = get_json("/api/hive")
            self.assertEqual(h["summary"]["open_decisions"], 1)
            self.assertEqual(h["summary"]["open_signals"], 1)
            self.assertEqual(h["summary"]["unread_reports"], 1)

            post_json("/api/decision", {"id": d["id"], "status": "approved", "reply": "LGTM"})
            post_json("/api/signal/resolve", {"id": s["id"], "resolution": "fixed"})
            post_json("/api/report/ack", {"id": rep["id"]})
            post_json("/api/task/promote", {"id": t["id"]})

            h2 = get_json("/api/hive")
            self.assertEqual(h2["summary"]["open_decisions"], 0)
            self.assertEqual(h2["summary"]["open_signals"], 0)
            self.assertEqual(h2["summary"]["unread_reports"], 0)
            self.assertEqual(h2["swarms"][0]["tasks"][0]["status"], "queued")

            with urllib.request.urlopen("http://127.0.0.1:%d/" % port) as r:
                html = r.read().decode()
            for asset in ("hive.css", "hive_icons.js", "hive_topology.js", "hive_panels.js",
                          "hive_evolution.js", "hive_inspector.js"):
                self.assertIn("/static/hive/" + asset, html)
            with urllib.request.urlopen("http://127.0.0.1:%d/static/hive/hive.css" % port) as r:
                self.assertIn("text/css", r.headers["Content-Type"])
                self.assertEqual(r.headers["Cache-Control"], "no-cache")
                self.assertIn(".hive", r.read().decode())
            with urllib.request.urlopen("http://127.0.0.1:%d/static/hive/hive_panels.js" % port) as r:
                self.assertIn("application/javascript", r.headers["Content-Type"])
                self.assertIn("HiveUI.panels", r.read().decode())
            with urllib.request.urlopen("http://127.0.0.1:%d/static/hive/sc2_drone.png" % port) as r:
                self.assertEqual(r.headers["Content-Type"], "image/png")
                self.assertEqual(r.headers["Cache-Control"], "public, max-age=86400")
                self.assertTrue(r.read().startswith(b"\x89PNG"))
            with urllib.request.urlopen("http://127.0.0.1:%d/static/hive/sc2_portrait_overlord.gif" % port) as r:
                self.assertEqual(r.headers["Content-Type"], "image/gif")
                self.assertEqual(r.headers["Cache-Control"], "public, max-age=86400")
                self.assertTrue(r.read().startswith(b"GIF8"))
            for bad_path in ("/static/hive/../gj", "/static/hive/%2e%2e/gj", "/static/hive/missing.js",
                             "/static/hive/test_gj.py"):
                with self.assertRaises(urllib.error.HTTPError) as hctx:
                    urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, bad_path))
                self.assertEqual(hctx.exception.code, 404)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_load_ui_asset_validation(self):
        for name, expected_ct in (
            ("hive.css", "text/css"),
            ("hive_icons.js", "application/javascript"),
            ("hive_topology.js", "application/javascript"),
            ("hive_panels.js", "application/javascript"),
            ("hive_evolution.js", "application/javascript"),
            ("hive_inspector.js", "application/javascript"),
            ("sc2_drone.png", "image/png"),
            ("sc2_overlord.png", "image/png"),
            ("sc2_portrait_overlord.gif", "image/gif"),
            ("sc2_zerg_crest.png", "image/png"),
        ):
            body, ctype = gj.load_ui_asset(name)
            self.assertIsNotNone(body, name)
            self.assertEqual(ctype, expected_ct)
        for bad in ("", "..", "../gj", "sub/hive.js", "hive.py", "missing.js", "hive.css\x00.js",
                    "a" * 300 + ".js"):
            self.assertEqual(gj.load_ui_asset(bad), (None, None), bad)

        # Containment & symlink escape against a real external .js file
        ui_dir = self.tmp / "ui_test"
        ui_dir.mkdir()
        (ui_dir / "ok.js").write_text("window.ok = 1;\n")
        ext_js = self.tmp / "secret.js"
        ext_js.write_text("secret = true;\n")
        (ui_dir / "link.js").symlink_to(ext_js)
        os.mkfifo(str(ui_dir / "fifo.js"))
        dir_link = self.tmp / "ui_symlink"
        dir_link.symlink_to(ui_dir)
        prev_fn = gj.ui_assets_dir
        gj.ui_assets_dir = lambda: ui_dir
        try:
            body, ctype = gj.load_ui_asset("ok.js")
            self.assertEqual((body, ctype), (b"window.ok = 1;\n", "application/javascript"))
            self.assertEqual(gj.load_ui_asset("link.js"), (None, None))
            self.assertEqual(gj.load_ui_asset("fifo.js"), (None, None))
            self.assertEqual(gj.load_ui_asset("../secret.js"), (None, None))

            gj.ui_assets_dir = lambda: dir_link
            self.assertEqual(gj.load_ui_asset("ok.js"), (None, None))
            gj.ui_assets_dir = lambda: ui_dir

            from http.server import ThreadingHTTPServer
            import threading
            import urllib.error
            import urllib.request

            srv = ThreadingHTTPServer(("127.0.0.1", 0), gj.Handler)
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                for p in ("/static/hive/link.js", "/static/hive/%2e%2e%2fsecret.js",
                          "/static/hive/" + ("a" * 300) + ".js"):
                    with self.assertRaises(urllib.error.HTTPError) as hctx:
                        urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, p))
                    self.assertEqual(hctx.exception.code, 404)
            finally:
                srv.shutdown()
                srv.server_close()
        finally:
            gj.ui_assets_dir = prev_fn

    def test_hive_inspector_drawer_races(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
let cleanup = null;
const pending = [];
const makeDrawer = () => {
  const mk = () => ({ innerHTML: '', hidden: false, scrollTop: 0, scrollHeight: 100, clientHeight: 100, addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; } });
  const parts = {
    '.z-insp-head': mk(), '.z-insp-info': mk(), '.z-insp-notes': mk(),
    '.z-insp-notice': mk(), '.z-insp-tabs': mk(), '.z-insp-log': mk(), '[data-runtime]': mk(),
  };
  parts['.z-insp-tabs'].parentElement = mk();
  parts['.z-insp-log'].firstElementChild = mk();
  const body = Object.assign(mk(), { querySelector: s => parts[s] || null });
  return {
    parts, body,
    querySelector: s => s === '.dbody' ? body : (parts[s] || null),
    get text() { return parts['.z-insp-head'].innerHTML + parts['.z-insp-log'].innerHTML + parts['.z-insp-notice'].innerHTML; },
  };
};
let drawer = makeDrawer();
const sandbox = {
  window: {},
  AbortController,
  document: { querySelector: () => null, addEventListener: () => {} },
  setInterval: () => 0,
  clearInterval: () => {},
  fetch: (url) => new Promise((resolve, reject) => pending.push({url, resolve, reject})),
};
sandbox.window.HiveHost = {
  $: id => id === 'drawer' ? drawer : null,
  esc: s => String(s ?? ''),
  ago: () => 'now',
  prChip: () => '',
  toast: () => {},
  openDrawerHtml: (html, opts) => {
    if (cleanup) { const fn = cleanup; cleanup = null; fn(); }
    drawer = makeDrawer();
    cleanup = opts && typeof opts.onClose === 'function' ? opts.onClose : null;
  },
  closeDrawer: () => { if (cleanup) { const fn = cleanup; cleanup = null; fn(); } },
};
vm.runInNewContext(code, sandbox);
const insp = sandbox.window.HiveUI.inspector;
const okJson = (id, title, log) => ({
  ok: true,
  json: () => Promise.resolve({
    id, title, log_path: '/t' + id, log,
    events: [{ kind: 'msg', title: log, detail: '' }],
    task: { id, swarm_name: 'hive', title, status: 'done', harness: 'codex', live: { pid_alive: false }, prs: [] },
  }),
});

(async () => {
  // Race 1: open task 1, then immediately open task 2 while task 1 is still in flight
  const p1 = insp.open(1, sandbox.window.HiveHost);
  const p2 = insp.open(2, sandbox.window.HiveHost);
  pending[1].resolve(okJson(2, 'Two', 'LOG2'));
  await p2;
  if (!drawer.text.includes('LOG2')) throw new Error('expected LOG2, got: ' + drawer.text);
  pending[0].resolve(okJson(1, 'One', 'LOG1'));
  await p1;
  if (!drawer.text.includes('LOG2') || drawer.text.includes('LOG1')) throw new Error('stale task 1 overwrote task 2: ' + drawer.text);

  // Race 2: close and reopen same task; delayed first response must not overwrite second
  const p3 = insp.open(5, sandbox.window.HiveHost);
  if (cleanup) { const fn = cleanup; cleanup = null; fn(); }
  const p4 = insp.open(5, sandbox.window.HiveHost);
  pending[3].resolve(okJson(5, 'FiveNew', 'NEW5'));
  await p4;
  if (!drawer.text.includes('NEW5')) throw new Error('expected NEW5, got: ' + drawer.text);
  pending[2].resolve(okJson(5, 'FiveOld', 'OLD5'));
  await p3;
  if (!drawer.text.includes('NEW5') || drawer.text.includes('OLD5')) throw new Error('stale reopen overwrote NEW5: ' + drawer.text);

  // HTTP 404 renders error instead of (empty)
  const pErr = insp.open(99, sandbox.window.HiveHost);
  pending[4].resolve({ ok: false, status: 404, statusText: 'Not Found', json: () => Promise.resolve({ error: 'task not found' }) });
  await pErr;
  if (!drawer.text.includes('task not found')) throw new Error('expected 404 error, got: ' + drawer.text);

  // Truncated/invalid JSON on HTTP 200 renders parse error instead of (empty)
  const pBadJson = insp.open(100, sandbox.window.HiveHost);
  pending[5].resolve({ ok: true, status: 200, json: () => Promise.reject(new SyntaxError('Unexpected end of JSON input')) });
  await pBadJson;
  if (!drawer.text.includes('Unexpected end of JSON input')) throw new Error('expected parse error, got: ' + drawer.text);
  console.log('OK');
})().catch(e => { console.error(e); process.exit(1); });
"""
        p = subprocess.run([node, "-e", script, str(HERE / "ui" / "hive_inspector.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "OK")

        # Malformed Claude/Codex JSON lines never crash _parse_drone_stream_line
        for bad in (
            '{"type":"assistant","message":"bad"}',
            '{"type":"assistant","message":{"content":"bad"}}',
            '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash","input":"bad"}]}}',
            '{"type":"item.completed","item":"bad"}',
            '{"type":"item.completed","item":{"type":"file_change","changes":"bad"}}',
            '{"type":"item.completed","item":{"type":"agent_message","text":123}}',
        ):
            sid, doing, final = gj._parse_drone_stream_line(bad)
            self.assertIsInstance(sid, str)
            self.assertIsInstance(doing, str)
            self.assertIsInstance(final, str)

        # Race 3 & 4: summary() and Escape closeDrawer() while drone log fetch is pending must invalidate inspector
        sum_script = r"""
const fs = require('fs'), vm = require('vm');
const page = fs.readFileSync(process.argv[1], 'utf8').split('PAGE = r\"\"\"')[1].split('\"\"\"')[0];
const els = {}, hooks = {}, pend = [];
const mkNode = () => ({
  value: '', style: {}, innerHTML: '', hidden: false, scrollTop: 0, scrollHeight: 100, clientHeight: 100, disabled: false,
  classList: { add() {}, remove() {}, toggle() {} },
  setAttribute() {}, addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; },
});
const elem = (id) => {
  if (els[id]) return els[id];
  const node = mkNode();
  if (id === 'drawer') {
    const parts = {
      '.z-insp-head': mkNode(), '.z-insp-info': mkNode(), '.z-insp-notes': mkNode(),
      '.z-insp-notice': mkNode(), '.z-insp-tabs': mkNode(), '.z-insp-log': mkNode(), '[data-runtime]': mkNode(),
    };
    parts['.z-insp-tabs'].parentElement = mkNode();
    parts['.z-insp-log'].firstElementChild = mkNode();
    const body = Object.assign(mkNode(), { querySelector: s => parts[s] || null });
    node.querySelector = s => s === '.dbody' ? body : (parts[s] || null);
    node.parts = parts;
  }
  return (els[id] = node);
};
const sandbox = {
  console,
  AbortController,
  document: { getElementById: elem, querySelectorAll: () => [], addEventListener: (n, fn) => { (hooks[n] ||= []).push(fn); }, body: elem('body') },
  location: { hash: '#hive' }, history: { replaceState() {} }, setInterval() {}, clearInterval() {}, setTimeout() {},
  fetch: (url) => new Promise((resolve, reject) => pend.push({ url, respond: (body, ok = true) => resolve({ ok, json: () => Promise.resolve(body) }), reject })),
};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const tag of page.matchAll(/<script(?: src="\/static\/hive\/([^"]+)")?>([\s\S]*?)<\/script>/g)) {
  if (tag[2].startsWith('setView(view)')) continue;
  vm.runInContext(tag[1] ? fs.readFileSync(process.argv[2] + '/' + tag[1], 'utf8') : tag[2], sandbox);
}
const click = (attr, dataset) => {
  const ev = { target: { closest: sel => sel === attr ? { dataset } : null } };
  let res;
  for (const fn of (hooks.click || [])) res = fn(ev);
  return res;
};
(async () => {
  // Race 3: Escape closes drawer while drone log fetch is pending; delayed response must not reopen
  const pEsc = click('[data-hive-act]', { hiveAct: 'log', id: '1' });
  for (const fn of (hooks.keydown || [])) fn({ key: 'Escape' });
  pend[0].respond({ id: 1, title: 'esc log', log_path: '/t1', log: 'STALE_ESC', events: [], task: { id: 1, title: 'esc log', status: 'done', live: { pid_alive: false }, prs: [] } });
  await pEsc;
  if (vm.runInContext('drawerOpen', sandbox)) throw new Error('Escape race reopened drawer');
  if (els.drawer.innerHTML.includes('STALE_ESC')) throw new Error('Escape race rendered stale log');

  // Race 4: starting summary() while drone log fetch is pending must invalidate inspector
  const pLog = click('[data-hive-act]', { hiveAct: 'log', id: '2' });
  const pSum = click('[data-sum]', { sum: 'daily' });
  pend[1].respond({ id: 2, title: 'stale log', log_path: '/t2', log: 'STALE', events: [], task: { id: 2, title: 'stale log', status: 'done', live: { pid_alive: false }, prs: [] } });
  await pLog;
  pend[2].respond({ text: 'Daily summary body', created_at: 1000 });
  await pSum;
  if (!els.drawer.innerHTML.includes('Daily summary body')) {
    throw new Error('stale drone log clobbered summary: ' + els.drawer.innerHTML);
  }
  console.log('OK');
})().catch(e => { console.error(e); process.exit(1); });
"""
        p2 = subprocess.run([node, "-e", sum_script, str(HERE / "gj"), str(HERE / "ui")],
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
        self.assertEqual(p2.stdout.strip(), "OK")

        # Startup & full extracted render coverage: counts, escaping, report filter, Evolution drawer draft preservation, missing-asset error
        render_script = r"""
const fs = require('fs'), vm = require('vm');
const page = fs.readFileSync(process.argv[1], 'utf8').split('PAGE = r\"\"\"')[1].split('\"\"\"')[0];
const els = {}, hooks = {};
let draftEl = null;
const mkPart = () => ({
  innerHTML: '', scrollTop: 0, value: '', style: {},
  querySelector(sel) { return sel.includes('data-dec-input') ? draftEl : null; },
  querySelectorAll() { return []; },
});
const elem = (id) => {
  if (els[id]) return els[id];
  const node = {
    value: '', style: {}, innerHTML: '', scrollTop: 0, disabled: false,
    classes: new Set(),
    get classList() { const c = this.classes; return { add(...a){a.forEach(x=>c.add(x));}, remove(...a){a.forEach(x=>c.delete(x));}, toggle(k,b){if(b)c.add(k);else c.delete(k);} }; },
    setAttribute() {}, addEventListener() {},
    querySelector(sel) { return sel.includes('data-dec-input') ? draftEl : null; },
    querySelectorAll() { return []; },
    contains() { return false; },
  };
  if (id === 'drawer') {
    const parts = { '.z-evo-head': mkPart(), '.z-evo-notice': mkPart(), '.z-evo-body': mkPart(), '.z-evo-foot-wrap': mkPart() };
    node.parts = parts;
    node.querySelector = (sel) => parts[sel] || (sel.includes('data-dec-input') ? draftEl : null);
  }
  return (els[id] = node);
};
const sample = {
  summary: { total_supply: 2, max_supply: 10, open_decisions: 1, open_signals: 0, merge_gate_prs: 1, unread_reports: 1 },
  open_decisions: [{ id: 4, title: 'Decide', swarm_name: 'hive', status: 'open', context_md: '**Test** <decision>', created_at: 100, comments: [] }],
  recent_decisions: [],
  swarms: [{ id: 2, name: 'hive', active_supply: 2, max_supply: 10, status: 'active', tasks: [{ id: 3, title: 'Log task', status: 'in_progress', harness: 'codex', log_path: '/foo', updated_at: 100 }], open_signals: [] }],
  reports: [
    { id: 2, kind: 'hourly', author: 'overlord:hive', swarm_name: 'hive', summary_md: 'hourly report', created_at: 100 },
    { id: 3, kind: 'meta_2h', author: 'overlord:hive', swarm_name: 'hive', summary_md: 'two hour report', created_at: 90 },
  ],
  ci_failures: [],
};
const sandbox = {
  console,
  AbortController,
  document: {
    getElementById: elem,
    querySelector: (sel) => sel.includes('data-dec-input') ? draftEl : null,
    querySelectorAll: (sel) => sel.includes('data-dec-input') && draftEl ? [draftEl] : [],
    addEventListener: (n, fn) => { (hooks[n] ||= []).push(fn); },
    body: elem('body'),
    activeElement: null,
  },
  location: { hash: '#hive', reload() {} }, history: { replaceState() {} }, setInterval() {}, clearInterval() {}, setTimeout() {},
  fetch: async (url) => ({
    ok: true, status: 200,
    json: async () => url.includes('board') ? { efforts: [] }
      : url.startsWith('/api/decision?id=') ? (sample.open_decisions[0] || { id: 4, title: 'Decide', status: 'open', context_md: '**Test** <decision>' })
      : sample,
  }),
};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const tag of page.matchAll(/<script(?: src="\/static\/hive\/([^"]+)")?>([\s\S]*?)<\/script>/g)) {
  vm.runInContext(tag[1] ? fs.readFileSync(process.argv[2] + '/' + tag[1], 'utf8') : tag[2], sandbox);
}
const click = (attr, dataset) => {
  const ev = { target: { closest: sel => sel === attr ? { dataset } : null } };
  let res;
  for (const fn of (hooks.click || [])) res = fn(ev);
  return res;
};
const footHtml = () => els.drawer.parts['.z-evo-foot-wrap'].innerHTML;
const footDraft = () => (footHtml().match(/<textarea[^>]*>\n?([^<]*)/) || ['', ''])[1];
(async () => {
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  if (!els.counts.innerHTML.includes('2/10')) throw new Error('missing supply count: ' + els.counts.innerHTML);
  if (!els.hive.innerHTML.includes('&lt;decision&gt;')) throw new Error('unescaped context');
  if (!els.hive.innerHTML.includes('two hour report')) throw new Error('missing meta report');
  if (!els.hive.innerHTML.includes('data-evo-open="4"')) throw new Error('missing triage Review & Decide trigger');

  // Open Evolution Chamber drawer: draft survives hive rerenders & report filter toggles
  await click('[data-evo-open]', { evoOpen: '4' });
  draftEl = { dataset: { decInput: '4' }, value: 'Overmind draft text', selectionStart: 3, selectionEnd: 3, focus() {}, setSelectionRange() {} };
  await click('[data-rep-filter]', { repFilter: 'hourly' });
  if (els.hive.innerHTML.includes('two hour report')) throw new Error('report filter failed');
  sandbox.renderHive();
  if (draftEl.value !== 'Overmind draft text') throw new Error('draft not preserved across rerender');

  // Delayed Discuss POST with intervening renderHive() must clear replaced textarea if unchanged, keep new edits,
  // keep decision buttons disabled across renders, and reject concurrent submissions for the same decision
  const origFetch = sandbox.fetch;
  let finishPost = null, postCount = 0;
  sandbox.fetch = (url, opts) => url === '/api/decision'
    ? new Promise(r => { postCount++; finishPost = () => r({ ok: true, status: 200, json: async () => ({ id: 4, status: 'discussing', overmind_reply: 'sent text', comments: [{ author: 'overmind', status: 'discussing', body: 'sent text', at: 101 }] }) }); })
    : origFetch(url, opts);
  draftEl = { dataset: { decInput: '4' }, value: 'sent text', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  const pSub1 = sandbox.submitDecision(4, 'discussing', null);
  sandbox.renderHive();
  const btnsWhileBusy = footHtml().match(/<button[^>]+data-dec-act=[^>]+>/g) || [];
  if (btnsWhileBusy.length !== 4 || !btnsWhileBusy.every(b => b.includes(' disabled'))) {
    throw new Error('decision buttons not kept disabled across rerender: ' + JSON.stringify(btnsWhileBusy));
  }
  await sandbox.submitDecision(4, 'approved', null);
  if (postCount !== 1) throw new Error('concurrent decision submission was not blocked: ' + postCount);
  finishPost();
  await pSub1;
  if (footDraft() !== '') throw new Error('stale submitted draft survived rerender: ' + JSON.stringify(footDraft()));
  const btnsAfter = footHtml().match(/<button[^>]+data-dec-act=[^>]+>/g) || [];
  if (btnsAfter.some(b => b.includes(' disabled'))) throw new Error('decision buttons remained disabled after completion');

  draftEl = { dataset: { decInput: '4' }, value: 'first reply', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  const pSub2 = sandbox.submitDecision(4, 'discussing', null);
  sandbox.renderHive();
  draftEl = { dataset: { decInput: '4' }, value: 'typed while pending', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  finishPost();
  await pSub2;
  if (footDraft() !== 'typed while pending') throw new Error('new draft clobbered by pending submit: ' + JSON.stringify(footDraft()));

  // Closed decision drafts are pruned instead of lingering when reopened later
  const savedDec = sample.open_decisions[0];
  sample.open_decisions = [];
  sandbox.renderHive();
  draftEl = null;
  sample.open_decisions = [savedDec];
  sandbox.renderHive();
  await click('[data-evo-open]', { evoOpen: '4' });
  if (footDraft() !== '') throw new Error('closed decision draft leaked back: ' + JSON.stringify(footDraft()));

  // Out-of-order refreshes discard stale responses, while overlapping in-order refreshes still apply (no starvation)
  const gate = () => { const fns = []; return { wait: (v) => new Promise(r => fns.push(() => r(v))), flush: () => fns.forEach(f => f()) }; };
  const slow1 = gate(), slow2 = gate();
  const staleSample = { ...sample, open_decisions: [], summary: { ...sample.summary, open_decisions: 0 } };
  const freshSample = { ...sample, summary: { ...sample.summary, total_supply: 5 } };
  sandbox.fetch = url => slow1.wait({ ok: true, status: 200, json: async () => url.includes('board') ? { efforts: [] } : freshSample });
  const pSlow1 = sandbox.refresh();
  sandbox.fetch = url => slow2.wait({ ok: true, status: 200, json: async () => url.includes('board') ? { efforts: [] } : sample });
  const pSlow2 = sandbox.refresh();
  slow1.flush();
  await pSlow1;
  if (!els.counts.innerHTML.includes('5/10')) throw new Error('overlapping in-order refresh starved: ' + els.counts.innerHTML);
  slow2.flush();
  await pSlow2;

  const staleGate = gate();
  sandbox.fetch = url => staleGate.wait({ ok: true, status: 200, json: async () => url.includes('board') ? { efforts: [] } : staleSample });
  const pStale = sandbox.refresh();
  sandbox.fetch = origFetch;
  await sandbox.refresh();
  draftEl = { dataset: { decInput: '4' }, value: 'unsent draft', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  staleGate.flush();
  await pStale;
  sandbox.renderHive();
  if (draftEl.value !== 'unsent draft') throw new Error('stale refresh discarded draft: ' + JSON.stringify(draftEl.value));

  // Draft pruning runs even while viewing Efforts, so close+reopen while away does not revive obsolete draft
  draftEl = { dataset: { decInput: '4' }, value: 'obsolete while on efforts', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  await click('[data-view]', { view: 'efforts' });
  sample.open_decisions = [];
  await sandbox.refresh();
  sample.open_decisions = [savedDec];
  await sandbox.refresh();
  await click('[data-view]', { view: 'hive' });
  draftEl = null;
  await click('[data-evo-open]', { evoOpen: '4' });
  if (footDraft() !== '') throw new Error('obsolete draft survived close/reopen while on Efforts: ' + JSON.stringify(footDraft()));

  // Stalled post-Discuss refresh does not keep decision buttons locked; empty Discuss clears prior overmind_reply
  // even when persisted comment history still retains earlier messages
  savedDec.overmind_reply = 'Old reply';
  savedDec.comments = [{ author: 'overmind', role: 'human', status: 'discussing', body: 'Old reply', at: 100 }];
  sample.open_decisions = [{ ...savedDec }];
  sandbox.fetch = origFetch;
  await sandbox.refresh();
  if (!els.hive.innerHTML.includes('Old reply')) throw new Error('expected prior reply before clear');
  draftEl = { dataset: { decInput: '4' }, value: '', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  sandbox.fetch = (url) => url === '/api/decision'
    ? Promise.resolve({ ok: true, status: 200, json: async () => ({
        id: 4, status: 'discussing', overmind_reply: '',
        comments: [
          { author: 'overmind', role: 'human', status: 'discussing', body: 'Old reply', at: 100 },
          { author: 'overmind', role: 'human', status: 'discussing', body: '', at: 101 },
        ],
      }) })
    : new Promise(() => {});
  await sandbox.submitDecision(4, 'discussing', null);
  const btnsAfterStalledRefresh = footHtml().match(/<button[^>]+data-dec-act=[^>]+>/g) || [];
  if (btnsAfterStalledRefresh.length !== 4 || btnsAfterStalledRefresh.some(b => b.includes(' disabled'))) {
    throw new Error('decision buttons stayed disabled when post-submit refresh stalled');
  }
  if (els.hive.innerHTML.includes('Old reply')) throw new Error('empty Discuss reply did not clear prior overmind_reply');

  // Newer refresh whose /api/hive fails must not block an older successful /api/hive response
  let finishOlderHive = null;
  const closedSample = { ...sample, open_decisions: [], summary: { ...sample.summary, open_decisions: 0 } };
  sandbox.fetch = url => url.includes('hive')
    ? new Promise(r => { finishOlderHive = () => r({ ok: true, status: 200, json: async () => closedSample }); })
    : Promise.resolve({ ok: true, status: 200, json: async () => ({ efforts: [] }) });
  const pOlder = sandbox.refresh();
  sandbox.fetch = url => url.includes('hive')
    ? Promise.resolve({ ok: false, status: 500, json: async () => ({}) })
    : Promise.resolve({ ok: true, status: 200, json: async () => ({ efforts: [] }) });
  await sandbox.refresh();
  finishOlderHive();
  await pOlder;
  if (els.hive.innerHTML.includes('data-dec-act="approved"')) {
    throw new Error('failed newer /api/hive blocked older successful /api/hive');
  }

  // Malformed /api/hive JSON must not discard a newer /api/board response
  let finishOldBoard = null;
  sandbox.fetch = url => url.includes('board')
    ? new Promise(r => { finishOldBoard = () => r({ ok: true, status: 200, json: async () => ({ efforts: [], synced: 100 }) }); })
    : Promise.resolve({ ok: true, status: 200, json: async () => sample });
  const pOldBoard = sandbox.refresh();
  sandbox.fetch = url => url.includes('board')
    ? Promise.resolve({ ok: true, status: 200, json: async () => ({ efforts: [], synced: 200 }) })
    : Promise.resolve({ ok: true, status: 200, json: async () => { throw new SyntaxError('bad hive json'); } });
  await sandbox.refresh();
  finishOldBoard();
  await pOldBoard;
  if (vm.runInContext('data.synced', sandbox) !== 200) throw new Error('malformed hive allowed old board overwrite');

  // Overlapping stale poll started before approval must not revive decision; swarms[].open_decisions and title update immediately
  sample.open_decisions = [{ ...savedDec, decided_at: 100 }];
  sample.swarms[0].open_decisions = [{ ...savedDec, decided_at: 100 }];
  sandbox.fetch = origFetch;
  await sandbox.refresh();
  let finishPreApprovalPoll = null;
  const stalePrePoll = JSON.parse(JSON.stringify(sample));
  sandbox.fetch = url => url.includes('hive')
    ? new Promise(r => { finishPreApprovalPoll = () => r({ ok: true, status: 200, json: async () => stalePrePoll }); })
    : Promise.resolve({ ok: true, status: 200, json: async () => ({ efforts: [] }) });
  const pPrePoll = sandbox.refresh();
  sandbox.fetch = (url) => url === '/api/decision'
    ? Promise.resolve({ ok: true, status: 200, json: async () => ({ id: 4, status: 'approved', overmind_reply: '', decided_at: 101, comments: [] }) })
    : Promise.reject(new Error('transient refresh error'));
  await sandbox.submitDecision(4, 'approved', null);
  if (els.hive.innerHTML.includes('data-dec-act="approved"')) throw new Error('approved decision remained clickable after refresh failure');
  if (sandbox.HiveHost.getHiveData().swarms[0].open_decisions.length !== 0) throw new Error('swarms[].open_decisions not updated on approval');
  if (sandbox.document.title.startsWith('(1)')) throw new Error('document.title still shows stale alert count: ' + sandbox.document.title);
  finishPreApprovalPoll();
  await pPrePoll;
  if (els.hive.innerHTML.includes('data-dec-act="approved"')) throw new Error('stale pre-approval poll revived approved decision');

  // Delayed approval response older than a reopened decision must not erase the reopened decision's draft
  let finishDelayedApprove = null;
  const reopenedSample = { ...sample, open_decisions: [{ ...savedDec, status: 'open', decided_at: 102 }], swarms: [{ ...sample.swarms[0], open_decisions: [{ ...savedDec, status: 'open', decided_at: 102 }] }] };
  sample.open_decisions = [{ ...savedDec, status: 'open', decided_at: 100 }];
  sandbox.fetch = origFetch;
  await sandbox.refresh();
  await click('[data-evo-open]', { evoOpen: '4' });
  sandbox.fetch = url => url === '/api/decision'
    ? new Promise(r => { finishDelayedApprove = () => r({ ok: true, status: 200, json: async () => ({ id: 4, status: 'approved', decided_at: 101 }) }); })
    : url.includes('board')
      ? Promise.resolve({ ok: true, status: 200, json: async () => ({ efforts: [] }) })
      : Promise.resolve({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(reopenedSample)) });
  const pDelayedApprove = sandbox.submitDecision(4, 'approved', null);
  await sandbox.refresh();
  draftEl = { dataset: { decInput: '4' }, value: 'note on reopened decision', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  finishDelayedApprove();
  await pDelayedApprove;
  await new Promise(r => setImmediate(r));
  if (draftEl.value !== 'note on reopened decision') {
    throw new Error('stale approval erased reopened draft: ' + JSON.stringify(draftEl.value));
  }
  sample.open_decisions = [savedDec];
  sandbox.fetch = origFetch;
  await sandbox.refresh();

  // Delayed Discuss POST when textarea is unmounted (drawer closed) must not clear a newer draft typed later,
  // and Quick Approve must ignore closed-drawer drafts & selected options while drawer Approve preserves BOTH selection + comment.
  const postedBodies = [];
  let finishDiscPost = null;
  draftEl = { dataset: { decInput: '4' }, value: 'old draft', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  await click('[data-evo-open]', { evoOpen: '4' });
  // Simulate typing into drawer input listener + selecting Option A
  sandbox.fetch = (url, opts) => {
    if (url === '/api/decision') {
      postedBodies.push(JSON.parse(opts.body));
      return new Promise(r => { finishDiscPost = () => r({ ok: true, status: 200, json: async () => ({ id: 4, status: 'discussing', revision: 2, proposal_rev: 1, overmind_reply: 'old draft', comments: [{ author: 'overmind', role: 'human', status: 'discussing', body: 'old draft', at: 102 }] }) }); });
    }
    return origFetch(url, opts);
  };
  const pUnmounted = sandbox.submitDecision(4, 'discussing', null);
  // While Discuss is pending, textarea updates to a newer draft and then drawer closes (unmounting textarea)
  draftEl.value = 'newer draft while pending';
  sandbox.renderHive();
  sandbox.closeDrawer();
  draftEl = null;
  finishDiscPost();
  await pUnmounted;
  await click('[data-evo-open]', { evoOpen: '4' });
  if (footDraft() !== 'newer draft while pending') {
    throw new Error('delayed unmounted Discuss erased newer draft: ' + JSON.stringify(footDraft()));
  }

  // Drawer Approve preserves BOTH selected option AND typed comment (and whitespace-only comment still submits selected option)
  sample.open_decisions[0].options = [
    { id: 'A', title: 'Unified', summary: 'One path', pros: [], cons: [], scope: '', recommended: true },
    { id: 'B', title: 'Split', summary: 'Two paths', pros: [], cons: [], scope: '', recommended: false },
  ];
  sample.open_decisions[0].proposal_rev = 1;
  sample.open_decisions[0].revision = 2;
  const realEvoSel = sandbox.window.HiveUI.evolution.selectedReply;
  const realEvoOpen = sandbox.window.HiveUI.evolution.isOpenFor;
  sandbox.window.HiveUI.evolution.selectedReply = () => 'Approved Option A: Unified';
  sandbox.window.HiveUI.evolution.isOpenFor = () => true;
  postedBodies.length = 0;
  sandbox.fetch = (url, opts) => {
    if (url === '/api/decision') {
      postedBodies.push(JSON.parse(opts.body));
      return Promise.resolve({ ok: true, status: 200, json: async () => ({ id: 4, status: 'discussing', revision: 3, proposal_rev: 1, overmind_reply: JSON.parse(opts.body).reply, comments: [] }) });
    }
    return origFetch(url, opts);
  };
  draftEl = { dataset: { decInput: '4' }, value: '  cap memory at 16Gi  ', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  await sandbox.submitDecision(4, 'approved', { dataset: { id: '4', decAct: 'approved', propRev: '1' }, disabled: false });
  if (!postedBodies[0] || postedBodies[0].reply !== 'Approved Option A: Unified\n\ncap memory at 16Gi' || postedBodies[0].expected_proposal_rev !== 1) {
    throw new Error('drawer approve did not combine selection + comment + expected_proposal_rev: ' + JSON.stringify(postedBodies[0]));
  }
  draftEl = { dataset: { decInput: '4' }, value: '   ', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  await sandbox.submitDecision(4, 'approved', { dataset: { id: '4', decAct: 'approved', propRev: '1' }, disabled: false });
  if (!postedBodies[1] || postedBodies[1].reply !== 'Approved Option A: Unified') {
    throw new Error('whitespace comment dropped selected option: ' + JSON.stringify(postedBodies[1]));
  }
  // Quick Approve ignores drawer draft and selected option
  draftEl = { dataset: { decInput: '4' }, value: 'do not leak this draft', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  await sandbox.submitDecision(4, 'approved', { dataset: { id: '4', decAct: 'approved', decQuick: '1', propRev: '1' }, disabled: false });
  if (!postedBodies[2] || postedBodies[2].reply !== '' || postedBodies[2].expected_proposal_rev !== 1) {
    throw new Error('Quick Approve leaked drawer draft/selection: ' + JSON.stringify(postedBodies[2]));
  }
  // 409 conflict invokes onConflict and updates drawer state without closing
  let conflictSeen = null;
  const origConflict = sandbox.window.HiveUI.evolution.onConflict;
  sandbox.window.HiveUI.evolution.onConflict = (id, fresh) => { conflictSeen = { id, fresh }; return origConflict(id, fresh); };
  sandbox.fetch = (url) => url === '/api/decision'
    ? Promise.resolve({ ok: false, status: 409, statusText: 'Conflict', json: async () => ({ error: 'revised', code: 'revision_mismatch', decision: { id: 4, status: 'open', revision: 4, proposal_rev: 2, title: 'Decide', context_md: 'Updated' } }) })
    : origFetch(url);
  await sandbox.submitDecision(4, 'approved', { dataset: { id: '4', decAct: 'approved', propRev: '1' }, disabled: false });
  if (!conflictSeen || conflictSeen.fresh.proposal_rev !== 2) {
    throw new Error('409 revision_mismatch did not trigger onConflict: ' + JSON.stringify(conflictSeen));
  }
  sandbox.window.HiveUI.evolution.onConflict = origConflict;
  sandbox.window.HiveUI.evolution.selectedReply = realEvoSel;
  sandbox.window.HiveUI.evolution.isOpenFor = realEvoOpen;
  draftEl = null;

  // Discuss response carrying a newer proposal_rev + updated options replaces full cached decision in both lists
  const updatedDec = {
    id: 4, title: 'Decide v2', status: 'discussing', revision: 5, proposal_rev: 2,
    overmind_reply: 'checking', summary: 'Revised summary',
    options: [{ id: 'A', title: 'Updated Option A', summary: 'New behavior', pros: [], cons: [], scope: '', recommended: true }],
    comments: [{ author: 'overmind', role: 'human', status: 'discussing', body: 'checking', at: 105 }],
    lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] },
  };
  sample.open_decisions = [{ ...savedDec, revision: 2, proposal_rev: 1, title: 'Decide v1' }];
  sample.swarms[0].open_decisions = [{ ...savedDec, revision: 2, proposal_rev: 1, title: 'Decide v1' }];
  sandbox.fetch = origFetch;
  await sandbox.refresh();
  await click('[data-evo-open]', { evoOpen: '4' });
  draftEl = { dataset: { decInput: '4' }, value: 'checking', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  sandbox.fetch = (url) => url === '/api/decision'
    ? Promise.resolve({ ok: true, status: 200, json: async () => updatedDec })
    : new Promise(() => {});
  await sandbox.submitDecision(4, 'discussing', null);
  if (sandbox.HiveHost.getHiveData().open_decisions[0].title !== 'Decide v2'
      || sandbox.HiveHost.getHiveData().swarms[0].open_decisions[0].options[0].title !== 'Updated Option A') {
    throw new Error('Discuss full response did not replace cached decision in both lists');
  }

  // Closing drawer clears mounted drawer DOM, lifts inert, restores focus, and blocks Ctrl/Meta+Enter on detached textarea
  let keyPosts = 0;
  sandbox.fetch = (url) => { if (url === '/api/decision') keyPosts++; return origFetch(url); };
  if (!els.hive.inert || !els.board.inert) throw new Error('background not inert while drawer is open');
  const hiddenTa = { dataset: { decInput: '4' }, value: 'stale hidden draft', blur() {} };
  sandbox.document.activeElement = hiddenTa;
  sandbox.closeDrawer();
  if (els.drawer.innerHTML !== '') throw new Error('closeDrawer did not unmount drawer children');
  if (els.hive.inert || els.board.inert) throw new Error('background remained inert after closeDrawer');
  for (const fn of (hooks.keydown || [])) fn({ metaKey: true, ctrlKey: false, key: 'Enter', preventDefault() {} });
  if (keyPosts !== 0) throw new Error('Ctrl/Meta+Enter submitted hidden draft after closeDrawer');
  sandbox.document.activeElement = null;

  // Newer agent comment arriving before Discuss response still clears matching submitted draft (prevents duplicate submit)
  sample.open_decisions = [{ ...savedDec, revision: 6, proposal_rev: 2 }];
  await click('[data-evo-open]', { evoOpen: '4' });
  draftEl = { dataset: { decInput: '4' }, value: 'already submitted text', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  sandbox.fetch = (url) => url === '/api/decision'
    ? Promise.resolve({ ok: true, status: 200, json: async () => ({ id: 4, status: 'discussing', revision: 5, proposal_rev: 2, overmind_reply: 'already submitted text', comments: [] }) })
    : new Promise(() => {});
  await sandbox.submitDecision(4, 'discussing', null);
  if (draftEl.value !== '') throw new Error('matching submitted draft stayed populated when newer revision existed: ' + JSON.stringify(draftEl.value));

  // Stale /api/hive poll showing closed rev 2 must NOT prune draft typed against newer reopened rev 3 in active drawer;
  // delayed Revise response with older revision than active drawer must NOT close drawer or erase its draft
  sandbox.fetch = (url) => url.startsWith('/api/decision?id=')
    ? Promise.resolve({ ok: true, status: 200, json: async () => ({ ...savedDec, id: 4, status: 'open', revision: 10, proposal_rev: 3 }) })
    : origFetch(url);
  await click('[data-evo-open]', { evoOpen: '4' });
  draftEl = { dataset: { decInput: '4' }, value: 'draft on reopened rev 10', selectionStart: 0, selectionEnd: 0, focus() {}, setSelectionRange() {} };
  sandbox.window.HiveUI.panels.pruneDrafts([], [{ id: 4, status: 'revised', revision: 9 }]);
  sandbox.window.HiveUI.evolution.pruneDrafts([], [{ id: 4, status: 'revised', revision: 9 }]);
  if (draftEl.value !== 'draft on reopened rev 10') throw new Error('older hive snapshot erased reopened drawer draft: ' + JSON.stringify(draftEl.value));
  // Delayed Revise (rev 9) arriving while active drawer already holds reopened rev 10 must keep drawer open and preserve draft
  sandbox.fetch = (url) => url === '/api/decision'
    ? Promise.resolve({ ok: true, status: 200, json: async () => ({ id: 4, status: 'revised', revision: 9, proposal_rev: 2, decided_at: 99, overmind_reply: 'draft on reopened rev 10' }) })
    : new Promise(() => {});
  await sandbox.submitDecision(4, 'revised', { dataset: { id: '4', decAct: 'revised', propRev: '2' }, disabled: false });
  if (!sandbox.window.HiveUI.evolution.isOpenFor(4)) throw new Error('stale Revise closed drawer showing newer reopened revision');
  if (draftEl.value !== 'draft on reopened rev 10') throw new Error('stale Revise erased reopened drawer draft: ' + JSON.stringify(draftEl.value));
  sandbox.closeDrawer();
  draftEl = null;

  // Host PR chips: compact symbols for Efforts, words for the Hive (opt-in object only), accessible name on both
  const prSample = { number: 4313, state: 'OPEN', checks: 'fail', mergeable: 'CONFLICTING', url: 'https://x/4313', title: 'Cache',
    ops_gates: [{ id: 7, ops_timing: 'pre_merge', ops_state: 'pending', title: 'Drain' }] };
  const symChip = sandbox.HiveHost.prChip(prSample), wordChip = sandbox.HiveHost.prChip(prSample, { words: true });
  if (!symChip.includes('>#4313 ✕ conflict<') || !symChip.includes('>⚠ PRE-MERGE OPS #7<')) throw new Error('Efforts PR chip changed: ' + symChip);
  if (!wordChip.includes('>#4313 checks failed · conflict<') || !wordChip.includes('>pre-merge ops #7<')
      || !wordChip.includes('aria-label="PR #4313, checks failed, conflict: Cache"')) throw new Error('Hive worded PR chip wrong: ' + wordChip);
  if ([prSample].map(sandbox.HiveHost.prChip)[0] !== symChip) throw new Error('Array.map index must not switch PR chips to words');
  // Hive tab: one crest and only the combined open count; Tools/Activity header controls exist
  const tabSum = sandbox.HiveHost.getHiveData().summary;
  const tabOpen = (tabSum.open_ops_gates || 0) + (tabSum.open_decisions || 0) + (tabSum.open_signals || 0);
  const tabBadge = (els.hivetab.innerHTML.match(/<span class="bdg"[^>]*>(\d+)<\/span>/) || [])[1];
  if (!els.hivetab.innerHTML.includes('sc2_zerg_crest.png') || (tabOpen ? tabBadge !== String(tabOpen) : tabBadge !== undefined)) {
    throw new Error('Hive tab identity/badge wrong (' + tabOpen + ' open): ' + els.hivetab.innerHTML);
  }
  if (!page.includes('id="toolsbtn"') || !page.includes('id="actbtn"') || !page.includes('id="toolmenu"')) throw new Error('header Tools/Activity controls missing');

  // Switching back to Efforts removes .on from #hive and .off from #board (safe even if hive.css 404s)
  await click('[data-view]', { view: 'efforts' });
  if (els.hive.classes.has('on')) throw new Error('#hive still has .on after switching to efforts');
  if (els.board.classes.has('off')) throw new Error('#board still has .off after switching to efforts');
  if (els.body.classes.has('view-hive')) throw new Error('body still has .view-hive after switching to efforts');
  await click('[data-view]', { view: 'hive' });

  // Missing required module clears stale Efforts counts and displays explicit asset error with Reload
  els.counts.innerHTML = '<span class="count">stale efforts</span>';
  delete sandbox.window.HiveUI.topology;
  sandbox.renderHive();
  if (els.counts.innerHTML !== '') throw new Error('stale counts not cleared: ' + els.counts.innerHTML);
  if (!els.hive.innerHTML.includes('hive_topology.js') || !els.hive.innerHTML.includes('data-act="reload"')) {
    throw new Error('missing asset error UI: ' + els.hive.innerHTML);
  }
  console.log('OK');
})().catch(e => { console.error(e); process.exit(1); });
"""
        p3 = subprocess.run([node, "-e", render_script, str(HERE / "gj"), str(HERE / "ui")],
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(p3.returncode, 0, p3.stderr + p3.stdout)
        self.assertEqual(p3.stdout.strip(), "OK")
        inline_css = gj.PAGE.split("<style>", 1)[1].split("</style>", 1)[0]
        self.assertIn(".hive:not(.on) { display:none }", inline_css)
        self.assertIn(".hive { flex:1; min-height:0; overflow-y:auto }", inline_css)

    def test_hive_icons_escaping_and_sanitization(self):
        import re
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = r"""
const fs = require('fs'), vm = require('vm');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const sandbox = { window: { HiveHost: { esc } } };
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
const icons = sandbox.window.HiveUI.icons;
const eq = (a, b, msg) => { if (a !== b) throw new Error(msg + ': got ' + JSON.stringify(a) + ' want ' + JSON.stringify(b)); };
const ok = (cond, msg) => { if (!cond) throw new Error(msg); };
eq(Object.keys(icons).sort().join(','), 'caste,casteUrl,glyph,label,portrait,portraitUrl', 'icons API');

// Every caste and alias resolves (case/space-insensitively) to its real HotS icon and portrait
const CASTE_FILES = {
  overmind: 'sc2_hive.png', overlord: 'sc2_overlord.png', hatchery: 'sc2_hatchery.png', pool: 'sc2_pool.png',
  claude: 'sc2_drone.png', codex: 'sc2_hydralisk.png', gemini: 'sc2_zergling.png', queen: 'sc2_queen.png',
  defiler: 'sc2_viper.png', infestor: 'sc2_infestor.png', overseer: 'sc2_overseer.png', evo: 'sc2_evo.png',
  creep: 'sc2_creep.gif', supply: 'sc2_supply.gif', cocoon: 'sc2_cocoon.gif', crest: 'sc2_zerg_crest.png',
  unknown: 'sc2_cocoon.gif',
};
const ALIASES = {
  drone: 'claude', hydralisk: 'codex', zergling: 'gemini', larva: 'unknown', evolution: 'evo', evolution_chamber: 'evo',
  decision: 'evo', tumor: 'creep', creep_tumor: 'creep', spawning_pool: 'pool', viper: 'defiler', zerg: 'crest',
  swarm: 'crest', hourly: 'overlord', meta_2h: 'overlord', queen_patrol: 'queen', daily_sweep: 'defiler',
};
const PORTRAITS = { overlord: 'overlord', claude: 'drone', codex: 'hydralisk', gemini: 'zergling', queen: 'queen',
  overseer: 'overseer', defiler: 'infestor', infestor: 'infestor' };
const kinds = Object.assign(Object.fromEntries(Object.keys(CASTE_FILES).map(k => [k, k])), ALIASES);
for (const [kind, c] of Object.entries(kinds)) {
  for (const k of [kind, ' ' + kind.toUpperCase() + ' ']) {
    const url = '/static/hive/' + CASTE_FILES[c];
    eq(icons.casteUrl(k), url, 'casteUrl ' + k);
    const t = esc(icons.label(k));
    eq(icons.caste(k), `<img class="z-ico z-sc2-ico z-caste z-caste-${c}" src="${url}" width="18" height="18" alt="${t}" title="${t}" loading="lazy" decoding="async">`, 'caste ' + k);
    const dec = icons.caste(k, { title: '' });
    ok(dec.includes(`src="${url}" width="18" height="18" alt="" aria-hidden="true" loading="lazy"`) && !dec.includes('title='), 'decorative caste ' + k + ': ' + dec);
    const pu = '/static/hive/sc2_portrait_' + (PORTRAITS[c] || 'larva') + '.gif';
    eq(icons.portraitUrl(k), pu, 'portraitUrl ' + k);
    // One carapace frame, no CRT scanline overlay.
    eq(icons.portrait(k), `<span class="z-portrait-box"><img class="z-portrait-img" src="${pu}" width="56" height="56" alt="${t}" title="${t}" decoding="async"></span>`, 'portrait ' + k);
  }
}

// Clear labels for castes, aliases, and harness names; unknown kinds read as a Larva
for (const [k, l] of [['drone', 'Drone · Claude'], ['claude', 'Drone · Claude'], ['hydralisk', 'Hydralisk · Codex'],
  ['codex', 'Hydralisk · Codex'], ['zergling', 'Zergling · Gemini'], ['gemini', 'Zergling · Gemini'], ['overlord', 'Overlord'],
  ['overmind', 'Overmind'], ['hatchery', 'Hatchery'], ['pool', 'Spawning Pool'], ['spawning_pool', 'Spawning Pool'],
  ['queen', 'Queen'], ['defiler', 'Defiler'], ['viper', 'Defiler'], ['infestor', 'Infestor'], ['overseer', 'Overseer'],
  ['evo', 'Evolution Chamber'], ['decision', 'Evolution Chamber'], ['creep', 'Creep Tumor'], ['supply', 'Supply'],
  ['cocoon', 'Supply Cocoon'], ['larva', 'Larva'], ['', 'Larva'], [null, 'Larva'], [' Grok ', 'Larva · Grok']]) {
  eq(icons.label(k), l, 'label ' + k);
}

// Malicious titles are escaped; malicious class tokens are stripped to [A-Za-z0-9_-]
const xss = icons.caste('claude', { title: '</title><script>alert(1)</script>"', class: 'ok " onclick="x', cls: 'bad/tok!' });
ok(!xss.includes('<script>') && !xss.includes('onclick="x'), 'XSS leaked: ' + xss);
ok(xss.includes(' alt="&lt;/title&gt;&lt;script&gt;alert(1)&lt;/script&gt;&quot;" title="&lt;/title&gt;&lt;script&gt;alert(1)&lt;/script&gt;&quot;"'), 'title not escaped: ' + xss);
ok(xss.startsWith('<img class="z-ico z-sc2-ico z-caste z-caste-claude ok onclickx badtok" '), 'class sanitization mismatch: ' + xss);

// Sizes must be positive finite numbers; a bare number is shorthand for { size }
for (const bad of ['16" onerror="x', -4, 0, NaN, Infinity, 'abc', {}, '']) {
  const s = icons.caste('codex', { size: bad, width: bad, height: bad });
  ok(s.includes(' width="18" height="18" ') && !s.includes('onerror'), 'caste size fallback ' + String(bad) + ': ' + s);
}
ok(icons.caste('crest', 20).includes(' width="20" height="20" '), 'numeric shorthand');
ok(icons.caste('codex', { size: 24, width: '30', height: 'x"' }).includes(' width="30" height="24" '), 'width/height override');

// Portraits: state classes sanitized, sizes validated, titles escaped, decorative when title is ''
const pBox = icons.portrait('codex', { size: 64, class: 'lg working" onload="x', title: '<b>"Hydra"</b>' });
ok(pBox.startsWith('<span class="z-portrait-box lg working onloadx"><img class="z-portrait-img" src="/static/hive/sc2_portrait_hydralisk.gif" width="64" height="64" alt="&lt;b&gt;&quot;Hydra&quot;&lt;/b&gt;"'), 'portrait opts: ' + pBox);
ok(!pBox.includes('onload="') && !pBox.includes('<b>'), 'portrait XSS leaked: ' + pBox);
const pDec = icons.portrait('overlord', { size: '54" onerror="x', cls: 'sm stalled', title: '' });
eq(pDec, '<span class="z-portrait-box sm stalled"><img class="z-portrait-img" src="/static/hive/sc2_portrait_overlord.gif" width="56" height="56" alt="" aria-hidden="true" decoding="async"></span>', 'decorative portrait');

// SC2 ability glyphs render crisp HotS <img> icons, decorative unless titled
const ABILITY = { inspect: 'sc2_overseer.png', kill: 'sc2_explode.png', skull: 'sc2_explode.png', promote: 'sc2_boost.png',
  check: 'sc2_transfusion.png', approve: 'sc2_transfusion.png', burrow: 'sc2_burrow.png', archive: 'sc2_burrow.png',
  signal: 'sc2_neural.png', topology: 'sc2_gen_creep.png', supply: 'sc2_supply.gif' };
for (const [g, f] of Object.entries(ABILITY)) {
  eq(icons.glyph(g), `<img class="z-ico z-sc2-ico z-glyph z-glyph-${g}" src="/static/hive/${f}" width="15" height="15" alt="" aria-hidden="true" loading="lazy" decoding="async">`, 'ability glyph ' + g);
}
const kill = icons.glyph('KILL', { size: 13, title: 'Kill <drone>', class: 'x"y' });
eq(kill, '<img class="z-ico z-sc2-ico z-glyph z-glyph-kill xy" src="/static/hive/sc2_explode.png" width="13" height="13" alt="Kill &lt;drone&gt;" title="Kill &lt;drone&gt;" loading="lazy" decoding="async">', 'titled ability glyph');

// Inside another <svg> (x / y given) icons become SVG <image> elements with sanitized coordinates
eq(icons.glyph('inspect', { x: 3, y: 'bad', size: 12 }),
  '<image class="z-ico z-sc2-ico z-glyph z-glyph-inspect" href="/static/hive/sc2_overseer.png" x="3" width="12" height="12" preserveAspectRatio="xMidYMid slice" aria-hidden="true"/>', 'svg ability glyph');
eq(icons.caste('queen', { x: 1, y: 2, title: 'Queen <3' }),
  '<image class="z-ico z-sc2-ico z-caste z-caste-queen" href="/static/hive/sc2_queen.png" x="1" y="2" width="18" height="18" preserveAspectRatio="xMidYMid slice" role="img"><title>Queen &lt;3</title></image>', 'svg caste');

// UI glyphs stay crisp inline SVGs; unknown names fall back to a dot
for (const g of ['pr', 'log', 'raw', 'copy', 'report', 'chevron', 'pulse', 'close']) {
  const s = icons.glyph(g);
  ok(s.startsWith(`<svg class="z-ico z-glyph z-glyph-${g}" width="14" height="14" viewBox="0 0 24 24"`) && s.includes(' aria-hidden="true" focusable="false">') && s.endsWith('</svg>'), 'vector glyph ' + g + ': ' + s);
}
ok(icons.glyph('nope').startsWith('<svg class="z-ico z-glyph z-glyph-dot"'), 'unknown glyph fallback');
const numBad = icons.glyph('pr', { size: '16" onerror="x', x: 'bad', y: Infinity, class: '"><script>' });
ok(numBad.includes('width="14" height="14"') && !numBad.includes('onerror') && !numBad.includes(' x=') && !numBad.includes(' y=') && !numBad.includes('<script>'), 'numeric sanitization failed: ' + numBad);
const numGood = icons.glyph('copy', { size: 20, x: 4, y: -2, title: 'Copy <it>' });
ok(numGood.includes('width="20" height="20" x="4" y="-2"') && numGood.includes('role="img"><title>Copy &lt;it&gt;</title>'), 'valid glyph attrs failed: ' + numGood);
const rectGlyph = icons.glyph('copy', { size: 19, width: 30, height: 22 });
ok(rectGlyph.includes('width="30" height="22"'), 'non-square vector glyph failed: ' + rectGlyph);

// Prototype keys never reach Object.prototype through the caste / portrait / glyph / label maps
for (const pk of ['toString', 'constructor', '__proto__', 'valueOf', 'hasOwnProperty', 'isPrototypeOf']) {
  eq(icons.casteUrl(pk), '/static/hive/sc2_cocoon.gif', 'proto casteUrl ' + pk);
  eq(icons.portraitUrl(pk), '/static/hive/sc2_portrait_larva.gif', 'proto portraitUrl ' + pk);
  ok(icons.caste(pk).includes('z-caste-unknown') && icons.caste(pk).includes('sc2_cocoon.gif'), 'proto caste ' + pk);
  ok(icons.portrait(pk).includes('sc2_portrait_larva.gif'), 'proto portrait ' + pk);
  ok(icons.glyph(pk).startsWith('<svg class="z-ico z-glyph z-glyph-dot"'), 'proto glyph ' + pk);
  eq(icons.label(pk), 'Larva · ' + pk, 'proto label ' + pk);
}
console.log('OK');
"""
        p = subprocess.run([node, "-e", script, str(HERE / "ui" / "hive_icons.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "OK")
        ui = HERE / "ui"
        css = (ui / "hive.css").read_text()
        self.assertEqual(css.count("{"), css.count("}"))
        self.assertIn("overflow-wrap: anywhere;", css)
        # Every HotS asset the icons and theme reference ships under ui/.
        refs = set(re.findall(r"sc2_[a-z0-9_]+\.(?:png|gif)", (ui / "hive_icons.js").read_text() + css))
        self.assertGreaterEqual(len(refs), 25)
        for name in sorted(refs):
            self.assertTrue((ui / name).is_file(), "missing HotS asset " + name)
        # Existing --z-* tokens keep their names; the carapace / amber tokens are defined.
        for tok in ("bg", "surface", "surface-2", "surface-3", "border", "border-glow", "creep", "creep-soft",
                    "creep-glow", "acid", "acid-2", "acid-soft", "larva", "larva-soft", "blood", "blood-fg",
                    "blood-soft", "violet", "violet-soft", "fg", "mut", "faint", "faint-hi", "claude", "codex",
                    "gemini", "carapace", "carapace-hi", "amber", "amber-dim", "amber-glow"):
            self.assertIn("--z-%s:" % tok, css)
        # Strict scoping: every selector targets the Hive (or a .z-* class), never the Efforts board.
        body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        body = re.sub(r"@keyframes[^{]*\{[^{}]*\{[^{}]*\}\s*\}", "", body)
        for group in re.findall(r"([^{};]+)\{", body):
            group = group.strip()
            if group.startswith("@"):
                continue
            for sel in group.split(","):
                sel = sel.strip()
                self.assertTrue(sel.startswith(".hive") or "body.view-hive" in sel or "aside.wide" in sel
                                or ".z-" in sel, "unscoped selector: " + sel)

    def test_hive_topology_rendering_and_keyboard(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = r"""
const fs = require('fs'), vm = require('vm');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let keydown = null, onScroll = null, scrollOpts = null, onResize = null, drawerOpen = false;
const sandbox = {
  window: { HiveHost: { esc, ago: () => '2m' }, addEventListener: (n, fn) => { if (n === 'resize') onResize = fn; } },
  document: {
    activeElement: null,
    addEventListener: (n, fn, opts) => {
      if (n === 'keydown') keydown = fn;
      if (n === 'scroll') { onScroll = fn; scrollOpts = opts; }
    },
    querySelector: (sel) => sel === '#drawer.on' && drawerOpen ? {} : null,
    querySelectorAll: () => [],
  },
  MouseEvent: function(type, opts) { this.type = type; this.opts = opts; },
};
sandbox.window.matchMedia = () => ({ matches: false });
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
const topo = sandbox.window.HiveUI.topology;

// Empty swarm
const emptySvg = topo.renderSwarmMap({ id: 1, name: 'hive', max_supply: 10, active_supply: 0, status: 'active', tasks: [] });
if (!emptySvg.includes('No brood hatched')) throw new Error('missing idle empty state');

// 25 mixed tasks: cap at 10 plotted + overflow badge, XSS escaping, OPEN-only merge-gate PR filter
const tasks = [];
for (let i = 1; i <= 25; i++) {
  tasks.push({
    id: i, title: i === 1 ? '<script>x</script>' : 'Task ' + i,
    status: i <= 2 ? 'in_progress' : i === 3 ? 'pr_open' : i === 4 ? 'blocked' : 'done',
    harness: i % 2 ? 'claude' : 'codex', assignee: 'drone-' + i, updated_at: 1000 + i,
    prs: i === 3 ? [{ number: 9, state: '' }, { number: 10, state: 'MERGED' }, { number: 11, state: 'OPEN' }, { number: 12, state: 'CLOSED' }] : [],
  });
}
const fullSvg = topo.renderSwarmMap({ id: 2, name: 'hive', max_supply: 10, active_supply: 2, status: 'active', tasks });
if (fullSvg.includes('<script>x</script>') || !fullSvg.includes('&lt;script&gt;x&lt;/script&gt;')) throw new Error('title not escaped');
if (!fullSvg.includes('+15 archived')) throw new Error('missing +15 archived overflow badge');
if (fullSvg.includes('PR #9') || fullSvg.includes('PR #10') || fullSvg.includes('PR #12') || !fullSvg.includes('PR #11')) throw new Error('PR state filter failed');
if (!fullSvg.includes('data-topo-id="zt-2"') || !fullSvg.includes('<div class="z-topo-scroll" data-topo-scroll="zt-2" data-hive-scroll="topo:zt-2">')) {
  throw new Error('missing topo scroll attrs');
}
if (!scrollOpts || scrollOpts.capture !== true) throw new Error('scroll listener must use capture: true');

// Supply strip has 10 cocoon pips and labels pr_open accurately as PR open
const strip = topo.renderSupplyStrip({ id: 2, name: 'hive', max_supply: 10, active_supply: 2, status: 'active', tasks });
if ((strip.match(/class="z-pip /g) || []).length !== 10) throw new Error('expected 10 pips');
if (!strip.includes('PR open')) throw new Error('expected PR open brood chip');

// Supply grid hides zero brood counts and carries no freshness chips (those moved to Team details)
if (strip.includes('z-fresh') || strip.includes('0 blocked') || strip.includes('larvae')) throw new Error('supply grid should only list nonzero brood counts: ' + strip);

// Supply tells the truth about activity and PRs: working needs a confirmed heartbeat, a live process with a
// stale heartbeat is stalled, open PRs are counted once by repo/number, and a merged-only follow-up is never "PR open".
const plain = html => html.replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim();
const survey = { id: 6, name: 'survey ingestion', max_supply: 10, active_supply: 2, status: 'active', tasks: [
  { id: 44, title: 'Resume upload', status: 'in_progress', harness: 'claude', live: { state: 'working', pid_alive: true }, prs: [] },
  { id: 45, title: 'Compare manifests', status: 'in_progress', harness: 'codex', live: { state: 'stalled', pid_alive: true, stale_pid: false }, prs: [] },
  { id: 46, title: 'Reconcile IDs', status: 'blocked', harness: 'codex', blocker: 'needs decision', live: { pid_alive: false, state: 'working' }, prs: [] },
  { id: 47, title: 'Audit trail', status: 'pr_open', harness: 'claude', prs: [{ number: 4315, repo: 'o/r', state: 'OPEN', checks: 'pending' }] },
  { id: 48, title: 'Dry run', status: 'proposed', harness: '', prs: [] },
] };
const surveyText = plain(topo.renderSupplyStrip(survey));
if (surveyText !== '2/10 supply · 1 working · 1 stalled · 1 PR open · 1 blocked · 1 larva') throw new Error('survey supply summary: ' + surveyText);
const hygiene = { id: 3, name: 'hygiene', max_supply: 8, active_supply: 0, status: 'active', tasks: [
  { id: 22, title: 'Delete map_demo', status: 'pr_open', harness: 'claude', prs: [{ number: 4107, repo: 'o/r', state: 'OPEN', checks: 'pass', mergeable: 'CONFLICTING' }] },
  { id: 24, title: 'Retire nodule v1', status: 'pr_open', harness: 'codex', prs: [{ number: 4116, repo: 'o/r', state: 'MERGED', checks: 'pass' }] },
  { id: 21, title: 'Restore CI tests', status: 'done', harness: 'codex', prs: [{ number: 4117, repo: 'o/r', state: 'MERGED' }] },
] };
const hygText = plain(topo.renderSupplyStrip(hygiene));
if (hygText !== '0/8 supply · 1 PR open · 1 merged follow-up · 1 done') throw new Error('hygiene supply summary: ' + hygText);
const hygMap = topo.renderSwarmMap(hygiene);
if (!hygMap.includes('merged PR #4116 · follow-up') || /PR #4116 · (open|PR open)/.test(hygMap) || hygMap.includes('PR open · PR')) {
  throw new Error('merged-only follow-up implied an open PR on the map: ' + hygMap);
}
if (!hygMap.includes('PR #4107 · conflict')) throw new Error('open PR identifier must lead the unit line');
// The same open PR linked from two tasks counts once; tile keeps 2/10 and 2 PR open
const tile = { id: 5, name: 'tile delivery', max_supply: 10, active_supply: 2, status: 'active', tasks: [
  { id: 39, title: 'Replay', status: 'in_progress', harness: 'claude', live: { state: 'working', pid_alive: true }, prs: [] },
  { id: 38, title: 'Bound', status: 'in_progress', harness: 'codex', live: {}, prs: [] },
  { id: 42, title: 'Hit rate', status: 'pr_open', harness: 'claude', prs: [{ number: 4313, repo: 'o/r', state: 'OPEN', checks: 'fail', mergeable: 'CONFLICTING' }] },
  { id: 41, title: 'Readers', status: 'pr_open', harness: 'codex', prs: [{ number: 4312, repo: 'o/r', state: 'OPEN', checks: 'pass' }, { number: 4313, repo: 'o/r', state: 'OPEN' }] },
] };
const tileText = plain(topo.renderSupplyStrip(tile));
if (tileText !== '2/10 supply · 1 working · 1 in progress · 2 PR open') throw new Error('tile supply summary: ' + tileText);
// Identifiers first on the unit line; wider panels give labels more room without changing symbol size or height
const narrow = topo.renderSwarmMap(tile), wide = topo.renderSwarmMap(tile, { width: 790 });
if (!narrow.includes('PR #4313 · conflict · checks failed') || narrow.includes('PR open · PR')) throw new Error('#42 line should lead with its PR: ' + narrow);
if (!wide.includes('viewBox="0 0 790 ') || !/height="(\d+)"/.test(wide) || wide.match(/height="(\d+)"/)[1] !== narrow.match(/height="(\d+)"/)[1]) {
  throw new Error('wide map should widen the viewBox but keep its height');
}

// Touch: coarse pointers get a 44px unit pitch (six units = 6x44 + 16 = 280px), hit rows never overlap;
// fine pointers keep 32px. A queued Larva reads "larva", not "larva · Larva" (the tooltip keeps the caste).
const six = Object.assign({}, tile, { tasks: tile.tasks.concat([
  { id: 43, title: 'Pan at low bandwidth', status: 'queued', harness: '', prs: [] },
  { id: 37, title: 'Spare', status: 'queued', harness: 'gemini', prs: [] },
]) });
const pitchOf = svg => { const ys = [...svg.matchAll(/<rect class="z-hit" x="[^"]+" y="([\d.]+)" width="[^"]+" height="(\d+)"/g)].map(m => [Number(m[1]), Number(m[2])]); return ys; };
const fineMap = topo.renderSwarmMap(six);
const fineRows = pitchOf(fineMap);
if (fineRows.length !== 6 || fineRows.some(r => r[1] !== 32) || fineMap.match(/height="(\d+)"/)[1] !== '208') throw new Error('fine pointer should keep 32px rows at 208px: ' + JSON.stringify(fineRows));
const savedMM = sandbox.window.matchMedia;
sandbox.window.matchMedia = q => ({ matches: /pointer:\s*coarse/.test(q) });
const coarseMap = topo.renderSwarmMap(six);
sandbox.window.matchMedia = savedMM;
const coarseRows = pitchOf(coarseMap);
if (coarseRows.length !== 6 || coarseRows.some(r => r[1] !== 44)) throw new Error('coarse pointer rows must be 44px: ' + JSON.stringify(coarseRows));
if (coarseRows.some((r, i) => i && r[0] < coarseRows[i - 1][0] + coarseRows[i - 1][1])) throw new Error('coarse hit rows overlap: ' + JSON.stringify(coarseRows));
if (coarseMap.match(/height="(\d+)"/)[1] !== '280') throw new Error('six coarse units should be 280px high');
if (/larva · Larva/i.test(fineMap) || !fineMap.includes('>larva</text>')) throw new Error('queued Larva line should read "larva" once');
if (!fineMap.includes('Larva\nStatus: queued')) throw new Error('Larva caste stays in the tooltip');

// Freshness chips (Team details) pause calmly (no warn/bad overdue alarm) when report_gate skips reports or swarm is non-active
const oldTs = Math.floor(Date.now() / 1000) - 6 * 3600;
const pausedStrip = topo.renderTeamVitals({
  id: 3, name: 'parked', max_supply: 10, active_supply: 0, status: 'active', tasks: [],
  last_report_at: oldTs, last_meta_at: 0,
  report_gate: { waiting_on_overmind: true, skip_hourly: true, skip_meta: true, reason: 'waiting on Overmind (1 open decision); no changes since last report' },
});
if (!pausedStrip.includes('chip z-fresh paused') || !pausedStrip.includes('1h report: paused · ') || !pausedStrip.includes('2h meta: paused')) {
  throw new Error('expected paused freshness chips when report_gate skips: ' + pausedStrip);
}
if (pausedStrip.includes('z-fresh bad') || pausedStrip.includes('z-fresh warn')) {
  throw new Error('paused freshness chip should not alarm warn/bad: ' + pausedStrip);
}
const doneStrip = topo.renderTeamVitals({
  id: 4, name: 'finished', max_supply: 10, active_supply: 0, status: 'done', tasks: [],
  last_report_at: oldTs, last_meta_at: oldTs,
});
if (!doneStrip.includes('chip z-fresh paused') || doneStrip.includes('z-fresh bad')) {
  throw new Error('done swarm freshness chip should be paused, not overdue: ' + doneStrip);
}
const activeOverdueStrip = topo.renderTeamVitals({
  id: 5, name: 'running', max_supply: 10, active_supply: 1, status: 'active', tasks: [tasks[0]],
  last_report_at: oldTs, last_meta_at: oldTs,
  report_gate: { waiting_on_overmind: false, skip_hourly: false, skip_meta: false, reason: '' },
});
if (!activeOverdueStrip.includes('chip z-fresh bad')) {
  throw new Error('active overdue swarm should still show bad freshness chip: ' + activeOverdueStrip);
}

// Horizontal scroll preservation & dynamic right-edge fade mask on the inner .z-topo-scroll container
const mkScroller = (scrollLeft, clientWidth, scrollWidth) => {
  const classes = new Set(['z-topo-scroll']);
  return {
    scrollLeft, clientWidth, scrollWidth,
    classList: {
      contains: k => classes.has(k),
      toggle: (k, b) => { if (b) classes.add(k); else classes.delete(k); },
    },
  };
};
let currentScroll = mkScroller(140, 330, 520);
const nextScroll = mkScroller(0, 330, 520);
const outerWrap = { scrollLeft: 0 };
sandbox.document.querySelector = (sel) => sel === '#drawer.on' && drawerOpen ? {}
  : sel === '.z-topo-scroll[data-topo-scroll="zt-2"]' ? currentScroll
  : sel === '.z-topo-wrap[data-topo-id="zt-2"]' ? outerWrap : null;
sandbox.document.querySelectorAll = (sel) => sel === '.z-topo-scroll' ? [nextScroll] : [];
topo.renderSwarmMap({ id: 2, name: 'hive', max_supply: 10, active_supply: 2, status: 'active', tasks });
currentScroll = nextScroll;
Promise.resolve().then(() => {
  if (nextScroll.scrollLeft !== 140 || outerWrap.scrollLeft !== 0) {
    console.error('scrollLeft not preserved on inner scroller:', nextScroll.scrollLeft, outerWrap.scrollLeft);
    process.exit(1);
  }
  if (!nextScroll.classList.contains('z-topo-fade-r')) {
    console.error('expected right fade mask while more content remains to the right');
    process.exit(1);
  }
  nextScroll.scrollLeft = 190; // 190 + 330 === 520 (scrolled to right end)
  onScroll({ target: nextScroll });
  if (nextScroll.classList.contains('z-topo-fade-r')) {
    console.error('right fade mask stayed on at scroll end');
    process.exit(1);
  }
  nextScroll.scrollLeft = 0;
  onScroll({ target: nextScroll });
  if (!nextScroll.classList.contains('z-topo-fade-r')) {
    console.error('right fade mask did not restore when scrolling back from end');
    process.exit(1);
  }
  nextScroll.clientWidth = 520; // no horizontal overflow after resize
  onResize();
  if (nextScroll.classList.contains('z-topo-fade-r')) {
    console.error('right fade mask stayed on with no overflow');
    process.exit(1);
  }
  console.log('OK');
});

// Keyboard Enter/Space ignores key repeat and ignores when drawer is already open
let clicks = 0;
const nodeEl = { matches: sel => sel === '.z-node[data-hive-act]', dispatchEvent: () => { clicks++; } };
let prevented = 0;
keydown({ key: 'Enter', repeat: false, target: nodeEl, preventDefault: () => { prevented++; } });
keydown({ key: 'Enter', repeat: true, target: nodeEl, preventDefault: () => { prevented++; } });
drawerOpen = true;
keydown({ key: ' ', repeat: false, target: nodeEl, preventDefault: () => { prevented++; } });
if (clicks !== 1 || prevented !== 3) throw new Error(`keyboard guard failed: clicks=${clicks} prevented=${prevented}`);
"""
        p = subprocess.run([node, "-e", script, str(HERE / "ui" / "hive_icons.js"), str(HERE / "ui" / "hive_topology.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "OK")

    def test_hive_panels_markdown_grouping_and_state(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = r"""
const fs = require('fs'), vm = require('vm');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let hiveEl = { innerHTML: '', scrollTop: 0, querySelectorAll: () => [], contains: () => true };
const sandbox = {
  console,
  window: { HiveHost: { esc, ago: () => '2m', prChip: p => `<span>PR#${p.number}</span>`, $: () => hiveEl, getRepFilter: () => 'all', getQuery: () => '' } },
  document: { querySelectorAll: () => [], addEventListener: () => {}, activeElement: null },
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
const panels = sandbox.window.HiveUI.panels;

// XSS, javascript: links, fenced code, ordered list, blockquote, bare URL inside bold emphasis
const md = panels.renderMarkdown('# Head ###\n\n<script>x</script> [bad](javascript:alert(1)) **https://example.com/docs**\n\n> quote\n\n1. one\n2. two\n\n```js\n<b>code</b>\n```');
if (md.includes('<script>') || md.includes('javascript:')) throw new Error('XSS leaked in markdown: ' + md);
if (!md.includes('<b><a href="https://example.com/docs" target="_blank" rel="noopener noreferrer">https://example.com/docs</a></b>')) {
  throw new Error('bold bare URL broken: ' + md);
}
if (!md.includes('<blockquote><p>quote</p></blockquote>') || !md.includes('<ol><li>one</li><li>two</li></ol>') || !md.includes('&lt;b&gt;code&lt;/b&gt;')) {
  throw new Error('markdown blocks broken: ' + md);
}

// Linear performance against pathological unmatched brackets, punctuation, and heading whitespace
const t0 = Date.now();
panels.renderMarkdown('['.repeat(20000) + ' https://example.com/' + '.'.repeat(20000) + '\n# ' + ' '.repeat(20000) + 'x');
if (Date.now() - t0 > 500) throw new Error('quadratic markdown slowdown: ' + (Date.now() - t0) + 'ms');

// Grouping (archive collapsed by default), live.doing/state search, truncated unread report counts
const data = {
  summary: { unread_reports: 55 },
  open_decisions: [],
  recent_decisions: [{ id: 9, title: 'Past choice', status: 'approved', swarm_name: 'hive', decided_at: 100 }],
  swarms: [{
    id: 1, name: 'hive', status: 'active', active_supply: 1, max_supply: 10, open_signals: [],
    stats: { counts_by_status: { in_progress: 1, done: 1 }, completed_24h: 1 },
    tasks: [
      { id: 1, title: 'Active task', status: 'in_progress', harness: 'claude', live: { state: 'working', doing: 'running_pytest_e2e', pid_alive: true }, updated_at: 200 },
      { id: 2, title: 'Finished task', status: 'done', harness: 'codex', updated_at: 100 },
    ],
  }],
  reports: [{ id: 1, kind: 'hourly', author: 'overlord:hive', swarm_name: 'hive', summary_md: 'ok', created_at: 100, acknowledged_at: null }],
  ci_failures: [{ check_name: 'unit', failures: 4, efforts: 2, latest: 100 }],
};
sandbox.window.HiveHost.getHiveData = () => data;
panels.renderHive(data, '', sandbox.window.HiveHost);
if (!hiveEl.innerHTML.includes('z-group-archive collapsed')) throw new Error('archive group not collapsed by default');
if (hiveEl.innerHTML.includes('Finished task')) throw new Error('collapsed archive body should not render');
if (!hiveEl.innerHTML.includes('All · 55') || hiveEl.innerHTML.includes('1h · 1')) {
  throw new Error('truncated per-kind unread counts not suppressed: ' + hiveEl.innerHTML);
}
if (!hiveEl.innerHTML.includes('z-evo-history collapsed')) throw new Error('recent decisions not collapsed by default');

// Search matches t.live.doing and t.live.state
panels.renderHive(data, 'running_pytest_e2e', sandbox.window.HiveHost);
if (!hiveEl.innerHTML.includes('Active task') || hiveEl.innerHTML.includes('Finished task')) throw new Error('live.doing search failed');

// Toggle opens archive group cleanly
const toggled = panels.handleClick({ target: { closest: () => ({ dataset: { hiveToggle: 'swarm:1:archive' }, getAttribute: () => 'false' }) } }, sandbox.window.HiveHost);
if (!toggled || !hiveEl.innerHTML.includes('Finished task')) throw new Error('archive toggle failed');
console.log('OK');
"""
        p = subprocess.run([node, "-e", script, str(HERE / "ui" / "hive_icons.js"), str(HERE / "ui" / "hive_panels.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "OK")

    def test_hive_multi_team_roster_queue_disclosures_scope_and_motion(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = r"""
const fs = require('fs'), vm = require('vm');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ok = (cond, msg) => { if (!cond) throw new Error(msg); };
let reduced = false;
const mqFns = [], docHooks = {};
let query = '', data = null;
const hiveEl = { innerHTML: '', scrollTop: 0, querySelectorAll: () => [], contains: () => true };
const host = {
  esc, ago: () => '5m', $: () => hiveEl, getRepFilter: () => 'all', getQuery: () => query, getHiveData: () => data,
  isDecisionPending: () => false,
  prChip: (p, o) => `<a class="chip" href="u">#${p.number}${o && o.words ? ' worded' : ' symbols'}</a>`,
};
const sandbox = {
  console,
  window: { HiveHost: host, matchMedia: () => ({ get matches() { return reduced; }, addEventListener: (n, fn) => mqFns.push(fn) }) },
  document: { activeElement: null, querySelectorAll: () => [], addEventListener: (n, fn) => { (docHooks[n] ||= []).push(fn); } },
};
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js']) vm.runInNewContext(fs.readFileSync(process.argv[1] + '/' + f, 'utf8'), sandbox);
const panels = sandbox.window.HiveUI.panels;
const html = () => hiveEl.innerHTML;
const render = () => panels.renderHive(data, query, host);
// handleClick with a target whose closest() answers only one selector, like a real click on that control
const clickOn = (sel, dataset, expanded) => panels.handleClick({ target: { closest: s => s === sel ? { dataset, getAttribute: () => (expanded ? 'true' : 'false') } : null } }, host);
const toggle = (key) => clickOn('[data-hive-toggle]', { hiveToggle: key }, html().includes(`data-hive-toggle="${key}" aria-expanded="true"`));
const fire = () => mqFns.forEach(fn => fn());

const task = (id, status, extra) => Object.assign({ id, title: 'Task ' + id, status, harness: 'claude', assignee: 'd' + id, priority: 0, updated_at: 100 + id, prs: [], live: {} }, extra || {});
const team = (id, name, status, tasks, extra) => Object.assign({ id, name, status, max_supply: 10, active_supply: tasks.filter(t => ['claimed', 'in_progress'].includes(t.status)).length, tasks, open_signals: [], open_decisions: [], open_ops_gates: [], stats: { counts_by_status: {}, completed_24h: 0 } }, extra || {});
const gate7 = { id: 7, kind: 'ops', title: 'Verify cache drained', swarm_id: 5, swarm_name: 'tile delivery', ops_state: 'pending', status: 'open', ops_timing: 'pre_merge', gate_scope: 'task', task_id: 40, revision: 1, proposal_rev: 1, created_at: 100, commands_md: 'atlas leases', comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] } };
const gate9 = { id: 9, kind: 'ops', title: 'Claimed op', swarm_id: 3, swarm_name: 'hygiene', ops_state: 'authorized', status: 'approved', authorized_seq: 2, verified_auth_seq: 2, ops_timing: 'now', gate_scope: 'swarm', revision: 2, proposal_rev: 1, created_at: 90, commands_md: 'echo', comments: [], lineage: {} };
const dec5 = { id: 5, kind: 'design', title: 'Cache expiry', swarm_id: 5, swarm_name: 'tile delivery', status: 'open', created_at: 120, comments: [], context_md: 'ctx <b>' };
const dec6 = { id: 6, kind: 'design', title: 'Duplicate IDs', swarm_id: 6, swarm_name: 'survey ingestion', status: 'open', created_at: 130, comments: [] };
const dec8 = { id: 8, kind: 'design', title: 'Waiting on Overlord', swarm_id: 6, swarm_name: 'survey ingestion', status: 'discussing', created_at: 80, comments: [{ author: 'Overmind', role: 'human', body: 'Please revise' }] };
const sig11 = { id: 11, kind: 'ESCALATE', from_agent: 'upload', to_agent: ' Overmind ', swarm_id: 6, swarm_name: 'survey ingestion', task_id: 44, body: 'Old manifest clients', created_at: 110 };
const sig12 = { id: 12, kind: 'BLOCKED', from_agent: 'cutover', to_agent: 'overlord', swarm_id: 5, swarm_name: 'tile delivery', task_id: 40, body: 'Held for lease check', created_at: 105 };
const sig13 = { id: 13, kind: 'QUEEN_FIX', from_agent: 'drone', to_agent: 'queen', swarm_id: 3, swarm_name: 'hygiene', body: 'Flaky lint', created_at: 104 };
const base = () => ({
  summary: { total_supply: 4, max_supply: 50, open_ops_gates: 2, open_decisions: 3, open_signals: 3, unread_reports: 3, merge_gate_prs: 11 },
  swarms: [
    team(5, 'tile delivery', 'active', [task(40, 'blocked', { blocker: 'lease' }), task(39, 'in_progress', { live: { state: 'working', pid_alive: true } }), task(42, 'pr_open', { prs: [{ number: 4313, state: 'OPEN', checks: 'fail', mergeable: 'CONFLICTING' }] })], { open_decisions: [dec5], open_ops_gates: [gate7] }),
    team(6, 'survey ingestion', 'active', [task(45, 'in_progress', { live: { state: 'stalled' } }), task(44, 'in_progress', { harness: '' })]),
    team(4, 'hive-ux-clean', 'active', [task(36, 'in_progress'), task(37, 'in_progress')]),
    team(3, 'hygiene', 'active', [task(22, 'pr_open', { prs: [{ number: 4107, state: 'OPEN', mergeable: 'CONFLICTING' }] })]),
    team(2, 'live pipelines', 'active', [task(35, 'done')]),
    team(8, 'archive crew', 'paused', [task(60, 'queued', { title: 'Replay the paused import' })]),
    team(1, 'hive', 'done', [task(9, 'done')]),
  ],
  open_ops_gates: [gate9, gate7],
  open_decisions: [dec5, dec6, dec8],
  open_signals: [sig11, sig12, sig13],
  recent_ops_gates: [{ id: 4, kind: 'ops', title: 'Transfer GIS loader', ops_state: 'completed', status: 'approved', swarm_name: 'live pipelines', created_at: 10 }],
  recent_decisions: [{ id: 3, title: 'Milestone 4', status: 'approved', swarm_name: 'live pipelines', decided_at: 20 }],
  reports: [
    { id: 1, kind: 'queen_patrol', author: 'Queen', swarm_id: null, swarm_name: '', summary_md: 'Global queen patrol', created_at: 300 },
    { id: 2, kind: 'hourly', author: 'overlord', swarm_id: 5, swarm_name: 'tile delivery', summary_md: 'Tile hourly [PR #4313](https://x/y)', created_at: 290 },
    { id: 3, kind: 'hourly', author: 'overlord', swarm_id: 6, swarm_name: 'survey ingestion', summary_md: 'Survey hourly', created_at: 280 },
  ],
  ci_failures: [{ check_name: 'lint', failures: 4, efforts: 2, latest: 100 }, { check_name: 'unit', failures: 2, efforts: 1, latest: 90 }, { check_name: 'e2e', failures: 1, efforts: 1, latest: 80 }, { check_name: 'judge', failures: 1, efforts: 1, latest: 70 }],
});
data = base();
render();

// --- Roster: stable alphabetical order within status, first-load focus, exceptions, folded inactive teams
const order = [...html().matchAll(/data-hive-team="(\d+)"/g)].map(m => m[1]);
ok(order.join(',') === '4,3,2,6,5', 'roster order should be alphabetical active teams, inactive folded: ' + order);
ok(html().includes('data-hive-team="5" aria-current="true"'), 'first load should focus the team with the highest-ranked human item (tile delivery)');
ok(/data-hive-team="5"[^]*?2 for you<\/span>[^]*?z-ex bad">conflict</.test(html()), 'tile delivery should read 2 for you · conflict (blocking gate already counted)');
ok(/data-hive-team="6"[^]*?2 for you<\/span>[^]*?z-ex warn">stalled</.test(html()), 'survey ingestion should read 2 for you · stalled');
ok(html().includes('data-hive-toggle="roster:paused" aria-expanded="false"') && html().includes('data-hive-toggle="roster:done" aria-expanded="false"'), 'paused and done teams fold under count disclosures');
ok(!html().includes('data-hive-team="8"'), 'folded paused team should stay out of the roster until revealed');
ok(html().includes('<optgroup label="Active">') && html().includes('<optgroup label="Paused">') && html().includes('<optgroup label="Done">'), 'phone team select needs Active/Paused/Done optgroups');
// A deliberate choice wins; new urgent work elsewhere never auto-switches the team
ok(clickOn('[data-hive-team]', { hiveTeam: '4' }), 'roster click handled');
ok(html().includes('data-hive-team="4" aria-current="true"') && html().includes('id="z-team-title" tabindex="-1" data-focus-head>hive-ux-clean'), 'roster click selects hive-ux-clean');
data.open_ops_gates.push(Object.assign({}, gate7, { id: 70, swarm_id: 3, swarm_name: 'hygiene', status: 'discussing', ops_state: 'authorized', authorized_seq: 5, verified_auth_seq: 5 }));
render();
ok(html().includes('data-hive-team="4" aria-current="true"'), 'new reconciliation work must not auto-switch the chosen team');
data.open_ops_gates.pop();
// Native select change
docHooks.change.forEach(fn => fn({ target: { matches: s => s === '#hive [data-hive-team-select]', value: '6' } }));
ok(html().includes('data-hive-team="6" aria-current="true"'), 'select change should switch the team');
// Removed team falls back to the first-load pick
data.swarms = data.swarms.filter(s => s.id !== 6);
render();
ok(html().includes('data-hive-team="5" aria-current="true"'), 'removed team should fall back to the automatic pick');
data = base();
render();

// --- Search across the whole roster: temporary focus, reveal matching inactive team, clear restores
query = 'paused import';
render();
ok(html().includes('archive crew') && html().includes('aria-current="true"') && /data-hive-team="8"[^>]*aria-current="true"/.test(html()), 'query should reveal and temporarily focus the matching paused team');
ok(html().includes('1 team matches') && html().includes('no matches'), 'roster should show matching team counts');
query = '';
toggle('roster:paused');
const pausedRow = html().split('data-hive-team="8"')[1].split('</button>')[0];
ok((pausedRow.match(/paused/g) || []).length === 1 && pausedRow.includes('1 task'), 'inactive team states its status once, counts on line two: ' + pausedRow);
toggle('roster:paused');
query = 'paused import';
ok((html().match(/class="dec z-dec-triage/g) || []).length >= 4, 'queue keeps global alerts visible under a query');
query = 'zz-nothing';
render();
ok(html().includes('No teams, Drones or signals match'), 'no-match state must differ from an empty team');
query = '';
render();
ok(html().includes('data-hive-team="5" aria-current="true"') && !html().includes('data-hive-team="8"'), 'clearing the query restores the previous team and folds');

// --- Unified triage: Needs Overmind, With Overlord, History
const human = [...html().split('id="zq-agent"')[0].matchAll(/class="dec z-dec-triage[^"]* z-q-row (ops|signal|design) human[^"]*" data-dec-id="(\d+)"/g)].map(m => m[1] + m[2]);
ok(human.join(',') === 'ops7,signal11,design5,design6', 'Needs Overmind ranking: pending ops, human signal, designs oldest first: ' + human);
ok(html().includes('Needs Overmind <span class="z-q-n">4</span>') && html().includes('With Overlord <span class="z-q-n">4</span>'), 'queue totals: 4 human items; claimed gate, design awaiting Overlord and two agent signals with Overlord');
const agentRegion = html().split('id="zq-agent"')[1].split('z-q-history')[0];
ok(/^ hidden>/.test(agentRegion), 'With Overlord starts collapsed');
ok(agentRegion.includes('EXECUTING · CLAIMED') && agentRegion.includes('owner unknown (queen)') && agentRegion.includes('awaiting Overlord'), 'agent rows keep explicit owner and state');
ok(html().includes('1 claimed execution') && html().includes('1 blocks a team'), 'persistent warning shows claimed execution and team block while collapsed');
ok(!agentRegion.includes('data-dec-quick="1" data-id="9"'), 'claimed execution exposes no quick actions');
ok(html().includes('id="zq-ops-7" hidden>') && html().split('id="zq-ops-7"')[1].includes('data-dec-act="approved" data-ops-action="authorize" data-dec-quick="1"'), 'guarded quick actions live inside the collapsed Details region');
ok(html().includes('data-evo-open="7">Review</button>'), 'each human row has one direct Review action');
ok(html().includes('data-focus-origin="queue:review:7" data-evo-open="7"') && html().includes('data-focus-origin="pool:40:gate:7" data-evo-open="7"'), 'queue Review and Pool gate link carry distinct origin keys');
const sigRow = html().split('data-dec-id="11"')[1].split('z-q-details')[0];
ok(!sigRow.includes('ESCALATE') && sigRow.includes('sc2_overseer.png') && sigRow.includes('>Escalation<'), 'signals read Escalation once with the Overseer mark: ' + sigRow);
// Per-team copies are never concatenated: #5 appears once though it is also in swarms[].open_decisions
ok((html().match(/data-dec-id="5"/g) || []).length === 1, 'decision #5 rendered once');
toggle('queue:agent');
ok(/id="zq-agent">/.test(html()) && html().includes('With Overlord · 1 ops gate · 2 signals · 1 design'), 'With Overlord expands with a breakdown: ' + (html().match(/With Overlord · [^<]*/) || [''])[0]);
ok(html().includes('id="zq-history" hidden>') && html().includes('z-evo-history collapsed'), 'History starts hidden with collapsed groups');
toggle('queue:history');
toggle('evo-history');
toggle('ops-history');
ok(html().includes('id="zq-history">') && html().includes('data-evo-open="3"') && html().includes('data-evo-open="4"'), 'History reveals recent decisions and ops gates');
// Limits: rows past the 4th carry the desktop hide class
data.open_decisions.push(Object.assign({}, dec6, { id: 16, created_at: 140 }));
render();
ok(/z-q-row design human z-q-over4 z-q-over2" data-dec-id="16"/.test(html()) && html().includes('Show all 5'), 'fifth human row is beyond the desktop limit with Show all 5');
data = base();
// Zero open items: one All clear row that still opens History
data.open_ops_gates = []; data.open_decisions = []; data.open_signals = [];
render();
ok(html().includes('z-queue clear') && html().includes('>All clear</h2>') && html().includes('data-hive-toggle="queue:history"'), 'zero open items collapse to All clear · History');
data = base();
render();

// --- Team disclosures: closed by default, Supply and Topology mutually exclusive, no SVG while closed
ok(!html().includes('z-topo-svg') && !html().includes('class="z-pips'), 'Supply and Topology closed by default');
ok(html().includes('data-hive-toggle="supply:5" aria-expanded="false">Supply <b>1/10</b>'), 'Supply disclosure is labeled with occupancy');
toggle('topo:5');
ok(html().includes('<svg class="z-topo-svg"') && html().includes('class="btn sm z-topo-close" data-hive-toggle="topo:5"'), 'Topology opens one map with a close control');
toggle('supply:5');
ok(!html().includes('z-topo-svg') && (html().match(/class="z-pip /g) || []).length === 10, 'Supply closes Topology and shows the 10-slot grid');
toggle('topo:5');
ok(html().includes('z-topo-svg') && !html().includes('class="z-pips'), 'Topology closes Supply');
toggle('topo:5');
ok(!html().includes('z-topo-svg'), 'closing Topology unmounts the SVG');
toggle('details:5');
ok(html().includes('chip z-fresh') && html().includes('z-team-details'), 'Team details shows report freshness');
toggle('details:5');
// Pool rows: worded PR truth, gate link, words for state
ok(html().includes('#4313 worded') && !html().includes('symbols'), 'Pool rows ask host.prChip for words');
data.swarms[0].tasks[1].live.doing = 'exec: await eval(load("s"))({ **x** })';
render();
ok(html().includes('<span class="z-doing">exec tool call</span>') && !html().includes('await eval'), 'noisy tool dumps reduce to a short activity label');
data.swarms[0].tasks[1].live.doing = '```json\n[ { "file": "site/js/app.js", "line": 7 } ]\n```';
render();
ok(html().includes('<span class="z-doing">json output</span>') && !html().includes('"file"'), 'fenced structured dumps reduce to a short activity label');
data.swarms[0].tasks[1].live.doing = '';
render();
ok(html().includes('data-evo-open="7" title="Manual Ops Gate #7: Verify cache drained">Gate #7</button>'), 'blocked task links to its local gate');

// --- Activity switch: Reports+Queen replace the Pool, roster click returns to the Pool
clickOn('[data-hive-toggle]', { hiveToggle: 'activity' }, false);
ok(html().startsWith('<div class="z-shell act-on">') && panels.activityOpen(), 'Activity switch on');
clickOn('[data-hive-team]', { hiveTeam: '5' });
ok(!html().startsWith('<div class="z-shell act-on">'), 'roster click returns to the Pool');

// --- Reports scope: All teams by default (teamless Queen included), explicit team mode tracks the roster
const repText = () => html().split('class="panel z-reports"')[1].split('class="panel z-telemetry"')[0];
ok(repText().includes('aria-pressed="true">All teams') && repText().includes('Global queen patrol'), 'Reports default to All teams with the teamless Queen report');
ok(repText().includes('Tile hourly PR #4313') && !repText().includes('](https'), 'report previews show link labels, not raw Markdown');
clickOn('[data-hive-scope]', { hiveScope: 'team' });
ok(repText().includes('aria-pressed="true">Selected team') && repText().includes('Tile hourly') && !repText().includes('Global queen patrol') && !repText().includes('Survey hourly'), 'team scope shows only the selected team');
ok(repText().includes('Showing tile delivery only'), 'team scope is labeled');
clickOn('[data-hive-team]', { hiveTeam: '6' });
ok(repText().includes('Survey hourly') && !repText().includes('Tile hourly'), 'explicit team scope tracks the new roster selection');
clickOn('[data-hive-scope]', { hiveScope: 'all' });
ok(repText().includes('Global queen patrol') && repText().includes('Tile hourly'), 'All teams restores every report');
clickOn('[data-hive-team]', { hiveTeam: '5' });

// --- Queen telemetry: top three checks, plain values
const queen = html().split('class="panel z-telemetry"')[1];
ok((queen.match(/<tr><th scope="row" class="z-ci-name"/g) || []).length === 3 && queen.includes('All 4 checks and team throughput'), 'Queen shows the three most frequent checks and discloses the rest');
toggle('queen:more');
ok(html().includes('class="panel z-telemetry expanded"') && (html().split('z-telemetry expanded')[1].match(/class="z-ci-name"/g) || []).length === 4, 'expanded Queen table marks itself so check names can wrap');
toggle('queen:more');

// --- Reduced motion: static art at first render and on change, including fallbacks and SVG images
const icons = sandbox.window.HiveUI.icons;
data.swarms[1].active_supply = 2;
clickOn('[data-hive-team]', { hiveTeam: '6' });
toggle('supply:6');
ok(html().includes('sc2_portrait_overlord.gif') && html().includes('z-still-twin') && html().includes('sc2_cocoon.gif'), 'animated portrait and cocoon slot render without reduced motion');
reduced = true; fire();
ok(!/\.gif/.test(html()), 'reduced motion swaps every GIF in the Hive for a static PNG on change');
ok(icons.casteUrl('supply') === '/static/hive/sc2_overlord.png' && icons.casteUrl('creep') === '/static/hive/sc2_gen_creep.png' && icons.casteUrl('unknown') === '/static/hive/sc2_pool.png', 'static caste fallbacks');
ok(icons.portrait('codex').includes('sc2_hydralisk.png') && icons.portrait('codex').includes('still'), 'portraits go static');
toggle('supply:6'); toggle('topo:6');
ok(html().includes('<svg class="z-topo-svg"') && !/\.gif/.test(html()), 'SVG images are static under reduced motion');
reduced = false; fire();
ok(html().includes('sc2_portrait_overlord.gif') && icons.portraitUrl('overlord').endsWith('.gif'), 'animation returns when the preference is lifted');
console.log('OK');
"""
        p = subprocess.run([node, "-e", script, str(HERE / "ui")], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "OK")

    def test_hive_drawer_opener_origin_and_activity_focus_round_trip(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        # 1. Host: a drawer opened from the Pool's gate link returns to that same origin after a changed background
        #    refresh rebuilt the view; if the opener is gone it lands on its section heading, never on the queue's
        #    Review that merely shares decision #7. Roster selection (.sel / aria-current) survives closing.
        page_script = r"""
const fs = require('fs'), vm = require('vm');
const page = fs.readFileSync(process.argv[1], 'utf8').split('PAGE = r\"\"\"')[1].split('\"\"\"')[0];
const els = {}, hooks = {};
const removed = [];
const mkNode = () => ({ value: '', style: {}, innerHTML: '', scrollTop: 0, disabled: false,
  classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  setAttribute() {}, removeAttribute() {}, addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; },
  contains() { return false; } });
const elem = id => els[id] || (els[id] = mkNode());
let candidates = [];
let sandbox;
const control = (origin, section, head) => ({ origin, section, head: !!head, focused: 0, isConnected: true, disabled: false,
  getAttribute(n) { return n === 'data-focus-origin' ? this.origin : null; },
  getClientRects() { return [1]; },
  closest(sel) { return sel === '[data-focus-section]' ? { getAttribute: () => this.section } : null; },
  focus() { this.focused++; sandbox.document.activeElement = this; } });
const rosterSel = { classList: { remove: () => removed.push('roster') } };
let hive = {
  summary: { total_supply: 1, max_supply: 10, open_ops_gates: 1, open_decisions: 0, open_signals: 0, merge_gate_prs: 0, unread_reports: 0 },
  open_ops_gates: [{ id: 7, kind: 'ops', title: 'Drain', swarm_id: 5, swarm_name: 'tile', ops_state: 'pending', status: 'open', task_id: 40, gate_scope: 'task', ops_timing: 'pre_merge', revision: 1, proposal_rev: 1, created_at: 1, comments: [] }],
  open_decisions: [], open_signals: [], recent_ops_gates: [], recent_decisions: [], reports: [], ci_failures: [],
  swarms: [{ id: 5, name: 'tile', status: 'active', max_supply: 10, active_supply: 1, open_signals: [], tasks: [{ id: 40, title: 'Drain old cache', status: 'blocked', harness: 'claude', prs: [] }] }],
};
sandbox = {
  console, AbortController,
  document: {
    getElementById: elem, body: elem('body'), activeElement: null,
    querySelector: sel => { const m = /data-focus-section="([^"]+)"\] \[data-focus-head\]/.exec(sel); return m ? candidates.find(c => c.head && c.section === m[1]) || null : null; },
    querySelectorAll: sel => {
      const m = /^\[data-focus-origin="([^"]+)"\]$/.exec(sel);
      if (m) return candidates.filter(c => c.origin === m[1]);
      if (sel === '.sel') return [rosterSel];
      return [];
    },
    addEventListener: (n, fn) => { (hooks[n] ||= []).push(fn); },
  },
  location: { hash: '#hive', reload() {} }, history: { replaceState() {} }, setInterval() {}, clearInterval() {}, setTimeout() {},
  fetch: async url => ({ ok: true, status: 200, json: async () => url.includes('board') ? { efforts: [] } : JSON.parse(JSON.stringify(hive)) }),
};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const tag of page.matchAll(/<script(?: src="\/static\/hive\/([^"]+)")?>([\s\S]*?)<\/script>/g)) {
  vm.runInContext(tag[1] ? fs.readFileSync(process.argv[2] + '/' + tag[1], 'utf8') : tag[2], sandbox);
}
const ok = (c, m) => { if (!c) throw new Error(m); };
(async () => {
  await new Promise(r => setImmediate(r)); await new Promise(r => setImmediate(r));
  // Opened from the Pool gate link while the queue also offers Review #7
  const poolGate = control('pool:40:gate:7', 'team'), queueReview = control('queue:review:7', 'queue');
  candidates = [queueReview, poolGate];
  sandbox.document.activeElement = poolGate;
  sandbox.openDrawerHtml('<div class="dhead"></div>', { wide: true, evo: true });
  // A changed background response arrives and rebuilds the queue and the Pool behind the drawer
  hive.summary.unread_reports = 3;
  hive.reports = [{ id: 1, kind: 'hourly', author: 'o', swarm_id: 5, swarm_name: 'tile', summary_md: 'new', created_at: 5 }];
  await sandbox.refresh();
  poolGate.isConnected = false; queueReview.isConnected = false;
  const queue2 = control('queue:review:7', 'queue'), pool2 = control('pool:40:gate:7', 'team');
  candidates = [queue2, pool2];
  sandbox.closeDrawer();
  ok(pool2.focused === 1 && queue2.focused === 0, 'drawer must return to the Pool gate link, not queue Review #7');
  ok(!removed.includes('roster'), 'closing a drawer must not clear the roster selection');
  // The opener disappeared on refresh (task unblocked): land on the Pool's section heading
  sandbox.document.activeElement = pool2;
  sandbox.openDrawerHtml('<div class="dhead"></div>', { wide: true, evo: true });
  hive.swarms[0].tasks[0].status = 'in_progress';
  await sandbox.refresh();
  pool2.isConnected = false;
  const queue3 = control('queue:review:7', 'queue'), teamHead = control('', 'team', true);
  candidates = [queue3, teamHead];
  sandbox.closeDrawer();
  ok(teamHead.focused === 1 && queue3.focused === 0, 'missing opener falls back to its section heading, never another action on #7');
  ok(!page.includes("document.querySelectorAll('.sel')"), 'only the Efforts board may clear .sel');
  console.log('OK');
})().catch(e => { console.error(e); process.exit(1); });
"""
        p = subprocess.run([node, "-e", page_script, str(HERE / "gj"), str(HERE / "ui")], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "OK")

        # 2. Panels: Activity is a keyboard round trip (800-1279). Enter moves focus to Back to Pool, refreshes keep
        #    it there (hidden duplicates of the same toggle never win), and Back to Pool returns to the Pool switch.
        activity_script = r"""
const fs = require('fs'), vm = require('vm');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let panels = null, data = null;
const sandbox = { console, window: {}, document: { activeElement: null, querySelectorAll: () => [], addEventListener: () => {} } };
const button = (isBack) => ({
  tagName: 'BUTTON', dataset: { hiveToggle: 'activity' }, focused: 0, disabled: false,
  getAttribute: n => (n === 'aria-expanded' ? (isBack ? 'true' : 'false') : null),
  getClientRects() { const on = panels && panels.activityOpen(); return (isBack ? on : !on) ? [1] : []; },
  closest: () => null,
  focus() { if (this.getClientRects().length) { this.focused++; sandbox.document.activeElement = this; } },
});
const actBtn = button(false), backBtn = button(true);
const hiveEl = {
  innerHTML: '', scrollTop: 0, contains: () => true,
  querySelectorAll: sel => (sel === '[data-hive-toggle]' ? [actBtn, backBtn] : []),
  querySelector: sel => (sel === '.z-side-back button' ? backBtn : sel === '.z-act-btn' ? actBtn : null),
};
const host = { esc, ago: () => '1m', $: () => hiveEl, getRepFilter: () => 'all', getQuery: () => '', getHiveData: () => data, prChip: () => '' };
sandbox.window.HiveHost = host;
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js']) vm.runInNewContext(fs.readFileSync(process.argv[1] + '/' + f, 'utf8'), sandbox);
panels = sandbox.window.HiveUI.panels;
data = { summary: { unread_reports: 2 }, swarms: [{ id: 1, name: 'tile', status: 'active', tasks: [], open_signals: [] }], reports: [], open_ops_gates: [], open_decisions: [], open_signals: [] };
const ok = (c, m) => { if (!c) throw new Error(m); };
panels.renderHive(data, '', host);
sandbox.document.activeElement = actBtn;
panels.handleClick({ target: { closest: s => (s === '[data-hive-toggle]' ? actBtn : null) } }, host);
ok(panels.activityOpen() && sandbox.document.activeElement === backBtn && actBtn.focused === 0, 'Enter on Activity must focus Back to Pool');
for (let i = 0; i < 2; i++) { data.summary.unread_reports += 1; panels.renderHive(data, '', host); }
ok(sandbox.document.activeElement === backBtn, 'two refreshes keep focus on the visible Back to Pool');
panels.handleClick({ target: { closest: s => (s === '[data-hive-toggle]' ? backBtn : null) } }, host);
ok(!panels.activityOpen() && sandbox.document.activeElement === actBtn, 'Back to Pool must return focus to the Activity switch');
console.log('OK');
"""
        p2 = subprocess.run([node, "-e", activity_script, str(HERE / "ui")], capture_output=True, text=True, timeout=30)
        self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
        self.assertEqual(p2.stdout.strip(), "OK")

    def test_gemini_session_cwd_disambiguation_and_wait_parked(self):
        brain = self.tmp / "ag" / "brain"
        c1 = brain / "conv-alpha" / ".system_generated/logs"
        c2 = brain / "conv-beta" / ".system_generated/logs"
        c1.mkdir(parents=True)
        c2.mkdir(parents=True)
        (c1 / "transcript.jsonl").write_text(json.dumps({"type": "USER_INPUT", "content": "cwd /tmp/wt-alpha"}) + "\n")
        time.sleep(0.02)
        (c2 / "transcript.jsonl").write_text(json.dumps({"type": "USER_INPUT", "content": "cwd /tmp/wt-beta"}) + "\n")
        prev_ag = os.environ.get("ANTIGRAVITY_APP_DATA_DIR")
        prev_cid = os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)
        os.environ["ANTIGRAVITY_APP_DATA_DIR"] = str(self.tmp / "ag")
        try:
            self.assertEqual(gj.gemini_session("/tmp/wt-alpha", 0), "conv-alpha")
            self.assertEqual(gj.gemini_session("/tmp/wt-beta", 0), "conv-beta")
        finally:
            if prev_ag is None:
                os.environ.pop("ANTIGRAVITY_APP_DATA_DIR", None)
            else:
                os.environ["ANTIGRAVITY_APP_DATA_DIR"] = prev_ag
            if prev_cid is not None:
                os.environ["ANTIGRAVITY_CONVERSATION_ID"] = prev_cid

        done, _ = gj.gemini_turn([{"type": "PLANNER_RESPONSE", "tool_calls": [
            {"name": "run_command", "args": {"CommandLine": "gj decision-wait 4"}}
        ]}])
        self.assertTrue(done)
        done2, _ = gj.gemini_turn([{"type": "PLANNER_RESPONSE", "tool_calls": [
            {"name": "run_command", "args": {"CommandLine": "gj swarm-wait alpha"}}
        ]}])
        self.assertTrue(done2)

    def test_install_skills_and_uninstall(self):
        d = self.tmp / "home"
        for sub in (".claude", ".codex", ".gemini/config"):
            (d / sub).mkdir(parents=True)
        prev_targets = dict(gj.TARGETS)
        gj.TARGETS.update({
            "claude": d / ".claude/CLAUDE.md",
            "codex": d / ".codex/AGENTS.md",
            "gemini": d / ".gemini/config/GEMINI.md",
        })
        try:
            for agent in ("claude", "codex", "gemini"):
                gj.install_skills(agent, False)
                for sk in gj.HIVE_SKILLS:
                    dst = gj.TARGETS[agent].parent / "skills" / sk
                    self.assertTrue(dst.is_symlink(), dst)
                    self.assertTrue((dst / "SKILL.md").is_file())
                # idempotent second pass
                gj.install_skills(agent, False)
                # uninstall cleans up managed symlinks and preserves user symlinks to other repos
                other_skill = self.tmp / "external" / "skills" / "queen"
                other_skill.mkdir(parents=True, exist_ok=True)
                (other_skill / "SKILL.md").write_text("# user queen\n")
                q_dst = gj.TARGETS[agent].parent / "skills" / "queen"
                q_dst.unlink()
                q_dst.symlink_to(other_skill)
                gj.install_skills(agent, True)
                self.assertTrue(q_dst.is_symlink() and q_dst.resolve() == other_skill.resolve())
                for sk in gj.HIVE_SKILLS:
                    if sk == "queen":
                        continue
                    dst = gj.TARGETS[agent].parent / "skills" / sk
                    self.assertFalse(dst.exists() or dst.is_symlink())
                q_dst.unlink()
        finally:
            gj.TARGETS.clear()
            gj.TARGETS.update(prev_targets)

    def test_review_regressions_mcp_protection_and_scoping(self):
        import subprocess
        call = lambda name, arguments=None: gj.mcp_handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}})["result"]

        # 1. Existing custom `tasks` table does not collide with namespaced `hive_*` tables
        r = call("sql", {"query": "CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT); INSERT INTO tasks VALUES (1, 'mine');"})
        self.assertFalse(r["isError"], r)

        # 2. swarm_create preserves omitted max_supply and status on partial update
        sw1 = json.loads(call("swarm_create", {"name": "s1", "goal": "g1", "repo_root": str(self.repo),
                                               "max_supply": 2, "status": "paused"})["content"][0]["text"])
        sw1b = json.loads(call("swarm_create", {"name": "s1", "goal": "g2"})["content"][0]["text"])
        self.assertEqual((sw1b["goal"], sw1b["max_supply"], sw1b["status"]), ("g2", 2, "paused"))
        call("swarm_create", {"name": "s2", "goal": "other", "repo_root": str(self.repo), "max_supply": 2})

        # 3. MCP task_update works (no duplicate task_id TypeError)
        t = json.loads(call("task_create", {"swarm": "s1", "title": "t1", "harness": "gemini",
                                            "status": "in_progress"})["content"][0]["text"])
        upd = call("task_update", {"task_id": t["id"], "status": "done", "result_summary": "completed via mcp"})
        self.assertFalse(upd["isError"], upd)
        self.assertEqual(json.loads(upd["content"][0]["text"])["status"], "done")

        # 4. Hive tables are read-only via general `gj sql`
        bad_mut = call("sql", {"query": "UPDATE hive_tasks SET status = 'dropped'"})
        self.assertTrue(bad_mut["isError"])
        ok_read = call("query", {"query": "SELECT id, status FROM hive_tasks"})
        self.assertFalse(ok_read["isError"], ok_read)

        # 5. Cross-swarm or completed task_id rejected by spawn_drone; TimeoutExpired returned as MCP error
        fake_codex = self._write_fake_bin("fake_cx2", "import sys; sys.exit(0)\n")
        prev_cx = os.environ.get("GJ_CODEX_BIN")
        os.environ["GJ_CODEX_BIN"] = fake_codex
        try:
            cross = call("spawn_drone", {"swarm": "s2", "title": "x", "spec": "y", "harness": "codex", "task_id": t["id"]})
            self.assertTrue(cross["isError"])
            self.assertIn("another swarm", cross["content"][0]["text"])
            done_sp = call("spawn_drone", {"swarm": "s1", "title": "x", "spec": "y", "harness": "codex", "task_id": t["id"]})
            self.assertTrue(done_sp["isError"])

            prev_ew = gj.ensure_worktree
            def boom(*a, **kw):
                raise subprocess.TimeoutExpired("git", 60)
            gj.ensure_worktree = boom
            try:
                to_res = call("spawn_drone", {"swarm": "s2", "title": "t", "spec": "s", "harness": "codex"})
                self.assertTrue(to_res["isError"])
                self.assertIn("timed out", to_res["content"][0]["text"])
            finally:
                gj.ensure_worktree = prev_ew
        finally:
            if prev_cx is None:
                os.environ.pop("GJ_CODEX_BIN", None)
            else:
                os.environ["GJ_CODEX_BIN"] = prev_cx

        # 6. MCP openWorldHint / destructiveHint on spawn_drone & resume_drone
        tl = {x["name"]: x for x in gj.MCP_TOOLS}
        self.assertTrue(tl["spawn_drone"]["annotations"]["openWorldHint"])
        self.assertTrue(tl["spawn_drone"]["annotations"]["destructiveHint"])
        self.assertTrue(tl["resume_drone"]["annotations"]["openWorldHint"])
        self.assertTrue(tl["resume_drone"]["annotations"]["destructiveHint"])

        # 7. Read-only hive_status never mutates stale PIDs, scopes merge_gate/CI, and counts >40 unread reports
        conn = gj.db()
        try:
            # Seed stale PID row (PID 999999 not owned) -> hive_status must NOT reap/mutate it
            stale_t = gj.hive_task_create(conn, "s1", "stale", harness="codex", status="in_progress")
            conn.execute("UPDATE hive_tasks SET pid = 999999, launch_token = 'deadtok' WHERE id = ?", (stale_t["id"],))
            # Unrelated effort at human stage -> must NOT inflate s1's scoped merge_gate_prs
            now_ts = time.time()
            eid = conn.execute("INSERT INTO efforts(title, status, stage, created_at, updated_at) "
                               "VALUES ('other', 'review', 'human', ?, ?)", (now_ts, now_ts)).lastrowid
            gj.add_pr(conn, eid, "https://github.com/o/r/pull/99")
            conn.execute("UPDATE prs SET state = 'OPEN', checks = 'pass', draft = 0 WHERE effort_id = ?", (eid,))
            conn.commit()

            # Post 45 reports -> unread_reports must be 45 even though LIMIT returns 40
            for i in range(45):
                gj.hive_report_post(conn, "hourly", "overlord:s1", "rep %d" % i, swarm_ref="s1")

            snap_s1 = gj.hive_status_data(conn, swarm_ref="s1")
            self.assertEqual(snap_s1["summary"]["merge_gate_prs"], 0)
            self.assertEqual(snap_s1["summary"]["unread_reports"], 45)
            # Confirm stale task was NOT mutated by read-only hive_status
            row_after = conn.execute("SELECT status, pid FROM hive_tasks WHERE id = ?", (stale_t["id"],)).fetchone()
            self.assertEqual((row_after["status"], row_after["pid"]), ("in_progress", 999999))
            # Refuses to kill unverified PID
            with self.assertRaises(ValueError):
                gj.hive_kill_drone(conn, stale_t["id"])
        finally:
            conn.close()

    def test_blocked_signal_preserved_on_zero_exit(self):
        # Drone posts BLOCKED signal via gj and exits 0 -> supervisor marks task blocked, not done
        fake_codex = self._write_fake_bin("fake_blk", """
import json, os, sqlite3, sys
args = sys.argv[1:]
tid = int(os.environ["GJ_TASK_ID"])
conn = sqlite3.connect(os.environ["GJ_DB"])
sw_id = conn.execute("SELECT swarm_id FROM hive_tasks WHERE id = ?", (tid,)).fetchone()[0]
conn.execute("INSERT INTO hive_signals(swarm_id, task_id, from_agent, to_agent, kind, body, created_at) "
             "VALUES (?, ?, 'd1', 'overlord', 'BLOCKED', 'needs credentials', 1)", (sw_id, tid))
conn.commit()
conn.close()
print(json.dumps({"type": "thread.started", "thread_id": "blk-1"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "waiting for help"}}), flush=True)
""")
        prev = os.environ.get("GJ_CODEX_BIN")
        os.environ["GJ_CODEX_BIN"] = fake_codex
        conn = gj.db()
        try:
            gj.hive_swarm_create(conn, "blk", goal="g", repo_root=str(self.repo))
            t = gj.hive_spawn_drone(conn, "blk", "blk task", "do work", "codex", assignee="d1")
            self._wait_task_done(conn, t["id"])
            r = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t["id"],)).fetchone())
            self.assertEqual(r["status"], "blocked")
            self.assertIn("needs credentials", r["blocker"])
        finally:
            conn.close()
            if prev is None:
                os.environ.pop("GJ_CODEX_BIN", None)
            else:
                os.environ["GJ_CODEX_BIN"] = prev

    def test_round2_hardening_trust_boundary_isolation_and_state(self):
        # 1. Codex auto-approval rule forbids _supervise and prompts on spawn/resume/kill
        self.assertIn('pattern=["gj", "_supervise"], decision="forbidden"', gj.CODEX_RULES_TEXT)
        self.assertIn('"spawn"', gj.CODEX_RULES_TEXT)
        self.assertIn('"resume-drone"', gj.CODEX_RULES_TEXT)
        self.assertIn('"kill-drone"', gj.CODEX_RULES_TEXT)

        # 2. drones_dir namespaces by full DB filename (a.db vs a.sqlite vs b.db)
        prev_db = gj.DB_PATH
        try:
            gj.DB_PATH = self.tmp / "a.db"
            d1 = gj.drones_dir()
            gj.DB_PATH = self.tmp / "a.sqlite"
            d2 = gj.drones_dir()
            gj.DB_PATH = self.tmp / "b.db"
            d3 = gj.drones_dir()
            self.assertEqual(len({d1, d2, d3}), 3)
        finally:
            gj.DB_PATH = prev_db

        # 3. verify_worktree rejects true primary checkout even when repo_root is a linked worktree,
        #    and rejects detached HEAD when expected_branch is given
        wt1, br1 = gj.ensure_worktree(str(self.repo), "wt-linked")
        with self.assertRaises(ValueError) as ctx:
            gj.verify_worktree(wt1, str(self.repo))
        self.assertIn("primary checkout", str(ctx.exception))
        self._git(wt1, "checkout", "--detach", "HEAD")
        with self.assertRaises(ValueError) as dctx:
            gj.verify_worktree(str(self.repo), wt1, expected_branch=br1)
        self.assertIn("detached HEAD", str(dctx.exception))
        self._git(wt1, "checkout", br1)

        # 4. Symlink alias to an occupied worktree is rejected before launch
        conn = gj.db()
        try:
            # Purely numeric swarm name is rejected
            with self.assertRaises(ValueError):
                gj.hive_swarm_create(conn, "1", goal="bad")
            sw = gj.hive_swarm_create(conn, "r2", goal="hardening", repo_root="", max_supply=5)
            sw_other = gj.hive_swarm_create(conn, "r2-other", goal="other", repo_root=str(self.repo), max_supply=5)

            occ = gj.hive_task_create(conn, "r2", "holder", harness="gemini", status="in_progress", worktree=wt1)
            alias = self.tmp / "wt-alias"
            alias.symlink_to(wt1)
            fake_cx = self._write_fake_bin("fake_r2_cx", """
import json, os, sqlite3, sys, time
args = sys.argv[1:]
prompt = sys.stdin.read()
tid = int(os.environ["GJ_TASK_ID"])
if "PROPEN_FAIL" in prompt:
    c = sqlite3.connect(os.environ["GJ_DB"])
    c.execute("UPDATE hive_tasks SET status = 'pr_open' WHERE id = ?", (tid,))
    c.commit()
    c.close()
    print(json.dumps({"type": "thread.started", "thread_id": "cx-pr-fail"}), flush=True)
    sys.exit(3)
if "PROPEN_KILL" in prompt:
    c = sqlite3.connect(os.environ["GJ_DB"])
    c.execute("UPDATE hive_tasks SET status = 'pr_open' WHERE id = ?", (tid,))
    c.commit()
    c.close()
    print(json.dumps({"type": "thread.started", "thread_id": "cx-pr-kill"}), flush=True)
    time.sleep(30)
    sys.exit(0)
if "HOLD_CHILD" in prompt:
    print(json.dumps({"type": "thread.started", "thread_id": "cx-hold"}), flush=True)
    time.sleep(30)
    sys.exit(0)
out_path = args[args.index("-o") + 1]
sid = "cx-r2-1" if "resume" not in args else args[args.index("-o") + 2]
print(json.dumps({"type": "thread.started", "thread_id": sid}), flush=True)
msg = "ok:" + prompt.strip()[:40]
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}), flush=True)
open(out_path, "w").write(msg)
""")
            prev_cx = os.environ.get("GJ_CODEX_BIN")
            os.environ["GJ_CODEX_BIN"] = fake_cx
            try:
                with self.assertRaises(ValueError) as sctx:
                    gj.hive_spawn_drone(conn, "r2", "dup", "work", "codex",
                                        repo_root=str(self.repo), worktree=str(alias))
                self.assertIn("already occupied", str(sctx.exception))

                # 5. Per-launch repo_root override (when swarm repo_root is empty) persists and resumes cleanly;
                #    no writable *.launch.json file is ever created
                t_ov = gj.hive_spawn_drone(conn, "r2", "override-repo", "ship A", "codex",
                                           assignee="ov1", repo_root=str(self.repo))
                self.assertEqual(list(gj.drones_dir().glob("*.launch.json")), [])
                self._wait_task_done(conn, t_ov["id"])
                gj.hive_resume_drone(conn, t_ov["id"], "follow up B")
                self._wait_task_done(conn, t_ov["id"])
                r_ov = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_ov["id"],)).fetchone())
                self.assertEqual(r_ov["status"], "done")
                self.assertIn("follow up B", r_ov["result_summary"])

                # 6. Failed respawn rollback restores full previous task fields (session_id, worktree, branch, etc.)
                gj.hive_task_update(conn, t_ov["id"], status="blocked")
                orig = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_ov["id"],)).fetchone())
                with self.assertRaises(ValueError):
                    gj.hive_spawn_drone(conn, "r2", "new-title", "new-spec", "codex",
                                        task_id=t_ov["id"], repo_root=str(self.repo),
                                        worktree=str(self.repo))   # primary checkout fails in Phase 2
                after_rb = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_ov["id"],)).fetchone())
                for col in ("title", "spec", "status", "harness", "session_id", "worktree", "branch", "repo_root"):
                    self.assertEqual(after_rb[col], orig[col], col)
                self.assertEqual(after_rb["launch_token"], "")

                # 7. Cross-swarm task_id rejected in signal_post and decision_open
                with self.assertRaises(ValueError):
                    gj.hive_signal_post(conn, "r2-other", "d", "overlord", "BLOCKED", "x", task_id=t_ov["id"])
                with self.assertRaises(ValueError):
                    gj.hive_decision_open(conn, "r2-other", "D", "ctx", task_id=t_ov["id"])

                # 8. Concurrent resume rejected while launch_token is reserved; task_update locks identity fields;
                #    abandoned reservation (dead launcher_pid) is reaped while live launcher_pid is preserved
                conn.execute("UPDATE hive_tasks SET launch_token = 'tok-live', launcher_pid = ?, status = 'in_progress' "
                             "WHERE id = ?", (os.getpid(), t_ov["id"]))
                conn.commit()
                with self.assertRaises(ValueError) as rctx:
                    gj.hive_resume_drone(conn, t_ov["id"], "concurrent")
                self.assertIn("active or pending", str(rctx.exception))
                with self.assertRaises(ValueError) as uctx:
                    gj.hive_task_update(conn, t_ov["id"], harness="gemini")
                self.assertIn("cannot modify", str(uctx.exception))
                # Normal status/result_summary updates remain allowed
                gj.hive_task_update(conn, t_ov["id"], result_summary="progress note")
                self.assertEqual(gj.reap_dead_drones(conn, sw["id"]), 0)   # live launcher_pid preserved
                # Dead launcher_pid -> reclaimed
                conn.execute("UPDATE hive_tasks SET launcher_pid = 999999 WHERE id = ?", (t_ov["id"],))
                conn.commit()
                self.assertEqual(gj.reap_dead_drones(conn, sw["id"]), 1)
                reclaimed = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_ov["id"],)).fetchone())
                self.assertEqual((reclaimed["status"], reclaimed["launch_token"]), ("blocked", ""))

                # 9. Nonzero exit after task marked pr_open transitions to blocked + posts BLOCKED signal
                t_pf = gj.hive_spawn_drone(conn, "r2", "pr-fail", "PROPEN_FAIL", "codex",
                                           assignee="pf1", repo_root=str(self.repo))
                self._wait_task_done(conn, t_pf["id"])
                r_pf = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_pf["id"],)).fetchone())
                self.assertEqual(r_pf["status"], "blocked")
                self.assertEqual(r_pf["exit_code"], 3)
                self.assertIsNotNone(conn.execute(
                    "SELECT 1 FROM hive_signals WHERE task_id = ? AND kind = 'BLOCKED'", (t_pf["id"],)).fetchone())

                # 10. hive_kill_drone preserves custom reason and marks dropped even when task is pr_open
                t_pk = gj.hive_spawn_drone(conn, "r2", "pr-kill", "PROPEN_KILL", "codex",
                                           assignee="pk1", repo_root=str(self.repo))
                deadline = time.time() + 5.0
                while time.time() < deadline:
                    st = conn.execute("SELECT status FROM hive_tasks WHERE id = ?", (t_pk["id"],)).fetchone()["status"]
                    if st == "pr_open":
                        break
                    time.sleep(0.05)
                self.assertEqual(st, "pr_open")
                killed = gj.hive_kill_drone(conn, t_pk["id"], reason="superseded by PR #9")
                self.assertEqual(killed["status"], "dropped")
                self.assertEqual(killed["blocker"], "superseded by PR #9")

                # 11. supervisor_pid_state returns 'unknown' when ps is denied -> reaper does NOT reap live drone
                t_unk = gj.hive_task_create(conn, "r2", "unk", harness="codex", status="in_progress")
                conn.execute("UPDATE hive_tasks SET pid = ?, launch_token = 'tok-u' WHERE id = ?",
                             (os.getpid(), t_unk["id"]))
                conn.commit()
                real_run = gj.run
                gj.run = lambda cmd, **kw: None if cmd and cmd[0] == "ps" else real_run(cmd, **kw)
                try:
                    self.assertEqual(gj.supervisor_pid_state(os.getpid(), t_unk["id"], "tok-u"), "unknown")
                    self.assertEqual(gj.reap_dead_drones(conn, sw["id"]), 0)
                    with self.assertRaises(ValueError):
                        gj.hive_kill_drone(conn, t_unk["id"])
                finally:
                    gj.run = real_run
                conn.execute("UPDATE hive_tasks SET pid = NULL, launch_token = '', status = 'done' WHERE id = ?",
                             (t_unk["id"],))
                conn.commit()

                # 12. Supervise terminates & reaps child if stream processing raises mid-flight
                t_ex = gj.hive_task_create(conn, "r2", "ex-child", harness="codex", status="in_progress")
                wt_ex, br_ex = gj.ensure_worktree(str(self.repo), "wt-ex-child")
                conn.execute(
                    "UPDATE hive_tasks SET launch_token = 'tok-ex', worktree = ?, branch = ?, repo_root = ?, "
                    "launch_prompt = 'HOLD_CHILD\n', log_path = ? WHERE id = ?",
                    (wt_ex, br_ex, str(self.repo), str(gj.drones_dir() / ("task-%d.jsonl" % t_ex["id"])), t_ex["id"]))
                conn.commit()
                spawned_pids = []
                real_popen = gj.subprocess.Popen
                real_parse = gj._parse_drone_stream_line
                def tracking_popen(*a, **kw):
                    p = real_popen(*a, **kw)
                    if a and a[0] and a[0][0] == fake_cx:
                        spawned_pids.append(p.pid)
                    return p
                def failing_parse(line):
                    raise RuntimeError("boom in stream parser")
                gj.subprocess.Popen = tracking_popen
                gj._parse_drone_stream_line = failing_parse
                try:
                    gj.supervise_drone(t_ex["id"], token="tok-ex")
                finally:
                    gj.subprocess.Popen = real_popen
                    gj._parse_drone_stream_line = real_parse
                self.assertEqual(len(spawned_pids), 1)
                self.assertFalse(gj.pid_alive(spawned_pids[0]))
                r_ex = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_ex["id"],)).fetchone())
                self.assertEqual((r_ex["status"], r_ex["launch_token"]), ("blocked", ""))
                self.assertIn("boom in stream parser", r_ex["blocker"])

                # 13. hive_task_promote rejects non-proposed tasks
                with self.assertRaises(ValueError):
                    gj.hive_task_promote(conn, occ["id"])

                # 14. Failed notifications are NOT marked as seen; reopened decisions notify again on new proposal_rev
                d_fail = gj.hive_decision_open(conn, "r2", "Notify test", "ctx")
                seen_d, seen_s = set(), set()
                self.assertEqual(gj.hive_notify_once(conn, seen_d, seen_s, notify=lambda t, b: False), 0)
                self.assertNotIn((d_fail["id"], 1), seen_d)
                self.assertEqual(gj.hive_notify_once(conn, seen_d, seen_s, notify=lambda t, b: True), 1)
                self.assertIn((d_fail["id"], 1), seen_d)
                r_rev = gj.hive_decision_reply(conn, d_fail["id"], "revised", reply="Need v2")
                gj.hive_decision_update(conn, d_fail["id"], comment="Updated", reopen=True, expected_revision=r_rev["revision"])
                self.assertEqual(gj.hive_notify_once(conn, seen_d, seen_s, notify=lambda t, b: True), 1)
                self.assertIn((d_fail["id"], 2), seen_d)

                # 15. latest_hourly / latest_meta selects newest by created_at even when acknowledged
                #     and when >40 unread reports exist on another swarm
                r_old = gj.hive_report_post(conn, "hourly", "overlord:r2", "old unread", swarm_ref="r2")
                conn.execute("UPDATE hive_reports SET created_at = 100 WHERE id = ?", (r_old["id"],))
                r_new = gj.hive_report_post(conn, "hourly", "overlord:r2", "new acked", swarm_ref="r2")
                conn.execute("UPDATE hive_reports SET created_at = 200 WHERE id = ?", (r_new["id"],))
                conn.commit()
                gj.hive_report_ack(conn, r_new["id"])
                for i in range(45):
                    gj.hive_report_post(conn, "hourly", "overlord:r2-other", "noise %d" % i, swarm_ref="r2-other")
                snap = gj.hive_status_data(conn)
                r2_snap = next(s for s in snap["swarms"] if s["name"] == "r2")
                self.assertEqual(r2_snap["latest_hourly"]["id"], r_new["id"])
                self.assertEqual(r2_snap["latest_hourly"]["summary_md"], "new acked")
            finally:
                if prev_cx is None:
                    os.environ.pop("GJ_CODEX_BIN", None)
                else:
                    os.environ["GJ_CODEX_BIN"] = prev_cx
        finally:
            conn.close()

    def test_round3_process_groups_manual_isolation_and_state(self):
        import contextlib
        import io
        import re
        import signal
        import subprocess
        import sys

        # 1. CODEX_RULES_TEXT uses explicit safe allowlist (no blanket gj allow; mcp requires prompt)
        self.assertNotIn('pattern=["gj"], decision="allow"', gj.CODEX_RULES_TEXT)
        self.assertIn('"mcp"', gj.CODEX_RULES_TEXT)
        self.assertIn('"_supervise"', gj.CODEX_RULES_TEXT)

        # 2. Relative GJ_DB resolves to absolute paths in _drone_env and drones_dir
        prev_db = gj.DB_PATH
        prev_cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            gj.DB_PATH = Path("rel.db")
            self.assertTrue(os.path.isabs(gj._drone_env(1, "s")["GJ_DB"]))
            self.assertTrue(gj.drones_dir().is_absolute())
        finally:
            os.chdir(prev_cwd)
            gj.DB_PATH = prev_db

        conn = gj.db()
        try:
            # 3. Swarm with path traversal characters sanitizes generated worktree inside <repo>-worktrees
            sw_tr = gj.hive_swarm_create(conn, "../../escape/sw", goal="g", repo_root=str(self.repo), max_supply=4)
            wt_cand, leaf = gj._default_worktree_path(os.path.realpath(str(self.repo)), sw_tr["name"], 7, "../bad")
            expected_root = os.path.realpath(str(self.repo.parent / (self.repo.name + "-worktrees")))
            self.assertTrue(wt_cand.startswith(expected_root + os.sep), wt_cand)
            self.assertNotIn("..", leaf)

            # 4. Manual task_create & task_update enforce canonical worktree ownership
            sw = gj.hive_swarm_create(conn, "r3", goal="g", repo_root=str(self.repo), max_supply=5)
            wt_a, br_a = gj.ensure_worktree(str(self.repo), "wt-r3-a")
            t_hold = gj.hive_task_create(conn, "r3", "holder", harness="gemini", status="in_progress", worktree=wt_a)
            with self.assertRaises(ValueError):
                gj.hive_task_create(conn, "r3", "dup-active", harness="gemini", status="in_progress", worktree=wt_a)
            t_q = gj.hive_task_create(conn, "r3", "queued-dup", harness="gemini", status="queued", worktree=wt_a)
            with self.assertRaises(ValueError):
                gj.hive_task_update(conn, t_q["id"], status="in_progress")
            gj.hive_task_update(conn, t_hold["id"], status="done")

            # 5. Reactivating manual task clears finished_at; completing again stamps new finished_at
            first_fin = conn.execute("SELECT finished_at FROM hive_tasks WHERE id = ?", (t_hold["id"],)).fetchone()["finished_at"]
            self.assertGreater(first_fin, 0)
            gj.hive_task_update(conn, t_hold["id"], status="in_progress")
            self.assertEqual(conn.execute("SELECT finished_at FROM hive_tasks WHERE id = ?", (t_hold["id"],)).fetchone()["finished_at"], 0)
            time.sleep(0.02)
            gj.hive_task_update(conn, t_hold["id"], status="done")
            second_fin = conn.execute("SELECT finished_at FROM hive_tasks WHERE id = ?", (t_hold["id"],)).fetchone()["finished_at"]
            self.assertGreater(second_fin, first_fin)

            # 6. Auto-infer task_id from GJ_TASK_ID on signal_post and decision_open
            prev_tid = os.environ.get("GJ_TASK_ID")
            os.environ["GJ_TASK_ID"] = str(t_q["id"])
            try:
                s_env = gj.hive_signal_post(conn, "r3", "d1", "overlord", "BLOCKED", "env inferred")
                d_env = gj.hive_decision_open(conn, "r3", "Env dec", "ctx")
                self.assertEqual(s_env["task_id"], t_q["id"])
                self.assertEqual(d_env["task_id"], t_q["id"])
            finally:
                if prev_tid is None:
                    os.environ.pop("GJ_TASK_ID", None)
                else:
                    os.environ["GJ_TASK_ID"] = prev_tid

            # 7. hourly and meta_2h reports require a swarm; queen/defiler allow global
            with self.assertRaises(ValueError):
                gj.hive_report_post(conn, "hourly", "overlord:x", "no swarm")
            with self.assertRaises(ValueError):
                gj.hive_report_post(conn, "meta_2h", "overlord:x", "no swarm")
            qrep = gj.hive_report_post(conn, "queen_patrol", "queen", "global sweep ok")
            self.assertIsNone(qrep["swarm_id"])

            # 8. Preserving queued task worktree, branch, and model when spawning by task_id
            fake_cx = self._write_fake_bin("fake_r3_cx", """
import json, os, sys
args = sys.argv[1:]
out_path = args[args.index("-o") + 1]
model = args[args.index("-m") + 1] if "-m" in args else ""
print(json.dumps({"type": "thread.started", "thread_id": "cx-r3"}), flush=True)
msg = "model=" + model + " cwd=" + os.getcwd()
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}), flush=True)
open(out_path, "w").write(msg)
""")
            prev_cx = os.environ.get("GJ_CODEX_BIN")
            os.environ["GJ_CODEX_BIN"] = fake_cx
            try:
                t_pre = gj.hive_task_create(conn, "r3", "prepared", harness="codex", model="gpt-6.3-astra",
                                            status="queued", worktree=wt_a, branch=br_a)
                gj.hive_spawn_drone(conn, "r3", "", "run prepared slice", "codex", task_id=t_pre["id"])
                self._wait_task_done(conn, t_pre["id"])
                r_pre = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_pre["id"],)).fetchone())
                self.assertEqual(r_pre["worktree"], wt_a)
                self.assertEqual(r_pre["branch"], br_a)
                self.assertEqual(r_pre["model"], "gpt-6.3-astra")
                self.assertIn("model=gpt-6.3-astra", r_pre["result_summary"])
            finally:
                if prev_cx is None:
                    os.environ.pop("GJ_CODEX_BIN", None)
                else:
                    os.environ["GJ_CODEX_BIN"] = prev_cx

            # 9. Orphaned process group keeps reservation until killed via hive_kill_drone
            orphan_launcher = subprocess.run(
                [sys.executable, "-c",
                 "import os, subprocess, sys; "
                 "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
                 "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                 "print(os.getpid()); sys.stdout.flush()"],
                start_new_session=True, capture_output=True, text=True, check=True)
            dead_leader_pgid = int(orphan_launcher.stdout.strip())
            try:
                self.assertFalse(gj.pid_alive(dead_leader_pgid))
                self.assertTrue(gj.pgid_alive(dead_leader_pgid))
                t_og = gj.hive_task_create(conn, "r3", "orphan-pg", harness="codex", status="in_progress", worktree=wt_a)
                conn.execute("UPDATE hive_tasks SET pid = ?, launch_token = 'tok-og' WHERE id = ?",
                             (dead_leader_pgid, t_og["id"]))
                conn.commit()
                self.assertEqual(gj.supervisor_pid_state(dead_leader_pgid, t_og["id"], "tok-og"), "orphaned_pg")
                self.assertEqual(gj.reap_dead_drones(conn, sw["id"]), 0)
                gj.hive_kill_drone(conn, t_og["id"], reason="cleanup orphan pg")
                self.assertFalse(gj.pgid_alive(dead_leader_pgid))
            finally:
                try:
                    os.killpg(dead_leader_pgid, signal.SIGKILL)
                except OSError:
                    pass

            # 10. Stalled liveness preserved when log & transcript are old even while supervisor PID is owned
            old_log = self.tmp / "stale.jsonl"
            old_log.write_text("old\n")
            old_ts = time.time() - (gj.WORKING_SECS + 120)
            os.utime(old_log, (old_ts, old_ts))
            real_sps = gj.supervisor_pid_state
            gj.supervisor_pid_state = lambda *a: "owned"
            try:
                lv = gj.task_liveness({"id": 1, "pid": os.getpid(), "launch_token": "tok",
                                       "log_path": str(old_log), "started_at": old_ts,
                                       "harness": "", "session_id": ""})
                self.assertEqual(lv["state"], "stalled")
                self.assertTrue(lv["pid_alive"])
            finally:
                gj.supervisor_pid_state = real_sps

            # 11. pr_open task reconciled when linked effort closes & terminal tasks skip liveness()
            now_ts = time.time()
            eid = conn.execute("INSERT INTO efforts(title, status, created_at, updated_at) "
                               "VALUES ('merged pr', 'done', ?, ?)", (now_ts, now_ts)).lastrowid
            t_pr = gj.hive_task_create(conn, "r3", "pr task", harness="codex", status="pr_open")
            conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (eid, t_pr["id"]))
            conn.commit()
            calls = []
            real_tl = gj.task_liveness
            gj.task_liveness = lambda t: (calls.append(t["id"]), real_tl(t))[1]
            try:
                snap = gj.hive_status_data(conn, swarm_ref="r3")
            finally:
                gj.task_liveness = real_tl
            pr_snap = next(x for x in snap["swarms"][0]["tasks"] if x["id"] == t_pr["id"])
            self.assertEqual(pr_snap["status"], "done")
            self.assertNotIn(t_pr["id"], calls)
            self.assertNotIn(t_hold["id"], calls)

            # 12. decision-wait immediately returns a discussing reply received before wait starts,
            #     and its printed decided_at timestamp round-trips cleanly into --since without prematurely waking
            d_fast = gj.hive_decision_open(conn, "r3", "Fast Discuss", "ctx")
            replied = gj.hive_decision_reply(conn, d_fast["id"], "discussing", reply="First question")
            # Force a sub-millisecond timestamp that %.3f would round down
            conn.execute("UPDATE hive_decisions SET decided_at = 1798090854.1234999 WHERE id = ?", (d_fast["id"],))
            conn.commit()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                gj.cmd_decision_wait(type("A", (), {"decision_id": d_fast["id"], "since": None, "timeout": 1, "interval": 0.05})())
            self.assertIn("First question", out.getvalue())
            self.assertIn("decided_at=", out.getvalue())
            m_ts = re.search(r"decided_at=([0-9.eE+-]+)", out.getvalue())
            self.assertIsNotNone(m_ts)
            printed_cursor = float(m_ts.group(1))
            # Waiting with the exact printed cursor must NOT immediately return the old reply
            with self.assertRaises(SystemExit) as to_ctx:
                with contextlib.redirect_stdout(io.StringIO()):
                    gj.cmd_decision_wait(type("A", (), {"decision_id": d_fast["id"], "since": printed_cursor,
                                                        "timeout": 0, "interval": 0.01})())
            self.assertEqual(to_ctx.exception.code, 2)
            # Passing --since <printed_cursor> wakes immediately once a newer reply arrives
            gj.hive_decision_reply(conn, d_fast["id"], "discussing", reply="Second question")
            out2 = io.StringIO()
            with contextlib.redirect_stdout(out2):
                gj.cmd_decision_wait(type("A", (), {"decision_id": d_fast["id"], "since": printed_cursor,
                                                    "timeout": 1, "interval": 0.05})())
            self.assertIn("Second question", out2.getvalue())
        finally:
            conn.close()

    def test_evolution_chamber_structured_decisions_and_doc_viewer(self):
        import sqlite3
        import urllib.error
        import urllib.request

        conn = gj.db()
        self.addCleanup(conn.close)
        prev_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.repo,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", prev_roots)
        call = lambda name, arguments=None: gj.mcp_handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}})["result"]

        # Create swarm + docs inside repo + hostile files outside repo
        sw = gj.hive_swarm_create(conn, "evo", goal="Ship faster dataset builds",
                                  repo_root=str(self.repo), overlord_session="conv-overlord-99")
        docs_dir = self.repo / "docs"
        docs_dir.mkdir(exist_ok=True)
        design_doc = docs_dir / "plan.md"
        design_doc.write_text("# Design Plan\n\nKeep one workflow template.\n", encoding="utf-8")
        huge_doc = docs_dir / "huge.md"
        huge_doc.write_text(("— " * 60000) + "\nEND\n", encoding="utf-8")
        non_doc = docs_dir / "secret.py"
        non_doc.write_text("SECRET = 1\n", encoding="utf-8")
        outside_doc = self.tmp / "outside_secret.md"
        outside_doc.write_text("TOP SECRET\n", encoding="utf-8")
        esc_link = docs_dir / "escape.md"
        esc_link.symlink_to(outside_doc)
        fifo_doc = docs_dir / "pipe.md"
        os.mkfifo(str(fifo_doc))

        # Linked task + PR so lineage auto-resolves both explicit and inferred references
        eid = conn.execute("INSERT INTO efforts(title, created_at, updated_at) VALUES ('m2a', 1, 1)").lastrowid
        gj.add_pr(conn, eid, "https://github.com/org/%s/pull/4057" % self.repo.name)
        conn.commit()
        t_audit = gj.hive_task_create(
            conn, "evo", "Audit workflow packing", status="done", harness="gemini",
            assignee="zergling-design", spec="See %s for milestone details" % str(design_doc),
        )
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (eid, t_audit["id"]))
        conn.commit()

        # 1. Structured decision_open + multi-turn reply + decision_update
        res_open = call("decision_open", {
            "swarm": "evo",
            "task_id": t_audit["id"],
            "title": "Single-template build packing",
            "summary": "Pack tiny serial builds into one pod while keeping distributed builds for large datasets.",
            "current_md": "Every dataset build spawns 6+ Argo step pods and a 100Gi PVC.",
            "context_md": "Audit in Task #%d against PR #4057 and `plan.md`." % t_audit["id"],
            "options": [
                {"id": "A", "title": "Single template with auto-packing", "summary": "Pick packed vs distributed by workload estimate.",
                 "pros": ["One pipeline path", "Drops small build time to <20s"], "cons": ["Adds estimator"], "scope": "2 PRs", "recommended": True},
                {"id": "B", "title": "Keep 6-pod workflow", "summary": "Only tune probes.", "pros": ["Minimal diff"], "cons": ["Misses SLA"], "recommended": False},
            ],
            "recommendation": "Option A keeps one pipeline contract and meets the latency target.",
            "source_refs": [
                {"kind": "doc", "label": "Design Plan", "ref": "docs/plan.md"},
                {"kind": "doc", "label": "Huge Doc", "ref": "docs/huge.md"},
                {"kind": "doc", "label": "Escape Symlink", "ref": "docs/escape.md"},
                {"kind": "doc", "label": "Traversal", "ref": "../outside_secret.md"},
                {"kind": "doc", "label": "Python File", "ref": "docs/secret.py"},
                {"kind": "doc", "label": "FIFO", "ref": "docs/pipe.md"},
                {"kind": "doc", "label": "System File", "ref": "/etc/passwd"},
                {"kind": "url", "label": "Bad JS", "ref": "javascript:alert(1)"},
                {"kind": "url", "label": "Good Link", "ref": "https://example.com/rfc"},
            ],
        })
        self.assertFalse(res_open["isError"], res_open)
        dec = json.loads(res_open["content"][0]["text"])

        # Multi-turn discourse: Overmind discusses -> Overlord responds & reopens via decision_update (requiring expected_revision)
        replied_d = gj.hive_decision_reply(conn, dec["id"], "discussing", reply="Can we cap packed memory at 16Gi?")
        # Missing or stale expected_revision is rejected when reopening/modifying
        self.assertTrue(call("decision_update", {"decision_id": dec["id"], "reopen": True})["isError"])
        self.assertTrue(call("decision_update", {"decision_id": dec["id"], "reopen": True,
                                                 "expected_revision": replied_d["revision"] - 1})["isError"])
        upd = call("decision_update", {
            "decision_id": dec["id"],
            "comment": "Yes — added a 16Gi cap and OOM retry escalation to Option A.",
            "author": "overlord:evo",
            "reopen": True,
            "expected_revision": replied_d["revision"],
        })
        self.assertFalse(upd["isError"], upd)
        dec_after = json.loads(upd["content"][0]["text"])
        self.assertEqual(dec_after["status"], "open")
        comments = json.loads(dec_after["comments_json"])
        self.assertEqual(len(comments), 2)
        self.assertEqual((comments[0]["author"], comments[1]["author"]), ("overmind", "overlord:evo"))

        # 2. HTTP /api/decision + /api/decision/doc containment & UTF-8 truncation cap
        get_json = self._serve_json()
        detail = get_json("/api/decision?id=%d" % dec["id"])
        self.assertEqual(detail["swarm_goal"], "Ship faster dataset builds")
        self.assertEqual(detail["overlord_resume"], "conversation://conv-overlord-99")
        self.assertEqual(len(detail["options"]), 2)
        self.assertEqual(len(detail["comments"]), 2)
        self.assertEqual([t["id"] for t in detail["lineage"]["tasks"]], [t_audit["id"]])
        self.assertEqual([p["number"] for p in detail["lineage"]["prs"]], [4057])
        self.assertEqual([u["url"] for u in detail["lineage"]["urls"]], ["https://example.com/rfc"])

        docs = detail["lineage"]["docs"]
        self.assertTrue(docs[0]["readable"])
        self.assertEqual(docs[0]["display_path"], "docs/plan.md")
        self.assertTrue(docs[1]["readable"])
        # Symlink escape, traversal, .py, FIFO, /etc/passwd are ALL marked unreadable
        for idx in range(2, len(docs)):
            self.assertFalse(docs[idx]["readable"], docs[idx])
        self.assertNotIn("_real_path", docs[0])

        loaded_plan = get_json("/api/decision/doc?id=%d&idx=0" % dec["id"])
        self.assertIn("# Design Plan", loaded_plan["content"])
        self.assertFalse(loaded_plan["truncated"])

        loaded_huge = get_json("/api/decision/doc?id=%d&idx=1" % dec["id"])
        self.assertTrue(loaded_huge["truncated"])
        self.assertLessEqual(len(loaded_huge["content"].encode("utf-8")), gj.DECISION_DOC_MAX_BYTES)
        self.assertNotIn("\ufffd", loaded_huge["content"])

        # Direct HTTP 404 on every blocked doc index and out-of-range index
        import threading
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), gj.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        for bad_q in [f"id={dec['id']}&idx={i}" for i in range(2, len(docs))] + [f"id={dec['id']}&idx=99", "id=999&idx=0", "id=abc&idx=0"]:
            with self.assertRaises(urllib.error.HTTPError) as hctx:
                urllib.request.urlopen("http://127.0.0.1:%d/api/decision/doc?%s" % (srv.server_port, bad_q))
            self.assertEqual(hctx.exception.code, 404, bad_q)

        # 3. Legacy decision without explicit source_refs auto-infers Task, PR, and spec-mentioned doc
        legacy = gj.hive_decision_open(
            conn, "evo", "Legacy prose decision",
            context_md="See Task #%d, PR #4057, and `plan.md` for details." % t_audit["id"],
            options_md="- **Option A (Recommended)**: Do A.\n- **Option B**: Do B.",
        )
        legacy_detail = get_json("/api/decision?id=%d" % legacy["id"])
        self.assertEqual([t["id"] for t in legacy_detail["lineage"]["tasks"]], [t_audit["id"]])
        self.assertEqual([p["number"] for p in legacy_detail["lineage"]["prs"]], [4057])
        self.assertEqual([d_item["display_path"] for d_item in legacy_detail["lineage"]["docs"]], ["docs/plan.md"])

        # 4. Security & concurrency regressions:
        #    (a) Hostile/unlisted swarm repo_root ("/" or unlisted git repo) cannot expose docs
        unlisted_repo = self.tmp / "unlisted_repo"
        unlisted_repo.mkdir()
        (unlisted_repo / ".git").mkdir()
        (unlisted_repo / "leak.md").write_text("UNLISTED SECRET\n", encoding="utf-8")
        gj.hive_swarm_create(conn, "hostile-root", goal="bad", repo_root="/")
        d_root = gj.hive_decision_open(conn, "hostile-root", "Root doc", "ctx",
                                       source_refs=[{"kind": "doc", "ref": str(outside_doc)}])
        d_root_detail = get_json("/api/decision?id=%d" % d_root["id"])
        self.assertFalse(d_root_detail["lineage"]["docs"][0]["readable"])
        gj.hive_swarm_create(conn, "hostile-unlisted", goal="bad", repo_root=str(unlisted_repo))
        d_unlisted = gj.hive_decision_open(conn, "hostile-unlisted", "Unlisted doc", "ctx",
                                           source_refs=[{"kind": "doc", "ref": "leak.md"}])
        d_unlisted_detail = get_json("/api/decision?id=%d" % d_unlisted["id"])
        self.assertFalse(d_unlisted_detail["lineage"]["docs"][0]["readable"])

        #    (b) Symlinked parent directory escaping root is blocked both via candidate check & direct _open_regular_under_root
        outside_dir = self.tmp / "outside_dir"
        outside_dir.mkdir()
        (outside_dir / "hidden.md").write_text("OUTSIDE\n", encoding="utf-8")
        sym_dir = docs_dir / "sym_out"
        sym_dir.symlink_to(outside_dir)
        self.assertIsNone(gj._open_regular_under_root(os.path.realpath(str(self.repo)), ("docs", "sym_out", "hidden.md")))
        self.assertEqual(gj._resolve_doc_candidate("docs/sym_out/hidden.md", repo_root=str(self.repo)), "")

        #    (c) Qualified doc path does not fall back to bare basename; ambiguous bare filename stays unresolved
        sub1 = docs_dir / "a"
        sub2 = docs_dir / "b"
        sub1.mkdir()
        sub2.mkdir()
        (sub1 / "shared.md").write_text("A\n", encoding="utf-8")
        (sub2 / "shared.md").write_text("B\n", encoding="utf-8")
        self.assertEqual(
            gj._resolve_doc_candidate("wrong/plan.md", repo_root=str(self.repo), spec_paths=(str(design_doc),)),
            "",
        )
        self.assertEqual(
            gj._resolve_doc_candidate("shared.md", repo_root=str(self.repo),
                                       spec_paths=(str(sub1 / "shared.md"), str(sub2 / "shared.md"))),
            "",
        )
        # Leading dot in hidden directory name (.docs/plan.md) must NOT be stripped to match docs/plan.md
        self.assertEqual(
            gj._resolve_doc_candidate(".docs/plan.md", repo_root=str(self.repo), spec_paths=(str(design_doc),)),
            "",
        )

        #    (d) Cross-repo PR number does not link an unrelated repo's PR (even when an effort on the swarm has that PR in another repo)
        other_eid = conn.execute("INSERT INTO efforts(title, created_at, updated_at) VALUES ('other', 1, 1)").lastrowid
        gj.add_pr(conn, other_eid, "https://github.com/other-org/other-repo/pull/8888")
        conn.commit()
        d_pr = gj.hive_decision_open(conn, "evo", "Cross repo PR", "Compare with PR #8888")
        d_pr_detail = get_json("/api/decision?id=%d" % d_pr["id"])
        self.assertEqual(d_pr_detail["lineage"]["prs"], [])
        # Even when swarm has a known origin remote AND a task linked to an effort with a PR in a different repo
        self._git(self.repo, "remote", "add", "origin", "https://github.com/org/%s.git" % self.repo.name)
        t_other_pr = gj.hive_task_create(conn, "evo", "Cross repo task", status="done", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (other_eid, t_other_pr["id"]))
        conn.commit()
        d_pr2 = gj.hive_decision_open(conn, "evo", "Cross repo origin guard", "Compare with PR #8888")
        self.assertEqual(get_json("/api/decision?id=%d" % d_pr2["id"])["lineage"]["prs"], [])

        #    (e) Unicode digits (e.g. '²') do not crash /api/hive or /api/decision
        d_uni = gj.hive_decision_open(conn, "evo", "Unicode ref", "ctx",
                                      source_refs=[{"kind": "task", "ref": "²"}, {"kind": "pr", "ref": "#²"}])
        self.assertIsNotNone(get_json("/api/decision?id=%d" % d_uni["id"]))
        with self.assertRaises(urllib.error.HTTPError) as uctx:
            urllib.request.urlopen("http://127.0.0.1:%d/api/decision?id=%%C2%%B2" % srv.server_port)
        self.assertEqual(uctx.exception.code, 404)

        #    (f) author='overmind' / 'overmind:*' rejected via decision_update; role stamped server-side
        bad_auth = call("decision_update", {"decision_id": dec["id"], "comment": "spoof", "author": "Overmind"})
        self.assertTrue(bad_auth["isError"])
        bad_auth2 = call("decision_update", {"decision_id": dec["id"], "comment": "spoof", "author": "overmind:bot"})
        self.assertTrue(bad_auth2["isError"])
        self.assertEqual([(c["author"], c["role"]) for c in detail["comments"]],
                         [("overmind", "human"), ("overlord:evo", "agent")])

        #    (g) Duplicate option IDs deduplicated; updating options_md clears options_json and vice versa;
        #        oversized options/refs, non-boolean recommended, or multiple recommended options raise ValueError
        self.assertTrue(call("decision_open", {
            "swarm": "evo", "title": "Bad rec type", "context_md": "ctx",
            "options": [{"title": "A", "summary": "s", "recommended": "false"}],
        })["isError"])
        self.assertTrue(call("decision_open", {
            "swarm": "evo", "title": "Two recs", "context_md": "ctx",
            "options": [
                {"title": "A", "summary": "s", "recommended": True},
                {"title": "B", "summary": "s", "recommended": True},
            ],
        })["isError"])
        self.assertTrue(call("decision_open", {
            "swarm": "evo", "title": "Too long opt", "context_md": "ctx",
            "options": [{"title": "x" * (gj.DECISION_MAX_OPTION_TITLE + 1), "summary": "s"}],
        })["isError"])
        self.assertTrue(call("decision_open", {
            "swarm": "evo", "title": "Too many opts", "context_md": "ctx",
            "options": [{"title": "t%d" % i, "summary": "s"} for i in range(gj.DECISION_MAX_OPTIONS + 1)],
        })["isError"])
        self.assertTrue(call("decision_open", {
            "swarm": "evo", "title": "Too many refs", "context_md": "ctx",
            "source_refs": [{"kind": "url", "ref": "https://example.com/%d" % i} for i in range(gj.DECISION_MAX_REFS + 1)],
        })["isError"])

        d_dup = gj.hive_decision_open(conn, "evo", "Dup opts", "ctx", options=[
            {"id": "A", "title": "First", "summary": "s1"},
            {"id": "a", "title": "Second", "summary": "s2"},
        ])
        self.assertEqual([o["id"] for o in gj._norm_decision_options(d_dup["options_json"])], ["A", "B"])
        d_dup = gj.hive_decision_update(conn, d_dup["id"], options_md="- **Option X**: X\n- **Option Y**: Y",
                                        expected_revision=d_dup["revision"])
        after_md = conn.execute("SELECT options_json, options_md, proposal_rev FROM hive_decisions WHERE id = ?",
                                (d_dup["id"],)).fetchone()
        self.assertEqual(after_md["options_json"], "[]")
        self.assertIn("Option X", after_md["options_md"])
        self.assertEqual(after_md["proposal_rev"], 2)
        d_dup = gj.hive_decision_update(conn, d_dup["id"], options=[{"id": "A", "title": "New", "summary": "s"}],
                                        expected_revision=d_dup["revision"])
        after_json = conn.execute("SELECT options_json, options_md, proposal_rev FROM hive_decisions WHERE id = ?",
                                  (d_dup["id"],)).fetchone()
        self.assertEqual(after_json["options_md"], "")
        self.assertEqual(after_json["proposal_rev"], 3)

        #    (h) Stale or missing expected_proposal_rev (when proposal_rev > 1) returns HTTP 409 for BOTH approved & discussing;
        #        non-integer/boolean/float IDs & revisions return HTTP 400 or MCP error
        for bad_payload in (
            {"id": d_dup["id"], "status": "approved", "reply": "ok", "expected_proposal_rev": 1},
            {"id": d_dup["id"], "status": "approved", "reply": "ok"},
            {"id": d_dup["id"], "status": "discussing", "reply": "stale discuss", "expected_proposal_rev": 1},
            {"id": d_dup["id"], "status": "discussing", "reply": "stale discuss"},
        ):
            req_409 = urllib.request.Request(
                "http://127.0.0.1:%d/api/decision" % srv.server_port,
                data=json.dumps(bad_payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cctx:
                urllib.request.urlopen(req_409)
            self.assertEqual(cctx.exception.code, 409)
            body_409 = json.loads(cctx.exception.read().decode())
            self.assertEqual(body_409["code"], "revision_mismatch")
            self.assertEqual(body_409["decision"]["proposal_rev"], 3)
        for bad_400 in (
            {"id": d_dup["id"], "status": "approved", "expected_proposal_rev": True},
            {"id": d_dup["id"], "status": "approved", "expected_proposal_rev": {}},
            {"id": 1.5, "status": "approved"},
            {"id": 9223372036854775808, "status": "approved"},
            {"id": d_dup["id"], "status": "approved", "expected_proposal_rev": 9223372036854775808},
        ):
            req_400 = urllib.request.Request(
                "http://127.0.0.1:%d/api/decision" % srv.server_port,
                data=json.dumps(bad_400).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as bctx:
                urllib.request.urlopen(req_400)
            self.assertEqual(bctx.exception.code, 400)
        self.assertTrue(call("decision_update", {
            "decision_id": float(d_dup["id"]) + 0.7, "comment": "bad float id",
        })["isError"])

        #    (i) Approved decision rejects substantive edits and reopen via decision_update (non-substantive comment allowed);
        #        stale tab reply against an already-approved decision returns HTTP 409 ('already_resolved')
        gj.hive_decision_reply(conn, d_dup["id"], "approved", reply="Approved Option A", expected_proposal_rev=3)
        self.assertTrue(call("decision_update", {"decision_id": d_dup["id"], "title": "Rewrite approved"})["isError"])
        self.assertTrue(call("decision_update", {"decision_id": d_dup["id"], "reopen": True})["isError"])
        self.assertFalse(call("decision_update", {"decision_id": d_dup["id"], "comment": "Implemented in PR #99"})["isError"])
        req_stale_tab = urllib.request.Request(
            "http://127.0.0.1:%d/api/decision" % srv.server_port,
            data=json.dumps({"id": d_dup["id"], "status": "rejected", "reply": "stale tab reject"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as sctx:
            urllib.request.urlopen(req_stale_tab)
        self.assertEqual(sctx.exception.code, 409)
        body_stale = json.loads(sctx.exception.read().decode())
        self.assertEqual(body_stale["code"], "already_resolved")
        self.assertEqual(body_stale["decision"]["status"], "approved")

        #    (j) Rejected decision rejects BOTH substantive edits AND reopen via decision_update (comment-only allowed)
        d_rej = gj.hive_decision_open(conn, "evo", "Reject me", "ctx")
        gj.hive_decision_reply(conn, d_rej["id"], "rejected", reply="No")
        self.assertTrue(call("decision_update", {"decision_id": d_rej["id"], "reopen": True})["isError"])
        self.assertTrue(call("decision_update", {"decision_id": d_rej["id"], "title": "Rewrite rejected"})["isError"])
        self.assertFalse(call("decision_update", {"decision_id": d_rej["id"], "comment": "Superseded by #99"})["isError"])

        #    (j2) Reopening a legacy revised decision without an agent comment materializes the human reply with status='revised'
        #         and clears overmind_reply and decided_at
        d_leg_rev = gj.hive_decision_open(conn, "evo", "Legacy revised", "ctx")
        conn.execute(
            "UPDATE hive_decisions SET status = 'revised', overmind_reply = 'Needs smaller scope', "
            "comments_json = '[]', decided_at = 555 WHERE id = ?", (d_leg_rev["id"],))
        conn.commit()
        upd_leg = call("decision_update", {"decision_id": d_leg_rev["id"], "summary": "Narrowed scope",
                                           "reopen": True, "expected_revision": d_leg_rev["revision"]})
        self.assertFalse(upd_leg["isError"], upd_leg)
        leg_after = get_json("/api/decision?id=%d" % d_leg_rev["id"])
        self.assertEqual(leg_after["status"], "open")
        self.assertEqual(leg_after["overmind_reply"], "")
        self.assertIsNone(leg_after["decided_at"])
        self.assertEqual(len(leg_after["comments"]), 1)
        self.assertEqual((leg_after["comments"][0]["status"], leg_after["comments"][0]["body"]),
                         ("revised", "Needs smaller scope"))

        #    (j3) Symlinked ~/.claude/plans or ~/.codex/visualizations pointing to HOME is rejected as a doc root
        fake_home = self.tmp / "sym_home"
        (fake_home / ".claude").mkdir(parents=True)
        (fake_home / "private.md").write_text("PRIVATE HOME FILE\n", encoding="utf-8")
        (fake_home / ".claude" / "plans").symlink_to(fake_home)
        prev_home = gj.HOME
        gj.HOME = fake_home
        try:
            self.assertEqual(gj.decision_doc_roots(""), [])
            self.assertIsNone(gj.load_decision_doc(os.path.realpath(str(fake_home / "private.md")), repo_root=""))
        finally:
            gj.HOME = prev_home

        #    (k) Empty Discuss appends an empty discussion event so comments[-1].body == '' and clears overmind_reply
        d_emp = gj.hive_decision_open(conn, "evo", "Empty discuss", "ctx")
        gj.hive_decision_reply(conn, d_emp["id"], "discussing", reply="Initial question")
        gj.hive_decision_reply(conn, d_emp["id"], "discussing", reply="")
        emp_detail = get_json("/api/decision?id=%d" % d_emp["id"])
        self.assertEqual(emp_detail["overmind_reply"], "")
        self.assertEqual(len(emp_detail["comments"]), 2)
        self.assertEqual((emp_detail["comments"][0]["body"], emp_detail["comments"][1]["body"]), ("Initial question", ""))

        #    (l) Decision detail reconciles pr_open task status to done when linked effort is done
        eid_done = conn.execute("INSERT INTO efforts(title, status, created_at, updated_at) VALUES ('merged', 'done', 1, 1)").lastrowid
        t_rec = gj.hive_task_create(conn, "evo", "Reconciled task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (eid_done, t_rec["id"]))
        conn.commit()
        d_rec = gj.hive_decision_open(conn, "evo", "Check reconciled", "ctx", task_id=t_rec["id"])
        rec_detail = get_json("/api/decision?id=%d" % d_rec["id"])
        self.assertEqual(rec_detail["lineage"]["tasks"][0]["status"], "done")

        #    (m) Symlinked repo root inside a trusted parent is blocked by anchor-pinned O_NOFOLLOW walk
        trusted_parent = self.tmp / "trusted_src"
        trusted_parent.mkdir()
        sym_repo = trusted_parent / "sym_repo"
        (outside_dir / ".git").mkdir(exist_ok=True)
        sym_repo.symlink_to(outside_dir)
        prev_r2 = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (trusted_parent,)
        try:
            self.assertEqual(gj._validated_doc_repo(str(sym_repo)), "")
            self.assertIsNone(gj._open_regular_under_root(os.path.realpath(str(trusted_parent)), ("sym_repo", "hidden.md")))
            self.assertIsNone(gj.load_decision_doc(os.path.join(os.path.realpath(str(trusted_parent)), "sym_repo", "hidden.md"),
                                                   repo_root=str(sym_repo)))
        finally:
            gj.DECISION_REPO_ROOTS = prev_r2

        #    (n) Multi-repo swarm prefers repo origin remote and rejects ambiguous multi-repo task fallback;
        #        hive_status_data slices recent_decisions to 10 BEFORE enrichment and caches git remote per swarm
        multi_tasks = [
            {"id": 1, "prs": [{"repo": "org/repo-a", "number": 1}]},
            {"id": 2, "prs": [{"repo": "org/repo-b", "number": 2}]},
        ]
        self.assertEqual(gj._swarm_github_repo("", multi_tasks), "")
        self.assertEqual(gj._swarm_github_repo("", [multi_tasks[0]]), "org/repo-a")
        gj.hive_swarm_create(conn, "many-decs", goal="perf", repo_root=str(self.repo))
        for i in range(25):
            dm = gj.hive_decision_open(conn, "many-decs", "Hist %d" % i, "ctx")
            gj.hive_decision_reply(conn, dm["id"], "approved", reply="ok")
        gj._repo_remote_cache.clear()
        git_calls = []
        real_run = gj.run
        def count_run(cmd, **kw):
            if cmd and cmd[:3] == ["git", "remote", "get-url"]:
                git_calls.append(cmd)
            return real_run(cmd, **kw)
        gj.run = count_run
        try:
            snap_many = gj.hive_status_data(conn, swarm_ref="many-decs")
        finally:
            gj.run = real_run
        self.assertEqual(len(snap_many["recent_decisions"]), 10)
        self.assertEqual(len(git_calls), 1)

        #    (o) Malformed MCP decision_update (non-array options/source_refs, string reopen="false") fails & leaves row untouched
        d_mal = gj.hive_decision_open(conn, "evo", "Strict MCP", "ctx",
                                      options=[{"id": "A", "title": "Keep", "summary": "s"}],
                                      source_refs=[{"kind": "url", "ref": "https://example.com/a"}])
        d_mal = gj.hive_decision_reply(conn, d_mal["id"], "revised", reply="revise")
        before_mal = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (d_mal["id"],)).fetchone())
        self.assertTrue(call("decision_update", {
            "decision_id": d_mal["id"], "options": "not-a-list", "expected_revision": d_mal["revision"],
        })["isError"])
        self.assertTrue(call("decision_update", {
            "decision_id": d_mal["id"], "source_refs": "not-a-list", "expected_revision": d_mal["revision"],
        })["isError"])
        self.assertTrue(call("decision_update", {
            "decision_id": d_mal["id"], "reopen": "false", "comment": "should fail",
            "expected_revision": d_mal["revision"],
        })["isError"])
        after_mal = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (d_mal["id"],)).fetchone())
        self.assertEqual(after_mal, before_mal)

        #    (p) `gj decide ID open` uses reopening semantics: clears decided_at/overmind_reply, bumps proposal_rev, and re-notifies
        seen_d2, seen_s2 = {(d_mal["id"], 1)}, set()
        reopened_cli = gj.hive_decision_reply(conn, d_mal["id"], "open", reply="Reopening for round 2")
        self.assertEqual(reopened_cli["status"], "open")
        self.assertEqual(reopened_cli["overmind_reply"], "")
        self.assertIsNone(reopened_cli["decided_at"])
        self.assertEqual(reopened_cli["proposal_rev"], 2)
        notified = []
        gj.hive_notify_once(conn, seen_d2, seen_s2, notify=lambda t, b: notified.append((t, b)) or True)
        self.assertTrue(any("#%d:" % d_mal["id"] in b for _, b in notified))
        self.assertIn((d_mal["id"], 2), seen_d2)

        #    (q) Pre-upgrade DB (origin/master hive_decisions without proposal_rev/revision) upgrades cleanly on notify/serve startup
        legacy_db = self.tmp / "legacy_upgrade.db"
        lconn = sqlite3.connect(str(legacy_db))
        lconn.row_factory = sqlite3.Row
        lconn.executescript("""
            CREATE TABLE hive_swarms(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, goal TEXT NOT NULL DEFAULT '',
                repo_root TEXT NOT NULL DEFAULT '', overlord_session TEXT NOT NULL DEFAULT '', max_supply INTEGER NOT NULL DEFAULT 10,
                status TEXT NOT NULL DEFAULT 'active', created_at REAL NOT NULL, updated_at REAL NOT NULL,
                last_report_at REAL NOT NULL DEFAULT 0, last_meta_at REAL NOT NULL DEFAULT 0);
            CREATE TABLE hive_tasks(id INTEGER PRIMARY KEY, swarm_id INTEGER NOT NULL, title TEXT NOT NULL,
                spec TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'queued', harness TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '', assignee TEXT NOT NULL DEFAULT '', priority INTEGER NOT NULL DEFAULT 50,
                worktree TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '', session_id TEXT NOT NULL DEFAULT '',
                pid INTEGER, effort_id INTEGER, log_path TEXT NOT NULL DEFAULT '', exit_code INTEGER,
                result_summary TEXT NOT NULL DEFAULT '', blocker TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL, started_at REAL NOT NULL DEFAULT 0, finished_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL);
            CREATE TABLE hive_signals(id INTEGER PRIMARY KEY, swarm_id INTEGER NOT NULL, task_id INTEGER,
                from_agent TEXT NOT NULL, to_agent TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
                created_at REAL NOT NULL, resolved_at REAL, resolution TEXT NOT NULL DEFAULT '');
            CREATE TABLE hive_decisions(id INTEGER PRIMARY KEY, swarm_id INTEGER NOT NULL, task_id INTEGER,
                title TEXT NOT NULL, context_md TEXT NOT NULL, options_md TEXT NOT NULL DEFAULT '',
                recommendation TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
                overmind_reply TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, decided_at REAL);
            CREATE TABLE hive_reports(id INTEGER PRIMARY KEY, swarm_id INTEGER, kind TEXT NOT NULL, author TEXT NOT NULL,
                summary_md TEXT NOT NULL, metrics_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, acknowledged_at REAL);
            INSERT INTO hive_swarms(id, name, created_at, updated_at) VALUES (1, 'oldsw', 1, 1);
            INSERT INTO hive_decisions(id, swarm_id, title, context_md, status, created_at) VALUES (1, 1, 'Legacy open', 'ctx', 'open', 1);
        """)
        lconn.commit()
        try:
            seen_up, seen_up_s = set(), set()
            self.assertEqual(gj.hive_notify_once(lconn, seen_up, seen_up_s, notify=lambda t, b: True), 1)
            self.assertIn((1, 1), seen_up)
            cols_after = {r[1] for r in lconn.execute("PRAGMA table_info(hive_decisions)")}
            self.assertTrue({"proposal_rev", "revision", "options_json", "comments_json"}.issubset(cols_after))
        finally:
            lconn.close()

        #    (r) Monotonic decided_at inside _ImmediateTx across both normal replies and reopen+clock-rollback;
        #        explicit #N PR ref verifies exact github.com host before synthesizing canonical PR URL;
        #        cross-repo doc_id changes when swarm switches repos even with identical display_path/label
        self.assertEqual(gj._parse_github_remote("https://git.corp.example/github.com/tools/infra.git"), "")
        self.assertEqual(gj._parse_github_remote("https://[bad/repo.git"), "")
        self.assertEqual(gj._parse_github_remote("https://github.com/org/../"), "")
        self.assertEqual(gj._parse_github_remote("https://github.com/./repo.git"), "")
        self.assertEqual(gj._parse_github_remote("https://github.com/org/repo.git"), "org/repo")
        self.assertEqual(gj._parse_github_remote("git@github.com:org/repo.git"), "org/repo")
        d_mono = gj.hive_decision_open(conn, "evo", "Monotonic clock", "ctx",
                                       source_refs=[{"kind": "pr", "ref": "#9123"}])
        mono_detail = get_json("/api/decision?id=%d" % d_mono["id"])
        self.assertEqual(len(mono_detail["lineage"]["prs"]), 1)
        self.assertEqual(mono_detail["lineage"]["prs"][0]["url"],
                         "https://github.com/org/%s/pull/9123" % self.repo.name)
        r1 = gj.hive_decision_reply(conn, d_mono["id"], "discussing", reply="first")
        real_now = gj.now
        gj.now = lambda: r1["decided_at"] - 10.0
        try:
            r2 = gj.hive_decision_reply(conn, d_mono["id"], "discussing", reply="second")
            reop = gj.hive_decision_update(conn, d_mono["id"], comment="reopened", reopen=True,
                                           expected_revision=r2["revision"])
            r3 = gj.hive_decision_reply(conn, d_mono["id"], "discussing", reply="after reopen rollback",
                                        expected_proposal_rev=reop["proposal_rev"])
        finally:
            gj.now = real_now
        self.assertGreater(r2["decided_at"], r1["decided_at"])
        self.assertGreater(r3["decided_at"], r2["decided_at"])
        # Legacy empty-reply decision reopened via BOTH decision_update(reopen=True) and decide(status='open')
        # (including after an intervening agent comment OR pre-existing agent comment) preserves timestamp floor under clock rollback
        for via_cli in (False, True):
            for mode in ("plain", "agent_comment", "preexisting_agent"):
                d_leg_empty = gj.hive_decision_open(conn, "evo", "Legacy empty %s %s" % (via_cli, mode), "ctx")
                init_comments = (
                    json.dumps([{"author": "overlord", "role": "agent", "status": "comment", "body": "pre", "at": 1400.0}])
                    if mode == "preexisting_agent" else "[]"
                )
                conn.execute(
                    "UPDATE hive_decisions SET status = 'revised', overmind_reply = '', comments_json = ?, "
                    "decided_at = 2000.0 WHERE id = ?",
                    (init_comments, d_leg_empty["id"]),
                )
                conn.commit()
                gj.now = lambda: 1500.0
                try:
                    cur_rev = 1
                    if mode == "agent_comment":
                        upd_c = gj.hive_decision_update(conn, d_leg_empty["id"], comment="agent follow-up")
                        cur_rev = upd_c["revision"]
                    if via_cli:
                        re_e = gj.hive_decision_reply(conn, d_leg_empty["id"], "open")
                    else:
                        re_e = gj.hive_decision_update(conn, d_leg_empty["id"], reopen=True, expected_revision=cur_rev)
                    re_comments = json.loads(re_e["comments_json"])
                    self.assertEqual(sum(1 for c in re_comments if c.get("role") == "human" and c.get("at") == 2000.0), 1)
                    if mode != "plain":
                        self.assertEqual(re_comments[0]["role"], "human")
                        self.assertEqual(re_comments[1]["role"], "agent")
                    r_after = gj.hive_decision_reply(conn, d_leg_empty["id"], "discussing", reply="next",
                                                     expected_proposal_rev=re_e["proposal_rev"])
                finally:
                    gj.now = real_now
                self.assertGreater(r_after["decided_at"], 2000.0)

        # Cross-repo doc_id: switching a swarm between two repos with identical docs/plan.md produces distinct doc_id tokens
        repo2 = self.tmp / "repo2"
        repo2.mkdir()
        (repo2 / ".git").mkdir()
        (repo2 / "docs").mkdir()
        (repo2 / "docs" / "plan.md").write_text("# Repo 2 Plan\n", encoding="utf-8")
        gj.DECISION_REPO_ROOTS = (self.repo, repo2)
        sw_swap = gj.hive_swarm_create(conn, "swap", goal="g", repo_root=str(self.repo))
        d_swap = gj.hive_decision_open(conn, "swap", "Swap doc", "ctx",
                                       source_refs=[{"kind": "doc", "label": "Plan", "ref": "docs/plan.md"}])
        tok1 = get_json("/api/decision?id=%d" % d_swap["id"])["lineage"]["docs"][0]["doc_id"]
        doc1 = get_json("/api/decision/doc?id=%d&idx=0" % d_swap["id"])
        self.assertEqual(doc1["doc_id"], tok1)
        conn.execute("UPDATE hive_swarms SET repo_root = ? WHERE id = ?", (str(repo2), sw_swap["id"]))
        conn.commit()
        tok2 = get_json("/api/decision?id=%d" % d_swap["id"])["lineage"]["docs"][0]["doc_id"]
        doc2 = get_json("/api/decision/doc?id=%d&idx=0" % d_swap["id"])
        self.assertNotEqual(tok1, tok2)
        self.assertEqual(doc2["doc_id"], tok2)

    def test_hive_evolution_drawer_and_option_parser(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = r"""
const fs = require('fs'), vm = require('vm');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const listeners = [];
const mkPart = () => ({ innerHTML: '', scrollTop: 0, querySelector: () => null, querySelectorAll: () => [] });
const parts = { '.z-evo-head': mkPart(), '.z-evo-notice': mkPart(), '.z-evo-body': mkPart(), '.z-evo-foot-wrap': mkPart() };
const drawer = {
  addEventListener: (ev, fn, opts) => listeners.push({ ev, fn, opts }),
  querySelector: (sel) => parts[sel] || null,
  querySelectorAll: () => [],
};
let onCloseFn = null, fetchCalls = [], pending = [];
const sandbox = {
  console,
  AbortController,
  document: { activeElement: null, addEventListener: () => {} },
  window: {
    HiveHost: {
      $: id => id === 'drawer' ? drawer : null,
      esc, ago: () => '3m', isDecisionPending: () => false,
      getHiveData: () => ({ open_decisions: [], recent_decisions: [] }),
      openDrawerHtml: (html, opts) => { onCloseFn = opts && opts.onClose; if (!opts || !opts.evo) throw new Error('expected evo:true'); },
      closeDrawer: () => { if (onCloseFn) onCloseFn(); },
    },
  },
  fetch: (url, opts) => new Promise((resolve, reject) => { fetchCalls.push({ url, opts }); pending.push({ url, resolve, reject }); }),
};
sandbox.window.window = sandbox.window;
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
const evo = sandbox.window.HiveUI.evolution;

// 1. Legacy Option A/B/C parser extracts cards cleanly, ignores negations ("not recommended"), and omits ambiguous rec badges
const legacyOpts = evo.parseOptions({
  options_md: '- **Option A (Recommended — Unified packing)**:\n  1. **Single graph**: Keep one template.\n  2. **1s probe**: Fast startup.\n- **Option B (Loader DAG)**: Build dynamically.\n- **Option C**: Defer packing.',
  recommendation: 'Option A keeps one pathway.',
});
if (legacyOpts.length !== 3 || legacyOpts[0].id !== 'A' || !legacyOpts[0].recommended || legacyOpts[1].recommended) {
  throw new Error('legacy option parse failed: ' + JSON.stringify(legacyOpts));
}
const negOpts = evo.parseOptions({
  options_md: '- **Option A (not recommended)**: Risky.\n- **Option B (Recommended)**: Safe.',
  recommendation: '',
});
if (negOpts[0].recommended || !negOpts[1].recommended) {
  throw new Error('negated recommendation misclassified: ' + JSON.stringify(negOpts));
}
const ambigOpts = evo.parseOptions({
  options_md: '- **Option A**: Fast.\n- **Option B**: Cheap.',
  recommendation: 'Option A is faster but Option B is cheaper; pick based on budget.',
});
if (ambigOpts.some(o => o.recommended)) {
  throw new Error('ambiguous recommendation should not badge an option: ' + JSON.stringify(ambigOpts));
}
const postNegOpts = evo.parseOptions({
  options_md: '- **Option A**: Legacy.\n- **Option B**: Modern.',
  recommendation: 'Option A is not recommended due to lock contention.',
});
if (postNegOpts.some(o => o.recommended)) {
  throw new Error('post-identifier negation misclassified as recommended: ' + JSON.stringify(postNegOpts));
}
const notPrefOpts = evo.parseOptions({
  options_md: '- **Option A (not preferred)**: Legacy.\n- **Option B**: Modern.',
  recommendation: 'Option A should be rejected.',
});
if (notPrefOpts.some(o => o.recommended)) {
  throw new Error('not preferred / should be rejected misclassified as recommended: ' + JSON.stringify(notPrefOpts));
}
const noLongerOpts = evo.parseOptions({
  options_md: '- **Option A (no longer recommended)**: Old.\n- **Option B**: New.',
  recommendation: 'Go with Option B.',
});
if (noLongerOpts[0].recommended || !noLongerOpts[1].recommended) {
  throw new Error('no longer recommended misclassified: ' + JSON.stringify(noLongerOpts));
}
const notCurrOpts = evo.parseOptions({
  options_md: '- **Option A (not currently recommended)**: Old.\n- **Option B**: New.',
  recommendation: 'Go with Option B.',
});
if (notCurrOpts[0].recommended || !notCurrOpts[1].recommended) {
  throw new Error('not currently recommended misclassified: ' + JSON.stringify(notCurrOpts));
}
// Ordinary prose ("Option A is cheaper.") must NOT become a duplicate Option A card; duplicate IDs fall back to raw markdown
const proseOpts = evo.parseOptions({
  options_md: '- **Option A**: Fast.\nOption A is cheaper.\n- **Option B**: Slow.',
  recommendation: 'Go with Option A.',
});
if (proseOpts.length !== 2 || !proseOpts[0].bodyMd.includes('Option A is cheaper.') || !proseOpts[0].recommended) {
  throw new Error('prose Option line split incorrectly: ' + JSON.stringify(proseOpts));
}
const dupIdOpts = evo.parseOptions({
  options_md: '- **Option A**: First.\n- **Option A**: Duplicate.',
  recommendation: '',
});
if (dupIdOpts.length !== 0) {
  throw new Error('duplicate option IDs should fall back to raw markdown: ' + JSON.stringify(dupIdOpts));
}

const preambleDec = {
  id: 99, title: 'Legacy preamble', status: 'open', revision: 1, proposal_rev: 1,
  swarm_name: 'evo', created_at: 100, summary: 'Pick one', context_md: 'ctx',
  options: [],
  options_md: '**Constraint: zero downtime required.**\n\n- **Option A**: Blue/green.\n- **Option B**: Rolling.',
  comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] },
};

// 2. Open decision, verify signal-bound listeners, role-based comment badge, select option, proposal_rev invalidation, stale GET rejection, load doc, doc invalidation on proposal_rev, doc-close before GET completes, and XSS escaping
const dec = {
  id: 2, title: 'Contract <script>x</script>', status: 'open', revision: 2, proposal_rev: 1,
  swarm_name: 'live pipelines', swarm_repo_name: 'drydock',
  swarm_goal: 'Ship fast builds', overlord_resume: 'conversation://abc', created_at: 100,
  summary: 'Pick a packing strategy.', context_md: 'Why now.',
  options: [
    { id: 'A', title: 'Auto-pack', summary: 'Pack small jobs', pros: ['Fast'], cons: ['Estimator'], scope: '2 PRs', recommended: true },
    { id: 'B', title: 'Keep pods', summary: 'No packing', pros: ['Simple'], cons: ['Slow'], scope: '1 PR', recommended: false },
  ],
  comments: [
    { author: 'overmind', role: 'human', status: 'discussing', body: 'Check <b>memory</b>', at: 110 },
    { author: 'overmind-helper', role: 'agent', status: 'comment', body: 'Capped at 16Gi', at: 111 },
  ],
  lineage: { tasks: [{ id: 15, title: 'Audit', status: 'done', assignee: 'zergling' }], prs: [{ label: 'PR #4057', url: 'https://github.com/o/r/pull/4057', state: 'OPEN' }], docs: [{ idx: 0, label: 'plan.md', display_path: 'docs/plan.md', readable: true }], urls: [], commits: [] },
};
const pOpen = evo.open(2, sandbox.window.HiveHost);
if (listeners.length !== 3 || !listeners.every(l => l.opts && l.opts.signal)) {
  throw new Error('drawer listeners must pass AbortSignal to prevent leaks');
}
// Sync a newer revision (rev 3) BEFORE the initial GET (rev 2) resolves -> stale GET must NOT overwrite rev 3
evo.sync({ open_decisions: [{ ...dec, revision: 3, summary: 'Newer synced summary.' }], recent_decisions: [] });
pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => dec });
(async () => {
  await pOpen;
  if (!parts['.z-evo-body'].innerHTML.includes('Newer synced summary.')) {
    throw new Error('stale GET /api/decision overwrote newer synced revision');
  }
  if (!parts['.z-evo-body'].innerHTML.includes('z-evo-msg human') || !parts['.z-evo-body'].innerHTML.includes('z-evo-msg agent')) {
    throw new Error('role-based comment styling missing');
  }
  if (parts['.z-evo-head'].innerHTML.includes('<script>')) throw new Error('XSS in drawer header');
  if (!parts['.z-evo-body'].innerHTML.includes('Origin Swarm') || !parts['.z-evo-body'].innerHTML.includes('plan.md')) {
    throw new Error('missing lineage rail or doc link');
  }
  if (!parts['.z-evo-body'].innerHTML.includes('Discourse Thread')) throw new Error('missing discourse thread');
  // Click option A card -> selectedReply populates and footer button updates
  const clickFn = listeners.find(l => l.ev === 'click').fn;
  clickFn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'A', evoOptTitle: 'Auto-pack' } } : null }, preventDefault() {} });
  if (evo.selectedReply(2) !== 'Approved Option A: Auto-pack') throw new Error('selectedReply wrong: ' + evo.selectedReply(2));
  if (!parts['.z-evo-foot-wrap'].innerHTML.includes('Approve Option A')) throw new Error('footer did not reflect selected option');
  // Click doc -> loads /api/decision/doc?id=2&idx=0; then proposal_rev bump aborts & clears stale doc pane
  const docCallIdx = fetchCalls.length;
  clickFn({ target: { closest: sel => sel === '[data-evo-doc]' ? { dataset: { evoDoc: '0' } } : null }, preventDefault() {} });
  if (!fetchCalls[docCallIdx] || fetchCalls[docCallIdx].url !== '/api/decision/doc?id=2&idx=0') throw new Error('bad doc fetch url');
  const staleDocPending = pending[pending.length - 1];
  // Proposal revision increment invalidates selected option, aborts in-flight doc request, clears doc pane, and displays revision notice
  evo.sync({ open_decisions: [{ ...dec, revision: 4, proposal_rev: 2, summary: 'Revised options.' }], recent_decisions: [] });
  if (evo.selectedReply(2) !== '') throw new Error('proposal_rev bump did not clear selected option');
  if (!parts['.z-evo-notice'].innerHTML.includes('Proposal revised')) throw new Error('missing revision notice');
  // Late resolution of aborted doc fetch must NOT re-populate doc pane
  staleDocPending.resolve({ ok: true, status: 200, json: async () => ({ decision_id: 2, idx: 0, label: 'plan.md', display_path: 'docs/plan.md', content: 'STALE DOC CONTENT', truncated: false, bytes: 17 }) });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  if (parts['.z-evo-body'].innerHTML.includes('STALE DOC CONTENT')) throw new Error('stale doc response leaked after proposal revision');
  // Fresh doc click loads cleanly with XSS escaping
  clickFn({ target: { closest: sel => sel === '[data-evo-doc]' ? { dataset: { evoDoc: '0' } } : null }, preventDefault() {} });
  // First simulate a mismatched doc payload (reordered index on server) -> must reject and refresh decision detail
  const mismatchCallCount = fetchCalls.length;
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => ({ decision_id: 2, idx: 0, label: 'other.md', display_path: 'docs/other.md', content: 'WRONG DOC', truncated: false, bytes: 9 }) });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  if (parts['.z-evo-body'].innerHTML.includes('WRONG DOC')) throw new Error('mismatched doc payload rendered');
  if (fetchCalls.length <= mismatchCallCount || !fetchCalls[fetchCalls.length - 1].url.startsWith('/api/decision?id=')) {
    throw new Error('doc identity mismatch did not trigger decision lineage refresh');
  }
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => ({ ...dec, revision: 5, proposal_rev: 2 }) });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  clickFn({ target: { closest: sel => sel === '[data-evo-doc]' ? { dataset: { evoDoc: '0' } } : null }, preventDefault() {} });
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => ({ decision_id: 2, idx: 0, label: 'plan.md', display_path: 'docs/plan.md', content: '# Full Plan\n<script>bad</script>', truncated: false, bytes: 32 }) });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  if (!parts['.z-evo-body'].innerHTML.includes('Full Plan') || parts['.z-evo-body'].innerHTML.includes('<script>bad')) {
    throw new Error('doc viewer render or escaping failed');
  }
  // Delayed HTTP 409 carrying an older revision must NOT clear an option selected on a newer proposal
  clickFn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
  if (evo.selectedReply(2) !== 'Approved Option B: Keep pods') throw new Error('expected Option B selected');
  evo.onConflict(2, { ...dec, revision: 3, proposal_rev: 2 }, 'revision_mismatch');
  if (evo.selectedReply(2) !== 'Approved Option B: Keep pods') {
    throw new Error('stale 409 cleared option selected on newer revision');
  }
  // Closing aborts AbortController so all drawer listeners detach
  onCloseFn();
  if (!listeners[listeners.length - 1].opts.signal.aborted) throw new Error('close did not abort drawer listeners');

  // Closing a reopened decision preserves its draft against an older Hive snapshot even after drawer close
  const reopenedNew = { ...dec, id: 4, status: 'open', revision: 4, proposal_rev: 2 };
  const olderClosed = { ...dec, id: 4, status: 'revised', revision: 3, proposal_rev: 1 };
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [], recent_decisions: [olderClosed] });
  const pKeep = evo.open(4, sandbox.window.HiveHost);
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => reopenedNew });
  await pKeep;
  const inputFn = listeners[listeners.length - 3].fn;
  inputFn({ target: { dataset: { decInput: '4' }, value: 'conditions after close' } });
  onCloseFn();
  evo.pruneDrafts([], [olderClosed]);
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [reopenedNew], recent_decisions: [] });
  const pReopenAfterClose = evo.open(4, sandbox.window.HiveHost);
  if (!parts['.z-evo-foot-wrap'].innerHTML.includes('conditions after close')) {
    throw new Error('stale poll erased draft after reopened drawer was closed');
  }
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => reopenedNew });
  await pReopenAfterClose;
  onCloseFn();

  // Closing doc before initial GET /api/decision resolves must NOT reopen doc when GET completes
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [dec], recent_decisions: [] });
  const preCount = fetchCalls.length;
  const pDocClose = evo.open(2, sandbox.window.HiveHost, { docIdx: 0 });
  const closeClickFn = listeners[listeners.length - 2].fn;
  closeClickFn({ target: { closest: sel => sel === '[data-evo-doc-close]' ? {} : null }, preventDefault() {} });
  if (!parts['.z-evo-body'].innerHTML.includes('Origin Swarm')) throw new Error('doc close did not return to context rail');
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => dec });
  await pDocClose;
  if (!parts['.z-evo-body'].innerHTML.includes('Origin Swarm')) throw new Error('GET /api/decision reopened user-closed doc pane');
  const docFetchesAfter = fetchCalls.slice(preCount).filter(f => f.url.startsWith('/api/decision/doc'));
  if (docFetchesAfter.length !== 1) throw new Error('expected exactly 1 doc fetch, got ' + docFetchesAfter.length);
  onCloseFn();

  // Reopening drawer against an older cached/revised proposal (proposal_rev 1) must NOT delete selection made on proposal_rev 2
  const decRev2 = { ...dec, id: 7, status: 'open', revision: 4, proposal_rev: 2 };
  const decRev1Revised = { ...dec, id: 7, status: 'revised', revision: 3, proposal_rev: 1 };
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [decRev2], recent_decisions: [] });
  const pSel = evo.open(7, sandbox.window.HiveHost);
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => decRev2 });
  await pSel;
  listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
  if (evo.selectedReply(7) !== 'Approved Option B: Keep pods') throw new Error('expected Option B selected on rev 2');
  onCloseFn();
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [], recent_decisions: [decRev1Revised] });
  const pStaleReopen = evo.open(7, sandbox.window.HiveHost);
  // Stale revised snapshot via sync must ALSO be rejected before GET resolves
  evo.sync({ open_decisions: [], recent_decisions: [decRev1Revised] });
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => decRev2 });
  await pStaleReopen;
  if (evo.selectedReply(7) !== 'Approved Option B: Keep pods') {
    throw new Error('reopening against older cached/revised proposal deleted newer selection');
  }
  // When stale cache is discarded and GET returns a resolved decision or newer proposal_rev, loading spinner clears cleanly
  onCloseFn();
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [], recent_decisions: [decRev1Revised] });
  const pResolved = evo.open(7, sandbox.window.HiveHost);
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => ({ ...decRev2, revision: 5, status: 'approved' }) });
  await pResolved;
  if (parts['.z-evo-notice'].innerHTML.includes('Loading decision')) {
    throw new Error('loading spinner lingered after resolved decision loaded: ' + parts['.z-evo-notice'].innerHTML);
  }
  onCloseFn();

  // Discarding stale cache with docIdx must NOT silently auto-open a different doc_id at the same index
  const staleDocDec = { ...dec, id: 10, revision: 2, proposal_rev: 1, lineage: { ...dec.lineage, docs: [{ idx: 0, doc_id: 'old-repo-doc', label: 'plan.md', display_path: 'docs/plan.md', readable: true }] } };
  const freshDocDec = { ...dec, id: 10, revision: 4, proposal_rev: 2, lineage: { ...dec.lineage, docs: [{ idx: 0, doc_id: 'new-repo-doc', label: 'plan.md', display_path: 'docs/plan.md', readable: true }] } };
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [freshDocDec], recent_decisions: [] });
  const pSeed10 = evo.open(10, sandbox.window.HiveHost);
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => freshDocDec });
  await pSeed10;
  listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
  onCloseFn();
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [staleDocDec], recent_decisions: [] });
  const callsBefore10 = fetchCalls.length;
  const pMismatchIdx = evo.open(10, sandbox.window.HiveHost, { docIdx: 0 });
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => freshDocDec });
  await pMismatchIdx;
  if (fetchCalls.slice(callsBefore10).some(f => f.url.startsWith('/api/decision/doc'))) {
    throw new Error('stale cache docIdx auto-opened a different document identity');
  }
  onCloseFn();

  // Newer Hive sync (rev 5) arriving before stale detail GET (rev 4) must still consume pendingDocIdx when doc_id matches (and skip if mismatched)
  const syncDocMatchLatest = { ...freshDocDec, id: 11 };
  const syncDocMatchStale = { ...staleDocDec, id: 11, lineage: syncDocMatchLatest.lineage };
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [syncDocMatchLatest], recent_decisions: [] });
  const pSeed11 = evo.open(11, sandbox.window.HiveHost);
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => syncDocMatchLatest });
  await pSeed11;
  listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
  onCloseFn();
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [syncDocMatchStale], recent_decisions: [] });
  const callsBefore11 = fetchCalls.length;
  const pSyncWins = evo.open(11, sandbox.window.HiveHost, { docIdx: 0 });
  const detailReq11 = pending[pending.length - 1];
  evo.sync({ open_decisions: [{ ...syncDocMatchLatest, revision: 5, comments: syncDocMatchLatest.comments.concat({ author: 'agent', role: 'agent', status: 'comment', body: 'ok' }) }], recent_decisions: [] });
  detailReq11.resolve({ ok: true, status: 200, json: async () => syncDocMatchLatest });
  await pSyncWins;
  const docCalls11 = fetchCalls.slice(callsBefore11).filter(f => f.url === '/api/decision/doc?id=11&idx=0');
  if (docCalls11.length !== 1 || evo.activeDecision(11).revision !== 5) {
    throw new Error('sync rev 5 before GET rev 4 dropped matching pendingDocIdx or lost rev 5: ' + JSON.stringify({ docCalls11, act: evo.activeDecision(11) }));
  }
  onCloseFn();

  const syncDocDiffLatest = { ...freshDocDec, id: 12 };
  const syncDocDiffStale = { ...staleDocDec, id: 12 };
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [syncDocDiffLatest], recent_decisions: [] });
  const pSeed12 = evo.open(12, sandbox.window.HiveHost);
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => syncDocDiffLatest });
  await pSeed12;
  listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
  onCloseFn();
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [syncDocDiffStale], recent_decisions: [] });
  const callsBefore12 = fetchCalls.length;
  const pSyncDiff = evo.open(12, sandbox.window.HiveHost, { docIdx: 0 });
  const detailReq12 = pending[pending.length - 1];
  evo.sync({ open_decisions: [{ ...syncDocDiffLatest, revision: 5 }], recent_decisions: [] });
  detailReq12.resolve({ ok: true, status: 200, json: async () => syncDocDiffLatest });
  await pSyncDiff;
  if (fetchCalls.slice(callsBefore12).some(f => f.url.startsWith('/api/decision/doc'))) {
    throw new Error('sync rev 5 before GET rev 4 opened mismatched doc_id');
  }
  onCloseFn();

  // Intermediate sync (rev 5) lacking requested doc or reply textarea must NOT discard pendingDocIdx / pendingFocusReply before GET (rev 6) arrives
  const footPart = parts['.z-evo-foot-wrap'];
  let focusHits = 0;
  footPart.querySelector = sel => (sel === '[data-dec-input]' && footPart.innerHTML.includes('<textarea')) ? { value: '', focus() { focusHits++; } } : null;
  for (const [kind, testId] of [['missing_doc', 13], ['unreadable_doc', 14], ['focus_reply', 15]]) {
    const base13 = { ...freshDocDec, id: testId };
    const stale13 = { ...staleDocDec, id: testId, lineage: base13.lineage };
    sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [base13], recent_decisions: [] });
    const pSeed = evo.open(testId, sandbox.window.HiveHost);
    pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => base13 });
    await pSeed;
    listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
    onCloseFn();
    sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [stale13], recent_decisions: [] });
    focusHits = 0;
    const beforeCalls = fetchCalls.length;
    const pOpenKind = evo.open(testId, sandbox.window.HiveHost, kind === 'focus_reply' ? { focusReply: true } : { docIdx: 0 });
    const detailP = pending[pending.length - 1];
    if (kind === 'focus_reply') {
      evo.sync({ open_decisions: [], recent_decisions: [{ ...base13, revision: 5, status: 'revised' }] });
    } else {
      const docs5 = kind === 'missing_doc' ? [] : [{ ...base13.lineage.docs[0], readable: false, doc_id: '' }];
      evo.sync({ open_decisions: [{ ...base13, revision: 5, lineage: { ...base13.lineage, docs: docs5 } }], recent_decisions: [] });
    }
    detailP.resolve({ ok: true, status: 200, json: async () => ({ ...base13, revision: 6, proposal_rev: kind === 'focus_reply' ? 3 : 2, status: 'open' }) });
    await pOpenKind;
    if (kind === 'focus_reply') {
      if (focusHits !== 1) throw new Error('intermediate sync dropped pendingFocusReply before GET rev 6: ' + focusHits);
    } else {
      const docCount = fetchCalls.slice(beforeCalls).filter(f => f.url === `/api/decision/doc?id=${testId}&idx=0`).length;
      if (docCount !== 1) throw new Error(`intermediate sync (${kind}) dropped pendingDocIdx before GET rev 6: ` + docCount);
    }
    onCloseFn();
  }
  // Failed or rejected-stale initial GET must keep pending actions until the first valid sync arrives (and finalize on that sync)
  for (const [failMode, kind, testId] of [['network_err', 'doc', 16], ['network_err', 'focus_reply', 17], ['stale_get', 'doc', 18], ['stale_get', 'focus_reply', 19]]) {
    const baseRec = { ...freshDocDec, id: testId };
    const staleRec = { ...staleDocDec, id: testId, lineage: baseRec.lineage };
    sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [baseRec], recent_decisions: [] });
    const pSeedR = evo.open(testId, sandbox.window.HiveHost);
    pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => baseRec });
    await pSeedR;
    listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
    onCloseFn();
    sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [staleRec], recent_decisions: [] });
    focusHits = 0;
    const beforeRecCalls = fetchCalls.length;
    const pRecover = evo.open(testId, sandbox.window.HiveHost, kind === 'focus_reply' ? { focusReply: true } : { docIdx: 0 });
    const detailRec = pending[pending.length - 1];
    if (failMode === 'network_err') detailRec.reject(new Error('temporary network failure'));
    else detailRec.resolve({ ok: true, status: 200, json: async () => staleRec });
    await pRecover;
    if (evo.activeDecision(testId)) throw new Error(`expected empty session.dec after ${failMode}`);
    evo.sync({ open_decisions: [{ ...baseRec, revision: 5 }], recent_decisions: [] });
    if (kind === 'focus_reply') {
      if (focusHits !== 1) throw new Error(`${failMode} lost pendingFocusReply before first valid sync: ` + focusHits);
    } else {
      const docCount = fetchCalls.slice(beforeRecCalls).filter(f => f.url === `/api/decision/doc?id=${testId}&idx=0`).length;
      if (docCount !== 1) throw new Error(`${failMode} lost pendingDocIdx before first valid sync: ` + docCount);
    }
    onCloseFn();
  }
  // Once detail GET has settled and the first valid sync lacks the doc/textarea, a later sync must NOT late-trigger pending actions
  {
    const baseFin = { ...freshDocDec, id: 20 };
    const staleFin = { ...staleDocDec, id: 20, lineage: baseFin.lineage };
    sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [baseFin], recent_decisions: [] });
    const pSeed20 = evo.open(20, sandbox.window.HiveHost);
    pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => baseFin });
    await pSeed20;
    listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
    onCloseFn();
    sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [staleFin], recent_decisions: [] });
    const before20 = fetchCalls.length;
    const pFin = evo.open(20, sandbox.window.HiveHost, { docIdx: 0 });
    pending[pending.length - 1].reject(new Error('temporary network failure'));
    await pFin;
    evo.sync({ open_decisions: [{ ...baseFin, revision: 4, lineage: { ...baseFin.lineage, docs: [] } }], recent_decisions: [] });
    evo.sync({ open_decisions: [{ ...baseFin, revision: 5 }], recent_decisions: [] });
    if (fetchCalls.slice(before20).some(f => f.url.startsWith('/api/decision/doc'))) {
      throw new Error('pendingDocIdx survived past first valid sync after settled GET');
    }
    onCloseFn();

    const baseFinFocus = { ...freshDocDec, id: 21 };
    const staleFinFocus = { ...staleDocDec, id: 21, lineage: baseFinFocus.lineage };
    sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [baseFinFocus], recent_decisions: [] });
    const pSeed21 = evo.open(21, sandbox.window.HiveHost);
    pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => baseFinFocus });
    await pSeed21;
    listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-opt]' ? { dataset: { evoOpt: 'B', evoOptTitle: 'Keep pods' } } : null }, preventDefault() {} });
    onCloseFn();
    sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [staleFinFocus], recent_decisions: [] });
    focusHits = 0;
    const pFinFocus = evo.open(21, sandbox.window.HiveHost, { focusReply: true });
    pending[pending.length - 1].reject(new Error('temporary network failure'));
    await pFinFocus;
    evo.sync({ open_decisions: [], recent_decisions: [{ ...baseFinFocus, revision: 5, status: 'revised' }] });
    evo.sync({ open_decisions: [{ ...baseFinFocus, revision: 6, proposal_rev: 3, status: 'open' }], recent_decisions: [] });
    if (focusHits !== 0) {
      throw new Error('pendingFocusReply survived past first valid sync after settled GET: ' + focusHits);
    }
    onCloseFn();
  }
  footPart.querySelector = () => null;

  // Cross-repo doc_id mismatch (same idx, display_path, label, and proposal_rev) is rejected without rendering stale doc
  const decDocId = { ...dec, id: 8, revision: 1, proposal_rev: 1, lineage: { ...dec.lineage, docs: [{ idx: 0, doc_id: 'tok-repo-2', label: 'plan.md', display_path: 'docs/plan.md', readable: true }] } };
  sandbox.window.HiveHost.getHiveData = () => ({ open_decisions: [decDocId], recent_decisions: [] });
  const pDocTok = evo.open(8, sandbox.window.HiveHost);
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => decDocId });
  await pDocTok;
  listeners[listeners.length - 2].fn({ target: { closest: sel => sel === '[data-evo-doc]' ? { dataset: { evoDoc: '0' } } : null }, preventDefault() {} });
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => ({ decision_id: 8, idx: 0, doc_id: 'tok-repo-1', label: 'plan.md', display_path: 'docs/plan.md', content: 'OLD REPO DOC', truncated: false, bytes: 12 }) });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  if (parts['.z-evo-body'].innerHTML.includes('OLD REPO DOC')) throw new Error('cross-repo doc_id mismatch rendered old repo doc');
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => decDocId });
  await new Promise(r => setImmediate(r));
  onCloseFn();

  // Verify legacy preamble renders cleanly
  const pPre2 = evo.open(99, sandbox.window.HiveHost);
  pending[pending.length - 1].resolve({ ok: true, status: 200, json: async () => preambleDec });
  await pPre2;
  if (!parts['.z-evo-body'].innerHTML.includes('Constraint: zero downtime required.')) {
    throw new Error('legacy options_md preamble was discarded');
  }
  onCloseFn();
  console.log('OK');
})().catch(e => { console.error(e); process.exit(1); });
"""
        p = subprocess.run([node, "-e", script, str(HERE / "ui" / "hive_panels.js"), str(HERE / "ui" / "hive_evolution.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "OK")

    def test_hive_report_gate_quiet_when_waiting_on_overmind(self):
        conn = gj.db()
        real_now = gj.now
        clock = [1000.0]

        def tick(delta=10.0):
            clock[0] += delta
            return clock[0]

        gj.now = lambda: clock[0]
        try:
            gj.hive_swarm_create(conn, "parked", goal="test quiet gate", repo_root=str(self.repo))

            def gate():
                return gj.hive_status_data(conn, swarm_ref="parked")["swarms"][0]["report_gate"]

            # 1. Active drone working -> never skipped even with an open decision
            t_work = gj.hive_task_create(conn, "parked", "Active slice", status="in_progress", harness="gemini")
            tick()
            d1 = gj.hive_decision_open(conn, "parked", "Pick strategy", "Need Overmind call.")
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:parked", "Working on slice + decision #1", swarm_ref="parked")
            g = gate()
            self.assertFalse(g["waiting_on_overmind"])
            self.assertFalse(g["skip_hourly"])
            self.assertFalse(g["skip_meta"])

            # 2. Drone finishes -> parked on unanswered open decision; one catch-up report allowed, then BOTH hourly & meta_2h skipped
            tick()
            gj.hive_task_update(conn, t_work["id"], status="done", result_summary="finished")
            g = gate()
            self.assertTrue(g["waiting_on_overmind"])
            self.assertTrue(g["changed_since_last_report"])
            self.assertFalse(g["skip_hourly"])
            self.assertFalse(g["skip_meta"])

            tick()
            gj.hive_report_post(conn, "hourly", "overlord:parked", "Parked waiting on decision #1", swarm_ref="parked")
            g = gate()
            self.assertTrue(g["waiting_on_overmind"])
            self.assertFalse(g["changed_since_last_report"])
            self.assertTrue(g["skip_hourly"])
            self.assertTrue(g["skip_meta"])

            # Queen patrol does NOT un-skip or count as Overlord activity
            tick()
            gj.hive_report_post(conn, "queen_patrol", "queen", "All clear", swarm_ref="parked")
            g = gate()
            self.assertTrue(g["skip_hourly"])
            self.assertTrue(g["skip_meta"])

            # 3. Overmind replies via Discuss -> ball returns to Overlord, so waiting_on_overmind flips False immediately
            tick()
            gj.hive_decision_reply(conn, d1["id"], "discussing", reply="Can we check option B?")
            g = gate()
            self.assertFalse(g["waiting_on_overmind"])
            self.assertFalse(g["skip_hourly"])
            self.assertFalse(g["skip_meta"])

            # Overlord answers in thread -> ball back to Overmind, needs 1 report, then quiet again
            tick()
            gj.hive_decision_update(conn, d1["id"], comment="Checked option B; ready for your call.")
            g = gate()
            self.assertTrue(g["waiting_on_overmind"])
            self.assertTrue(g["changed_since_last_report"])
            self.assertFalse(g["skip_hourly"])
            self.assertFalse(g["skip_meta"])

            tick()
            gj.hive_report_post(conn, "meta_2h", "overlord:parked", "Answered option B, waiting", swarm_ref="parked")
            g = gate()
            self.assertTrue(g["waiting_on_overmind"])
            self.assertTrue(g["skip_hourly"])
            self.assertTrue(g["skip_meta"])

            # Substantive decision_update without comment still advances updated_at -> un-skips for one update
            tick()
            cur_rev = conn.execute("SELECT revision FROM hive_decisions WHERE id = ?", (d1["id"],)).fetchone()[0]
            gj.hive_decision_update(conn, d1["id"], summary="Clarified scope", expected_revision=cur_rev)
            g = gate()
            self.assertTrue(g["waiting_on_overmind"])
            self.assertTrue(g["changed_since_last_report"])
            self.assertFalse(g["skip_hourly"])
            self.assertFalse(g["skip_meta"])

            tick()
            gj.hive_report_post(conn, "hourly", "overlord:parked", "Clarified decision #1", swarm_ref="parked")
            self.assertTrue(gate()["skip_hourly"])

            # 4. Decision approved + PR parked at human merge gate -> quiet after reporting; routine synced_at bump does NOT un-skip
            tick()
            cur_prop = conn.execute("SELECT proposal_rev FROM hive_decisions WHERE id = ?", (d1["id"],)).fetchone()[0]
            gj.hive_decision_reply(conn, d1["id"], "approved", reply="Ship it", expected_proposal_rev=cur_prop)
            eid = conn.execute(
                "INSERT INTO efforts(title, status, stage, stage_at, created_at, updated_at) "
                "VALUES ('PR slice', 'review', 'human', ?, ?, ?)",
                (clock[0], clock[0], clock[0]),
            ).lastrowid
            t_pr = gj.hive_task_create(conn, "parked", "Merge gate PR", status="pr_open", harness="codex")
            conn.execute("UPDATE hive_tasks SET effort_id = ?, updated_at = ? WHERE id = ?", (eid, clock[0], t_pr["id"]))
            conn.execute(
                "INSERT INTO prs(url, effort_id, repo, number, title, state, draft, review, checks, mergeable, pr_updated_at, synced_at, auto_merge, closed_at) "
                "VALUES ('https://github.com/o/r/pull/42', ?, 'o/r', 42, 'PR 42', 'OPEN', 0, 'REVIEW_REQUIRED', 'pass', 'MERGEABLE', ?, ?, '', 0)",
                (eid, clock[0], clock[0]),
            )
            conn.commit()
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:parked", "PR #42 waiting at human merge gate", swarm_ref="parked")
            self.assertTrue(gate()["waiting_on_overmind"])
            self.assertTrue(gate()["skip_hourly"])
            self.assertTrue(gate()["skip_meta"])

            # Routine gj sync updates synced_at only -> still skipped
            tick()
            conn.execute("UPDATE prs SET synced_at = ? WHERE number = 42", (clock[0],))
            conn.commit()
            self.assertTrue(gate()["skip_hourly"])
            self.assertTrue(gate()["skip_meta"])

            # Real GitHub PR update (pr_updated_at advances) -> un-skips for one report
            tick()
            conn.execute("UPDATE prs SET pr_updated_at = ? WHERE number = 42", (clock[0],))
            conn.commit()
            self.assertFalse(gate()["skip_hourly"])
            self.assertFalse(gate()["skip_meta"])

            tick()
            gj.hive_report_post(conn, "hourly", "overlord:parked", "Noted PR #42 update", swarm_ref="parked")
            self.assertTrue(gate()["skip_hourly"])

            # PR failing CI or still in codex stage -> NOT waiting on Overmind
            conn.execute("UPDATE prs SET checks = 'fail' WHERE number = 42")
            conn.commit()
            self.assertFalse(gate()["waiting_on_overmind"])
            self.assertFalse(gate()["skip_hourly"])
            conn.execute("UPDATE prs SET checks = 'pass' WHERE number = 42")
            conn.execute("UPDATE efforts SET stage = 'codex' WHERE id = ?", (eid,))
            conn.commit()
            self.assertFalse(gate()["waiting_on_overmind"])
            conn.execute("UPDATE efforts SET stage = 'human' WHERE id = ?", (eid,))
            conn.commit()
            self.assertTrue(gate()["waiting_on_overmind"])

            # Queued task without blocking decision -> NOT waiting on Overmind
            t_q = gj.hive_task_create(conn, "parked", "Next queued slice", status="queued", harness="claude")
            self.assertFalse(gate()["waiting_on_overmind"])
            gj.hive_task_update(conn, t_q["id"], status="done")

            # Non-active swarm always skips hourly & meta; reactivating or editing goal wakes reporting
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:parked", "All set on PR #42", swarm_ref="parked")
            self.assertTrue(gate()["skip_hourly"])
            tick()
            gj.hive_swarm_create(conn, "parked", status="done")
            g = gate()
            self.assertTrue(g["skip_hourly"])
            self.assertTrue(g["skip_meta"])
            tick()
            gj.hive_swarm_create(conn, "parked", status="active", goal="Updated objective")
            g = gate()
            self.assertTrue(g["waiting_on_overmind"])
            self.assertTrue(g["changed_since_last_report"])
            self.assertFalse(g["skip_hourly"])
            self.assertFalse(g["skip_meta"])

            # 5. Isolated escalation swarm: pauses solely on overmind escalation and resumes once resolved
            gj.hive_swarm_create(conn, "esc-only", goal="escalation test", repo_root=str(self.repo))
            tick()
            sig_om = gj.hive_signal_post(conn, "esc-only", "overlord", "overmind", "ESCALATE", "Need prod creds")
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:esc-only", "Waiting on prod creds", swarm_ref="esc-only")
            g_esc = gj.hive_status_data(conn, swarm_ref="esc-only")["swarms"][0]["report_gate"]
            self.assertTrue(g_esc["waiting_on_overmind"])
            self.assertTrue(g_esc["skip_hourly"])
            self.assertTrue(g_esc["skip_meta"])
            self.assertIn("1 overmind escalation", g_esc["reason"])
            # Overlord-bound signal breaks quiet mode; resolving restores it; resolving overmind escalation resumes
            tick()
            sig_ol = gj.hive_signal_post(conn, "esc-only", "drone-1", "overlord", "BLOCKED", "Flaky test")
            self.assertFalse(gj.hive_status_data(conn, swarm_ref="esc-only")["swarms"][0]["report_gate"]["waiting_on_overmind"])
            tick()
            gj.hive_signal_resolve(conn, sig_ol["id"], "handled")
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:esc-only", "Cleared flake; still waiting on creds", swarm_ref="esc-only")
            self.assertTrue(gj.hive_status_data(conn, swarm_ref="esc-only")["swarms"][0]["report_gate"]["skip_hourly"])
            tick()
            gj.hive_signal_resolve(conn, sig_om["id"], "creds added")
            g_esc_after = gj.hive_status_data(conn, swarm_ref="esc-only")["swarms"][0]["report_gate"]
            self.assertFalse(g_esc_after["waiting_on_overmind"])
            self.assertFalse(g_esc_after["skip_hourly"])
            self.assertFalse(g_esc_after["skip_meta"])

            # 6. Task blocked solely on a linked unanswered decision pauses cleanly; unrelated runnable queued task does NOT
            gj.hive_swarm_create(conn, "dec-blk", goal="blocked decision test", repo_root=str(self.repo))
            tick()
            t_blk = gj.hive_task_create(conn, "dec-blk", "Needs design signoff", status="blocked", harness="codex")
            d_blk = gj.hive_decision_open(conn, "dec-blk", "Approve schema", "Schema choice", task_id=t_blk["id"])
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:dec-blk", "Blocked on schema decision", swarm_ref="dec-blk")
            g_blk = gj.hive_status_data(conn, swarm_ref="dec-blk")["swarms"][0]["report_gate"]
            self.assertTrue(g_blk["waiting_on_overmind"])
            self.assertTrue(g_blk["skip_hourly"])
            self.assertTrue(g_blk["skip_meta"])
            # Adding an unrelated runnable queued task keeps reporting active
            tick()
            t_run = gj.hive_task_create(conn, "dec-blk", "Independent slice", status="queued", harness="claude")
            g_run = gj.hive_status_data(conn, swarm_ref="dec-blk")["swarms"][0]["report_gate"]
            self.assertFalse(g_run["waiting_on_overmind"])
            self.assertFalse(g_run["skip_hourly"])
            # Linking that queued task to an unanswered overmind escalation lets the swarm park
            tick()
            gj.hive_signal_post(conn, "dec-blk", "overlord", "overmind", "ESCALATE", "Need API key for slice", task_id=t_run["id"])
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:dec-blk", "Both slices waiting on Overmind", swarm_ref="dec-blk")
            g_both = gj.hive_status_data(conn, swarm_ref="dec-blk")["swarms"][0]["report_gate"]
            self.assertTrue(g_both["waiting_on_overmind"])
            self.assertTrue(g_both["skip_hourly"])
            # Unlinked blocked task still wakes Overlord
            tick()
            gj.hive_task_create(conn, "dec-blk", "Crashed drone", status="blocked", harness="codex")
            self.assertFalse(gj.hive_status_data(conn, swarm_ref="dec-blk")["swarms"][0]["report_gate"]["waiting_on_overmind"])

            # 7. PR gate validation: unsynced PR (state='') never silences; approved PR never masks codex PR; counts actual PRs
            gj.hive_swarm_create(conn, "pr-gate", goal="pr gate test", repo_root=str(self.repo))
            tick()
            e_pg = conn.execute(
                "INSERT INTO efforts(title, status, stage, stage_at, created_at, updated_at) "
                "VALUES ('Multi PR', 'review', 'human', ?, ?, ?)",
                (clock[0], clock[0], clock[0]),
            ).lastrowid
            t_pg = gj.hive_task_create(conn, "pr-gate", "Two PR slice", status="pr_open", harness="codex")
            conn.execute("UPDATE hive_tasks SET effort_id = ?, updated_at = ? WHERE id = ?", (e_pg, clock[0], t_pg["id"]))
            u1 = gj.add_pr(conn, e_pg, "https://github.com/o/r/pull/101")
            conn.commit()
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:pr-gate", "Opened PR 101", swarm_ref="pr-gate")
            # state='' (unsynced) -> NOT parked at human merge gate
            self.assertFalse(gj.hive_status_data(conn, swarm_ref="pr-gate")["swarms"][0]["report_gate"]["waiting_on_overmind"])
            # Two PRs under stage='codex': #101 APPROVED, #102 REVIEW_REQUIRED -> #101 must NOT mask #102
            u2 = gj.add_pr(conn, e_pg, "https://github.com/o/r/pull/102")
            conn.execute("UPDATE efforts SET stage = 'codex' WHERE id = ?", (e_pg,))
            conn.execute("UPDATE prs SET state='OPEN', draft=0, review='APPROVED', checks='pass', mergeable='MERGEABLE', pr_updated_at=? WHERE url=?", (clock[0], u1))
            conn.execute("UPDATE prs SET state='OPEN', draft=0, review='REVIEW_REQUIRED', checks='pass', mergeable='MERGEABLE', pr_updated_at=? WHERE url=?", (clock[0], u2))
            conn.commit()
            self.assertFalse(gj.hive_status_data(conn, swarm_ref="pr-gate")["swarms"][0]["report_gate"]["waiting_on_overmind"])
            # Both at stage='human' -> parked, and reason reports 2 PRs (not 1 task)
            conn.execute("UPDATE efforts SET stage = 'human' WHERE id = ?", (e_pg,))
            conn.commit()
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:pr-gate", "2 PRs ready", swarm_ref="pr-gate")
            g_pg = gj.hive_status_data(conn, swarm_ref="pr-gate")["swarms"][0]["report_gate"]
            self.assertTrue(g_pg["waiting_on_overmind"])
            self.assertTrue(g_pg["skip_hourly"])
            self.assertIn("2 PRs at merge gate", g_pg["reason"])

            # 8. sync_prs() CI recovery without GitHub updatedAt bump logs pr_sync event and wakes report_gate
            real_fetch_pr = gj.fetch_pr
            fixed_gh_updated = "1970-01-01T00:01:00Z"
            try:
                conn.execute("UPDATE prs SET checks='fail', pr_updated_at=? WHERE url=?", (gj.parse_ts(fixed_gh_updated), u1))
                conn.commit()
                tick()
                gj.hive_report_post(conn, "hourly", "overlord:pr-gate", "CI failing on 101", swarm_ref="pr-gate")
                tick()
                gj.fetch_pr = lambda url: (url, {
                    "title": "PR 101", "state": "OPEN", "isDraft": False, "reviewDecision": "REVIEW_REQUIRED",
                    "mergeable": "MERGEABLE", "autoMergeRequest": None, "updatedAt": fixed_gh_updated, "closedAt": None,
                    "statusCheckRollup": [{"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                })
                gj.sync_prs(conn, [u1])
                g_rec = gj.hive_status_data(conn, swarm_ref="pr-gate")["swarms"][0]["report_gate"]
                self.assertTrue(g_rec["waiting_on_overmind"])
                self.assertTrue(g_rec["changed_since_last_report"])
                self.assertFalse(g_rec["skip_hourly"])
                # Posting report then re-syncing unchanged PR stays silent (no spurious pr_sync event)
                tick()
                gj.hive_report_post(conn, "hourly", "overlord:pr-gate", "CI recovered on 101", swarm_ref="pr-gate")
                self.assertTrue(gj.hive_status_data(conn, swarm_ref="pr-gate")["swarms"][0]["report_gate"]["skip_hourly"])
                tick()
                gj.sync_prs(conn, [u1])
                self.assertTrue(gj.hive_status_data(conn, swarm_ref="pr-gate")["swarms"][0]["report_gate"]["skip_hourly"])
            finally:
                gj.fetch_pr = real_fetch_pr

            # 9. Snapshot race: decision arriving between hive_status() and report_post(snapshot_at=..., activity_rev=...) is NOT marked reported
            gj.hive_swarm_create(conn, "snap-race", goal="snapshot race test", repo_root=str(self.repo))
            tick()
            gj.hive_decision_open(conn, "snap-race", "Decision A", "First question")
            tick()
            g_snap_a = gj.hive_status_data(conn, swarm_ref="snap-race")["swarms"][0]["report_gate"]
            snap_t = g_snap_a["snapshot_at"]
            snap_rev = g_snap_a["activity_rev"]
            # New decision arrives while Overlord is drafting its report
            tick()
            gj.hive_decision_open(conn, "snap-race", "Decision B", "Concurrent question")
            tick()
            rep = gj.hive_report_post(
                conn, "hourly", "overlord:snap-race", "Summary of A", swarm_ref="snap-race",
                snapshot_at=snap_t, activity_rev=snap_rev,
            )
            self.assertEqual(rep["snapshot_at"], snap_t)
            self.assertEqual(rep["activity_rev"], snap_rev)
            g_race = gj.hive_status_data(conn, swarm_ref="snap-race")["swarms"][0]["report_gate"]
            self.assertTrue(g_race["waiting_on_overmind"])
            self.assertTrue(g_race["changed_since_last_report"])
            self.assertFalse(g_race["skip_hourly"])
            self.assertFalse(g_race["skip_meta"])
            # Next report via MCP using fresh (snapshot_at, activity_rev) pair cleanly silences
            snap_t2 = g_race["snapshot_at"]
            snap_rev2 = g_race["activity_rev"]
            tick()
            mcp_txt, mcp_err = gj.mcp_call_tool("report_post", {
                "kind": "hourly", "author": "overlord:snap-race", "summary_md": "Summary of A + B",
                "swarm": "snap-race", "snapshot_at": snap_t2, "activity_rev": snap_rev2,
            })
            self.assertFalse(mcp_err, mcp_txt)
            self.assertEqual(json.loads(mcp_txt)["snapshot_at"], snap_t2)
            self.assertEqual(json.loads(mcp_txt)["activity_rev"], snap_rev2)
            # MCP schema documents only report_gate.snapshot_at (never hive_status.now)
            rep_schema = next(t for t in gj.MCP_TOOLS if t["name"] == "report_post")["inputSchema"]["properties"]
            self.assertIn("report_gate.snapshot_at", rep_schema["snapshot_at"]["description"])
            self.assertNotIn("hive_status.now", rep_schema["snapshot_at"]["description"])
            g_race2 = gj.hive_status_data(conn, swarm_ref="snap-race")["swarms"][0]["report_gate"]
            self.assertTrue(g_race2["skip_hourly"])
            self.assertTrue(g_race2["skip_meta"])
            # Invalid snapshot_at / activity_rev rejected (including 0)
            with self.assertRaises(ValueError):
                gj.hive_report_post(conn, "hourly", "overlord:snap-race", "Bad snap", swarm_ref="snap-race", snapshot_at=True)
            with self.assertRaises(ValueError):
                gj.hive_report_post(conn, "hourly", "overlord:snap-race", "Bad snap", swarm_ref="snap-race", snapshot_at=0)
            with self.assertRaises(ValueError):
                gj.hive_report_post(conn, "hourly", "overlord:snap-race", "Bad snap", swarm_ref="snap-race", snapshot_at=-1)
            with self.assertRaises(ValueError):
                gj.hive_report_post(conn, "hourly", "overlord:snap-race", "Bad rev", swarm_ref="snap-race", activity_rev=0)

            # 10. Commit-order race across two SQLite connections: decision timestamped BEFORE hive_status() but committed AFTER
            # is still detected via transactional activity_rev (and unchanged swarm re-registration does NOT bump updated_at/rev)
            import sqlite3
            import threading
            gj.hive_swarm_create(conn, "race2", goal="initial", repo_root=str(self.repo))
            tick()
            gj.hive_decision_open(conn, "race2", "Base Q", "Need input")
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:race2", "Reported base", swarm_ref="race2")
            self.assertTrue(gj.hive_status_data(conn, swarm_ref="race2")["swarms"][0]["report_gate"]["skip_hourly"])
            # Unchanged re-registration is a true no-op -> stays skipped
            tick()
            gj.hive_swarm_create(conn, "race2", goal="initial", repo_root=str(self.repo), status="active")
            self.assertTrue(gj.hive_status_data(conn, swarm_ref="race2")["swarms"][0]["report_gate"]["skip_hourly"])
            # Two-connection commit-order race: conn2 timestamps decision at t_early < snap_t, commits AFTER hive_status() snapshot
            t_early = clock[0] + 1.0
            snap_t_r2 = clock[0] + 10.0
            clock[0] = snap_t_r2
            g_before = gj.hive_status_data(conn, swarm_ref="race2")["swarms"][0]["report_gate"]
            conn2 = sqlite3.connect(str(gj.DB_PATH), timeout=10)
            conn2.row_factory = sqlite3.Row
            try:
                clock[0] = t_early
                gj.hive_decision_open(conn2, "race2", "Early-ts late-commit", "Arrived concurrently")
            finally:
                conn2.close()
            clock[0] = snap_t_r2 + 5.0
            gj.hive_report_post(
                conn, "hourly", "overlord:race2", "Report from before commit", swarm_ref="race2",
                snapshot_at=g_before["snapshot_at"], activity_rev=g_before["activity_rev"],
            )
            g_after_race = gj.hive_status_data(conn, swarm_ref="race2")["swarms"][0]["report_gate"]
            self.assertTrue(g_after_race["waiting_on_overmind"])
            self.assertTrue(g_after_race["changed_since_last_report"])
            self.assertFalse(g_after_race["skip_hourly"])
            self.assertFalse(g_after_race["skip_meta"])

            # 11. Unsynced PR alongside a human-gate PR on the same effort prevents silence;
            #     approved + auto_merge PR with review-gate ACTION_REQUIRED stays at human gate;
            #     sync_prs() detects title / pr_updated_at changes and serializes concurrent syncs without duplicate pr_sync events
            gj.hive_swarm_create(conn, "pr-edge", goal="pr edge", repo_root=str(self.repo))
            tick()
            e_pe = conn.execute(
                "INSERT INTO efforts(title, status, stage, stage_at, created_at, updated_at) "
                "VALUES ('PR edge', 'review', 'human', ?, ?, ?)",
                (clock[0], clock[0], clock[0]),
            ).lastrowid
            t_pe = gj.hive_task_create(conn, "pr-edge", "Edge PR task", status="pr_open", harness="codex")
            conn.execute("UPDATE hive_tasks SET effort_id = ?, updated_at = ? WHERE id = ?", (e_pe, clock[0], t_pe["id"]))
            u_ok = gj.add_pr(conn, e_pe, "https://github.com/o/r/pull/201")
            conn.execute(
                "UPDATE prs SET state='OPEN', draft=0, review='APPROVED', checks='pass', mergeable='MERGEABLE', "
                "auto_merge='SQUASH', review_gate_action_required=1, pr_updated_at=? WHERE url=?",
                (clock[0], u_ok),
            )
            conn.commit()
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:pr-edge", "Waiting on review-gate", swarm_ref="pr-edge")
            # Approved + auto_merge WITH review_gate_action_required=1 -> waits on Overmind AND counts in merge_gate_prs
            st_pe1 = gj.hive_status_data(conn, swarm_ref="pr-edge")
            g_pe1 = st_pe1["swarms"][0]["report_gate"]
            self.assertTrue(g_pe1["waiting_on_overmind"])
            self.assertTrue(g_pe1["skip_hourly"])
            self.assertEqual(st_pe1["summary"]["merge_gate_prs"], 1)
            # Adding a second unsynced PR (state='') on the same effort breaks silence immediately
            u_unsync = gj.add_pr(conn, e_pe, "https://github.com/o/r/pull/202")
            conn.commit()
            self.assertFalse(gj.hive_status_data(conn, swarm_ref="pr-edge")["swarms"][0]["report_gate"]["waiting_on_overmind"])
            conn.execute("DELETE FROM prs WHERE url = ?", (u_unsync,))
            conn.commit()
            # True title-only sync_prs() test: initialize identical metadata + check results first,
            # then change ONLY the title (with same updatedAt) and assert 1 pr_sync event + wake-up;
            # also verify concurrent sync_prs() stale response cannot overwrite a newer review_gate_action_required=1
            real_fetch_pr = gj.fetch_pr
            try:
                fixed_ts_str = "1970-01-01T00:01:00Z"
                base_payload = {
                    "title": "PR 201", "state": "OPEN", "isDraft": False, "reviewDecision": "APPROVED",
                    "mergeable": "MERGEABLE", "autoMergeRequest": {"mergeMethod": "SQUASH"},
                    "updatedAt": fixed_ts_str, "closedAt": None,
                    "statusCheckRollup": [
                        {"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"},
                        {"name": "review-gate", "status": "COMPLETED", "conclusion": "ACTION_REQUIRED"},
                    ],
                }
                gj.fetch_pr = lambda url: (url, dict(base_payload))
                gj.sync_prs(conn, [u_ok])
                tick()
                gj.hive_report_post(conn, "hourly", "overlord:pr-edge", "Synced baseline", swarm_ref="pr-edge")
                self.assertTrue(gj.hive_status_data(conn, swarm_ref="pr-edge")["swarms"][0]["report_gate"]["skip_hourly"])
                tick()
                bar = threading.Barrier(2)
                fetch_count = [0]
                fetch_lock = threading.Lock()

                def _fetch_title_only(url):
                    with fetch_lock:
                        fetch_count[0] += 1
                        n = fetch_count[0]
                    if n <= 2:
                        bar.wait(timeout=5)
                    return (url, dict(base_payload, title="Renamed PR 201"))

                gj.fetch_pr = _fetch_title_only
                errs = []

                def _worker():
                    c_w = sqlite3.connect(str(gj.DB_PATH), timeout=10)
                    c_w.row_factory = sqlite3.Row
                    try:
                        gj.sync_prs(c_w, [u_ok])
                    except Exception as ex:
                        errs.append(ex)
                    finally:
                        c_w.close()

                ev_before = conn.execute("SELECT COUNT(*) FROM events WHERE effort_id = ? AND kind = 'pr_sync'", (e_pe,)).fetchone()[0]
                t1 = threading.Thread(target=_worker)
                t2 = threading.Thread(target=_worker)
                t1.start(); t2.start()
                t1.join(timeout=10); t2.join(timeout=10)
                self.assertEqual(errs, [])
                ev_after = conn.execute("SELECT COUNT(*) FROM events WHERE effort_id = ? AND kind = 'pr_sync'", (e_pe,)).fetchone()[0]
                self.assertEqual(ev_after - ev_before, 1)
                self.assertFalse(gj.hive_status_data(conn, swarm_ref="pr-edge")["swarms"][0]["report_gate"]["skip_hourly"])

                # Concurrent stale sync_prs response (review_gate_ar=0) must NOT overwrite newer committed state (review_gate_ar=1)
                conn.execute("UPDATE prs SET review_gate_action_required = 0 WHERE url = ?", (u_ok,))
                conn.commit()
                ev_stale_started = threading.Event()
                ev_newer_committed = threading.Event()
                stale_calls = [0]

                def _fetch_racy(url):
                    with fetch_lock:
                        stale_calls[0] += 1
                        call_n = stale_calls[0]
                    if call_n == 1:
                        # Worker A gets stale payload (review-gate SUCCESS) and waits until Worker B commits ACTION_REQUIRED
                        ev_stale_started.set()
                        ev_newer_committed.wait(timeout=5)
                        return (url, dict(base_payload, title="Renamed PR 201", statusCheckRollup=[
                            {"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"},
                            {"name": "review-gate", "status": "COMPLETED", "conclusion": "SUCCESS"},
                        ]))
                    # Worker B (call 2) and Worker A's refetch on sync_ver mismatch (call 3) see fresh ACTION_REQUIRED
                    return (url, dict(base_payload, title="Renamed PR 201"))

                gj.fetch_pr = _fetch_racy

                def _worker_a():
                    c_a = sqlite3.connect(str(gj.DB_PATH), timeout=10)
                    c_a.row_factory = sqlite3.Row
                    try:
                        gj.sync_prs(c_a, [u_ok])
                    except Exception as ex:
                        errs.append(ex)
                    finally:
                        c_a.close()

                def _worker_b():
                    ev_stale_started.wait(timeout=5)
                    c_b = sqlite3.connect(str(gj.DB_PATH), timeout=10)
                    c_b.row_factory = sqlite3.Row
                    try:
                        gj.sync_prs(c_b, [u_ok])
                    except Exception as ex:
                        errs.append(ex)
                    finally:
                        c_b.close()
                        ev_newer_committed.set()

                ta = threading.Thread(target=_worker_a)
                tb = threading.Thread(target=_worker_b)
                ta.start(); tb.start()
                ta.join(timeout=10); tb.join(timeout=10)
                self.assertEqual(errs, [])
                rg_row = conn.execute("SELECT review_gate_action_required FROM prs WHERE url = ?", (u_ok,)).fetchone()
                self.assertEqual(rg_row["review_gate_action_required"], 1)
                self.assertGreaterEqual(stale_calls[0], 3)
            finally:
                gj.fetch_pr = real_fetch_pr

            # 12. ESCALATE addressed to queen does NOT classify its blocked task as waiting on Overmind
            gj.hive_swarm_create(conn, "queen-esc", goal="queen esc", repo_root=str(self.repo))
            tick()
            t_qblk = gj.hive_task_create(conn, "queen-esc", "Build broken", status="blocked", harness="codex")
            gj.hive_signal_post(conn, "queen-esc", "drone", "queen", "ESCALATE", "Fix CI image", task_id=t_qblk["id"])
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:queen-esc", "Escalated to queen", swarm_ref="queen-esc")
            g_qesc = gj.hive_status_data(conn, swarm_ref="queen-esc")["swarms"][0]["report_gate"]
            self.assertFalse(g_qesc["waiting_on_overmind"])
            self.assertFalse(g_qesc["skip_hourly"])

            # 13. Disjoint (snapshot_at, activity_rev) pairs across hourly & meta reports must NOT be merged into a fake covering pair;
            #     legacy snapshot_at=0 falls back to publication time cleanly
            gj.hive_swarm_create(conn, "pair-check", goal="pair", repo_root=str(self.repo))
            tick()
            gj.hive_decision_open(conn, "pair-check", "Q1", "ctx")
            sw_pc = gj.hive_get_swarm(conn, "pair-check")
            cur_r = int(sw_pc["activity_rev"])
            # Hourly covers rev=cur_r but old ts (clock[0]-100); meta covers new ts (clock[0]+100) but old rev (cur_r-1)
            conn.execute(
                "UPDATE hive_swarms SET last_report_at = ?, last_report_snapshot_at = ?, last_report_activity_rev = ?, "
                "last_meta_at = ?, last_meta_snapshot_at = ?, last_meta_activity_rev = ? WHERE id = ?",
                (clock[0] + 5, clock[0] - 100, cur_r, clock[0] + 5, clock[0] + 100, cur_r - 1, sw_pc["id"]),
            )
            conn.commit()
            g_pair = gj.hive_status_data(conn, swarm_ref="pair-check")["swarms"][0]["report_gate"]
            self.assertTrue(g_pair["waiting_on_overmind"])
            self.assertTrue(g_pair["changed_since_last_report"])
            self.assertFalse(g_pair["skip_hourly"])
            self.assertFalse(g_pair["skip_meta"])
            # Legacy snapshot_at=0 with NULL rev falls back to last_report_at + baseline rev 1;
            # bumping activity_rev (e.g. reassigning one of two parked PRs) immediately wakes it
            conn.execute(
                "UPDATE hive_swarms SET activity_rev = 1, last_report_at = ?, last_report_snapshot_at = 0, "
                "last_report_activity_rev = NULL, last_meta_at = 0, last_meta_snapshot_at = 0, "
                "last_meta_activity_rev = NULL WHERE id = ?",
                (clock[0] + 5, sw_pc["id"]),
            )
            conn.commit()
            g_leg = gj.hive_status_data(conn, swarm_ref="pair-check")["swarms"][0]["report_gate"]
            self.assertFalse(g_leg["changed_since_last_report"])
            self.assertTrue(g_leg["skip_hourly"])
            # ensure_hive_schema backfills legacy NULL report rev to baseline 1, and rev bump wakes reporting
            gj.ensure_hive_schema(conn)
            self.assertEqual(gj.hive_get_swarm(conn, "pair-check")["last_report_activity_rev"], 1)
            conn.execute("UPDATE hive_swarms SET activity_rev = 2 WHERE id = ?", (sw_pc["id"],))
            conn.commit()
            g_leg_bump = gj.hive_status_data(conn, swarm_ref="pair-check")["swarms"][0]["report_gate"]
            self.assertTrue(g_leg_bump["changed_since_last_report"])
            self.assertFalse(g_leg_bump["skip_hourly"])

            # 14. Reassigning a PR via add_pr wakes BOTH original and destination swarms; failed drone rollback bumps activity_rev
            gj.hive_swarm_create(conn, "sw-src", goal="src", repo_root=str(self.repo))
            gj.hive_swarm_create(conn, "sw-dst", goal="dst", repo_root=str(self.repo))
            tick()
            e_src = conn.execute(
                "INSERT INTO efforts(title, status, stage, stage_at, created_at, updated_at) "
                "VALUES ('Src', 'review', 'human', ?, ?, ?)", (clock[0], clock[0], clock[0]),
            ).lastrowid
            e_dst = conn.execute(
                "INSERT INTO efforts(title, status, stage, stage_at, created_at, updated_at) "
                "VALUES ('Dst', 'review', 'human', ?, ?, ?)", (clock[0], clock[0], clock[0]),
            ).lastrowid
            t_src = gj.hive_task_create(conn, "sw-src", "Src PR", status="pr_open", harness="codex")
            t_dst = gj.hive_task_create(conn, "sw-dst", "Dst PR", status="pr_open", harness="codex")
            conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_src, t_src["id"]))
            conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_dst, t_dst["id"]))
            u_move = gj.add_pr(conn, e_src, "https://github.com/o/r/pull/301")
            conn.execute("UPDATE prs SET state='OPEN', draft=0, review='REVIEW_REQUIRED', checks='pass', mergeable='MERGEABLE', pr_updated_at=? WHERE url=?", (clock[0], u_move))
            conn.commit()
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:sw-src", "Src waiting", swarm_ref="sw-src")
            src_rev_before = gj.hive_get_swarm(conn, "sw-src")["activity_rev"]
            dst_rev_before = gj.hive_get_swarm(conn, "sw-dst")["activity_rev"]
            gj.add_pr(conn, e_dst, u_move)
            conn.commit()
            self.assertGreater(gj.hive_get_swarm(conn, "sw-src")["activity_rev"], src_rev_before)
            self.assertGreater(gj.hive_get_swarm(conn, "sw-dst")["activity_rev"], dst_rev_before)

            # Deleting and recreating a PR resets sync_ver=0 (trigger advances to 1 on material update),
            # so matching sync_ver=1 proves new row_gen prevents a stale OPEN fetch from overwriting MERGED
            real_fetch_pr2 = gj.fetch_pr
            try:
                u_gen = gj.add_pr(conn, e_dst, "https://github.com/o/r/pull/302")
                conn.execute("UPDATE prs SET sync_ver = 1 WHERE url = ?", (u_gen,))
                conn.commit()
                ev_gen_started = threading.Event()
                ev_gen_recreated = threading.Event()
                gen_calls = [0]

                def _fetch_gen(url):
                    gen_calls[0] += 1
                    if gen_calls[0] == 1:
                        ev_gen_started.set()
                        ev_gen_recreated.wait(timeout=5)
                        return (url, {
                            "title": "Stale OPEN", "state": "OPEN", "isDraft": False, "reviewDecision": "REVIEW_REQUIRED",
                            "mergeable": "MERGEABLE", "autoMergeRequest": None,
                            "updatedAt": "1970-01-01T00:01:00Z", "closedAt": None, "statusCheckRollup": [],
                        })
                    return (url, {
                        "title": "Fresh MERGED", "state": "MERGED", "isDraft": False, "reviewDecision": "APPROVED",
                        "mergeable": "", "autoMergeRequest": None,
                        "updatedAt": "1970-01-01T00:02:00Z", "closedAt": "1970-01-01T00:02:00Z", "statusCheckRollup": [],
                    })

                gj.fetch_pr = _fetch_gen
                gen_errs = []

                def _gen_worker():
                    c_g = sqlite3.connect(str(gj.DB_PATH), timeout=10)
                    c_g.row_factory = sqlite3.Row
                    try:
                        gj.sync_prs(c_g, [u_gen])
                    except Exception as ex:
                        gen_errs.append(ex)
                    finally:
                        c_g.close()

                tg = threading.Thread(target=_gen_worker)
                tg.start()
                ev_gen_started.wait(timeout=5)
                conn.execute("DELETE FROM prs WHERE url = ?", (u_gen,))
                conn.commit()
                gj.add_pr(conn, e_dst, u_gen)
                conn.execute("UPDATE prs SET state='MERGED', sync_ver=0 WHERE url = ?", (u_gen,))
                conn.commit()
                ev_gen_recreated.set()
                tg.join(timeout=10)
                self.assertEqual(gen_errs, [])
                self.assertEqual(conn.execute("SELECT state FROM prs WHERE url = ?", (u_gen,)).fetchone()["state"], "MERGED")
                self.assertGreaterEqual(gen_calls[0], 2)
            finally:
                gj.fetch_pr = real_fetch_pr2

            # _rollback_reservation deleting a failed launch reservation bumps swarm activity_rev
            sw_rb = gj.hive_get_swarm(conn, "sw-src")
            rb_rev_before = sw_rb["activity_rev"]
            tok_rb = "tok-rb-1"
            tid_rb = conn.execute(
                "INSERT INTO hive_tasks(swarm_id, title, status, harness, launch_token, created_at, updated_at) "
                "VALUES (?, 'Failed launch', 'in_progress', 'codex', ?, ?, ?)",
                (sw_rb["id"], tok_rb, clock[0], clock[0]),
            ).lastrowid
            conn.commit()
            gj._rollback_reservation(conn, tid_rb, tok_rb, None, "spawn failed")
            self.assertGreater(gj.hive_get_swarm(conn, "sw-src")["activity_rev"], rb_rev_before)

            # 15. Deferred BEGIN read snapshot captures pre-read `now` (for legacy --since callers)
            #     and post-read `report_gate.snapshot_at` (no spurious re-report)
            gj.hive_swarm_create(conn, "pin-snap", goal="pin", repo_root=str(self.repo))
            real_tables_exist = gj.hive_tables_exist
            intervened = []
            intervene_ts = [0.0]

            def _intervene_once(c):
                if c is conn and not intervened:
                    intervened.append(True)
                    c_other = sqlite3.connect(str(gj.DB_PATH), timeout=10)
                    c_other.row_factory = sqlite3.Row
                    try:
                        intervene_ts[0] = tick()
                        gj.hive_decision_open(c_other, "pin-snap", "Arrived before first read", "ctx")
                    finally:
                        c_other.close()
                return real_tables_exist(c)

            gj.hive_tables_exist = _intervene_once
            try:
                st_pin = gj.hive_status_data(conn, swarm_ref="pin-snap")
            finally:
                gj.hive_tables_exist = real_tables_exist
            g_pin = st_pin["swarms"][0]["report_gate"]
            self.assertLess(st_pin["now"], intervene_ts[0])
            self.assertGreaterEqual(g_pin["snapshot_at"], intervene_ts[0])
            self.assertEqual(len(st_pin["open_decisions"]), 1)
            tick()
            gj.hive_report_post(
                conn, "hourly", "overlord:pin-snap", "Covered decision", swarm_ref="pin-snap",
                snapshot_at=g_pin["snapshot_at"], activity_rev=g_pin["activity_rev"],
            )
            g_pin_after = gj.hive_status_data(conn, swarm_ref="pin-snap")["swarms"][0]["report_gate"]
            self.assertFalse(g_pin_after["changed_since_last_report"])
            self.assertTrue(g_pin_after["skip_hourly"])

            # 16. swarm-wait --since-rev never misses concurrent commits, mixed-version writers,
            #     migrated legacy rows, or tasks restarted / decisions reopened before the next poll
            import contextlib
            import io
            gj.hive_swarm_create(conn, "wait-race", goal="wait cursor", repo_root=str(self.repo))
            d_wr = gj.hive_decision_open(conn, "wait-race", "Wait Q", "ctx")
            t_wr = gj.hive_task_create(conn, "wait-race", "Wait slice", status="in_progress", harness="gemini")
            ev_before_commit = threading.Event()
            ev_status_done = threading.Event()
            sig_errs = []
            real_imm_exit = gj._ImmediateTx.__exit__

            def _pause_before_commit(tx_self, exc_type, exc, tb):
                if getattr(tx_self.conn, "_pause_on_commit", False):
                    tx_self.conn._pause_on_commit = False
                    ev_before_commit.set()
                    ev_status_done.wait(timeout=5)
                return real_imm_exit(tx_self, exc_type, exc, tb)

            class _MarkConn(sqlite3.Connection):
                _pause_on_commit = False

            t_early_sig = tick()

            def _sig_writer():
                cw = sqlite3.connect(str(gj.DB_PATH), timeout=10, factory=_MarkConn)
                cw.row_factory = sqlite3.Row
                cw._pause_on_commit = True
                try:
                    gj.hive_signal_post(cw, "wait-race", "drone-1", "overlord", "BLOCKED", "early-ts late-commit")
                except Exception as ex:
                    sig_errs.append(ex)
                finally:
                    cw.close()

            gj._ImmediateTx.__exit__ = _pause_before_commit
            try:
                tw = threading.Thread(target=_sig_writer)
                tw.start()
                self.assertTrue(ev_before_commit.wait(timeout=5))
                # Advance clock past the uncommitted signal's created_at, then pin hive_status WAL snapshot
                tick(5.0)
                st_wr = gj.hive_status_data(conn, swarm_ref="wait-race")
                self.assertEqual(st_wr["open_signals"], [])
                self.assertGreater(st_wr["now"], t_early_sig)
                wait_rev = st_wr["swarms"][0]["activity_rev"]
                ev_status_done.set()
                tw.join(timeout=5)
            finally:
                gj._ImmediateTx.__exit__ = real_imm_exit
            self.assertEqual(sig_errs, [])

            # Committed signal has created_at < st_wr["now"], yet --since-rev catches it immediately
            out_wr = io.StringIO()
            with contextlib.redirect_stdout(out_wr):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "wait-race", "since": None, "since_rev": wait_rev, "timeout": -1, "interval": 0.01,
                })())
            self.assertIn("BLOCKED", out_wr.getvalue())
            self.assertIn("early-ts late-commit", out_wr.getvalue())

            # After fresh hive_status includes the signal, --since-rev does NOT double-wake
            st_wr2 = gj.hive_status_data(conn, swarm_ref="wait-race")
            self.assertEqual(len(st_wr2["open_signals"]), 1)
            wait_rev2 = st_wr2["swarms"][0]["activity_rev"]
            self.assertGreater(wait_rev2, wait_rev)
            with self.assertRaises(SystemExit) as sysex:
                with contextlib.redirect_stdout(io.StringIO()):
                    gj.cmd_swarm_wait(type("A", (), {
                        "swarm": "wait-race", "since": None, "since_rev": wait_rev2, "timeout": -1, "interval": 0.01,
                    })())
            self.assertEqual(sysex.exception.code, 2)

            # Agent comment alone does NOT wake as an Overmind reply
            gj.hive_decision_update(conn, d_wr["id"], comment="agent note")
            with self.assertRaises(SystemExit) as sysex2:
                with contextlib.redirect_stdout(io.StringIO()):
                    gj.cmd_swarm_wait(type("A", (), {
                        "swarm": "wait-race", "since": None, "since_rev": wait_rev2, "timeout": -1, "interval": 0.01,
                    })())
            self.assertEqual(sysex2.exception.code, 2)

            # Completing a task then IMMEDIATELY restarting it AND replying to a decision then IMMEDIATELY reopening it
            # before the next poll must STILL wake swarm-wait (and preserve the human reply text), without double-waking after
            gj.hive_task_update(conn, t_wr["id"], status="done", result_summary="shipped v1")
            gj.hive_task_update(conn, t_wr["id"], status="in_progress")
            gj.hive_decision_reply(conn, d_wr["id"], "revised", reply="clarify memory cap")
            cur_drev = conn.execute("SELECT revision FROM hive_decisions WHERE id = ?", (d_wr["id"],)).fetchone()[0]
            gj.hive_decision_update(conn, d_wr["id"], reopen=True, expected_revision=cur_drev)
            out_wr3 = io.StringIO()
            with contextlib.redirect_stdout(out_wr3):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "wait-race", "since": None, "since_rev": wait_rev2, "timeout": -1, "interval": 0.01,
                })())
            self.assertIn("Wait slice", out_wr3.getvalue())
            self.assertIn("clarify memory cap", out_wr3.getvalue())
            wait_rev3 = gj.hive_status_data(conn, swarm_ref="wait-race")["swarms"][0]["activity_rev"]
            with self.assertRaises(SystemExit) as sysex3:
                with contextlib.redirect_stdout(io.StringIO()):
                    gj.cmd_swarm_wait(type("A", (), {
                        "swarm": "wait-race", "since": None, "since_rev": wait_rev3, "timeout": -1, "interval": 0.01,
                    })())
            self.assertEqual(sysex3.exception.code, 2)

            # Mixed-version legacy writers omitting wait_seq/event_seq/decided_seq still trigger sequence assignment
            # (even under PRAGMA recursive_triggers = ON) and wake swarm-wait cleanly
            sw_wr = gj.hive_get_swarm(conn, "wait-race")
            t_leg = gj.hive_task_create(conn, "wait-race", "Legacy supervisor task", status="in_progress", harness="codex")
            d_leg = gj.hive_decision_open(conn, "wait-race", "Legacy serve dec", "ctx")
            rev_before_legacy = gj.hive_status_data(conn, swarm_ref="wait-race")["swarms"][0]["activity_rev"]
            c_leg = sqlite3.connect(str(gj.DB_PATH), timeout=10)
            c_leg.row_factory = sqlite3.Row
            try:
                c_leg.execute("PRAGMA recursive_triggers = ON")
                tick()
                c_leg.execute(
                    "INSERT INTO hive_signals(swarm_id, task_id, from_agent, to_agent, kind, body, created_at) "
                    "VALUES (?, ?, 'old-drone', 'overlord', 'DESIGN', 'legacy mcp signal', ?)",
                    (sw_wr["id"], t_leg["id"], clock[0]),
                )
                c_leg.execute(
                    "UPDATE hive_tasks SET status = 'done', result_summary = 'legacy done', finished_at = ?, updated_at = ? WHERE id = ?",
                    (clock[0], clock[0], t_leg["id"]),
                )
                c_leg.execute(
                    "UPDATE hive_decisions SET status = 'approved', overmind_reply = 'legacy serve approve', decided_at = ?, updated_at = ? WHERE id = ?",
                    (clock[0], clock[0], d_leg["id"]),
                )
                c_leg.commit()
            finally:
                c_leg.close()
            out_leg = io.StringIO()
            with contextlib.redirect_stdout(out_leg):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "wait-race", "since": None, "since_rev": rev_before_legacy, "timeout": -1, "interval": 0.01,
                })())
            self.assertIn("Legacy supervisor task", out_leg.getvalue())
            self.assertIn("legacy mcp signal", out_leg.getvalue())
            self.assertIn("legacy serve approve", out_leg.getvalue())
            # Protected Hive triggers cannot be dropped via gj sql and are excluded from custom schema
            drop_txt, drop_err = gj.mcp_call_tool("sql", {"query": "DROP TRIGGER trg_hive_signals_ins_seq"})
            self.assertTrue(drop_err, drop_txt)
            self.assertFalse(any(o["name"] in gj.HIVE_TRIGGER_NAMES for o in gj.sql_schema(conn)["custom"]))

            # Migration backfill populates zero sequence columns on existing completed tasks, unresolved signals,
            # and replied decisions so --since-rev 0 sees them while --since-rev <current> does not spuriously wake
            gj.hive_swarm_create(conn, "mig-seq", goal="migration backfill", repo_root=str(self.repo))
            sw_mig = gj.hive_get_swarm(conn, "mig-seq")
            for trg in gj.HIVE_TRIGGER_NAMES:
                conn.execute("DROP TRIGGER IF EXISTS %s" % trg)
            tick()
            conn.execute(
                "INSERT INTO hive_tasks(swarm_id, title, status, finished_at, created_at, updated_at, wait_seq) "
                "VALUES (?, 'Old done task', 'done', ?, ?, ?, 0)", (sw_mig["id"], clock[0], clock[0], clock[0]),
            )
            conn.execute(
                "INSERT INTO hive_tasks(swarm_id, title, status, finished_at, created_at, updated_at, wait_seq) "
                "VALUES (?, 'Old active task', 'in_progress', 0, ?, ?, 0)", (sw_mig["id"], clock[0], clock[0]),
            )
            conn.execute(
                "INSERT INTO hive_signals(swarm_id, from_agent, to_agent, kind, body, event_seq, created_at) "
                "VALUES (?, 'd1', 'overlord', 'BLOCKED', 'old open sig', 0, ?)", (sw_mig["id"], clock[0]),
            )
            conn.execute(
                "INSERT INTO hive_decisions(swarm_id, title, context_md, status, overmind_reply, decided_at, decided_seq, created_at) "
                "VALUES (?, 'Old replied dec', 'ctx', 'approved', 'old ok', ?, 0, ?)", (sw_mig["id"], clock[0], clock[0]),
            )
            conn.execute("UPDATE hive_swarms SET activity_rev = 7 WHERE id = ?", (sw_mig["id"],))
            conn.commit()
            gj.ensure_hive_schema(conn)
            self.assertEqual(conn.execute("SELECT wait_seq FROM hive_tasks WHERE title = 'Old done task'").fetchone()[0], 7)
            self.assertEqual(conn.execute("SELECT wait_seq FROM hive_tasks WHERE title = 'Old active task'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT event_seq FROM hive_signals WHERE body = 'old open sig'").fetchone()[0], 7)
            self.assertEqual(conn.execute("SELECT decided_seq FROM hive_decisions WHERE title = 'Old replied dec'").fetchone()[0], 7)
            out_mig0 = io.StringIO()
            with contextlib.redirect_stdout(out_mig0):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "mig-seq", "since": None, "since_rev": 0, "timeout": -1, "interval": 0.01,
                })())
            self.assertIn("Old done task", out_mig0.getvalue())
            self.assertNotIn("Old active task", out_mig0.getvalue())
            self.assertIn("old open sig", out_mig0.getvalue())
            self.assertIn("old ok", out_mig0.getvalue())
            with self.assertRaises(SystemExit) as sysex_mig:
                with contextlib.redirect_stdout(io.StringIO()):
                    gj.cmd_swarm_wait(type("A", (), {
                        "swarm": "mig-seq", "since": None, "since_rev": 7, "timeout": -1, "interval": 0.01,
                    })())
            self.assertEqual(sysex_mig.exception.code, 2)

            # Empty approval must NOT display an earlier human objection; reopening with --reply MUST advance decided_seq;
            # setting kill_reason metadata on a pr_open task must NOT prematurely wake swarm-wait
            gj.hive_swarm_create(conn, "edge-wait", goal="edge wait", repo_root=str(self.repo))
            d_emp = gj.hive_decision_open(conn, "edge-wait", "Empty approve test", "ctx")
            gj.hive_decision_reply(conn, d_emp["id"], "discussing", reply="Do not ship yet")
            rev_after_obj = gj.hive_status_data(conn, swarm_ref="edge-wait")["swarms"][0]["activity_rev"]
            gj.hive_decision_reply(conn, d_emp["id"], "approved", reply="")
            out_emp = io.StringIO()
            with contextlib.redirect_stdout(out_emp):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "edge-wait", "since": None, "since_rev": rev_after_obj, "timeout": -1, "interval": 0.01,
                })())
            self.assertIn("Empty approve test", out_emp.getvalue())
            self.assertNotIn("Do not ship yet", out_emp.getvalue())

            d_re = gj.hive_decision_open(conn, "edge-wait", "Reopen reply test", "ctx")
            gj.hive_decision_reply(conn, d_re["id"], "revised", reply="first note")
            rev_after_rev = gj.hive_status_data(conn, swarm_ref="edge-wait")["swarms"][0]["activity_rev"]
            gj.hive_decision_reply(conn, d_re["id"], "open", reply="reopening with fresh constraints")
            out_re = io.StringIO()
            with contextlib.redirect_stdout(out_re):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "edge-wait", "since": None, "since_rev": rev_after_rev, "timeout": -1, "interval": 0.01,
                })())
            self.assertIn("Reopen reply test", out_re.getvalue())
            self.assertIn("reopening with fresh constraints", out_re.getvalue())

            t_pr_meta = gj.hive_task_create(conn, "edge-wait", "PR open meta", status="pr_open", harness="codex")
            rev_pr_meta = gj.hive_status_data(conn, swarm_ref="edge-wait")["swarms"][0]["activity_rev"]
            conn.execute("UPDATE hive_tasks SET kill_reason = 'stopping', updated_at = ? WHERE id = ?", (tick(), t_pr_meta["id"]))
            conn.commit()
            with self.assertRaises(SystemExit) as sysex_meta:
                with contextlib.redirect_stdout(io.StringIO()):
                    gj.cmd_swarm_wait(type("A", (), {
                        "swarm": "edge-wait", "since": None, "since_rev": rev_pr_meta, "timeout": -1, "interval": 0.01,
                    })())
            self.assertEqual(sysex_meta.exception.code, 2)

            # 17. Final edge regressions:
            # (a) Reaping a dead supervisor on an already-done task updates wait_seq so --since-rev wakes
            t_dead_done = gj.hive_task_create(conn, "edge-wait", "Dead done sup", status="done", harness="codex")
            conn.execute("UPDATE hive_tasks SET pid = 999998, launch_token = 'tok-dead-done' WHERE id = ?", (t_dead_done["id"],))
            conn.commit()
            rev_before_reap = gj.hive_status_data(conn, swarm_ref="edge-wait")["swarms"][0]["activity_rev"]
            out_reap = io.StringIO()
            with contextlib.redirect_stdout(out_reap):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "edge-wait", "since": None, "since_rev": rev_before_reap, "timeout": -1, "interval": 0.01,
                })())
            self.assertIn("Dead done sup", out_reap.getvalue())

            # (b) Resolving an Overmind escalation wakes swarm-wait --since-rev and prints its resolution
            sig_om_res = gj.hive_signal_post(conn, "edge-wait", "overlord", "overmind", "ESCALATE", "Need secret")
            rev_before_res = gj.hive_status_data(conn, swarm_ref="edge-wait")["swarms"][0]["activity_rev"]
            gj.hive_signal_resolve(conn, sig_om_res["id"], "secret added to vault")
            out_sig_res = io.StringIO()
            with contextlib.redirect_stdout(out_sig_res):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "edge-wait", "since": None, "since_rev": rev_before_res, "timeout": -1, "interval": 0.01,
                })())
            self.assertIn("ESCALATE resolved", out_sig_res.getvalue())
            self.assertIn("secret added to vault", out_sig_res.getvalue())

            # (c) Blocked task with linked open decision AND failing linked PR does NOT suppress reports
            gj.hive_swarm_create(conn, "blk-pr", goal="blk pr", repo_root=str(self.repo))
            e_bp = conn.execute(
                "INSERT INTO efforts(title, status, stage, stage_at, created_at, updated_at) "
                "VALUES ('BP', 'review', 'human', ?, ?, ?)", (clock[0], clock[0], clock[0]),
            ).lastrowid
            t_bp = gj.hive_task_create(conn, "blk-pr", "Blocked with failing PR", status="blocked", harness="codex")
            conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_bp, t_bp["id"]))
            u_bp = gj.add_pr(conn, e_bp, "https://github.com/o/r/pull/401")
            conn.execute(
                "UPDATE prs SET state='OPEN', draft=0, review='REVIEW_REQUIRED', checks='fail', mergeable='MERGEABLE', pr_updated_at=? WHERE url=?",
                (clock[0], u_bp),
            )
            conn.commit()
            gj.hive_decision_open(conn, "blk-pr", "Schema Q", "ctx", task_id=t_bp["id"])
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:blk-pr", "Blocked", swarm_ref="blk-pr")
            self.assertFalse(gj.hive_status_data(conn, swarm_ref="blk-pr")["swarms"][0]["report_gate"]["waiting_on_overmind"])

            # (d) Legacy prs UPDATE without sync_ver increment still triggers sync_ver + swarm activity_rev bump;
            #     legacy undecided decision INSERT + proposal-only UPDATE bump activity_rev without advancing decided_seq;
            #     identical task_update retry is a true no-op (no activity_rev/updated_at bump)
            conn.execute("UPDATE prs SET checks='pass' WHERE url=?", (u_bp,))
            conn.commit()
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:blk-pr", "CI passed", swarm_ref="blk-pr")
            self.assertTrue(gj.hive_status_data(conn, swarm_ref="blk-pr")["swarms"][0]["report_gate"]["skip_hourly"])
            sv_before = conn.execute("SELECT sync_ver FROM prs WHERE url = ?", (u_bp,)).fetchone()[0]
            bp_rev_before = gj.hive_get_swarm(conn, "blk-pr")["activity_rev"]
            # Legacy writer commits MERGED without incrementing sync_ver
            conn.execute("UPDATE prs SET state = 'MERGED' WHERE url = ?", (u_bp,))
            conn.commit()
            self.assertEqual(conn.execute("SELECT sync_ver FROM prs WHERE url = ?", (u_bp,)).fetchone()[0], sv_before + 1)
            self.assertGreater(gj.hive_get_swarm(conn, "blk-pr")["activity_rev"], bp_rev_before)
            # Identical retry of hive_task_update does NOT advance activity_rev or updated_at
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:blk-pr", "Reported merge", swarm_ref="blk-pr")
            rev_noop = gj.hive_get_swarm(conn, "blk-pr")["activity_rev"]
            upd_noop = conn.execute("SELECT updated_at FROM hive_tasks WHERE id = ?", (t_bp["id"],)).fetchone()[0]
            tick()
            gj.hive_task_update(conn, t_bp["id"], status="blocked")
            self.assertEqual(gj.hive_get_swarm(conn, "blk-pr")["activity_rev"], rev_noop)
            self.assertEqual(conn.execute("SELECT updated_at FROM hive_tasks WHERE id = ?", (t_bp["id"],)).fetchone()[0], upd_noop)
            self.assertTrue(gj.hive_status_data(conn, swarm_ref="blk-pr")["swarms"][0]["report_gate"]["skip_hourly"])
            # Legacy undecided decision insert + proposal-only edit bump activity_rev (waking report_gate) without touching decided_seq
            sw_bp = gj.hive_get_swarm(conn, "blk-pr")
            rev_before_dec_ins = sw_bp["activity_rev"]
            d_raw_id = conn.execute(
                "INSERT INTO hive_decisions(swarm_id, title, context_md, status, created_at) "
                "VALUES (?, 'Legacy open dec', 'ctx', 'open', ?)", (sw_bp["id"], clock[0] - 50),
            ).lastrowid
            conn.commit()
            self.assertGreater(gj.hive_get_swarm(conn, "blk-pr")["activity_rev"], rev_before_dec_ins)
            self.assertEqual(conn.execute("SELECT decided_seq FROM hive_decisions WHERE id = ?", (d_raw_id,)).fetchone()[0], 0)
            self.assertFalse(gj.hive_status_data(conn, swarm_ref="blk-pr")["swarms"][0]["report_gate"]["skip_hourly"])
            tick()
            gj.hive_report_post(conn, "hourly", "overlord:blk-pr", "Reported legacy open dec", swarm_ref="blk-pr")
            rev_before_dec_upd = gj.hive_get_swarm(conn, "blk-pr")["activity_rev"]
            conn.execute("UPDATE hive_decisions SET summary = 'Updated legacy summary' WHERE id = ?", (d_raw_id,))
            conn.commit()
            self.assertGreater(gj.hive_get_swarm(conn, "blk-pr")["activity_rev"], rev_before_dec_upd)
            self.assertEqual(conn.execute("SELECT decided_seq FROM hive_decisions WHERE id = ?", (d_raw_id,)).fetchone()[0], 0)
            self.assertFalse(gj.hive_status_data(conn, swarm_ref="blk-pr")["swarms"][0]["report_gate"]["skip_hourly"])

            # (e) Legacy PR INSERT omitting row_gen gets a unique row_gen via trg_prs_ins_gen;
            #     outdated trigger SQL is replaced transactionally by ensure_hive_schema;
            #     mixed update containing unchanged status="done" still initializes finished_at once
            u_leg_pr = "https://github.com/o/r/pull/402"
            conn.execute("INSERT INTO prs(url, effort_id, repo, number) VALUES (?, ?, 'o/r', 402)", (u_leg_pr, e_bp))
            conn.commit()
            rg1 = conn.execute("SELECT row_gen FROM prs WHERE url = ?", (u_leg_pr,)).fetchone()[0]
            self.assertEqual(len(rg1), 32)
            conn.execute("DELETE FROM prs WHERE url = ?", (u_leg_pr,))
            conn.execute("INSERT INTO prs(url, effort_id, repo, number) VALUES (?, ?, 'o/r', 402)", (u_leg_pr, e_bp))
            conn.commit()
            rg2 = conn.execute("SELECT row_gen FROM prs WHERE url = ?", (u_leg_pr,)).fetchone()[0]
            self.assertEqual(len(rg2), 32)
            self.assertNotEqual(rg1, rg2)

            conn.execute("DROP TRIGGER trg_hive_tasks_upd_seq")
            conn.execute(
                "CREATE TRIGGER trg_hive_tasks_upd_seq AFTER UPDATE ON hive_tasks "
                "WHEN COALESCE(NEW.wait_seq, 0) = COALESCE(OLD.wait_seq, 0) AND NEW.status != OLD.status "
                "BEGIN UPDATE hive_swarms SET activity_rev = activity_rev + 1 WHERE id = NEW.swarm_id; END"
            )
            conn.commit()
            gj.ensure_hive_schema(conn)
            upgraded_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'trg_hive_tasks_upd_seq'"
            ).fetchone()[0]
            self.assertIn("OLD.pid IS NOT NULL AND NEW.pid IS NULL", upgraded_sql)

            t_done_init = gj.hive_task_create(conn, "blk-pr", "Pre-done", status="done", harness="gemini")
            self.assertEqual(t_done_init["finished_at"], 0)
            tick()
            upd_done = gj.hive_task_update(conn, t_done_init["id"], status="done", result_summary="finalized")
            self.assertGreater(upd_done["finished_at"], 0)

            # (f) Existing-row row_gen backfill preserves existing row_gen and sync_ver and stays stable across re-init;
            #     custom trigger colliding with a managed trigger name raises migration conflict without deleting it
            conn.execute("DROP TRIGGER trg_prs_ins_gen")
            conn.executemany(
                "INSERT INTO prs(url, effort_id, repo, number, row_gen, sync_ver) VALUES (?, ?, 'o/r', ?, ?, 7)",
                [
                    ("https://github.com/o/r/pull/410", e_bp, 410, ""),
                    ("https://github.com/o/r/pull/411", e_bp, 411, ""),
                    ("https://github.com/o/r/pull/412", e_bp, 412, "a" * 32),
                ],
            )
            conn.commit()
            gj._db_initialized.clear()
            c_reinit = gj.db()
            try:
                rows_bf = [
                    (r["row_gen"], r["sync_ver"])
                    for r in c_reinit.execute(
                        "SELECT row_gen, sync_ver FROM prs WHERE number IN (410, 411, 412) ORDER BY number"
                    )
                ]
                self.assertEqual(len({rg for rg, _ in rows_bf}), 3)
                self.assertTrue(all(len(rg) == 32 and sv == 7 for rg, sv in rows_bf))
                self.assertEqual(rows_bf[2][0], "a" * 32)
            finally:
                c_reinit.close()
            gj._db_initialized.clear()
            c_reinit2 = gj.db()
            try:
                rows_bf2 = [
                    (r["row_gen"], r["sync_ver"])
                    for r in c_reinit2.execute(
                        "SELECT row_gen, sync_ver FROM prs WHERE number IN (410, 411, 412) ORDER BY number"
                    )
                ]
                self.assertEqual(rows_bf2, rows_bf)
            finally:
                c_reinit2.close()

            conn.execute("DROP TRIGGER trg_prs_ins_gen")
            conn.execute("CREATE TABLE custom_user_t(id INTEGER)")
            conn.execute(
                "CREATE TRIGGER trg_prs_ins_gen AFTER INSERT ON custom_user_t "
                "BEGIN SELECT 1; END"
            )
            conn.commit()
            gj._db_initialized.clear()
            closed_on_err = [0]
            real_connect = sqlite3.connect

            class _TrackCloseConn(sqlite3.Connection):
                def close(self):
                    closed_on_err[0] += 1
                    return super().close()

            sqlite3.connect = lambda *a, **kw: real_connect(*a, factory=_TrackCloseConn, **kw)
            try:
                with self.assertRaises(RuntimeError) as rctx:
                    gj.db()
                self.assertIn("migration conflict", str(rctx.exception))
            finally:
                sqlite3.connect = real_connect
            self.assertEqual(closed_on_err[0], 1)
            still_custom = conn.execute(
                "SELECT tbl_name FROM sqlite_master WHERE type = 'trigger' AND name = 'trg_prs_ins_gen'"
            ).fetchone()
            self.assertIsNotNone(still_custom)
            self.assertEqual(still_custom["tbl_name"], "custom_user_t")
            conn.execute("DROP TRIGGER trg_prs_ins_gen")
            conn.execute("DROP TABLE custom_user_t")
            conn.commit()

            # Unicode lookalike table name (Kelvin sign U+212A) must NOT match ASCII hive_tasks
            kelvin_tbl = "hive_tas\u212as"
            conn.execute("DROP TRIGGER trg_hive_tasks_upd_seq")
            conn.execute('CREATE TABLE "%s"(id INTEGER)' % kelvin_tbl)
            conn.execute(
                'CREATE TRIGGER trg_hive_tasks_upd_seq AFTER INSERT ON "%s" BEGIN SELECT 1; END' % kelvin_tbl
            )
            conn.commit()
            with self.assertRaises(RuntimeError) as kctx:
                gj.ensure_hive_schema(conn)
            self.assertIn("migration conflict", str(kctx.exception))
            still_kelvin = conn.execute(
                "SELECT tbl_name FROM sqlite_master WHERE type = 'trigger' AND name = 'trg_hive_tasks_upd_seq'"
            ).fetchone()
            self.assertIsNotNone(still_kelvin)
            self.assertEqual(still_kelvin["tbl_name"], kelvin_tbl)
            conn.execute("DROP TRIGGER trg_hive_tasks_upd_seq")
            conn.execute('DROP TABLE "%s"' % kelvin_tbl)
            conn.commit()
            gj._db_initialized.clear()
            gj.db().close()
        finally:
            gj.now = real_now
            conn.close()

    def test_manual_ops_gates_lifecycle_blocking_ui_and_waits(self):
        import contextlib
        import io
        import sqlite3
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer

        conn = gj.db()
        self.addCleanup(conn.close)
        prev_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.repo,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", prev_roots)
        call = lambda name, arguments=None: gj.mcp_handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}})["result"]

        # Give self.repo a GitHub remote slug so PR matching is repo-scoped
        self._git(self.repo, "remote", "add", "origin", "https://github.com/wetstone-co/drydock.git")
        runbook = self.repo / "DATASETS.md"
        runbook.write_text("# Cutover\n\n```sql\nBEGIN;\nSELECT 1;\nCOMMIT;\n```\n", encoding="utf-8")

        sw = gj.hive_swarm_create(conn, "ops-sw", goal="Cutover live pipelines", repo_root=str(self.repo))
        sw_other = gj.hive_swarm_create(conn, "other-sw", goal="Other repo", repo_root=str(self.repo))

        # Seed linked PR #4123 in drydock and same-number PR #4123 in another repo (must NOT cross-badge)
        now_ts = time.time()
        e_dry = conn.execute(
            "INSERT INTO efforts(title, status, stage, repo, created_at, updated_at) "
            "VALUES ('Shapefiles cutover', 'review', 'human', 'wetstone-co/drydock', ?, ?)",
            (now_ts, now_ts),
        ).lastrowid
        gj.add_pr(conn, e_dry, "https://github.com/wetstone-co/drydock/pull/4123")
        conn.execute("UPDATE prs SET state = 'OPEN', checks = 'pass', draft = 0 WHERE effort_id = ?", (e_dry,))

        e_other = conn.execute(
            "INSERT INTO efforts(title, status, stage, repo, created_at, updated_at) "
            "VALUES ('Unrelated repo PR', 'review', 'human', 'other-org/other-repo', ?, ?)",
            (now_ts, now_ts),
        ).lastrowid
        gj.add_pr(conn, e_other, "https://github.com/other-org/other-repo/pull/4123")
        conn.execute("UPDATE prs SET state = 'OPEN', checks = 'pass', draft = 0 WHERE effort_id = ?", (e_other,))
        conn.commit()

        t_pr = gj.hive_task_create(conn, "ops-sw", "PR #4123 task", status="pr_open", harness="codex",
                                   assignee="drone-sf", worktree=str(self.repo), session_id="sid-sf")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_dry, t_pr["id"]))
        t_other = gj.hive_task_create(conn, "ops-sw", "Next wave task", status="queued", harness="codex",
                                      assignee="drone-next", session_id="sid-next")
        conn.commit()

        # 1. Drone opens a pre_merge Manual Ops Gate via MCP (defaults gate_scope='swarm')
        rev_before_open = gj.hive_status_data(conn, swarm_ref="ops-sw")["swarms"][0]["activity_rev"]
        res_open = call("ops_gate_open", {
            "swarm": "ops-sw",
            "title": "Run public.shapefile UNION ALL cutover before merging #4123",
            "summary": "Pause extract-schema and run the atomic lab_gis cutover before merging PR #4123.",
            "commands_md": "```sql\nBEGIN;\nALTER TABLE public.shapefile RENAME TO shapefile_legacy;\nCOMMIT;\n```",
            "verify_md": "Confirm `tileserver` returns HTTP 200 on shapefile layers.",
            "ops_timing": "pre_merge",
            "pr_number": 4123,
            "task_id": t_pr["id"],
            "source_refs": [{"kind": "doc", "label": "DATASETS.md", "ref": "DATASETS.md"}],
        })
        self.assertFalse(res_open["isError"], res_open)
        gate = json.loads(res_open["content"][0]["text"])
        self.assertEqual(gate["kind"], "ops")
        self.assertEqual(gate["gate_scope"], "swarm")
        self.assertEqual(gate["ops_timing"], "pre_merge")
        self.assertEqual(gate["ops_state"], "pending")
        self.assertEqual(gate["pr_number"], 4123)

        # 1b. Opening an ops gate wakes swarm-wait --since-rev immediately
        out_open = io.StringIO()
        with contextlib.redirect_stdout(out_open):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "ops-sw", "since": None, "since_rev": rev_before_open, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("ops gate #%d [opened" % gate["id"], out_open.getvalue())

        # 1c. macOS notification uses distinct Manual Ops Gate title
        sent = []
        seen_d, seen_s = set(), set()
        self.assertEqual(
            gj.hive_notify_once(conn, seen_d, seen_s, notify=lambda title, body: sent.append((title, body)) or True),
            1,
        )
        self.assertIn("Manual Ops Gate", sent[0][0])
        self.assertIn("PRE MERGE", sent[0][1])
        self.assertEqual(gj.hive_notify_once(conn, seen_d, seen_s, notify=lambda title, body: sent.append((title, body)) or True), 0)

        # 2. Scoped hard-blocking: swarm scope blocks spawn_drone, active task_create, task_update -> in_progress,
        #    and resuming OTHER tasks, while allowing queuing AND resuming the pre_merge gate's own PR task
        fake_cx = self._write_fake_bin("fake_ops_cx", """
import json, sys
print(json.dumps({"type": "thread.started", "thread_id": "cx-ops"}), flush=True)
""")
        prev_cx = os.environ.get("GJ_CODEX_BIN")
        os.environ["GJ_CODEX_BIN"] = fake_cx
        self.addCleanup(lambda: os.environ.pop("GJ_CODEX_BIN", None) if prev_cx is None else os.environ.__setitem__("GJ_CODEX_BIN", prev_cx))

        with self.assertRaises(ValueError) as b1:
            gj.hive_spawn_drone(conn, "ops-sw", "Wave 4", "do wave 4", "codex", repo_root=str(self.repo))
        self.assertIn("blocked by manual ops gate #%d" % gate["id"], str(b1.exception))
        with self.assertRaises(ValueError) as b2:
            gj.hive_task_create(conn, "ops-sw", "Active zergling", status="in_progress", harness="gemini")
        self.assertIn("blocked by manual ops gate", str(b2.exception))
        with self.assertRaises(ValueError) as b3:
            gj.hive_task_update(conn, t_other["id"], status="in_progress")
        self.assertIn("blocked by manual ops gate", str(b3.exception))
        with self.assertRaises(ValueError) as b4:
            gj.hive_resume_drone(conn, t_other["id"], "keep going")
        self.assertIn("blocked by manual ops gate", str(b4.exception))
        # Queuing backlog larvae stays allowed
        t_backlog = gj.hive_task_create(conn, "ops-sw", "Queued backlog", status="queued", harness="gemini")
        self.assertEqual(t_backlog["status"], "queued")
        # Resuming the pre_merge gate's own PR task passes the ops-gate check (fails only on worktree check here)
        with self.assertRaises(ValueError) as b_own:
            gj.hive_resume_drone(conn, t_pr["id"], "fix review comment on #4123")
        self.assertNotIn("blocked by manual ops gate", str(b_own.exception))

        # 2b. PR badges appear on BOTH hive_status_data AND board(conn) for drydock#4123 only (NOT other-repo#4123)
        snap = gj.hive_status_data(conn, swarm_ref="ops-sw")
        self.assertEqual(snap["summary"]["open_ops_gates"], 1)
        self.assertEqual(snap["summary"]["open_decisions"], 0)
        self.assertEqual(len(snap["open_ops_gates"]), 1)
        self.assertEqual(snap["swarms"][0]["blocked_by_ops_gates"][0]["id"], gate["id"])
        # Even with queued backlog tasks, swarm-scoped pending ops gate parks report_gate once reported
        gj.hive_report_post(
            conn, "hourly", "overlord:ops-sw", "Waiting on cutover", swarm_ref="ops-sw",
            snapshot_at=snap["swarms"][0]["report_gate"]["snapshot_at"],
            activity_rev=snap["swarms"][0]["report_gate"]["activity_rev"],
        )
        snap_parked = gj.hive_status_data(conn, swarm_ref="ops-sw")
        self.assertTrue(snap_parked["swarms"][0]["report_gate"]["waiting_on_overmind"])
        self.assertTrue(snap_parked["swarms"][0]["report_gate"]["skip_hourly"])
        self.assertIn("open ops gate", snap_parked["swarms"][0]["report_gate"]["reason"])

        pr_on_hive = next(t for t in snap["swarms"][0]["tasks"] if t["id"] == t_pr["id"])["prs"][0]
        self.assertEqual([g["id"] for g in pr_on_hive["ops_gates"]], [gate["id"]])

        brd = gj.board(conn)
        dry_eff = next(e for e in brd["efforts"] if e["id"] == e_dry)
        other_eff = next(e for e in brd["efforts"] if e["id"] == e_other)
        self.assertEqual([g["id"] for g in dry_eff["prs"][0]["ops_gates"]], [gate["id"]])
        self.assertEqual(other_eff["prs"][0]["ops_gates"], [])

        # 3. Safety invariants: agent CANNOT self-complete a pending ops gate OR weaken gate_scope
        res_self = call("ops_gate_complete", {
            "decision_id": gate["id"], "evidence": "ran it anyway", "expected_authorization_seq": 1,
        })
        self.assertTrue(res_self["isError"])
        self.assertIn("not authorized", res_self["content"][0]["text"])
        res_weaken = call("decision_update", {
            "decision_id": gate["id"], "gate_scope": "none", "expected_revision": gate["revision"],
        })
        self.assertTrue(res_weaken["isError"])
        self.assertIn("cannot reduce", res_weaken["content"][0]["text"])
        res_weaken2 = call("decision_update", {
            "decision_id": gate["id"], "gate_scope": "task", "expected_revision": gate["revision"],
        })
        self.assertTrue(res_weaken2["isError"])
        self.assertIn("cannot reduce", res_weaken2["content"][0]["text"])

        # 4. Path 1 (Authorize Overlord to run) via HTTP POST /api/decision:
        #    wakes Overlord with authorized_seq, KEEPS gate active & blocking, locks runbook, marks report_gate active
        srv = ThreadingHTTPServer(("127.0.0.1", 0), gj.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base_url = "http://127.0.0.1:%d" % srv.server_port

        def post_json(path, payload):
            req = urllib.request.Request(
                base_url + path,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        rev_before_auth = gj.hive_status_data(conn, swarm_ref="ops-sw")["swarms"][0]["activity_rev"]
        st_code, auth_dec = post_json("/api/decision", {
            "id": gate["id"], "status": "approved", "ops_action": "authorize",
            "reply": "Go ahead and run cutover", "expected_revision": gate["revision"],
        })
        self.assertEqual(st_code, 200)
        self.assertEqual(auth_dec["ops_state"], "authorized")
        self.assertEqual(auth_dec["status"], "approved")
        self.assertGreater(auth_dec["authorized_seq"], 0)

        # Double-authorize returns 409 conflict (both with stale revision and current revision)
        with self.assertRaises(urllib.error.HTTPError) as conflict_err:
            post_json("/api/decision", {
                "id": gate["id"], "status": "approved", "ops_action": "authorize",
                "expected_revision": auth_dec["revision"],
            })
        self.assertEqual(conflict_err.exception.code, 409)

        # Wakes swarm-wait --since-rev with ops_state=authorized and authorized_seq
        out_auth = io.StringIO()
        with contextlib.redirect_stdout(out_auth):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "ops-sw", "since": None, "since_rev": rev_before_auth, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("ops_state=authorized", out_auth.getvalue())
        self.assertIn("authorized_seq=%d" % auth_dec["authorized_seq"], out_auth.getvalue())

        # Still blocking spawns while authorized!
        with self.assertRaises(ValueError) as still_blk:
            gj.hive_task_create(conn, "ops-sw", "Premature wave", status="in_progress", harness="gemini")
        self.assertIn("state=authorized", str(still_blk.exception))

        # Cannot tamper with commands_md while authorized (progress comments remain allowed)
        res_tamper = call("decision_update", {
            "decision_id": gate["id"], "commands_md": "DROP DATABASE lab_gis;",
            "expected_revision": auth_dec["revision"],
        })
        self.assertTrue(res_tamper["isError"])
        res_prog = call("decision_update", {
            "decision_id": gate["id"], "comment": "Running cutover transaction now.",
        })
        self.assertFalse(res_prog["isError"], res_prog)

        # report_gate sees Overlord has active execution work while authorized
        snap_auth = gj.hive_status_data(conn, swarm_ref="ops-sw")
        self.assertEqual(snap_auth["summary"]["open_ops_gates"], 1)
        self.assertFalse(snap_auth["swarms"][0]["report_gate"]["waiting_on_overmind"])

        # Overlord verifies pre-execution snapshot, executes, and calls ops_gate_complete -> clears block, records evidence, removes PR badge, wakes swarm-wait
        rev_before_comp = snap_auth["swarms"][0]["activity_rev"]
        ts_before_comp = gj.now() - 0.01
        res_ver = call("ops_gate_verify", {
            "decision_id": gate["id"],
            "expected_authorization_seq": auth_dec["authorized_seq"],
        })
        self.assertFalse(res_ver["isError"], res_ver)
        ver_snap = json.loads(res_ver["content"][0]["text"])
        self.assertEqual(ver_snap["authorized_seq"], auth_dec["authorized_seq"])
        res_comp = call("ops_gate_complete", {
            "decision_id": gate["id"],
            "evidence": "Cutover committed; extract-schema synced; tileserver HTTP 200 on 19/19 layers.",
            "expected_authorization_seq": auth_dec["authorized_seq"],
            "author": "overlord:ops-sw",
        })
        self.assertFalse(res_comp["isError"], res_comp)
        comp = json.loads(res_comp["content"][0]["text"])
        self.assertEqual(comp["ops_state"], "completed")
        self.assertIn("HTTP 200", comp["ops_evidence"])
        self.assertGreater(comp["completed_seq"], rev_before_comp)

        # Both swarm-wait --since-rev AND --since wake on agent completion
        out_comp_rev = io.StringIO()
        with contextlib.redirect_stdout(out_comp_rev):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "ops-sw", "since": None, "since_rev": rev_before_comp, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("[completed · agent]", out_comp_rev.getvalue())
        self.assertIn("HTTP 200", out_comp_rev.getvalue())
        out_comp_ts = io.StringIO()
        with contextlib.redirect_stdout(out_comp_ts):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "ops-sw", "since": ts_before_comp, "since_rev": None, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("[completed · agent]", out_comp_ts.getvalue())

        snap_done = gj.hive_status_data(conn, swarm_ref="ops-sw")
        self.assertEqual(snap_done["summary"]["open_ops_gates"], 0)
        self.assertEqual(len(snap_done["recent_ops_gates"]), 1)
        self.assertEqual(snap_done["swarms"][0]["blocked_by_ops_gates"], [])
        self.assertEqual(gj.board(conn)["efforts"][0]["prs"][0]["ops_gates"], [])
        # Unblocked now!
        t_unblocked = gj.hive_task_create(conn, "ops-sw", "Wave 4 unblocked", status="in_progress", harness="gemini")
        self.assertEqual(t_unblocked["status"], "in_progress")
        gj.hive_task_update(conn, t_unblocked["id"], status="done")

        # 5. gate_scope='task' blocks only its linked task; cleanup defaults to gate_scope='none';
        #    revoking & revising rejects stale browser reauthorize (409) and stale expected_authorization_seq
        with self.assertRaises(ValueError):
            gj.hive_ops_gate_open(conn, "ops-sw", "Missing task", "s", "echo 1", gate_scope="task")
        g_task = gj.hive_ops_gate_open(
            conn, "ops-sw", "Task-only op", "Wait for secret", "kubectl apply -f secret.yaml",
            ops_timing="now", gate_scope="task", task_id=t_other["id"],
        )
        with self.assertRaises(ValueError):
            gj.hive_task_update(conn, t_other["id"], status="in_progress")
        # Unrelated task is NOT blocked
        t_par = gj.hive_task_create(conn, "ops-sw", "Parallel ok", status="in_progress", harness="gemini")
        gj.hive_task_update(conn, t_par["id"], status="done")
        # Authorize -> revoke via Discuss -> stale tab reauthorize MUST 409!
        auth1 = gj.hive_decision_reply(conn, g_task["id"], "approved", ops_action="authorize",
                                       expected_revision=g_task["revision"])
        revoked = gj.hive_decision_reply(conn, g_task["id"], "discussing", ops_action="discuss",
                                         reply="Hold on", expected_revision=auth1["revision"])
        self.assertEqual((revoked["status"], revoked["ops_state"], revoked["authorized_seq"]), ("discussing", "pending", 0))
        with self.assertRaises(urllib.error.HTTPError) as stale_tab_err:
            post_json("/api/decision", {
                "id": g_task["id"], "status": "approved", "ops_action": "authorize",
                "expected_revision": g_task["revision"], "expected_proposal_rev": g_task["proposal_rev"],
            })
        self.assertEqual(stale_tab_err.exception.code, 409)
        # Reopen with --reply preserves the human's reply in swarm-wait output
        rev_before_reopen = gj.hive_status_data(conn, swarm_ref="ops-sw")["swarms"][0]["activity_rev"]
        reopened = gj.hive_decision_reply(conn, g_task["id"], "open", reply="Updated secret path, please revise",
                                          expected_revision=revoked["revision"])
        out_reopen = io.StringIO()
        with contextlib.redirect_stdout(out_reopen):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "ops-sw", "since": None, "since_rev": rev_before_reopen, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("Updated secret path, please revise", out_reopen.getvalue())
        # Revise commands -> re-authorize -> stale auth1.authorized_seq MUST fail; new auth2.authorized_seq succeeds
        revised_g = gj.hive_decision_update(conn, g_task["id"], commands_md="kubectl apply -f secret-v2.yaml",
                                            expected_revision=reopened["revision"])
        auth2 = gj.hive_decision_reply(conn, g_task["id"], "approved", ops_action="authorize",
                                       expected_revision=revised_g["revision"],
                                       expected_proposal_rev=revised_g["proposal_rev"])
        self.assertGreater(auth2["authorized_seq"], auth1["authorized_seq"])
        with self.assertRaises(gj.DecisionConflictError):
            gj.hive_ops_gate_complete(conn, g_task["id"], "stale completion",
                                      expected_authorization_seq=auth1["authorized_seq"])
        done_human = gj.hive_decision_reply(conn, g_task["id"], "approved", ops_action="complete",
                                            reply="Applied manually", expected_revision=auth2["revision"],
                                            expected_proposal_rev=auth2["proposal_rev"])
        self.assertEqual((done_human["status"], done_human["ops_state"]), ("approved", "completed"))
        self.assertEqual(done_human["ops_evidence"], "Applied manually")

        # Cleanup defaults to gate_scope='none', can tighten scope to swarm (never reduce back), and skips cleanly
        g_clean = gj.hive_ops_gate_open(
            conn, "ops-sw", "Drop legacy schema", "Optional cleanup", "DROP SCHEMA nodule_runs_legacy CASCADE;",
            ops_timing="cleanup",
        )
        self.assertEqual(g_clean["gate_scope"], "none")
        g_tight = gj.hive_decision_update(conn, g_clean["id"], gate_scope="swarm", expected_revision=g_clean["revision"])
        self.assertEqual(g_tight["gate_scope"], "swarm")
        with self.assertRaises(ValueError):
            gj.hive_decision_update(conn, g_clean["id"], gate_scope="none", expected_revision=g_tight["revision"])
        skipped = gj.hive_decision_reply(conn, g_clean["id"], "rejected", ops_action="skip",
                                         reply="Keep for 24h", expected_revision=g_tight["revision"],
                                         expected_proposal_rev=g_tight["proposal_rev"])
        self.assertEqual((skipped["status"], skipped["ops_state"]), ("rejected", "skipped"))
        t_par2 = gj.hive_task_create(conn, "ops-sw", "Still unblocked", status="in_progress", harness="gemini")
        gj.hive_task_update(conn, t_par2["id"], status="done")

        # 6. Additive migration on legacy hive_decisions table (without ops columns) preserves existing design decisions
        legacy_db = self.tmp / "legacy_ops.db"
        lconn = sqlite3.connect(str(legacy_db))
        lconn.row_factory = sqlite3.Row
        lconn.executescript(gj.SCHEMA)
        for stmt in gj.HIVE_SCHEMA_STMTS:
            if "CREATE TABLE IF NOT EXISTS hive_decisions" in stmt:
                lconn.execute("""CREATE TABLE hive_decisions (
                    id INTEGER PRIMARY KEY,
                    swarm_id INTEGER NOT NULL REFERENCES hive_swarms(id) ON DELETE CASCADE,
                    task_id INTEGER REFERENCES hive_tasks(id) ON DELETE SET NULL,
                    title TEXT NOT NULL, context_md TEXT NOT NULL,
                    options_md TEXT NOT NULL DEFAULT '', recommendation TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open'
                        CHECK(status IN ('open','discussing','approved','rejected','revised')),
                    overmind_reply TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, decided_at REAL
                )""")
            else:
                lconn.execute(stmt)
        lconn.execute("INSERT INTO hive_swarms(id, name, created_at, updated_at) VALUES (1, 'leg', 1, 1)")
        lconn.execute("INSERT INTO hive_decisions(id, swarm_id, title, context_md, created_at) VALUES (1, 1, 'Old RFC', 'ctx', 1)")
        lconn.commit()
        gj.ensure_hive_schema(lconn)
        migrated_cols = {r[1] for r in lconn.execute("PRAGMA table_info(hive_decisions)")}
        self.assertTrue({
            "kind", "gate_scope", "ops_timing", "commands_md", "verify_md", "ops_state",
            "ops_evidence", "pr_number", "opened_seq", "authorized_seq", "completed_seq", "completed_at",
        }.issubset(migrated_cols))
        old_row = dict(lconn.execute("SELECT * FROM hive_decisions WHERE id = 1").fetchone())
        self.assertEqual(old_row["kind"], "design")
        self.assertEqual(old_row["title"], "Old RFC")
        lconn.close()

    def test_manual_ops_gates_supervisor_multi_pr_post_merge_and_ui_invariants(self):
        import shutil, subprocess
        conn = gj.db()
        gj.ensure_hive_schema(conn)
        subprocess.run(
            ["git", "-C", str(self.repo), "remote", "add", "origin", "https://github.com/wetstone/drydock.git"],
            check=True, capture_output=True,
        )
        sw = gj.hive_swarm_create(conn, "ops-reg", goal="Regression tests", repo_root=str(self.repo), max_supply=4)

        # 1. Multi-PR effort badge precision + post_merge resume exception while PR is OPEN vs MERGED
        eff_id = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Stacked PR effort', 'review', 'human', ?, 'codex', 'wetstone/drydock', 'feat/post', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, eff_id, "https://github.com/wetstone/drydock/pull/4050")
        gj.add_pr(conn, eff_id, "https://github.com/wetstone/drydock/pull/4115")
        conn.execute("UPDATE prs SET state = 'MERGED', checks = 'pass', draft = 0 WHERE number = 4050")
        conn.execute("UPDATE prs SET state = 'OPEN', checks = 'pass', draft = 0 WHERE number = 4115")
        t_pm = gj.hive_task_create(conn, "ops-reg", "Delete CronJob after #4115", status="pr_open",
                                   harness="codex", assignee="drone-pm", worktree=str(self.repo), session_id="sid-pm")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (eff_id, t_pm["id"]))
        conn.commit()

        g_pm = gj.hive_ops_gate_open(
            conn, "ops-reg", "Delete legacy CronJob after PR #4115 merges",
            summary="Delete CronJob right after #4115 merges.",
            commands_md="```bash\nkubectl delete cj legacy-job\n```",
            ops_timing="post_merge", pr_number=4115, task_id=t_pm["id"],
        )
        # ONLY PR #4115 is badged (NOT older merged PR #4050 on the same effort) on BOTH hive & board!
        snap = gj.hive_status_data(conn, swarm_ref="ops-reg")
        hive_prs = {p["number"]: p["ops_gates"] for p in snap["swarms"][0]["tasks"][0]["prs"]}
        self.assertEqual([g["id"] for g in hive_prs[4115]], [g_pm["id"]])
        self.assertEqual(hive_prs[4050], [])
        brd_prs = {p["number"]: p["ops_gates"] for p in gj.board(conn)["efforts"][0]["prs"]}
        self.assertEqual([g["id"] for g in brd_prs[4115]], [g_pm["id"]])
        self.assertEqual(brd_prs[4050], [])

        # While #4115 is OPEN, resuming t_pm is allowed (for review feedback); once #4115 is MERGED, resuming is blocked
        self.assertEqual(gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_pm["id"], is_resume=True), [])
        conn.execute("UPDATE prs SET state = 'MERGED' WHERE number = 4115")
        conn.commit()
        self.assertEqual(
            [g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_pm["id"], is_resume=True)],
            [g_pm["id"]],
        )

        # 2. supervise_drone aborts atomically before Popen if a blocking ops gate opened concurrently
        wt_abort = self.tmp / "wt-abort"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-b", "hive/abort-test", str(wt_abort), "HEAD"],
                       check=True, capture_output=True)
        marker = self.tmp / "ran_marker.txt"
        fake_bin = self._write_fake_bin("fake_ops_abort", f"""
from pathlib import Path
Path({str(marker)!r}).write_text("RAN")
""")
        prev_cx = os.environ.get("GJ_CODEX_BIN")
        os.environ["GJ_CODEX_BIN"] = fake_bin
        self.addCleanup(lambda: os.environ.pop("GJ_CODEX_BIN", None) if prev_cx is None else os.environ.__setitem__("GJ_CODEX_BIN", prev_cx))

        t_race = gj.hive_task_create(conn, "ops-reg", "Race launch", status="queued", harness="codex",
                                     assignee="drone-race", worktree=str(wt_abort), branch="hive/abort-test")
        tok = "tok-race-1"
        conn.execute(
            "UPDATE hive_tasks SET status = 'in_progress', launch_token = ?, repo_root = ?, log_path = ? WHERE id = ?",
            (tok, str(self.repo), str(self.tmp / "race.jsonl"), t_race["id"]),
        )
        conn.commit()
        gj.supervise_drone(t_race["id"], token=tok)
        self.assertFalse(marker.exists(), "supervisor must NOT exec harness when a blocking ops gate is active")
        raced = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_race["id"],)).fetchone())
        self.assertEqual(raced["status"], "blocked")
        self.assertEqual(raced["launch_token"], "")
        self.assertIsNone(raced["pid"])
        self.assertIn("blocked by manual ops gate #%d" % g_pm["id"], raced["blocker"])

        # Clear g_pm so we can test supervisor clean exit (rc == 0) with an open advisory/pre_merge ops gate
        gj.hive_decision_reply(conn, g_pm["id"], "rejected", ops_action="skip", expected_revision=g_pm["revision"])

        # 3. supervise_drone clean exit (rc == 0) keeps status='pr_open' even when task has an open ops gate
        wt_ok = self.tmp / "wt-pr-open-ok"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-b", "hive/pr-open-ok", str(wt_ok), "HEAD"],
                       check=True, capture_output=True)
        fake_ok = self._write_fake_bin("fake_ops_ok", """
import json
print(json.dumps({"type": "thread.started", "thread_id": "cx-ok"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "PR ready"}}), flush=True)
""")
        os.environ["GJ_CODEX_BIN"] = fake_ok
        t_ok = gj.hive_task_create(conn, "ops-reg", "PR with cleanup ops", status="queued", harness="codex",
                                   assignee="drone-ok", worktree=str(wt_ok), branch="hive/pr-open-ok")
        g_clean = gj.hive_ops_gate_open(
            conn, "ops-reg", "Optional post-merge cleanup", summary="Drop old table later",
            commands_md="DROP TABLE old;", ops_timing="cleanup", task_id=t_ok["id"],
        )
        self.assertEqual(g_clean["gate_scope"], "none")
        tok2 = "tok-ok-2"
        conn.execute(
            "UPDATE hive_tasks SET status = 'pr_open', launch_token = ?, repo_root = ?, log_path = ? WHERE id = ?",
            (tok2, str(self.repo), str(self.tmp / "ok.jsonl"), t_ok["id"]),
        )
        conn.commit()
        gj.supervise_drone(t_ok["id"], token=tok2)
        ok_row = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_ok["id"],)).fetchone())
        self.assertEqual(ok_row["status"], "pr_open")
        self.assertEqual(ok_row["blocker"], "")

        # 4. drone_brief instructs Drones to open Manual Ops Gates and never mark open-PR tasks done
        brief = gj.drone_brief(sw, ok_row, "Do the work")
        self.assertIn("ops_gate_open", brief)
        self.assertIn("pr_open", brief)

        # 5. UI Node VM invariants: multi-block independent copy, opsAction focus preservation, boardAppliedSeq guard
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
const pageHtml = fs.readFileSync(process.argv[2], 'utf8');

function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const sandbox = { window: {}, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
sandbox.window.HiveUI = {};
vm.createContext(sandbox);
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js', 'hive_evolution.js']) {
  vm.runInContext(fs.readFileSync(path.join(uiDir, f), 'utf8'), sandbox, { filename: f });
}

// 5a. Multi-block commands_md does NOT concatenate deploy + rollback into one Copy payload
const multiMd = "Run cutover:\n```bash\nkubectl apply -f deploy.yaml\n```\nRollback if needed:\n```bash\nkubectl rollout undo deploy/api\n```";
const fakeEl = { innerHTML: '', scrollTop: 0, contains: () => false, querySelectorAll: () => [] };
const host = {
  $: () => fakeEl, esc, ago: () => 'now', clip: s => s,
  prChip: () => '', getRepFilter: () => 'all', isDecisionPending: () => false,
  openDrawerHtml: html => { fakeEl.drawerHtml = html; },
  getHiveData: () => null,
};
const gate = {
  id: 77, kind: 'ops', title: 'Cutover', summary: 'Run deploy cutover.',
  ops_timing: 'pre_merge', gate_scope: 'swarm', ops_state: 'pending', status: 'open',
  revision: 1, proposal_rev: 1, created_at: 1000, commands_md: multiMd, verify_md: 'curl /healthz',
  swarm_name: 'ops-reg', comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] },
};
sandbox.window.HiveUI.panels.renderHive({
  swarms: [], open_ops_gates: [gate], recent_ops_gates: [], open_decisions: [], recent_decisions: [],
  open_signals: [], reports: [], ci_failures: [],
  summary: { total_supply: 0, max_supply: 4, open_ops_gates: 1, open_decisions: 0, open_signals: 0, unread_reports: 0, merge_gate_prs: 0 },
}, '', host);
if (!fakeEl.innerHTML.includes('data-v="kubectl apply -f deploy.yaml"') || fakeEl.innerHTML.includes('data-v="Run cutover')) {
  throw new Error('triage card Copy payload leaked prose or rollback block: ' + fakeEl.innerHTML);
}
if (!fakeEl.innerHTML.includes('+1 more command block')) {
  throw new Error('triage card missing multi-block notice');
}
if (!fakeEl.innerHTML.includes('data-dec-rev="1"')) {
  throw new Error('triage card ops actions missing data-dec-rev');
}

// 5b. Drawer renders independent copy buttons for block 1 and block 2
let drawerDom = '';
const drawerEls = {
  '.z-evo-head': { innerHTML: '' },
  '.z-evo-notice': { innerHTML: '' },
  '.z-evo-body': { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] },
  '.z-evo-foot-wrap': { innerHTML: '', querySelector: () => null },
};
const fakeDrawer = {
  querySelector: sel => drawerEls[sel] || null,
  addEventListener: () => {},
};
sandbox.AbortController = class { constructor() { this.signal = {}; } abort() {} };
sandbox.fetch = () => new Promise(() => {});
sandbox.window.HiveUI.evolution.open(77, Object.assign({}, host, {
  $: id => id === 'drawer' ? fakeDrawer : fakeEl,
  getHiveData: () => ({ open_ops_gates: [gate] }),
}));
drawerDom = drawerEls['.z-evo-body'].innerHTML;
if (!drawerDom.includes('data-v="kubectl apply -f deploy.yaml"') || !drawerDom.includes('data-v="kubectl rollout undo deploy/api"')) {
  throw new Error('drawer did not render independent copy buttons per fenced block: ' + drawerDom);
}
if (drawerDom.includes('kubectl apply -f deploy.yaml\nkubectl rollout undo')) {
  throw new Error('drawer concatenated separate command blocks');
}

// 5c. Focus capture/restore distinguishes Authorize vs Done via dataset.opsAction
const btnAuth = { tagName: 'BUTTON', dataset: { decAct: 'approved', id: '77', opsAction: 'authorize' }, focused: false, focus() { this.focused = true; } };
const btnDone = { tagName: 'BUTTON', dataset: { decAct: 'approved', id: '77', opsAction: 'complete' }, focused: false, focus() { this.focused = true; } };
// Simulate refresh where Authorize disappears (gate transitioned to authorized) and only Done remains
let phase = 0;
const hFocus = {
  scrollTop: 0, innerHTML: '',
  contains: el => el === btnAuth,
  querySelectorAll: sel => sel === '[data-dec-act]' ? (phase === 0 ? [btnAuth, btnDone] : [btnDone]) : [],
};
sandbox.document.activeElement = btnAuth;
Object.defineProperty(hFocus, 'innerHTML', {
  set() { phase = 1; },
  get() { return ''; },
});
sandbox.window.HiveUI.panels.renderHive({
  swarms: [], open_ops_gates: [Object.assign({}, gate, { ops_state: 'authorized' })], recent_ops_gates: [],
  open_decisions: [], recent_decisions: [], open_signals: [], reports: [], ci_failures: [],
  summary: { total_supply: 0, max_supply: 4, open_ops_gates: 1, open_decisions: 0, open_signals: 0, unread_reports: 0, merge_gate_prs: 0 },
}, '', Object.assign({}, host, { $: () => hFocus }));
if (btnDone.focused) {
  throw new Error('focus transferred from Authorize Overlord to I ran it (Done) on refresh!');
}

// 5d. PAGE submitDecision advances boardAppliedSeq on ops mutation
if (!pageHtml.includes('if (isOps) boardAppliedSeq = hiveAppliedSeq;')) {
  throw new Error('PAGE submitDecision does not advance boardAppliedSeq on ops mutations');
}
console.log('OPS_UI_OK');
"""
            gj_src = Path(gj.__file__).resolve()
            r = subprocess.run(["node", "-e", script, str(ui_dir), str(gj_src)],
                               capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("OPS_UI_OK", r.stdout)

    def test_manual_ops_gates_round2_races_resolutions_waits_and_fences(self):
        import contextlib, io, shutil, subprocess
        conn = gj.db()
        gj.ensure_hive_schema(conn)
        subprocess.run(
            ["git", "-C", str(self.repo), "remote", "add", "origin", "https://github.com/wetstone/drydock.git"],
            check=True, capture_output=True,
        )
        sw = gj.hive_swarm_create(conn, "ops-r2", goal="Round 2 hardening", repo_root=str(self.repo), max_supply=4)

        # 1. `approved` without explicit ops_action is rejected (never silently completes a gate)
        g0 = gj.hive_ops_gate_open(conn, "ops-r2", "Explicit action required", "Run op", "echo hi", ops_timing="now")
        with self.assertRaises(ValueError) as no_act:
            gj.hive_decision_reply(conn, g0["id"], "approved", reply="Please run this for me")
        self.assertIn("explicit ops_action", str(no_act.exception))
        gj.hive_decision_reply(conn, g0["id"], "rejected", ops_action="skip", expected_revision=g0["revision"])

        # 2. Cannot weaken blocking via ops_timing='pre_merge' OR task->swarm on pre_merge
        t_blk = gj.hive_task_create(conn, "ops-r2", "Blocked task", status="queued", harness="codex")
        g_now = gj.hive_ops_gate_open(conn, "ops-r2", "Now gate", "Hold", "echo 1", ops_timing="now",
                                      gate_scope="swarm", task_id=t_blk["id"])
        with self.assertRaises(ValueError) as wk1:
            gj.hive_decision_update(conn, g_now["id"], ops_timing="pre_merge", expected_revision=g_now["revision"])
        self.assertIn("resume exemption", str(wk1.exception))
        gj.hive_decision_reply(conn, g_now["id"], "rejected", ops_action="skip", expected_revision=g_now["revision"])

        # task+now -> task+pre_merge is rejected (would introduce resume exemption);
        # task+pre_merge -> swarm+pre_merge is allowed (both exempt owning task pre-merge; swarm strictly tightens other tasks).
        g_tnow = gj.hive_ops_gate_open(conn, "ops-r2", "Task now", "Hold", "echo 1", ops_timing="now",
                                       gate_scope="task", task_id=t_blk["id"])
        with self.assertRaises(ValueError) as wk2:
            gj.hive_decision_update(conn, g_tnow["id"], ops_timing="pre_merge", expected_revision=g_tnow["revision"])
        self.assertIn("resume exemption", str(wk2.exception))
        gj.hive_decision_reply(conn, g_tnow["id"], "rejected", ops_action="skip", expected_revision=g_tnow["revision"])

        g_tpre = gj.hive_ops_gate_open(conn, "ops-r2", "Task pre_merge", "Hold", "echo 1", ops_timing="pre_merge",
                                       gate_scope="task", task_id=t_blk["id"])
        g_tpre_sw = gj.hive_decision_update(conn, g_tpre["id"], gate_scope="swarm", expected_revision=g_tpre["revision"])
        self.assertEqual(g_tpre_sw["gate_scope"], "swarm")
        gj.hive_decision_reply(conn, g_tpre["id"], "rejected", ops_action="skip",
                               expected_revision=g_tpre_sw["revision"], expected_proposal_rev=g_tpre_sw["proposal_rev"])

        # 3. post_merge resume checks explicit source_refs URL (including /files?w=1#diff) and unlinked tasks stay blocked
        g_unlinked = gj.hive_ops_gate_open(conn, "ops-r2", "Unlinked post_merge", "Run after merge", "echo 1",
                                           ops_timing="post_merge", task_id=t_blk["id"])
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_blk["id"], is_resume=True)],
                         [g_unlinked["id"]])
        gj.hive_decision_reply(conn, g_unlinked["id"], "rejected", ops_action="skip", expected_revision=g_unlinked["revision"])

        e_multi = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Multi PR', 'review', 'human', ?, 'codex', 'wetstone/drydock', 'feat/m', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_multi, "https://github.com/wetstone/drydock/pull/500")
        gj.add_pr(conn, e_multi, "https://github.com/wetstone/drydock/pull/501")
        conn.execute("UPDATE prs SET state = 'MERGED' WHERE number = 500")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE number = 501")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_multi, t_blk["id"]))
        conn.commit()
        g_ref_merged = gj.hive_ops_gate_open(
            conn, "ops-r2", "Post-merge for #500", "Delete cron", "kubectl delete cj x",
            ops_timing="post_merge", task_id=t_blk["id"],
            source_refs=[{"kind": "pr", "ref": "https://github.com/wetstone/drydock/pull/500/files?w=1#diff-abc"}],
        )
        # #500 is MERGED even though #501 on same effort is OPEN -> MUST stay blocked AND badge ONLY #500!
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_blk["id"], is_resume=True)],
                         [g_ref_merged["id"]])
        brd_m = {p["number"]: p["ops_gates"] for p in gj.board(conn)["efforts"][0]["prs"]}
        self.assertEqual([g["id"] for g in brd_m[500]], [g_ref_merged["id"]])
        self.assertEqual(brd_m[501], [])
        gj.hive_decision_reply(conn, g_ref_merged["id"], "rejected", ops_action="skip", expected_revision=g_ref_merged["revision"])

        # 4. Drone repo override: task linked to other/repo#501 badges ONLY other/repo#501, NOT wetstone/drydock#501
        e_ovr = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Override repo', 'review', 'human', ?, 'codex', 'other/repo', 'feat/o', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_ovr, "https://github.com/other/repo/pull/501")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = 'https://github.com/other/repo/pull/501'")
        t_ovr = gj.hive_task_create(conn, "ops-r2", "Override task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_ovr, t_ovr["id"]))
        conn.commit()
        g_ovr = gj.hive_ops_gate_open(conn, "ops-r2", "Override pre_merge", "Run op", "echo 1",
                                      ops_timing="pre_merge", pr_number=501, task_id=t_ovr["id"])
        brd_by_url = {p["url"]: [x["id"] for x in p["ops_gates"]]
                      for e in gj.board(conn)["efforts"] for p in e["prs"]}
        self.assertEqual(brd_by_url["https://github.com/other/repo/pull/501"], [g_ovr["id"]])
        self.assertEqual(brd_by_url["https://github.com/wetstone/drydock/pull/501"], [])
        gj.hive_decision_reply(conn, g_ovr["id"], "rejected", ops_action="skip", expected_revision=g_ovr["revision"])

        # 5. Reservation rollback preserves a new task row as 'blocked' if a task-scoped ops gate references it
        t_new = gj.hive_task_create(conn, "ops-r2", "New reserved", status="in_progress", harness="codex")
        conn.execute("UPDATE hive_tasks SET launch_token = 'tok-new-1' WHERE id = ?", (t_new["id"],))
        conn.commit()
        g_ref_new = gj.hive_ops_gate_open(conn, "ops-r2", "Gate on new task", "Hold", "echo 1",
                                          ops_timing="now", gate_scope="task", task_id=t_new["id"])
        gj._rollback_reservation(conn, t_new["id"], "tok-new-1", None, "blocked during worktree prep")
        t_after = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_new["id"],)).fetchone())
        g_after = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_ref_new["id"],)).fetchone())
        self.assertEqual(t_after["status"], "blocked")
        self.assertEqual(t_after["launch_token"], "")
        self.assertEqual(g_after["task_id"], t_new["id"])
        gj.hive_decision_reply(conn, g_ref_new["id"], "rejected", ops_action="skip", expected_revision=g_ref_new["revision"])

        # 6. Race test: gate opened DURING verify_worktree inside supervise_drone aborts BEFORE Popen!
        wt_mid = self.tmp / "wt-mid-race"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-b", "hive/mid-race", str(wt_mid), "HEAD"],
                       check=True, capture_output=True)
        mid_marker = self.tmp / "mid_race_ran.txt"
        fake_mid = self._write_fake_bin("fake_mid_cx", f"from pathlib import Path\nPath({str(mid_marker)!r}).write_text('RAN')\n")
        prev_cx = os.environ.get("GJ_CODEX_BIN")
        os.environ["GJ_CODEX_BIN"] = fake_mid
        self.addCleanup(lambda: os.environ.pop("GJ_CODEX_BIN", None) if prev_cx is None else os.environ.__setitem__("GJ_CODEX_BIN", prev_cx))

        t_mid = gj.hive_task_create(conn, "ops-r2", "Mid-verify race", status="queued", harness="codex",
                                    assignee="drone-mid", worktree=str(wt_mid), branch="hive/mid-race")
        conn.execute("UPDATE hive_tasks SET status = 'in_progress', launch_token = 'tok-mid', repo_root = ?, log_path = ? WHERE id = ?",
                     (str(self.repo), str(self.tmp / "mid.jsonl"), t_mid["id"]))
        conn.commit()
        orig_verify = gj.verify_worktree
        opened_mid = []

        def verify_and_open_gate(repo_r, wt_p, expected_branch=""):
            res = orig_verify(repo_r, wt_p, expected_branch=expected_branch)
            c2 = gj.db()
            try:
                opened_mid.append(gj.hive_ops_gate_open(c2, "ops-r2", "Mid-verify gate", "Stop launch", "echo stop"))
            finally:
                c2.close()
            return res

        gj.verify_worktree = verify_and_open_gate
        try:
            gj.supervise_drone(t_mid["id"], token="tok-mid")
        finally:
            gj.verify_worktree = orig_verify
        self.assertEqual(len(opened_mid), 1)
        self.assertFalse(mid_marker.exists(), "harness binary MUST NOT run when gate opened during verify_worktree")
        mid_row = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_mid["id"],)).fetchone())
        self.assertEqual(mid_row["status"], "blocked")
        self.assertEqual(mid_row["launch_token"], "")
        self.assertIsNone(mid_row["pid"])
        self.assertIn("blocked by manual ops gate #%d" % opened_mid[0]["id"], mid_row["blocker"])

        # 7. decision-wait --since honors active authorized cursor, prints completion evidence alongside Overmind reply,
        #    and swarm-wait --since wakes on reopen-with-reply where decided_at IS NULL
        g_w = opened_mid[0]
        auth_w = gj.hive_decision_reply(conn, g_w["id"], "approved", ops_action="authorize",
                                        reply="Go run it", expected_revision=g_w["revision"])
        # decision-wait --since <auth_w.decided_at> MUST time out (exit 2) while unchanged authorized
        with self.assertRaises(SystemExit) as wait_to:
            with contextlib.redirect_stdout(io.StringIO()):
                gj.cmd_decision_wait(type("A", (), {
                    "decision_id": g_w["id"], "since": auth_w["decided_at"], "timeout": -1, "interval": 0.01,
                })())
        self.assertEqual(wait_to.exception.code, 2)
        # Agent verifies & completes -> decision-wait wakes and prints BOTH Verification evidence AND Overmind reply
        gj.hive_ops_gate_verify(conn, g_w["id"], expected_authorization_seq=auth_w["authorized_seq"])
        gj.hive_ops_gate_complete(conn, g_w["id"], "Verified 200 OK", expected_authorization_seq=auth_w["authorized_seq"])
        out_dw = io.StringIO()
        with contextlib.redirect_stdout(out_dw):
            gj.cmd_decision_wait(type("A", (), {
                "decision_id": g_w["id"], "since": auth_w["decided_at"], "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("Verification evidence:\nVerified 200 OK", out_dw.getvalue())
        self.assertIn("Overmind reply:\nGo run it", out_dw.getvalue())

        # Reopen with reply wakes swarm-wait --since <ts_before_reopen> even though decided_at is NULL
        g_re = gj.hive_ops_gate_open(conn, "ops-r2", "Reopen wait test", "Check", "echo 1", ops_timing="cleanup")
        d_disc = gj.hive_decision_reply(conn, g_re["id"], "discussing", ops_action="discuss", reply="Need change",
                                        expected_revision=g_re["revision"])
        ts_before_reopen = d_disc["decided_at"]
        gj.hive_decision_reply(conn, g_re["id"], "open", reply="Reopened with new note",
                               expected_revision=d_disc["revision"])
        out_sw_ts = io.StringIO()
        with contextlib.redirect_stdout(out_sw_ts):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "ops-r2", "since": ts_before_reopen, "since_rev": None, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("Reopened with new note", out_sw_ts.getvalue())

        # 8. Node VM: multiword fence info strings (`bash title=deploy`) + footSig updates data-dec-rev on comment rev bump
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const sandbox = { window: {}, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
sandbox.window.HiveUI = {};
vm.createContext(sandbox);
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js', 'hive_evolution.js']) {
  vm.runInContext(fs.readFileSync(path.join(uiDir, f), 'utf8'), sandbox, { filename: f });
}
const md = "Deploy:\n```bash title=deploy\nkubectl apply -f deploy.yaml\n```\nRollback:\n```bash title=rollback\nkubectl rollout undo deploy/api\n```";
const segs = sandbox.window.HiveUI.parseCommandSegments(md);
const codes = segs.filter(s => s.kind === 'code');
if (codes.length !== 2 || codes[0].code !== 'kubectl apply -f deploy.yaml' || codes[1].code !== 'kubectl rollout undo deploy/api') {
  throw new Error('multiword fence info string misparsed: ' + JSON.stringify(segs));
}

// Verify triage card copies ONLY block #1 (deploy), NOT rollback
const fakeEl = { innerHTML: '', scrollTop: 0, contains: () => false, querySelectorAll: () => [] };
const host = {
  $: () => fakeEl, esc, ago: () => 'now', clip: s => s, prChip: () => '', getRepFilter: () => 'all',
  isDecisionPending: () => false, openDrawerHtml: () => {}, getHiveData: () => null,
};
const gate = {
  id: 88, kind: 'ops', title: 'Multiword fence', summary: 'Run deploy.',
  ops_timing: 'pre_merge', gate_scope: 'swarm', ops_state: 'pending', status: 'open',
  revision: 1, proposal_rev: 1, created_at: 1000, commands_md: md, verify_md: 'ok',
  swarm_name: 'ops-r2', comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] },
};
sandbox.window.HiveUI.panels.renderHive({
  swarms: [], open_ops_gates: [gate], recent_ops_gates: [], open_decisions: [], recent_decisions: [],
  open_signals: [], reports: [], ci_failures: [],
  summary: { total_supply: 0, max_supply: 4, open_ops_gates: 1, open_decisions: 0, open_signals: 0, unread_reports: 0, merge_gate_prs: 0 },
}, '', host);
if (!fakeEl.innerHTML.includes('data-v="kubectl apply -f deploy.yaml"') || fakeEl.innerHTML.includes('data-v="kubectl rollout undo')) {
  throw new Error('triage card multiword fence copied wrong block: ' + fakeEl.innerHTML);
}

// Verify drawer footSig updates data-dec-rev when progress comment increments revision (proposal_rev unchanged)
const drawerEls = {
  '.z-evo-head': { innerHTML: '' },
  '.z-evo-notice': { innerHTML: '' },
  '.z-evo-body': { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] },
  '.z-evo-foot-wrap': { innerHTML: '', querySelector: () => null },
};
const fakeDrawer = { querySelector: sel => drawerEls[sel] || null, addEventListener: () => {} };
sandbox.AbortController = class { constructor() { this.signal = {}; } abort() {} };
sandbox.fetch = () => new Promise(() => {});
sandbox.window.HiveUI.evolution.open(88, Object.assign({}, host, {
  $: id => id === 'drawer' ? fakeDrawer : fakeEl,
  getHiveData: () => ({ open_ops_gates: [gate] }),
}));
if (!drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-dec-rev="1"')) {
  throw new Error('expected initial data-dec-rev="1"');
}
// Sync refreshed payload with revision=2, proposal_rev=1 (progress comment added)
const updatedGate = Object.assign({}, gate, { revision: 2, comments: [{ author: 'overlord', role: 'agent', status: 'comment', body: 'Ready', at: 1005 }] });
sandbox.window.HiveUI.evolution.sync({ open_ops_gates: [updatedGate] });
if (!drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-dec-rev="2"')) {
  throw new Error('footSig did not refresh data-dec-rev to 2 after comment revision bump: ' + drawerEls['.z-evo-foot-wrap'].innerHTML);
}
console.log('ROUND2_UI_OK');
"""
            r = subprocess.run(["node", "-e", script, str(ui_dir)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("ROUND2_UI_OK", r.stdout)

    def test_manual_ops_gates_round3_canonical_repo_worktree_docs_and_quiet_gate(self):
        import contextlib, io, shutil, subprocess
        conn = gj.db()
        gj.ensure_hive_schema(conn)
        subprocess.run(
            ["git", "-C", str(self.repo), "remote", "add", "origin", "https://github.com/wetstone/drydock.git"],
            check=True, capture_output=True,
        )
        other_repo = self.tmp / "other-repo"
        other_repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(other_repo), check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/other/service.git"],
                       cwd=str(other_repo), check=True)
        sw = gj.hive_swarm_create(conn, "ops-r3", goal="Round 3 hardening", repo_root=str(self.repo), max_supply=4)

        # Seed open PR #700 on wetstone/drydock (Swarm's repo)
        e_sw = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Swarm PR', 'review', 'human', ?, 'codex', 'wetstone/drydock', 'feat/sw', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_sw, "https://github.com/wetstone/drydock/pull/700")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE number = 700")
        conn.commit()

        # 1a. Task with repo_root override (other/service) and no synced #700 PR yet:
        #     post_merge gate with pr_number=700 MUST stay blocked (cannot use wetstone/drydock#700!) and MUST NOT badge wetstone/drydock#700
        t_ov = gj.hive_task_create(conn, "ops-r3", "Override task", status="queued", harness="codex")
        conn.execute("UPDATE hive_tasks SET repo_root = ? WHERE id = ?", (str(other_repo), t_ov["id"]))
        conn.commit()
        g_ov = gj.hive_ops_gate_open(conn, "ops-r3", "Post-merge on other/service#700", "Wait", "echo 1",
                                     ops_timing="post_merge", pr_number=700, task_id=t_ov["id"])
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_ov["id"], is_resume=True)],
                         [g_ov["id"]])
        self.assertEqual(gj.board(conn)["efforts"][0]["prs"][0]["ops_gates"], [])
        gj.hive_decision_reply(conn, g_ov["id"], "rejected", ops_action="skip", expected_revision=g_ov["revision"])

        # 1b. Unrecognized explicit PR URL stays blocked even when task's effort has an OPEN GitHub PR
        conn.execute("UPDATE hive_tasks SET effort_id = ?, repo_root = '' WHERE id = ?", (e_sw, t_ov["id"]))
        conn.commit()
        g_ext = gj.hive_ops_gate_open(
            conn, "ops-r3", "External MR", "Wait", "echo 1", ops_timing="post_merge", task_id=t_ov["id"],
            source_refs=[{"kind": "pr", "ref": "https://gitlab.example.com/org/repo/-/merge_requests/9"}],
        )
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_ov["id"], is_resume=True)],
                         [g_ext["id"]])
        gj.hive_decision_reply(conn, g_ext["id"], "rejected", ops_action="skip", expected_revision=g_ext["revision"])

        # 2. Static future-exemption guard: changing now->post_merge (even with no PR yet) or post_merge->pre_merge is rejected
        t_no_pr = gj.hive_task_create(conn, "ops-r3", "No PR yet", status="queued", harness="codex")
        g_now = gj.hive_ops_gate_open(conn, "ops-r3", "Now gate", "Hold", "echo 1", ops_timing="now",
                                      gate_scope="swarm", task_id=t_no_pr["id"])
        with self.assertRaises(ValueError) as fut_err:
            gj.hive_decision_update(conn, g_now["id"], ops_timing="post_merge", expected_revision=g_now["revision"])
        self.assertIn("introduce a task resume exemption", str(fut_err.exception))
        gj.hive_decision_reply(conn, g_now["id"], "rejected", ops_action="skip", expected_revision=g_now["revision"])

        g_pm = gj.hive_ops_gate_open(conn, "ops-r3", "Post merge", "Hold", "echo 1", ops_timing="post_merge",
                                     gate_scope="swarm", task_id=t_no_pr["id"])
        with self.assertRaises(ValueError) as pm_err:
            gj.hive_decision_update(conn, g_pm["id"], ops_timing="pre_merge", expected_revision=g_pm["revision"])
        self.assertIn("introduce a task resume exemption", str(pm_err.exception))
        gj.hive_decision_reply(conn, g_pm["id"], "rejected", ops_action="skip", expected_revision=g_pm["revision"])

        # 3. Pre-merge runbook docs resolve against verified task worktree (seeing new & updated files; rejecting symlinks)
        prev_doc_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.tmp,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", prev_doc_roots)
        (self.repo / "RUNBOOK.md").write_text("# Old Master Version\n", encoding="utf-8")
        subprocess.run(["git", "add", "RUNBOOK.md"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "commit", "-qm", "add runbook"], cwd=str(self.repo), check=True)
        wt_doc = self.tmp / "wt-doc-test"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-b", "hive/doc-test", str(wt_doc), "HEAD"],
                       check=True, capture_output=True)
        (wt_doc / "RUNBOOK.md").write_text("# Updated PR Branch Version\n", encoding="utf-8")
        (wt_doc / "NEW_CUTOVER.md").write_text("# Brand New Pre-Merge Runbook\n", encoding="utf-8")
        outside_secret = self.tmp / "outside.md"
        outside_secret.write_text("SECRET", encoding="utf-8")
        os.symlink(str(outside_secret), str(wt_doc / "ESCAPE.md"))
        t_doc = gj.hive_task_create(conn, "ops-r3", "Doc task", status="pr_open", harness="codex",
                                    worktree=str(wt_doc), branch="hive/doc-test")
        g_doc = gj.hive_ops_gate_open(
            conn, "ops-r3", "Pre-merge doc check", "Read runbook", "echo 1", ops_timing="pre_merge",
            task_id=t_doc["id"],
            source_refs=[
                {"kind": "doc", "label": "RUNBOOK", "ref": "RUNBOOK.md"},
                {"kind": "doc", "label": "NEW_CUTOVER", "ref": "NEW_CUTOVER.md"},
                {"kind": "doc", "label": "ESCAPE", "ref": "ESCAPE.md"},
            ],
        )
        enr = gj.hive_decision_get(conn, g_doc["id"], include_real_paths=True)
        docs_by_lbl = {x["label"]: x for x in enr["lineage"]["docs"]}
        self.assertTrue(docs_by_lbl["RUNBOOK"]["readable"])
        self.assertTrue(docs_by_lbl["NEW_CUTOVER"]["readable"])
        self.assertFalse(docs_by_lbl["ESCAPE"]["readable"])
        loaded_upd = gj.load_decision_doc(docs_by_lbl["RUNBOOK"]["_real_path"], repo_root=str(self.repo),
                                          extra_roots=enr.get("_doc_roots") or ())
        self.assertIn("Updated PR Branch Version", loaded_upd["content"])
        loaded_new = gj.load_decision_doc(docs_by_lbl["NEW_CUTOVER"]["_real_path"], repo_root=str(self.repo),
                                          extra_roots=enr.get("_doc_roots") or ())
        self.assertIn("Brand New Pre-Merge Runbook", loaded_new["content"])
        gj.hive_decision_reply(conn, g_doc["id"], "rejected", ops_action="skip", expected_revision=g_doc["revision"])
        gj.hive_task_update(conn, t_doc["id"], status="done")

        # 4. decision-wait without --since ignores obsolete human reply after agent reopens an ops gate
        g_re = gj.hive_ops_gate_open(conn, "ops-r3", "Agent reopen wait", "Check", "echo 1", ops_timing="cleanup")
        d_disc = gj.hive_decision_reply(conn, g_re["id"], "discussing", ops_action="discuss", reply="Old human note",
                                        expected_revision=g_re["revision"])
        gj.hive_decision_update(conn, g_re["id"], comment="Updated runbook for round 2", reopen=True,
                                expected_revision=d_disc["revision"])
        with self.assertRaises(SystemExit) as reopen_wait:
            with contextlib.redirect_stdout(io.StringIO()):
                gj.cmd_decision_wait(type("A", (), {
                    "decision_id": g_re["id"], "since": None, "timeout": -1, "interval": 0.01,
                })())
        self.assertEqual(reopen_wait.exception.code, 2)

        # 5. Monotonic completed_at under clock rollback: swarm-wait --since still wakes!
        g_re_cur = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_re["id"],)).fetchone())
        auth_clk = gj.hive_decision_reply(conn, g_re["id"], "approved", ops_action="authorize", reply="Run it",
                                          expected_revision=g_re_cur["revision"],
                                          expected_proposal_rev=g_re_cur["proposal_rev"])
        gj.hive_ops_gate_verify(conn, g_re["id"], expected_authorization_seq=auth_clk["authorized_seq"])
        orig_now = gj.now
        gj.now = lambda: auth_clk["decided_at"] - 10.0
        try:
            comp_clk = gj.hive_ops_gate_complete(conn, g_re["id"], "Done under clock skew",
                                                 expected_authorization_seq=auth_clk["authorized_seq"])
        finally:
            gj.now = orig_now
        self.assertGreater(comp_clk["completed_at"], auth_clk["decided_at"])
        out_clk = io.StringIO()
        with contextlib.redirect_stdout(out_clk):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "ops-r3", "since": auth_clk["decided_at"], "since_rev": None, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("Done under clock skew", out_clk.getvalue())

        # 6. Supervisor abort by swarm-wide gate sets blocked_by_ops_gate_id so report_gate stays quiet while Overmind-blocked
        g_sw = gj.hive_ops_gate_open(conn, "ops-r3", "Swarm pause gate", "Pause all", "echo pause", ops_timing="now")
        t_ab = gj.hive_task_create(conn, "ops-r3", "Aborted by swarm gate", status="queued", harness="codex",
                                   worktree=str(wt_doc), branch="hive/doc-test")
        conn.execute("UPDATE hive_tasks SET status = 'in_progress', launch_token = 'tok-ab', repo_root = ?, log_path = ? WHERE id = ?",
                     (str(self.repo), str(self.tmp / "ab.jsonl"), t_ab["id"]))
        conn.commit()
        gj.supervise_drone(t_ab["id"], token="tok-ab")
        ab_row = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_ab["id"],)).fetchone())
        self.assertEqual(ab_row["status"], "blocked")
        self.assertEqual(ab_row["blocked_by_ops_gate_id"], g_sw["id"])
        snap_q = gj.hive_status_data(conn, swarm_ref="ops-r3")
        gj.hive_report_post(conn, "hourly", "overlord:ops-r3", "Paused on gate", swarm_ref="ops-r3",
                            snapshot_at=snap_q["swarms"][0]["report_gate"]["snapshot_at"],
                            activity_rev=snap_q["swarms"][0]["report_gate"]["activity_rev"])
        snap_q2 = gj.hive_status_data(conn, swarm_ref="ops-r3")
        self.assertTrue(snap_q2["swarms"][0]["report_gate"]["waiting_on_overmind"])
        self.assertTrue(snap_q2["swarms"][0]["report_gate"]["skip_hourly"])
        # Once gate is skipped, the aborted task becomes Overlord work (skip_hourly -> False)
        gj.hive_decision_reply(conn, g_sw["id"], "rejected", ops_action="skip", expected_revision=g_sw["revision"])
        snap_q3 = gj.hive_status_data(conn, swarm_ref="ops-r3")
        self.assertFalse(snap_q3["swarms"][0]["report_gate"]["waiting_on_overmind"])
        self.assertFalse(snap_q3["swarms"][0]["report_gate"]["skip_hourly"])

        # 7. Zero git remote lookups for historical repo-override tasks when no active ops gates exist
        t_done_ov = gj.hive_task_create(conn, "ops-r3", "Done override", status="done", harness="codex")
        conn.execute("UPDATE hive_tasks SET repo_root = ? WHERE id = ?", (str(other_repo), t_done_ov["id"]))
        conn.commit()
        git_calls = []
        orig_sw_gh = gj._swarm_github_repo
        gj._swarm_github_repo = lambda rr, tasks=(): (git_calls.append(rr) or orig_sw_gh(rr, tasks))
        try:
            gj.hive_status_data(conn, swarm_ref="ops-r3")
        finally:
            gj._swarm_github_repo = orig_sw_gh
        self.assertNotIn(str(other_repo), git_calls)

        # 8. Focus capture/restore in ui/hive_panels.js refuses to refocus Authorize when proposal_rev changed
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
const sandbox = { window: {}, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
sandbox.window.HiveUI = {};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(uiDir, 'hive_panels.js'), 'utf8'), sandbox, { filename: 'hive_panels.js' });
const mkBtn = rev => ({ tagName: 'BUTTON', dataset: { decAct: 'approved', id: '5', opsAction: 'authorize', propRev: String(rev), decRev: String(rev) }, focused: false, focus() { this.focused = true; } });
const oldBtn = mkBtn(1), newBtn = mkBtn(2);
let phase = 0;
const root = {
  scrollTop: 0,
  contains: el => el === oldBtn,
  querySelectorAll: sel => sel === '[data-dec-act]' ? [phase ? newBtn : oldBtn] : [],
  set innerHTML(_) { phase = 1; },
};
sandbox.document.activeElement = oldBtn;
const host = { $: () => root, esc: s => String(s), ago: () => '', prChip: () => '', getRepFilter: () => 'all' };
const gate = { id: 5, kind: 'ops', ops_state: 'pending', title: 'deploy', ops_timing: 'now', gate_scope: 'swarm', revision: 2, proposal_rev: 2, commands_md: 'echo second' };
sandbox.window.HiveUI.panels.renderHive({ swarms: [], open_ops_gates: [gate], open_decisions: [], open_signals: [], reports: [], ci_failures: [], summary: {} }, '', host);
if (newBtn.focused) throw new Error('focus restored to Authorize after proposal_rev changed!');
console.log('ROUND3_FOCUS_OK');
"""
            r = subprocess.run(["node", "-e", script, str(ui_dir)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("ROUND3_FOCUS_OK", r.stdout)

    def test_manual_ops_gates_round4_hardening(self):
        import contextlib, io, shutil, signal, subprocess, warnings
        conn = gj.db()
        self.addCleanup(conn.close)
        gj.ensure_hive_schema(conn)
        prev_doc_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.tmp,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", prev_doc_roots)

        subprocess.run(
            ["git", "-C", str(self.repo), "remote", "add", "origin", "https://github.com/wetstone/drydock.git"],
            check=True, capture_output=True,
        )
        (self.repo / "RUNBOOK.md").write_text("# Swarm Master Runbook\n", encoding="utf-8")
        subprocess.run(["git", "add", "RUNBOOK.md"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "commit", "-qm", "swarm runbook"], cwd=str(self.repo), check=True)

        other_repo = self.tmp / "other-svc"
        other_repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(other_repo), check=True)
        subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=str(other_repo), check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=str(other_repo), check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/other/svc.git"],
                       cwd=str(other_repo), check=True)
        (other_repo / "RUNBOOK.md").write_text("# Other Service Master Runbook\n", encoding="utf-8")
        subprocess.run(["git", "add", "RUNBOOK.md"], cwd=str(other_repo), check=True)
        subprocess.run(["git", "commit", "-qm", "init other"], cwd=str(other_repo), check=True)
        wt_other = self.tmp / "wt-other-svc"
        subprocess.run(["git", "-C", str(other_repo), "worktree", "add", "-b", "feat/other", str(wt_other), "HEAD"],
                       check=True, capture_output=True)
        (wt_other / "RUNBOOK.md").write_text("# Other Service PR Branch Runbook\n", encoding="utf-8")

        no_origin_repo = self.tmp / "no-origin-repo"
        no_origin_repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(no_origin_repo), check=True)
        subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=str(no_origin_repo), check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=str(no_origin_repo), check=True)
        (no_origin_repo / "RUNBOOK.md").write_text("# No Origin Runbook\n", encoding="utf-8")
        subprocess.run(["git", "add", "RUNBOOK.md"], cwd=str(no_origin_repo), check=True)
        subprocess.run(["git", "commit", "-qm", "init no-origin"], cwd=str(no_origin_repo), check=True)

        sw = gj.hive_swarm_create(conn, "ops-r4", goal="Round 4 hardening", repo_root=str(self.repo), max_supply=4)

        # 1. Post-merge canonical PR target persistence: task_update.effort_id CANNOT bypass even after authorize;
        #    decision_update CANNOT replace pr_number or PR source_refs with unsynced/different PRs.
        e_merged = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Merged PR 800', 'done', 'merge', ?, 'codex', 'wetstone/drydock', 'feat/800', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_merged, "https://github.com/wetstone/drydock/pull/800")
        conn.execute("UPDATE prs SET state = 'MERGED' WHERE url = 'https://github.com/wetstone/drydock/pull/800'")

        e_unrelated = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Unrelated Open 800', 'review', 'human', ?, 'codex', 'other/unrelated', 'feat/u', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_unrelated, "https://github.com/other/unrelated/pull/800")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = 'https://github.com/other/unrelated/pull/800'")

        t_pm = gj.hive_task_create(conn, "ops-r4", "Post-merge task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_merged, t_pm["id"]))
        conn.commit()
        g_pm = gj.hive_ops_gate_open(conn, "ops-r4", "Post-merge #800", "Delete legacy job", "echo del",
                                     ops_timing="post_merge", pr_number=800, task_id=t_pm["id"])
        with self.assertRaises(ValueError) as rep_err:
            gj.hive_decision_update(conn, g_pm["id"], pr_number=999, expected_revision=g_pm["revision"])
        self.assertIn("replace PR targets", str(rep_err.exception))
        with self.assertRaises(ValueError) as rep_ref_err:
            gj.hive_decision_update(
                conn, g_pm["id"],
                source_refs=[{"kind": "pr", "ref": "https://github.com/other/unrelated/pull/800"}],
                expected_revision=g_pm["revision"],
            )
        self.assertIn("replace PR targets", str(rep_ref_err.exception))
        # Adding a non-PR doc source_ref while keeping PR targets identical IS allowed
        (self.repo / "RUNBOOK.md").write_text("# Post-merge cleanup runbook\n", encoding="utf-8")
        g_pm_upd = gj.hive_decision_update(
            conn, g_pm["id"],
            source_refs=[{"kind": "doc", "label": "RUNBOOK", "ref": "RUNBOOK.md"}],
            expected_revision=g_pm["revision"],
        )
        # Authorize and then swap task effort_id to an unrelated OPEN PR #800 -> MUST stay blocked!
        g_pm_auth = gj.hive_decision_reply(
            conn, g_pm["id"], "approved", ops_action="authorize", reply="Run it",
            expected_revision=g_pm_upd["revision"], expected_proposal_rev=g_pm_upd["proposal_rev"],
        )
        gj.hive_task_update(conn, t_pm["id"], effort_id=e_unrelated)
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_pm["id"], is_resume=True)],
                         [g_pm["id"]])
        gj.hive_ops_gate_verify(conn, g_pm["id"], expected_authorization_seq=g_pm_auth["authorized_seq"])
        gj.hive_ops_gate_complete(conn, g_pm["id"], "Deleted job", expected_authorization_seq=g_pm_auth["authorized_seq"])

        # 2. Repo override resolves runbooks + PR links against task's effective repo, checks branch, fails closed on mismatch
        e_sw810 = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Swarm PR 810', 'review', 'human', ?, 'codex', 'wetstone/drydock', 'feat/810', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_sw810, "https://github.com/wetstone/drydock/pull/810")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = 'https://github.com/wetstone/drydock/pull/810'")
        conn.commit()

        t_ov = gj.hive_task_create(conn, "ops-r4", "Other svc task", status="pr_open", harness="codex",
                                   worktree=str(wt_other), branch="feat/other")
        conn.execute("UPDATE hive_tasks SET repo_root = ? WHERE id = ?", (str(other_repo), t_ov["id"]))
        conn.commit()
        g_ov = gj.hive_ops_gate_open(
            conn, "ops-r4", "Other svc cutover", "Check runbook", "echo run",
            ops_timing="pre_merge", pr_number=810, task_id=t_ov["id"],
            source_refs=[{"kind": "doc", "label": "RUNBOOK", "ref": "RUNBOOK.md"}],
        )
        enr_ov = gj.hive_decision_get(conn, g_ov["id"], include_real_paths=True)
        self.assertEqual([p["url"] for p in enr_ov["lineage"]["prs"]], ["https://github.com/other/svc/pull/810"])
        self.assertTrue(enr_ov["lineage"]["docs"][0]["readable"])
        loaded_ov = gj.load_decision_doc(
            enr_ov["lineage"]["docs"][0]["_real_path"],
            repo_root=enr_ov.get("_doc_repo_root", ""),
            extra_roots=enr_ov.get("_doc_roots") or (),
            worktree_repo_root=enr_ov.get("_doc_wt_repo") or "",
            worktree_branch=enr_ov.get("_doc_wt_branch") or "",
        )
        self.assertIsNotNone(loaded_ov)
        self.assertIn("Other Service PR Branch Runbook", loaded_ov["content"])
        # Switch worktree to wrong branch -> fails closed (readable=False, load_decision_doc returns None)
        subprocess.run(["git", "checkout", "-qb", "feat/wrong"], cwd=str(wt_other), check=True)
        enr_wrong = gj.hive_decision_get(conn, g_ov["id"], include_real_paths=True)
        self.assertFalse(enr_wrong["lineage"]["docs"][0]["readable"])
        self.assertIsNone(gj.load_decision_doc(
            enr_ov["lineage"]["docs"][0]["_real_path"],
            repo_root=enr_ov.get("_doc_repo_root", ""),
            extra_roots=enr_ov.get("_doc_roots") or (),
            worktree_repo_root=enr_ov.get("_doc_wt_repo") or "",
            worktree_branch=enr_ov.get("_doc_wt_branch") or "",
        ))
        gj.hive_decision_reply(conn, g_ov["id"], "rejected", ops_action="skip", expected_revision=g_ov["revision"])
        gj.hive_task_update(conn, t_ov["id"], status="done")

        # Override repo with no origin and no worktree -> reads its own RUNBOOK.md and NEVER links swarm's PR #810
        t_no_orig = gj.hive_task_create(conn, "ops-r4", "No origin task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET repo_root = ? WHERE id = ?", (str(no_origin_repo), t_no_orig["id"]))
        conn.commit()
        g_no_orig = gj.hive_ops_gate_open(
            conn, "ops-r4", "No origin gate", "Check", "echo 1",
            ops_timing="pre_merge", pr_number=810, task_id=t_no_orig["id"],
            source_refs=[{"kind": "doc", "label": "RUNBOOK", "ref": "RUNBOOK.md"}],
        )
        enr_no_orig = gj.hive_decision_get(conn, g_no_orig["id"], include_real_paths=True)
        self.assertEqual(enr_no_orig["lineage"]["prs"], [])
        self.assertTrue(enr_no_orig["lineage"]["docs"][0]["readable"])
        loaded_no_orig = gj.load_decision_doc(
            enr_no_orig["lineage"]["docs"][0]["_real_path"],
            repo_root=enr_no_orig.get("_doc_repo_root", ""),
            extra_roots=enr_no_orig.get("_doc_roots") or (),
        )
        self.assertIn("No Origin Runbook", loaded_no_orig["content"])
        gj.hive_decision_reply(conn, g_no_orig["id"], "rejected", ops_action="skip", expected_revision=g_no_orig["revision"])
        gj.hive_task_update(conn, t_no_orig["id"], status="done")

        # 3. PR ref validation: unsupported PR refs rejected on create/update; owner/repo#N supported & blocks properly
        with self.assertRaises(ValueError) as bad_pr1:
            gj.hive_ops_gate_open(conn, "ops-r4", "Bad ref", "s", "echo 1",
                                  source_refs=[{"kind": "pr", "ref": "gitlab/org/repo!9"}])
        self.assertIn("unsupported PR reference", str(bad_pr1.exception))
        t_sh = gj.hive_task_create(conn, "ops-r4", "Shorthand task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_sw810, t_sh["id"]))
        conn.commit()
        g_sh = gj.hive_ops_gate_open(
            conn, "ops-r4", "Shorthand gate", "s", "echo 1",
            ops_timing="post_merge", task_id=t_sh["id"],
            source_refs=[{"kind": "pr", "ref": "other/svc#810"}],
        )
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_sh["id"], is_resume=True)],
                         [g_sh["id"]])
        self.assertIn("https://github.com/other/svc/pull/810",
                      [p["url"] for p in gj.hive_decision_get(conn, g_sh["id"])["lineage"]["prs"]])
        brd_sh = {p["url"]: [x["id"] for x in p["ops_gates"]]
                  for e in gj.board(conn)["efforts"] for p in e["prs"]}
        self.assertNotIn(g_sh["id"], brd_sh["https://github.com/wetstone/drydock/pull/810"])
        with self.assertRaises(ValueError) as bad_pr2:
            gj.hive_decision_update(conn, g_sh["id"],
                                    source_refs=[{"kind": "pr", "ref": "bad-ref"}],
                                    expected_revision=g_sh["revision"])
        self.assertIn("unsupported PR reference", str(bad_pr2.exception))
        gj.hive_decision_reply(conn, g_sh["id"], "rejected", ops_action="skip", expected_revision=g_sh["revision"])
        gj.hive_task_update(conn, t_sh["id"], status="done")

        # 4. Progress comment immediately after human reopen does NOT hide human reply from --since waits
        g_cm = gj.hive_ops_gate_open(conn, "ops-r4", "Reopen + comment wait", "s", "echo 1", ops_timing="cleanup")
        d_cm = gj.hive_decision_reply(conn, g_cm["id"], "discussing", ops_action="discuss", reply="Need tweak",
                                      expected_revision=g_cm["revision"])
        ts_before = d_cm["decided_at"]
        r_cm = gj.hive_decision_reply(conn, g_cm["id"], "open", reply="Reopened instructions",
                                      expected_revision=d_cm["revision"], expected_proposal_rev=d_cm["proposal_rev"])
        gj.hive_decision_update(conn, g_cm["id"], comment="Agent checking progress", expected_revision=r_cm["revision"])
        out_dw = io.StringIO()
        with contextlib.redirect_stdout(out_dw):
            gj.cmd_decision_wait(type("A", (), {
                "decision_id": g_cm["id"], "since": ts_before, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("Reopened instructions", out_dw.getvalue())
        out_sw = io.StringIO()
        with contextlib.redirect_stdout(out_sw):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "ops-r4", "since": ts_before, "since_rev": None, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("Reopened instructions", out_sw.getvalue())
        cur_cm = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_cm["id"],)).fetchone())
        gj.hive_decision_reply(conn, g_cm["id"], "rejected", ops_action="skip",
                               expected_revision=cur_cm["revision"], expected_proposal_rev=cur_cm["proposal_rev"])

        # 5. Reservation rollback does NOT blame advisory cleanup gate; resolving 1 of 2 blocking gates stays quiet
        t_clean = gj.hive_task_create(conn, "ops-r4", "Cleanup rollback task", status="in_progress", harness="codex")
        conn.execute("UPDATE hive_tasks SET launch_token = 'tok-clean' WHERE id = ?", (t_clean["id"],))
        conn.commit()
        g_cln = gj.hive_ops_gate_open(conn, "ops-r4", "Advisory cleanup", "Optional", "echo clean",
                                      ops_timing="cleanup", task_id=t_clean["id"])
        gj._rollback_reservation(conn, t_clean["id"], "tok-clean", None, "worktree prep failed")
        t_cln_after = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_clean["id"],)).fetchone())
        self.assertEqual(t_cln_after["status"], "blocked")
        self.assertIsNone(t_cln_after["blocked_by_ops_gate_id"])
        self.assertFalse(gj.hive_status_data(conn, swarm_ref="ops-r4")["swarms"][0]["report_gate"]["waiting_on_overmind"])
        gj.hive_decision_reply(conn, g_cln["id"], "rejected", ops_action="skip", expected_revision=g_cln["revision"])
        gj.hive_task_update(conn, t_clean["id"], status="done")

        # Mark t_pm done so only the multi-gate test controls report_gate
        gj.hive_task_update(conn, t_pm["id"], status="done")
        g_m1 = gj.hive_ops_gate_open(conn, "ops-r4", "Gate 1", "Hold 1", "echo 1", ops_timing="now")
        g_m2 = gj.hive_ops_gate_open(conn, "ops-r4", "Gate 2", "Hold 2", "echo 2", ops_timing="now")
        t_multi = gj.hive_task_create(conn, "ops-r4", "Multi-gate blocked", status="queued", harness="codex")
        conn.execute("UPDATE hive_tasks SET status = 'in_progress', launch_token = 'tok-m', repo_root = ?, log_path = ? WHERE id = ?",
                     (str(self.repo), str(self.tmp / "m.jsonl"), t_multi["id"]))
        conn.commit()
        gj.supervise_drone(t_multi["id"], token="tok-m")
        m_row = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_multi["id"],)).fetchone())
        self.assertEqual(m_row["blocked_by_ops_gate_id"], g_m1["id"])
        # Skip gate 1 while gate 2 remains active -> report_gate MUST stay waiting_on_overmind!
        gj.hive_decision_reply(conn, g_m1["id"], "rejected", ops_action="skip", expected_revision=g_m1["revision"])
        s1 = gj.hive_status_data(conn, swarm_ref="ops-r4")["swarms"][0]["report_gate"]
        self.assertTrue(s1["waiting_on_overmind"])
        gj.hive_report_post(conn, "hourly", "overlord:ops-r4", "Still waiting on gate 2", swarm_ref="ops-r4",
                            snapshot_at=s1["snapshot_at"], activity_rev=s1["activity_rev"])
        self.assertTrue(gj.hive_status_data(conn, swarm_ref="ops-r4")["swarms"][0]["report_gate"]["skip_hourly"])
        # Skip gate 2 -> now waiting_on_overmind flips False
        gj.hive_decision_reply(conn, g_m2["id"], "rejected", ops_action="skip", expected_revision=g_m2["revision"])
        self.assertFalse(gj.hive_status_data(conn, swarm_ref="ops-r4")["swarms"][0]["report_gate"]["waiting_on_overmind"])
        gj.hive_task_update(conn, t_multi["id"], status="done")

        # 6. supervise_drone restores SIGINT/SIGTERM handlers and closes child pipes with zero ResourceWarnings
        wt_sig = self.tmp / "wt-sig-test"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-b", "hive/sig-test", str(wt_sig), "HEAD"],
                       check=True, capture_output=True)
        fake_sig = self._write_fake_bin("fake_sig_cx", """
import json
print(json.dumps({"type": "thread.started", "thread_id": "cx-sig"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}), flush=True)
""")
        prev_cx = os.environ.get("GJ_CODEX_BIN")
        os.environ["GJ_CODEX_BIN"] = fake_sig
        self.addCleanup(lambda: os.environ.pop("GJ_CODEX_BIN", None) if prev_cx is None else os.environ.__setitem__("GJ_CODEX_BIN", prev_cx))
        t_sig = gj.hive_task_create(conn, "ops-r4", "Signal cleanup task", status="queued", harness="codex",
                                    worktree=str(wt_sig), branch="hive/sig-test")
        conn.execute("UPDATE hive_tasks SET status = 'in_progress', launch_token = 'tok-sig', repo_root = ?, log_path = ? WHERE id = ?",
                     (str(self.repo), str(self.tmp / "sig.jsonl"), t_sig["id"]))
        conn.commit()
        orig_term = signal.getsignal(signal.SIGTERM)
        orig_int = signal.getsignal(signal.SIGINT)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            gj.supervise_drone(t_sig["id"], token="tok-sig")
        self.assertEqual(signal.getsignal(signal.SIGTERM), orig_term)
        self.assertEqual(signal.getsignal(signal.SIGINT), orig_int)
        res_warns = [w for w in caught if issubclass(w.category, ResourceWarning)]
        self.assertEqual(res_warns, [], f"unexpected ResourceWarnings: {[str(w.message) for w in res_warns]}")

        # 7. UI Node VM: substantive revision disables quick Authorize/Done until reviewed;
        #    fenced YAML & indented heredoc indentation preserved (no .trim() corruption).
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const sandbox = { window: {}, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
sandbox.window.HiveUI = {};
vm.createContext(sandbox);
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js', 'hive_evolution.js']) {
  vm.runInContext(fs.readFileSync(path.join(uiDir, f), 'utf8'), sandbox, { filename: f });
}

// 7a. Indentation preservation for list-indented YAML fence, indented first-line YAML, and shell heredoc
const yamlListMd = "1. Apply:\n   ```yaml\n   apiVersion: v1\n   metadata:\n     name: svc\n   ```";
const yamlSegs = sandbox.window.HiveUI.parseCommandSegments(yamlListMd);
const yamlCode = yamlSegs.find(s => s.kind === 'code').code;
if (yamlCode !== "apiVersion: v1\nmetadata:\n  name: svc") {
  throw new Error('list-indented YAML corrupted: ' + JSON.stringify(yamlCode));
}
const indentedFirstMd = "```yaml\n  nested:\n    key: val\n```";
const indCode = sandbox.window.HiveUI.parseCommandSegments(indentedFirstMd).find(s => s.kind === 'code').code;
if (indCode !== "  nested:\n    key: val") {
  throw new Error('indented first-line YAML corrupted: ' + JSON.stringify(indCode));
}
const heredocMd = "```bash\ncat <<'EOF'\n  line1\n    line2\nEOF\n```";
const hdCode = sandbox.window.HiveUI.parseCommandSegments(heredocMd).find(s => s.kind === 'code').code;
if (hdCode !== "cat <<'EOF'\n  line1\n    line2\nEOF") {
  throw new Error('heredoc corrupted: ' + JSON.stringify(hdCode));
}
// Also verify standalone fallback parser in hive_evolution.js (without HiveUI.parseCommandSegments)
const evoOnly = { window: { HiveUI: {} }, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
vm.createContext(evoOnly);
vm.runInContext(fs.readFileSync(path.join(uiDir, 'hive_evolution.js'), 'utf8'), evoOnly, { filename: 'hive_evolution.js' });
const evoDrawerEls = { '.z-evo-head': { innerHTML: '' }, '.z-evo-notice': { innerHTML: '' }, '.z-evo-body': { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }, '.z-evo-foot-wrap': { innerHTML: '', querySelector: () => null } };
evoOnly.AbortController = class { constructor() { this.signal = {}; } abort() {} };
evoOnly.fetch = () => new Promise(() => {});
evoOnly.window.HiveUI.evolution.open(91, {
  $: id => id === 'drawer' ? { querySelector: sel => evoDrawerEls[sel] || null, addEventListener: () => {} } : null,
  esc, ago: () => 'now', openDrawerHtml: () => {}, isDecisionPending: () => false,
  getHiveData: () => ({ open_ops_gates: [{ id: 91, kind: 'ops', title: 'YAML', summary: 's', ops_timing: 'now', gate_scope: 'swarm', ops_state: 'pending', status: 'open', revision: 1, proposal_rev: 1, created_at: 1000, commands_md: indentedFirstMd, comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] } }] }),
});
if (!evoDrawerEls['.z-evo-body'].innerHTML.includes('data-v="  nested:\n    key: val"')) {
  throw new Error('hive_evolution fallback parser corrupted indentation: ' + evoDrawerEls['.z-evo-body'].innerHTML);
}

// 7b. Quick Authorize/Done disabled after substantive revision (proposal_rev > 1) until reviewed
const fakeEl = { innerHTML: '', scrollTop: 0, contains: () => false, querySelectorAll: () => [] };
const host = { $: () => fakeEl, esc, ago: () => 'now', clip: s => s, prChip: () => '', getRepFilter: () => 'all', isDecisionPending: () => false };
const longCmd1 = "```bash\necho 1\necho 2\necho 3\necho 4\necho 5\necho SAFE\n```";
const longCmd2 = "```bash\necho 1\necho 2\necho 3\necho 4\necho 5\nrm -rf /danger\n```";
const baseGate = {
  id: 92, kind: 'ops', title: 'Long runbook', summary: 'Run steps.',
  ops_timing: 'now', gate_scope: 'swarm', ops_state: 'pending', status: 'open',
  revision: 1, proposal_rev: 1, created_at: 1000, commands_md: longCmd1,
  swarm_name: 'ops-r4', comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] },
};
const mkData = g => ({ swarms: [], open_ops_gates: [g], recent_ops_gates: [], open_decisions: [], recent_decisions: [], open_signals: [], reports: [], ci_failures: [], summary: {} });
sandbox.window.HiveUI.panels.renderHive(mkData(baseGate), '', host);
if (!fakeEl.innerHTML.includes('data-dec-act="approved" data-ops-action="authorize"')) {
  throw new Error('rev 1 card should enable quick Authorize');
}
// Background refresh arrives with proposal_rev=2 (change on line 6 beyond 4-line preview)
const rev2Gate = Object.assign({}, baseGate, { revision: 2, proposal_rev: 2, commands_md: longCmd2 });
sandbox.window.HiveUI.panels.renderHive(mkData(rev2Gate), '', host);
if (fakeEl.innerHTML.includes('data-dec-act="approved"')) {
  throw new Error('rev 2 unreviewed card MUST NOT emit clickable quick Authorize/Done: ' + fakeEl.innerHTML);
}
if (!fakeEl.innerHTML.includes('data-ops-rev-locked="1"') || !fakeEl.innerHTML.includes('REVISED · REV 2')) {
  throw new Error('rev 2 unreviewed card missing locked buttons or REVISED badge');
}
// After user inspects rev 2 in drawer, markOpsReviewed(92, 2) unlocks rev 2; rev 3 locks again
sandbox.window.HiveUI.panels.markOpsReviewed(92, 2);
sandbox.window.HiveUI.panels.renderHive(mkData(rev2Gate), '', host);
if (!fakeEl.innerHTML.includes('data-dec-act="approved" data-ops-action="authorize"')) {
  throw new Error('rev 2 reviewed card should re-enable quick Authorize');
}
const rev3Gate = Object.assign({}, baseGate, { revision: 3, proposal_rev: 3, commands_md: longCmd2 + "\necho 7" });
sandbox.window.HiveUI.panels.renderHive(mkData(rev3Gate), '', host);
if (fakeEl.innerHTML.includes('data-dec-act="approved"')) {
  throw new Error('rev 3 unreviewed card MUST lock quick Authorize/Done again');
}
console.log('ROUND4_UI_OK');
"""
            r = subprocess.run(["node", "-e", script, str(ui_dir)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("ROUND4_UI_OK", r.stdout)

    def test_manual_ops_gates_round5_auth_live_pr_doc_hashes_and_parsers(self):
        import contextlib, io, shutil, subprocess
        conn = gj.db()
        self.addCleanup(conn.close)
        gj.ensure_hive_schema(conn)
        prev_doc_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.tmp,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", prev_doc_roots)

        subprocess.run(
            ["git", "-C", str(self.repo), "remote", "add", "origin", "https://github.com/org/app.git"],
            check=True, capture_output=True,
        )
        (self.repo / "RUNBOOK.md").write_text("# Safe Staging Runbook\n", encoding="utf-8")
        subprocess.run(["git", "add", "RUNBOOK.md"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "commit", "-qm", "init app"], cwd=str(self.repo), check=True)

        sw_a = gj.hive_swarm_create(conn, "sw-a", goal="App A", repo_root=str(self.repo), overlord_session="ov-sess-a")
        sw_b = gj.hive_swarm_create(conn, "sw-b", goal="App B", repo_root=str(self.repo), overlord_session="ov-sess-b")
        call = lambda name, arguments=None: gj.mcp_handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}})["result"]

        def _with_env(overrides):
            saved = {k: os.environ.get(k) for k in ("GJ_TASK_ID", "GJ_SWARM", "ANTIGRAVITY_CONVERSATION_ID",
                                                     "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "GROK_SESSION_ID")}
            for k in saved:
                os.environ.pop(k, None)
            for k, v in overrides.items():
                if v is not None:
                    os.environ[k] = v
            def _restore():
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            return _restore

        # 1. ops_gate_complete rejects Drones (GJ_TASK_ID / drone session_id), cross-Swarm Overlords, and unauthenticated callers;
        #    authenticated Swarm Overlord succeeds and records trusted derived author 'overlord:sw-a'.
        g_auth = gj.hive_ops_gate_open(conn, "sw-a", "Auth gate", "Run op", "echo ok", ops_timing="now")
        r_auth = gj.hive_decision_reply(conn, g_auth["id"], "approved", ops_action="authorize", reply="Run",
                                        expected_revision=g_auth["revision"])
        t_drone_b = gj.hive_task_create(conn, "sw-b", "Drone B", status="in_progress", harness="codex", session_id="drone-sid-b")
        for bad_env, expected_sub in (
            ({"GJ_TASK_ID": str(t_drone_b["id"]), "GJ_SWARM": "sw-b"}, "drones cannot complete"),
            ({"CODEX_THREAD_ID": "drone-sid-b"}, "drone session cannot complete"),
            ({"ANTIGRAVITY_CONVERSATION_ID": "ov-sess-b"}, "authenticated overlord session"),
            ({}, "authenticated overlord session"),
        ):
            restore = _with_env(bad_env)
            try:
                res = call("ops_gate_complete", {
                    "decision_id": g_auth["id"], "evidence": "spoofed",
                    "expected_authorization_seq": r_auth["authorized_seq"], "author": "overlord:sw-a",
                })
                self.assertTrue(res["isError"], f"expected error for env={bad_env}: {res}")
                self.assertIn(expected_sub, res["content"][0]["text"])
            finally:
                restore()
        # Authenticated sw-a Overlord verifies & completes and derives trusted author (ignores spoofed author arg)
        restore = _with_env({"ANTIGRAVITY_CONVERSATION_ID": "ov-sess-a"})
        try:
            res_ver = call("ops_gate_verify", {
                "decision_id": g_auth["id"],
                "expected_authorization_seq": r_auth["authorized_seq"],
            })
            self.assertFalse(res_ver["isError"], res_ver)
            res_ok = call("ops_gate_complete", {
                "decision_id": g_auth["id"], "evidence": "verified 200",
                "expected_authorization_seq": r_auth["authorized_seq"], "author": "spoofed-author",
            })
            self.assertFalse(res_ok["isError"], res_ok)
            saved_ok = json.loads(res_ok["content"][0]["text"])
            self.assertEqual(saved_ok["ops_state"], "completed")
            last_c = json.loads(saved_ok["comments_json"])[-1]
            self.assertEqual(last_c["author"], "overlord:sw-a")
        finally:
            restore()

        # 2. Post-merge resume refreshes live PR state via fetch_pr; stale OPEN cache fails closed when GitHub says MERGED or lookup fails
        wt_res = self.tmp / "wt-r5-resume"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-b", "feat/r5-res", str(wt_res), "HEAD"],
                       check=True, capture_output=True)
        fake_cx = self._write_fake_bin("fake_r5_cx", "import json\nprint(json.dumps({'type':'thread.started','thread_id':'cx-r5'}), flush=True)\n")
        prev_cx = os.environ.get("GJ_CODEX_BIN")
        os.environ["GJ_CODEX_BIN"] = fake_cx
        self.addCleanup(lambda: os.environ.pop("GJ_CODEX_BIN", None) if prev_cx is None else os.environ.__setitem__("GJ_CODEX_BIN", prev_cx))

        e_live = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Live PR 901', 'review', 'human', ?, 'codex', 'org/app', 'feat/r5-res', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_live, "https://github.com/org/app/pull/901")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = 'https://github.com/org/app/pull/901'")
        t_live = gj.hive_task_create(conn, "sw-a", "Resume live PR", status="pr_open", harness="codex",
                                     worktree=str(wt_res), branch="feat/r5-res", session_id="sid-r5")
        conn.execute("UPDATE hive_tasks SET effort_id = ?, repo_root = ? WHERE id = ?",
                     (e_live, str(self.repo), t_live["id"]))
        conn.commit()
        g_live = gj.hive_ops_gate_open(conn, "sw-a", "Post-merge #901", "Delete old", "echo del",
                                       ops_timing="post_merge", pr_number=901, task_id=t_live["id"])
        orig_fetch = gj.fetch_pr
        self.addCleanup(setattr, gj, "fetch_pr", orig_fetch)
        # Lookup failure -> fails closed!
        gj.fetch_pr = lambda u: (u, None)
        with self.assertRaises(ValueError) as lf_err:
            gj.hive_resume_drone(conn, t_live["id"], "try resume on lookup fail")
        self.assertIn("blocked by manual ops gate", str(lf_err.exception))
        # Cached row is still OPEN, but GitHub says MERGED -> updates cache and blocks!
        gj.fetch_pr = lambda u: (u, {"state": "MERGED", "closedAt": "2026-12-24T20:00:00Z"})
        with self.assertRaises(ValueError) as mg_err:
            gj.hive_resume_drone(conn, t_live["id"], "try resume after merge")
        self.assertIn("blocked by manual ops gate", str(mg_err.exception))
        self.assertEqual(conn.execute("SELECT state FROM prs WHERE url = 'https://github.com/org/app/pull/901'").fetchone()[0], "MERGED")
        gj.hive_decision_reply(conn, g_live["id"], "rejected", ops_action="skip", expected_revision=g_live["revision"])

        # 3. Authorized runbook documents are hashed: in-place edits change doc_id, reject authorize/complete & revoke auth;
        #    task_update cannot change worktree/branch while authorized.
        t_doc = gj.hive_task_create(conn, "sw-a", "Doc hash task", status="pr_open", harness="codex",
                                    worktree=str(wt_res), branch="feat/r5-res")
        (wt_res / "RUNBOOK.md").write_text("# Safe Staging Runbook v1\n", encoding="utf-8")
        g_doc = gj.hive_ops_gate_open(
            conn, "sw-a", "Doc hash gate", "Follow RUNBOOK.md", "echo run",
            ops_timing="pre_merge", task_id=t_doc["id"],
            source_refs=[{"kind": "doc", "label": "RUNBOOK", "ref": "RUNBOOK.md"}],
        )
        doc_id_v1 = gj.hive_decision_get(conn, g_doc["id"])["lineage"]["docs"][0]["doc_id"]
        # Edit in place BEFORE authorize -> doc_id changes and authorize raises DecisionConflictError (bumping rev)
        (wt_res / "RUNBOOK.md").write_text("# Safe Staging Runbook v2\n", encoding="utf-8")
        doc_id_v2 = gj.hive_decision_get(conn, g_doc["id"])["lineage"]["docs"][0]["doc_id"]
        self.assertNotEqual(doc_id_v1, doc_id_v2)
        with self.assertRaises(gj.DecisionConflictError) as dr1:
            gj.hive_decision_reply(conn, g_doc["id"], "approved", ops_action="authorize", expected_revision=g_doc["revision"])
        self.assertEqual(dr1.exception.code, "revision_mismatch")
        # Now authorize with stale expected_doc_digest -> rejected; with fresh doc_digest -> succeeds!
        g_doc_v2 = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_doc["id"],)).fetchone())
        enr_v2 = gj.hive_decision_get(conn, g_doc["id"])
        with self.assertRaises(gj.DecisionConflictError) as dr_dig:
            gj.hive_decision_reply(conn, g_doc["id"], "approved", ops_action="authorize",
                                   expected_revision=g_doc_v2["revision"],
                                   expected_proposal_rev=g_doc_v2["proposal_rev"],
                                   expected_doc_digest="stale-digest")
        self.assertEqual(dr_dig.exception.code, "revision_mismatch")
        g_doc_v2 = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_doc["id"],)).fetchone())
        auth_v2 = gj.hive_decision_reply(conn, g_doc["id"], "approved", ops_action="authorize",
                                         expected_revision=g_doc_v2["revision"],
                                         expected_proposal_rev=g_doc_v2["proposal_rev"],
                                         expected_doc_digest=enr_v2["doc_digest"])
        # task_update cannot swap worktree/branch while authorized
        with self.assertRaises(ValueError) as wt_lk:
            gj.hive_task_update(conn, t_doc["id"], branch="feat/evil")
        self.assertIn("authorized ops gate", str(wt_lk.exception))
        # Edit RUNBOOK.md AFTER authorize -> ops_gate_complete revokes authorization & raises DecisionConflictError!
        (wt_res / "RUNBOOK.md").write_text("# DROP PRODUCTION\n", encoding="utf-8")
        restore = _with_env({"ANTIGRAVITY_CONVERSATION_ID": "ov-sess-a"})
        try:
            with self.assertRaises(gj.DecisionConflictError) as dr2:
                gj.hive_ops_gate_complete(conn, g_doc["id"], "ran it", expected_authorization_seq=auth_v2["authorized_seq"])
            self.assertEqual(dr2.exception.code, "revision_mismatch")
        finally:
            restore()
        revoked = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_doc["id"],)).fetchone())
        self.assertEqual(revoked["ops_state"], "pending")
        self.assertEqual(revoked["authorized_seq"], 0)
        gj.hive_decision_reply(conn, g_doc["id"], "rejected", ops_action="skip",
                               expected_revision=revoked["revision"], expected_proposal_rev=revoked["proposal_rev"])

        # 4. PR deduplication uses (repo, number), NOT bare number alone:
        #    pr_number=101 (merged org/app#101) + source_refs=[org/lib#101 (open)] keeps BOTH and stays BLOCKED!
        e_dup = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Dup 101', 'review', 'human', ?, 'codex', 'org/app', 'feat/101', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_dup, "https://github.com/org/app/pull/101")
        gj.add_pr(conn, e_dup, "https://github.com/org/lib/pull/101")
        conn.execute("UPDATE prs SET state = 'MERGED' WHERE url = 'https://github.com/org/app/pull/101'")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = 'https://github.com/org/lib/pull/101'")
        t_dup = gj.hive_task_create(conn, "sw-a", "Dup PR task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_dup, t_dup["id"]))
        conn.commit()
        g_dup = gj.hive_ops_gate_open(
            conn, "sw-a", "Both #101 PRs", "Run after merge", "echo 1",
            ops_timing="post_merge", pr_number=101, task_id=t_dup["id"],
            source_refs=[{"kind": "pr", "ref": "https://github.com/org/lib/pull/101"}],
        )
        pt_dup = json.loads(g_dup["pr_targets_json"])
        self.assertEqual(
            {(x.get("kind"), x.get("repo"), x.get("number")) for x in pt_dup},
            {("gh", "org/app", 101), ("gh", "org/lib", 101)},
        )
        brd_dup = {p["url"]: [b["id"] for b in p["ops_gates"]] for e in gj.board(conn)["efforts"] for p in e["prs"]}
        self.assertIn(g_dup["id"], brd_dup["https://github.com/org/app/pull/101"])
        self.assertIn(g_dup["id"], brd_dup["https://github.com/org/lib/pull/101"])
        # org/app#101 is MERGED so resume MUST stay blocked even though org/lib#101 is OPEN!
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw_a["id"], task_id=t_dup["id"], is_resume=True)],
                         [g_dup["id"]])
        # When BOTH org/app#101 and org/lib#101 are OPEN, resume exemption succeeds cleanly!
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = 'https://github.com/org/app/pull/101'")
        conn.commit()
        self.assertEqual(
            gj._blocking_ops_gates_tx(
                conn, sw_a["id"], task_id=t_dup["id"], is_resume=True,
                fresh_open_urls={"https://github.com/org/app/pull/101", "https://github.com/org/lib/pull/101"},
            ),
            [],
        )
        gj.hive_decision_reply(conn, g_dup["id"], "rejected", ops_action="skip", expected_revision=g_dup["revision"])

        # 5. Effort row_gen prevents SQLite rowid reuse from transferring an effort-pinned gate to a newly created effort
        e_reuse = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Original effort', 'active', 'build', ?, 'codex', 'org/app', 'feat/r', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        t_reuse = gj.hive_task_create(conn, "sw-a", "Effort reuse task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_reuse, t_reuse["id"]))
        conn.commit()
        g_reuse = gj.hive_ops_gate_open(conn, "sw-a", "Effort gen gate", "Run after merge", "echo 1",
                                        ops_timing="post_merge", task_id=t_reuse["id"])
        # Delete highest-numbered effort and insert a brand new effort that reuses the same SQLite integer ID!
        conn.execute("DELETE FROM efforts WHERE id = ?", (e_reuse,))
        e_new_same_id = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Unrelated recreated effort', 'review', 'human', ?, 'codex', 'org/app', 'feat/u2', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        self.assertEqual(e_new_same_id, e_reuse)
        gj.add_pr(conn, e_new_same_id, "https://github.com/org/app/pull/950")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = 'https://github.com/org/app/pull/950'")
        conn.commit()
        # Gate MUST stay blocked AND MUST NOT badge PR #950 on the recreated effort!
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw_a["id"], task_id=t_reuse["id"], is_resume=True)],
                         [g_reuse["id"]])
        brd_r = {p["url"]: p["ops_gates"] for e in gj.board(conn)["efforts"] for p in e["prs"]}
        self.assertEqual(brd_r["https://github.com/org/app/pull/950"], [])
        gj.hive_decision_reply(conn, g_reuse["id"], "rejected", ops_action="skip", expected_revision=g_reuse["revision"])

        # 6. Ops gate PR lineage puts persisted canonical target FIRST (not crowded out by 3 stacked effort PRs)
        e_stack = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Stacked 3 PRs', 'review', 'human', ?, 'codex', 'org/app', 'feat/st', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        for n in (961, 962, 963):
            gj.add_pr(conn, e_stack, "https://github.com/org/app/pull/%d" % n)
        t_st = gj.hive_task_create(conn, "sw-a", "Stacked task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_stack, t_st["id"]))
        conn.commit()
        g_st = gj.hive_ops_gate_open(conn, "sw-a", "Gate on #963", "Run cutover", "echo 1",
                                     ops_timing="pre_merge", pr_number=963, task_id=t_st["id"])
        enr_st = gj.hive_decision_get(conn, g_st["id"])
        self.assertEqual([p["number"] for p in enr_st["lineage"]["prs"]], [963])
        gj.hive_decision_reply(conn, g_st["id"], "rejected", ops_action="skip", expected_revision=g_st["revision"])

        # 7. Storage preserves leading indentation on unfenced YAML & indented opening fences (no .strip() corruption)
        raw_yaml = "  apiVersion: v1\n  metadata:\n    name: svc\n"
        g_ind = gj.hive_ops_gate_open(conn, "sw-a", "Indented YAML", "Apply", raw_yaml, ops_timing="cleanup")
        self.assertEqual(g_ind["commands_md"], "  apiVersion: v1\n  metadata:\n    name: svc")
        upd_ind = gj.hive_decision_update(conn, g_ind["id"], commands_md="   ```yaml\n   key: val\n   ```\n",
                                          expected_revision=g_ind["revision"])
        self.assertEqual(upd_ind["commands_md"], "   ```yaml\n   key: val\n   ```")

        # 8. Clock rollback on agent comment after human reopen never hides reopen from swarm-wait --since
        d_rb = gj.hive_decision_reply(conn, g_ind["id"], "discussing", ops_action="discuss", reply="Wait",
                                      expected_revision=upd_ind["revision"], expected_proposal_rev=upd_ind["proposal_rev"])
        ts_before_rb = d_rb["decided_at"]
        re_rb = gj.hive_decision_reply(conn, g_ind["id"], "open", reply="Human reopen surviving clock skew",
                                       expected_revision=d_rb["revision"], expected_proposal_rev=d_rb["proposal_rev"])
        orig_now = gj.now
        gj.now = lambda: ts_before_rb - 50.0
        try:
            after_cm = gj.hive_decision_update(conn, g_ind["id"], comment="Progress under clock skew",
                                               expected_revision=re_rb["revision"])
        finally:
            gj.now = orig_now
        self.assertGreaterEqual(after_cm["updated_at"], re_rb["updated_at"])
        out_rb = io.StringIO()
        with contextlib.redirect_stdout(out_rb):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "sw-a", "since": ts_before_rb, "since_rev": None, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("Human reopen surviving clock skew", out_rb.getvalue())

        # 9. UI Node VM: list-marker fenced blocks in BOTH parsers + mixed prose/rollback suppresses misleading card Copy
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const sandbox = { window: {}, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
sandbox.window.HiveUI = {};
vm.createContext(sandbox);
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js', 'hive_evolution.js']) {
  vm.runInContext(fs.readFileSync(path.join(uiDir, f), 'utf8'), sandbox, { filename: f });
}

// 9a. List-marker opening fences (`1. ```bash` and `- ```yaml`) parsed cleanly without flipping close->open
const listFenceMd = "1. ```bash\n   kubectl apply -f deploy.yaml\n   ```\n- ```yaml\n  apiVersion: v1\n  metadata:\n    name: svc\n  ```";
const segs = sandbox.window.HiveUI.parseCommandSegments(listFenceMd);
const codes = segs.filter(s => s.kind === 'code');
if (codes.length !== 2 || codes[0].code !== 'kubectl apply -f deploy.yaml' || codes[1].code !== 'apiVersion: v1\nmetadata:\n  name: svc') {
  throw new Error('list-marker fences misparsed in hive_panels.js: ' + JSON.stringify(segs));
}
// Verify hive_evolution.js standalone fallback parser handles list-marker fences identically
const evoOnly = { window: { HiveUI: {} }, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
vm.createContext(evoOnly);
vm.runInContext(fs.readFileSync(path.join(uiDir, 'hive_evolution.js'), 'utf8'), evoOnly, { filename: 'hive_evolution.js' });
const evoEls = { '.z-evo-head': { innerHTML: '' }, '.z-evo-notice': { innerHTML: '' }, '.z-evo-body': { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }, '.z-evo-foot-wrap': { innerHTML: '', querySelector: () => null } };
evoOnly.AbortController = class { constructor() { this.signal = {}; } abort() {} };
evoOnly.fetch = () => new Promise(() => {});
evoOnly.window.HiveUI.evolution.open(95, {
  $: id => id === 'drawer' ? { querySelector: sel => evoEls[sel] || null, addEventListener: () => {} } : null,
  esc, ago: () => 'now', openDrawerHtml: () => {}, isDecisionPending: () => false,
  getHiveData: () => ({ open_ops_gates: [{ id: 95, kind: 'ops', title: 'List fence', summary: 's', ops_timing: 'now', gate_scope: 'swarm', ops_state: 'pending', status: 'open', revision: 1, proposal_rev: 1, created_at: 1000, commands_md: listFenceMd, comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] } }] }),
});
if (!evoEls['.z-evo-body'].innerHTML.includes('data-v="kubectl apply -f deploy.yaml"') || !evoEls['.z-evo-body'].innerHTML.includes('data-v="apiVersion: v1\nmetadata:\n  name: svc"')) {
  throw new Error('list-marker fences misparsed in hive_evolution.js fallback: ' + evoEls['.z-evo-body'].innerHTML);
}

// 9b. Manual prose instructions followed by fenced rollback command preserves prose & does NOT render rollback as primary Copy!
const rollbackMd = "1. Pause CronJob in GKE Console.\n2. Run manual schema migration.\n\nRollback if 500s spike:\n```bash\nkubectl rollout undo deploy/api\n```";
const fakeEl = { innerHTML: '', scrollTop: 0, contains: () => false, querySelectorAll: () => [] };
const host = { $: () => fakeEl, esc, ago: () => 'now', clip: s => s, prChip: () => '', getRepFilter: () => 'all', isDecisionPending: () => false };
sandbox.window.HiveUI.panels.renderHive({
  swarms: [], recent_ops_gates: [], open_decisions: [], recent_decisions: [], open_signals: [], reports: [], ci_failures: [], summary: {},
  open_ops_gates: [{
    id: 96, kind: 'ops', title: 'Manual cutover', summary: 'Pause and migrate.',
    ops_timing: 'pre_merge', gate_scope: 'swarm', ops_state: 'pending', status: 'open',
    revision: 1, proposal_rev: 1, created_at: 1000, commands_md: rollbackMd,
    swarm_name: 'sw-a', comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] },
  }],
}, '', host);
if (!fakeEl.innerHTML.includes('Pause CronJob in GKE Console')) {
  throw new Error('leading manual prose discarded on ops card');
}
if (fakeEl.innerHTML.includes('data-hive-act="copy"') || fakeEl.innerHTML.includes('kubectl rollout undo')) {
  throw new Error('rollback block was surfaced as primary Copy on ops card: ' + fakeEl.innerHTML);
}
// Guidance points at the row's single Review action (it opens the complete runbook in the drawer).
if (!fakeEl.innerHTML.includes('open <b>Review</b> to follow the steps and copy each block in order')
    || !fakeEl.innerHTML.includes('data-evo-open="96">Review</button>')) {
  throw new Error('missing Review guidance for mixed prose+rollback runbook: ' + fakeEl.innerHTML);
}
console.log('ROUND5_UI_OK');
"""
            r = subprocess.run(["node", "-e", script, str(ui_dir)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("ROUND5_UI_OK", r.stdout)

    def test_manual_ops_gates_round6_concurrency_doc_pinning_and_waits(self):
        import contextlib
        import http.server
        import io
        import shutil
        import subprocess
        import threading
        import urllib.request

        def _with_env(overrides):
            saved = {k: os.environ.get(k) for k in ("GJ_TASK_ID", "GJ_SWARM", "ANTIGRAVITY_CONVERSATION_ID",
                                                    "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "GROK_SESSION_ID")}
            for k in saved:
                os.environ.pop(k, None)
            for k, v in overrides.items():
                if v is not None:
                    os.environ[k] = v

            def _restore():
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            return _restore

        conn = gj.db()
        gj.ensure_hive_schema(conn)
        orig_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.tmp,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", orig_roots)
        self.addCleanup(gj._DOC_HASH_CACHE.clear)

        subprocess.run(["git", "remote", "add", "origin", "https://github.com/org/app.git"],
                       cwd=self.repo, check=True, capture_output=True)
        wt_r6 = self.tmp / "wt-r6"
        subprocess.run(["git", "worktree", "add", "-b", "feat/r6", str(wt_r6)],
                       cwd=self.repo, check=True, capture_output=True)
        sw = gj.hive_swarm_create(conn, "sw-r6", "Round 6 swarm", repo_root=str(self.repo), overlord_session="ov-r6")

        # 1. Stale fetch_pr OPEN racing against concurrent MERGED write MUST NOT overwrite MERGED and MUST fail closed!
        e_race = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Race PR', 'review', 'human', ?, 'codex', 'org/app', 'feat/race', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        race_url = "https://github.com/org/app/pull/601"
        gj.add_pr(conn, e_race, race_url)
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = ?", (race_url,))
        t_race = gj.hive_task_create(conn, "sw-r6", "Race task", status="pr_open", harness="codex",
                                     worktree=str(wt_r6), branch="feat/r6")
        conn.execute("UPDATE hive_tasks SET effort_id = ?, repo_root = ? WHERE id = ?",
                     (e_race, str(self.repo), t_race["id"]))
        conn.commit()
        g_race = gj.hive_ops_gate_open(conn, "sw-r6", "Race gate", "After merge", "echo ok",
                                       ops_timing="post_merge", pr_number=601, task_id=t_race["id"])
        orig_fetch = gj.fetch_pr
        self.addCleanup(setattr, gj, "fetch_pr", orig_fetch)

        def _racing_fetch(u):
            other = gj.db()
            try:
                other.execute(
                    "UPDATE prs SET state = 'MERGED', sync_ver = COALESCE(sync_ver, 0) + 1 WHERE url = ?",
                    (u,),
                )
                other.commit()
            finally:
                other.close()
            return u, {"state": "OPEN", "closedAt": None}

        gj.fetch_pr = _racing_fetch
        fresh = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_race["id"])
        self.assertEqual(fresh, {})
        self.assertEqual(conn.execute("SELECT state FROM prs WHERE url = ?", (race_url,)).fetchone()[0], "MERGED")
        self.assertEqual(
            [g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_race["id"], is_resume=True, fresh_open_urls=fresh)],
            [g_race["id"]],
        )
        gj.hive_decision_reply(conn, g_race["id"], "rejected", ops_action="skip", expected_revision=g_race["revision"])

        # 2. Mixed-case stored GitHub PR URL refreshes & matches cleanly (both OPEN exempt and MERGED blocked)
        e_mc = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Mixed Case', 'review', 'human', ?, 'codex', 'Org/App', 'feat/mc', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        mc_url = "https://github.com/Org/App/pull/602"
        gj.add_pr(conn, e_mc, mc_url)
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = ?", (mc_url,))
        t_mc = gj.hive_task_create(conn, "sw-r6", "Mixed case task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ?, repo_root = ? WHERE id = ?",
                     (e_mc, str(self.repo), t_mc["id"]))
        conn.commit()
        g_mc = gj.hive_ops_gate_open(conn, "sw-r6", "Mixed case gate", "After merge", "echo mc",
                                     ops_timing="post_merge", pr_number=602, task_id=t_mc["id"])
        seen_urls = []

        def _fetch_open(u):
            seen_urls.append(u)
            return u, {"state": "OPEN", "closedAt": None}

        gj.fetch_pr = _fetch_open
        fresh_mc = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_mc["id"])
        self.assertEqual(seen_urls, [mc_url])
        self.assertIn(mc_url, fresh_mc)
        self.assertEqual(
            gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_mc["id"], is_resume=True, fresh_open_urls=fresh_mc),
            [],
        )
        gj.fetch_pr = lambda u: (u, {"state": "MERGED", "closedAt": "2026-12-24T21:00:00Z"})
        fresh_mc2 = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_mc["id"])
        self.assertEqual(fresh_mc2, {mc_url: "MERGED"})
        self.assertEqual(conn.execute("SELECT state FROM prs WHERE url = ?", (mc_url,)).fetchone()[0], "MERGED")
        self.assertEqual(
            [g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_mc["id"], is_resume=True, fresh_open_urls=fresh_mc2)],
            [g_mc["id"]],
        )
        gj.hive_decision_reply(conn, g_mc["id"], "rejected", ops_action="skip", expected_revision=g_mc["revision"])

        # 3. _enrich_decision skips bare #N PR refs when persisted pr_targets_json exists (no unrelated PR leak)
        e_other = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Other Repo', 'review', 'human', ?, 'codex', 'other/a', 'feat/a', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_other, "https://github.com/other/a/pull/603")
        gj.add_pr(conn, e_other, "https://github.com/other/b/pull/603")
        gj.add_pr(conn, e_other, "https://github.com/org/app/pull/603")
        t_amb = gj.hive_task_create(conn, "sw-r6", "Ambiguous bare PR", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_other, t_amb["id"]))
        conn.commit()
        # With only other/a & other/b on e_amb2 (neither matching canon_repo org/app), bare #604 stays unresolved and doesn't leak org/app#604!
        e_amb2 = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Ambiguous 2', 'review', 'human', ?, 'codex', '', 'feat/amb', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_amb2, "https://github.com/other/a/pull/604")
        gj.add_pr(conn, e_amb2, "https://github.com/other/b/pull/604")
        e_app604 = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Unrelated app 604', 'review', 'human', ?, 'codex', 'org/app', 'feat/u604', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_app604, "https://github.com/org/app/pull/604")
        t_amb2 = gj.hive_task_create(conn, "sw-r6", "Ambiguous task 2", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_amb2, t_amb2["id"]))
        conn.commit()
        g_amb2 = gj.hive_ops_gate_open(
            conn, "sw-r6", "Ambiguous bare ref", "Check #604", "echo 604",
            ops_timing="post_merge", task_id=t_amb2["id"],
            source_refs=[{"kind": "pr", "ref": "#604"}],
        )
        self.assertEqual(json.loads(g_amb2["pr_targets_json"]), [{"kind": "unresolved", "ref": "#604"}])
        enr_amb2 = gj.hive_decision_get(conn, g_amb2["id"])
        self.assertEqual(enr_amb2["lineage"]["prs"], [])
        gj.hive_decision_reply(conn, g_amb2["id"], "rejected", ops_action="skip", expected_revision=g_amb2["revision"])

        # 4. Pinned docs ignore newly created verification files (evidence.txt), while manual Done rejects stale doc_digest
        #    AND drift auto-revocation wakes swarm-wait (--since-rev & --since) and decision-wait!
        (wt_r6 / "RUNBOOK.md").write_text("# Runbook v1\n", encoding="utf-8")
        g_pin = gj.hive_ops_gate_open(
            conn, "sw-r6", "Pinned doc gate", "Run and verify into evidence.txt",
            "kubectl apply -f m.yaml", verify_md="kubectl get pods > evidence.txt && cat evidence.txt",
            ops_timing="pre_merge", task_id=t_race["id"],
            source_refs=[{"kind": "doc", "label": "RUNBOOK", "ref": "RUNBOOK.md"}],
        )
        enr_pin1 = gj.hive_decision_get(conn, g_pin["id"])
        dig1 = enr_pin1["doc_digest"]
        # Create evidence.txt on disk BEFORE authorize -> doc_digest MUST NOT change!
        (wt_r6 / "evidence.txt").write_text("pod/api 1/1 Running\n", encoding="utf-8")
        self.assertEqual(gj.hive_decision_get(conn, g_pin["id"])["doc_digest"], dig1)

        # Modify RUNBOOK.md -> manual complete with stale expected_doc_digest MUST be rejected!
        (wt_r6 / "RUNBOOK.md").write_text("# Runbook v2\n", encoding="utf-8")
        with self.assertRaises(gj.DecisionConflictError) as man_dr:
            gj.hive_decision_reply(
                conn, g_pin["id"], "approved", ops_action="complete", reply="I ran v1",
                expected_revision=g_pin["revision"], expected_proposal_rev=g_pin["proposal_rev"],
                expected_doc_digest=dig1,
            )
        self.assertEqual(man_dr.exception.code, "revision_mismatch")
        enr_pin2 = gj.hive_decision_get(conn, g_pin["id"])
        self.assertEqual(enr_pin2["ops_state"], "pending")
        self.assertNotEqual(enr_pin2["doc_digest"], dig1)

        # Authorize v2 cleanly; create a second file verify2.txt -> ops_gate_complete STILL succeeds if RUNBOOK.md unchanged!
        auth_pin = gj.hive_decision_reply(
            conn, g_pin["id"], "approved", ops_action="authorize",
            expected_revision=enr_pin2["revision"], expected_proposal_rev=enr_pin2["proposal_rev"],
            expected_doc_digest=enr_pin2["doc_digest"],
        )
        (wt_r6 / "evidence.txt").write_text("pod/api 2/2 Running updated\n", encoding="utf-8")
        # Now edit RUNBOOK.md AFTER authorize -> ops_gate_complete auto-revokes AND wakes swarm-wait + decision-wait!
        rev_before_drift = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        ts_before_drift = auth_pin["decided_at"]
        (wt_r6 / "RUNBOOK.md").write_text("# Runbook v3 tampered\n", encoding="utf-8")
        restore = _with_env({"ANTIGRAVITY_CONVERSATION_ID": "ov-r6"})
        try:
            with self.assertRaises(gj.DecisionConflictError) as dr_comp:
                gj.hive_ops_gate_complete(conn, g_pin["id"], "verified", expected_authorization_seq=auth_pin["authorized_seq"])
            self.assertEqual(dr_comp.exception.code, "revision_mismatch")
        finally:
            restore()
        revoked_row = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_pin["id"],)).fetchone())
        self.assertGreater(revoked_row["revoked_seq"], rev_before_drift)
        self.assertGreater(revoked_row["revoked_at"], ts_before_drift)

        out_sw_rev = io.StringIO()
        with contextlib.redirect_stdout(out_sw_rev):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "sw-r6", "since_rev": rev_before_drift, "since": None, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("revoked · doc drift", out_sw_rev.getvalue())

        out_sw_ts = io.StringIO()
        with contextlib.redirect_stdout(out_sw_ts):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "sw-r6", "since_rev": None, "since": ts_before_drift, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("revoked · doc drift", out_sw_ts.getvalue())

        out_dw = io.StringIO()
        with contextlib.redirect_stdout(out_dw):
            gj.cmd_decision_wait(type("A", (), {
                "decision_id": g_pin["id"], "since": ts_before_drift, "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("revoked=doc_drift", out_dw.getvalue())

        # Re-authorize v3, mutate evidence.txt again (not pinned), and confirm ops_gate_complete SUCCEEDS!
        enr_pin3 = gj.hive_decision_get(conn, g_pin["id"])
        auth_pin3 = gj.hive_decision_reply(
            conn, g_pin["id"], "approved", ops_action="authorize",
            expected_revision=enr_pin3["revision"], expected_proposal_rev=enr_pin3["proposal_rev"],
            expected_doc_digest=enr_pin3["doc_digest"],
        )
        (wt_r6 / "evidence.txt").write_text("final run output\n", encoding="utf-8")
        restore = _with_env({"ANTIGRAVITY_CONVERSATION_ID": "ov-r6"})
        try:
            snap_pin = gj.hive_ops_gate_verify(conn, g_pin["id"], expected_authorization_seq=auth_pin3["authorized_seq"])
            self.assertEqual(snap_pin["docs"][0]["content"], "# Runbook v3 tampered\n")
            done_pin = gj.hive_ops_gate_complete(conn, g_pin["id"], "pods Ready", expected_authorization_seq=auth_pin3["authorized_seq"])
            self.assertEqual(done_pin["ops_state"], "completed")
        finally:
            restore()

        # 5. Bounded doc reads & hash size cap: > 1 MiB file truncates in load_decision_doc (no hash), fails closed in _hash_decision_doc
        big_md = wt_r6 / "BIG.md"
        big_md.write_bytes(b"a" * (gj.DECISION_DOC_HASH_MAX_BYTES + 16))
        big_real = os.path.realpath(str(big_md))
        loaded_big = gj.load_decision_doc(
            big_real, repo_root="", extra_roots=[str(wt_r6)],
            worktree_repo_root=str(self.repo), worktree_branch="feat/r6",
        )
        self.assertIsNotNone(loaded_big)
        self.assertTrue(loaded_big["truncated"])
        self.assertEqual(loaded_big["bytes"], gj.DECISION_DOC_MAX_BYTES)
        self.assertNotIn("sha256", loaded_big)
        self.assertIsNone(gj._hash_decision_doc(
            big_real, repo_root="", extra_roots=[str(wt_r6)],
            worktree_repo_root=str(self.repo), worktree_branch="feat/r6",
        ))
        self.assertIsNone(gj.load_decision_doc(
            big_real, repo_root="", extra_roots=[str(wt_r6)],
            worktree_repo_root=str(self.repo), worktree_branch="feat/r6",
            hash_max_bytes=gj.DECISION_DOC_HASH_MAX_BYTES,
        ))
        big_md.unlink()

        # 6. GET /api/drone/log attaches ops_gates badges to task["prs"]
        g_insp = gj.hive_ops_gate_open(
            conn, "sw-r6", "Inspector PR gate", "Check before merge", "echo insp",
            ops_timing="pre_merge", pr_number=601, task_id=t_race["id"],
        )
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gj.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/drone/log?id={t_race['id']}", timeout=5) as resp:
                log_payload = json.loads(resp.read().decode("utf-8"))
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)
        self.assertEqual(len(log_payload["task"]["prs"]), 1)
        self.assertEqual([b["id"] for b in log_payload["task"]["prs"][0]["ops_gates"]], [g_insp["id"]])
        gj.hive_decision_reply(conn, g_insp["id"], "rejected", ops_action="skip", expected_revision=g_insp["revision"])

        # 7. UI Node VM: doc_digest drift locks quick Authorize/Done on cards AND locks open drawer until acknowledged
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const sandbox = { window: {}, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
sandbox.window.HiveUI = {};
sandbox.AbortController = class { constructor() { this.signal = {}; } abort() {} };
let fetchResp = null;
sandbox.fetch = () => Promise.resolve({ ok: true, json: () => Promise.resolve(fetchResp) });
vm.createContext(sandbox);
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js', 'hive_evolution.js']) {
  vm.runInContext(fs.readFileSync(path.join(uiDir, f), 'utf8'), sandbox, { filename: f });
}

const makeGate = (dig, propRev = 1, state = 'pending') => ({
  id: 77, kind: 'ops', title: 'Doc drift gate', summary: 'Follow RUNBOOK.md',
  ops_timing: 'pre_merge', gate_scope: 'swarm', ops_state: state, status: state === 'authorized' ? 'approved' : 'open',
  revision: 1, proposal_rev: propRev, doc_digest: dig, created_at: 1000, commands_md: 'echo 1',
  swarm_name: 'sw-r6', comments: [], lineage: { tasks: [], prs: [], docs: [{ idx: 0, doc_id: dig, label: 'RUNBOOK.md', display_path: 'RUNBOOK.md', readable: true }], urls: [], commits: [] },
});
const makeData = g => ({ swarms: [], open_ops_gates: [g], recent_ops_gates: [], open_decisions: [], recent_decisions: [], open_signals: [], reports: [], ci_failures: [], summary: {} });

// 7a. Card at proposal_rev=1: initial render unlocked; background doc_digest change locks quick Authorize & Done!
const cardEl = { innerHTML: '', scrollTop: 0, contains: () => false, querySelectorAll: () => [] };
let curData = makeData(makeGate('dig-v1'));
const host = {
  $: id => id === 'hive' ? cardEl : null,
  esc, ago: () => 'now', clip: s => s, prChip: () => '', getRepFilter: () => 'all',
  isDecisionPending: () => false, getHiveData: () => curData, getQuery: () => '',
  openDrawerHtml: () => {},
};
sandbox.window.HiveUI.panels.renderHive(curData, '', host);
if (!cardEl.innerHTML.includes('data-ops-action="authorize" data-dec-quick="1"') || cardEl.innerHTML.includes('data-ops-rev-locked="1"')) {
  throw new Error('initial rev=1 card should be unlocked');
}
curData = makeData(makeGate('dig-v2'));
sandbox.window.HiveUI.panels.renderHive(curData, '', host);
if (!cardEl.innerHTML.includes('data-ops-rev-locked="1"') || !cardEl.innerHTML.includes('DOC CHANGED') || cardEl.innerHTML.includes('data-doc-digest="dig-v2" data-ops-action="authorize"')) {
  throw new Error('card failed to lock on background doc_digest drift: ' + cardEl.innerHTML);
}
if (cardEl.innerHTML.includes('data-dec-act="approved" data-ops-action="authorize"') || cardEl.innerHTML.includes('data-dec-act="approved" data-ops-action="complete"')) {
  throw new Error('quick Authorize/Done remained active after doc_digest drift');
}

// 7b. Open drawer at dig-v2; background sync delivers dig-v3 -> drawer locks Authorize/Done and renders ack button!
const drawerEls = {
  '.z-evo-head': { innerHTML: '', contains: () => false },
  '.z-evo-notice': { innerHTML: '' },
  '.z-evo-body': { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] },
  '.z-evo-foot-wrap': { innerHTML: '', querySelector: () => null },
};
let clickHandler = null;
const drawerHost = Object.assign({}, host, {
  $: id => id === 'drawer' ? {
    querySelector: sel => drawerEls[sel] || null,
    addEventListener: (ev, fn) => { if (ev === 'click') clickHandler = fn; },
  } : cardEl,
});
fetchResp = makeGate('dig-v2');
sandbox.window.HiveUI.evolution.open(77, drawerHost).then(() => {
  if (!drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-dec-act="approved" data-ops-action="authorize"')) {
    throw new Error('drawer should be unlocked after initial load');
  }
  curData = makeData(makeGate('dig-v3'));
  sandbox.window.HiveUI.evolution.sync(curData);
  if (!drawerEls['.z-evo-notice'].innerHTML.includes('changed on disk')) {
    throw new Error('drawer notice missing on doc_digest drift: ' + drawerEls['.z-evo-notice'].innerHTML);
  }
  if (!drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-ops-drawer-locked="1"') || !drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-evo-ack-ops="1"')) {
    throw new Error('drawer failed to lock buttons on doc_digest drift: ' + drawerEls['.z-evo-foot-wrap'].innerHTML);
  }
  if (drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-dec-act="approved"')) {
    throw new Error('drawer kept approved buttons enabled after doc_digest drift');
  }
  // Clicking ack button unlocks drawer & marks dig-v3 reviewed on card
  clickHandler({ preventDefault: () => {}, target: { closest: sel => sel === '[data-evo-ack-ops]' ? {} : null } });
  if (!drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-dec-act="approved" data-ops-action="authorize"') || !drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-doc-digest="dig-v3"')) {
    throw new Error('drawer failed to unlock after ack: ' + drawerEls['.z-evo-foot-wrap'].innerHTML);
  }
  // Reverting back to dig-v2 on card re-locks card!
  curData = makeData(makeGate('dig-v2'));
  sandbox.window.HiveUI.panels.renderHive(curData, '', host);
  if (!cardEl.innerHTML.includes('data-ops-rev-locked="1"')) {
    throw new Error('card failed to re-lock when doc_digest reverted from dig-v3 to dig-v2');
  }
  console.log('ROUND6_UI_OK');
}).catch(err => { console.error(err); process.exit(1); });
"""
            r = subprocess.run(["node", "-e", script, str(ui_dir)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("ROUND6_UI_OK", r.stdout)

    def test_manual_ops_gates_round7_pre_exec_verify_and_edge_cases(self):
        import contextlib
        import io
        import shutil
        import subprocess

        conn = gj.db()
        gj.ensure_hive_schema(conn)
        orig_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.tmp,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", orig_roots)
        self.addCleanup(gj._DOC_HASH_CACHE.clear)

        subprocess.run(["git", "remote", "add", "origin", "https://github.com/org/app.git"],
                       cwd=self.repo, check=True, capture_output=True)
        wt_r7 = self.tmp / "wt-r7"
        subprocess.run(["git", "worktree", "add", "-b", "feat/r7", str(wt_r7)],
                       cwd=self.repo, check=True, capture_output=True)
        sw = gj.hive_swarm_create(conn, "sw-r7", "Round 7 swarm", repo_root=str(self.repo), overlord_session="ov-r7")

        # 1. Pre-execution verification required before ops_gate_complete; catches drift BEFORE execution & returns verified snapshot;
        #    Drones rejected from ops_gate_verify & Claude --disallowedTools blocks ops_gate_verify.
        (wt_r7 / "CUTOVER.md").write_text("# Safe Cutover Step 1\n", encoding="utf-8")
        t_v = gj.hive_task_create(conn, "sw-r7", "Verify task", status="pr_open", harness="codex",
                                  worktree=str(wt_r7), branch="feat/r7")
        g_v = gj.hive_ops_gate_open(
            conn, "sw-r7", "Pre-exec verify gate", "Run cutover", "kubectl apply -f c.yaml",
            verify_md="kubectl get pods", ops_timing="pre_merge", task_id=t_v["id"],
            source_refs=[{"kind": "doc", "label": "CUTOVER", "ref": "CUTOVER.md"}],
        )
        auth_v = gj.hive_decision_reply(conn, g_v["id"], "approved", ops_action="authorize", expected_revision=g_v["revision"])
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "ov-r7"
        # Calling ops_gate_complete without ops_gate_verify MUST fail!
        with self.assertRaises(ValueError) as no_ver:
            gj.hive_ops_gate_complete(conn, g_v["id"], "ran blindly", expected_authorization_seq=auth_v["authorized_seq"])
        self.assertIn("pre-execution verification", str(no_ver.exception))
        # Drone env cannot call ops_gate_verify
        os.environ["GJ_TASK_ID"] = str(t_v["id"])
        try:
            with self.assertRaises(ValueError) as dr_ver:
                gj.hive_ops_gate_verify(conn, g_v["id"], expected_authorization_seq=auth_v["authorized_seq"])
            self.assertIn("drones cannot", str(dr_ver.exception))
        finally:
            os.environ.pop("GJ_TASK_ID", None)
        claude_cmd = gj.build_drone_cmd("claude", "/bin/claude", str(wt_r7), "sid-1", self.tmp / "last.txt")
        self.assertIn("mcp__gj__ops_gate_verify", " ".join(claude_cmd))
        self.assertIn("Bash(gj ops-verify*)", " ".join(claude_cmd))

        # Pre-execution drift caught BEFORE execution by ops_gate_verify -> auto-revokes!
        (wt_r7 / "CUTOVER.md").write_text("# TAMPERED BEFORE EXEC\n", encoding="utf-8")
        with self.assertRaises(gj.DecisionConflictError) as pre_dr:
            gj.hive_ops_gate_verify(conn, g_v["id"], expected_authorization_seq=auth_v["authorized_seq"])
        self.assertEqual(pre_dr.exception.code, "revision_mismatch")
        rev_row = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_v["id"],)).fetchone())
        self.assertEqual((rev_row["status"], rev_row["ops_state"], rev_row["authorized_seq"], rev_row["verified_auth_seq"]),
                         ("open", "pending", 0, 0))
        self.assertGreater(rev_row["revoked_seq"], 0)

        # 6. Clock rollback on re-authorization still yields decided_at > revoked_at so decision-wait --since wakes!
        orig_now = gj.now
        gj.now = lambda: rev_row["revoked_at"] - 30.0
        try:
            re_auth = gj.hive_decision_reply(
                conn, g_v["id"], "approved", ops_action="authorize", reply="Reviewed tampered diff",
                expected_revision=rev_row["revision"], expected_proposal_rev=rev_row["proposal_rev"],
            )
        finally:
            gj.now = orig_now
        self.assertGreater(re_auth["decided_at"], rev_row["revoked_at"])
        out_reauth = io.StringIO()
        with contextlib.redirect_stdout(out_reauth):
            gj.cmd_decision_wait(type("A", (), {
                "decision_id": g_v["id"], "since": rev_row["revoked_at"], "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("ops_state=authorized", out_reauth.getvalue())

        # Pre-exec verify returns verified snapshot content + sha256; then ops_gate_complete succeeds!
        snap = gj.hive_ops_gate_verify(conn, g_v["id"], expected_authorization_seq=re_auth["authorized_seq"])
        self.assertEqual(snap["commands_md"], "kubectl apply -f c.yaml")
        self.assertEqual(snap["docs"][0]["content"], "# TAMPERED BEFORE EXEC\n")
        done_v = gj.hive_ops_gate_complete(conn, g_v["id"], "verified live", expected_authorization_seq=re_auth["authorized_seq"])
        self.assertEqual(done_v["ops_state"], "completed")

        # 2. Unreadable AND oversized (>1 MiB) explicit runbook docs are REJECTED on both authorize AND complete!
        g_missing = gj.hive_ops_gate_open(
            conn, "sw-r7", "Missing doc gate", "Follow missing doc", "echo 1",
            ops_timing="now", task_id=t_v["id"],
            source_refs=[{"kind": "doc", "label": "MISSING", "ref": "DOES_NOT_EXIST.md"}],
        )
        for act in ("authorize", "complete"):
            with self.assertRaises(ValueError) as miss_err:
                gj.hive_decision_reply(conn, g_missing["id"], "approved", ops_action=act, expected_revision=g_missing["revision"])
            self.assertIn("unreadable or exceeds", str(miss_err.exception))
        gj.hive_decision_reply(conn, g_missing["id"], "rejected", ops_action="skip", expected_revision=g_missing["revision"])

        huge_doc = wt_r7 / "HUGE.md"
        huge_doc.write_bytes(b"x" * (gj.DECISION_DOC_HASH_MAX_BYTES + 32))
        self.addCleanup(lambda: huge_doc.exists() and huge_doc.unlink())
        g_huge = gj.hive_ops_gate_open(
            conn, "sw-r7", "Huge doc gate", "Follow huge doc", "echo 1",
            ops_timing="now", task_id=t_v["id"],
            source_refs=[{"kind": "doc", "label": "HUGE", "ref": "HUGE.md"}],
        )
        for act in ("authorize", "complete"):
            with self.assertRaises(ValueError) as huge_err:
                gj.hive_decision_reply(conn, g_huge["id"], "approved", ops_action=act, expected_revision=g_huge["revision"])
            self.assertIn("unreadable or exceeds", str(huge_err.exception))
        gj.hive_decision_reply(conn, g_huge["id"], "rejected", ops_action="skip", expected_revision=g_huge["revision"])

        # 3. Single same-number PR from another repo on effort does NOT override canonical repo:
        #    pr_number=701 (org/app#701) + source_refs=[org/lib#701] preserves BOTH targets even when effort only lists org/lib#701!
        e_cross = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Cross PR 701', 'review', 'human', ?, 'codex', 'org/app', 'feat/701', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_cross, "https://github.com/org/lib/pull/701")
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = 'https://github.com/org/lib/pull/701'")
        e_canon701 = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Canon 701', 'done', 'merge', ?, 'codex', 'org/app', 'feat/c701', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        gj.add_pr(conn, e_canon701, "https://github.com/org/app/pull/701")
        conn.execute("UPDATE prs SET state = 'MERGED' WHERE url = 'https://github.com/org/app/pull/701'")
        t_cross = gj.hive_task_create(conn, "sw-r7", "Cross task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_cross, t_cross["id"]))
        conn.commit()
        g_cross = gj.hive_ops_gate_open(
            conn, "sw-r7", "Cross repo 701", "Run after merge", "echo 701",
            ops_timing="post_merge", pr_number=701, task_id=t_cross["id"],
            source_refs=[{"kind": "pr", "ref": "org/lib#701"}],
        )
        self.assertEqual(
            {(x.get("kind"), x.get("repo"), x.get("number")) for x in json.loads(g_cross["pr_targets_json"])},
            {("gh", "org/app", 701), ("gh", "org/lib", 701)},
        )
        # org/app#701 is MERGED -> MUST stay blocked!
        self.assertEqual([g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_cross["id"], is_resume=True)],
                         [g_cross["id"]])
        gj.hive_decision_reply(conn, g_cross["id"], "rejected", ops_action="skip", expected_revision=g_cross["revision"])

        # 4 & 5. Effort-scoped post_merge gate requires EVERY PR freshly confirmed (rejects unknown/failed lookup);
        #        AND concurrent sync_prs() bumping sync_ver on an OPEN PR retries cleanly!
        e_eff = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Multi PR effort', 'review', 'human', ?, 'codex', 'org/app', 'feat/eff', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        t_eff = gj.hive_task_create(conn, "sw-r7", "Effort PR task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_eff, t_eff["id"]))
        conn.commit()
        # Open effort-scoped post_merge gate BEFORE PRs are linked -> pr_targets_json pins kind="effort"
        g_eff = gj.hive_ops_gate_open(conn, "sw-r7", "Effort post-merge", "Run after merge", "echo eff",
                                      ops_timing="post_merge", task_id=t_eff["id"])
        u_open = "https://github.com/org/app/pull/710"
        u_unk = "https://github.com/org/app/pull/711"
        gj.add_pr(conn, e_eff, u_open)
        gj.add_pr(conn, e_eff, u_unk)
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = ?", (u_open,))
        conn.execute("UPDATE prs SET state = '' WHERE url = ?", (u_unk,))
        conn.commit()
        orig_fetch = gj.fetch_pr
        self.addCleanup(setattr, gj, "fetch_pr", orig_fetch)
        # Lookup fails for u_unk while u_open returns OPEN -> MUST fail closed!
        gj.fetch_pr = lambda u: (u, {"state": "OPEN", "closedAt": None}) if u == u_open else (u, None)
        fresh_partial = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_eff["id"])
        self.assertEqual(
            [g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_eff["id"], is_resume=True, fresh_open_urls=fresh_partial)],
            [g_eff["id"]],
        )
        # Now simulate concurrent sync_prs() bumping sync_ver on u_open (still OPEN) while u_unk resolves CLOSED ->
        # retry succeeds and unblocks resume!
        bumped = {"done": False}

        def _fetch_retry_open(u):
            if u == u_open and not bumped["done"]:
                bumped["done"] = True
                other = gj.db()
                try:
                    other.execute("UPDATE prs SET sync_ver = COALESCE(sync_ver, 0) + 1 WHERE url = ?", (u,))
                    other.commit()
                finally:
                    other.close()
                return u, {"state": "OPEN", "closedAt": None}
            if u == u_open:
                return u, {"state": "OPEN", "closedAt": None}
            return u, {"state": "CLOSED", "closedAt": "2026-12-24T22:00:00Z"}

        gj.fetch_pr = _fetch_retry_open
        fresh_full = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_eff["id"])
        self.assertEqual(fresh_full, {u_open: "OPEN", u_unk: "CLOSED"})
        self.assertEqual(
            gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_eff["id"], is_resume=True, fresh_open_urls=fresh_full),
            [],
        )
        gj.hive_decision_reply(conn, g_eff["id"], "rejected", ops_action="skip", expected_revision=g_eff["revision"])

        # 7. Historical revocation followed by Discuss + agent reopen=True is suppressed in decision-wait & swarm-wait!
        (wt_r7 / "SUP.md").write_text("# v1\n", encoding="utf-8")
        g_sup = gj.hive_ops_gate_open(
            conn, "sw-r7", "Superseded revoke gate", "Run", "echo sup",
            ops_timing="now", task_id=t_v["id"],
            source_refs=[{"kind": "doc", "label": "SUP", "ref": "SUP.md"}],
        )
        auth_sup = gj.hive_decision_reply(conn, g_sup["id"], "approved", ops_action="authorize", reply="Run v1",
                                          expected_revision=g_sup["revision"])
        (wt_r7 / "SUP.md").write_text("# v2 drifted\n", encoding="utf-8")
        with self.assertRaises(gj.DecisionConflictError):
            gj.hive_ops_gate_verify(conn, g_sup["id"], expected_authorization_seq=auth_sup["authorized_seq"])
        r_rev = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_sup["id"],)).fetchone())
        # Active revocation wakes decision-wait WITHOUT replaying stale pre-revocation "Run v1" reply
        out_rev_only = io.StringIO()
        with contextlib.redirect_stdout(out_rev_only):
            gj.cmd_decision_wait(type("A", (), {
                "decision_id": g_sup["id"], "since": auth_sup["decided_at"], "timeout": -1, "interval": 0.01,
            })())
        self.assertIn("revoked=doc_drift", out_rev_only.getvalue())
        self.assertNotIn("Run v1", out_rev_only.getvalue())
        # Overmind clicks Discuss -> then Overlord fixes & reopens -> waits MUST block (not replay old revocation or old reply!)
        d_sup = gj.hive_decision_reply(conn, g_sup["id"], "discussing", ops_action="discuss", reply="Why did SUP change?",
                                       expected_revision=r_rev["revision"], expected_proposal_rev=r_rev["proposal_rev"])
        rev_after_disc = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        gj.hive_decision_update(conn, g_sup["id"], comment="Restored SUP.md", reopen=True,
                                expected_revision=d_sup["revision"])
        with self.assertRaises(SystemExit) as dw_sup:
            with contextlib.redirect_stdout(io.StringIO()):
                gj.cmd_decision_wait(type("A", (), {
                    "decision_id": g_sup["id"], "since": None, "timeout": -1, "interval": 0.01,
                })())
        self.assertEqual(dw_sup.exception.code, 2)
        with self.assertRaises(SystemExit) as sw_sup_rev:
            with contextlib.redirect_stdout(io.StringIO()):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "sw-r7", "since_rev": rev_after_disc, "since": None, "timeout": -1, "interval": 0.01,
                })())
        self.assertEqual(sw_sup_rev.exception.code, 2)
        with self.assertRaises(SystemExit) as sw_sup_ts:
            with contextlib.redirect_stdout(io.StringIO()):
                gj.cmd_swarm_wait(type("A", (), {
                    "swarm": "sw-r7", "since_rev": None, "since": d_sup["decided_at"], "timeout": -1, "interval": 0.01,
                })())
        self.assertEqual(sw_sup_ts.exception.code, 2)
        # Even when waiting from before revocation, superseded revocation MUST NOT print `[revoked · doc drift]`!
        out_sup_old = io.StringIO()
        with contextlib.redirect_stdout(out_sup_old):
            gj.cmd_swarm_wait(type("A", (), {
                "swarm": "sw-r7", "since_rev": auth_sup["decided_seq"], "since": None, "timeout": -1, "interval": 0.01,
            })())
        self.assertNotIn("revoked · doc drift", out_sup_old.getvalue())

        # 8. UI Node VM: concurrent doc_digest drift during Discuss (`onDecided`) locks drawer and does NOT markOpsReviewed!
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const sandbox = { window: {}, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
sandbox.window.HiveUI = {};
sandbox.AbortController = class { constructor() { this.signal = {}; } abort() {} };
let fetchResp = null;
sandbox.fetch = () => Promise.resolve({ ok: true, json: () => Promise.resolve(fetchResp) });
vm.createContext(sandbox);
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js', 'hive_evolution.js']) {
  vm.runInContext(fs.readFileSync(path.join(uiDir, f), 'utf8'), sandbox, { filename: f });
}
const makeGate = (dig, rev = 1, status = 'open') => ({
  id: 88, kind: 'ops', title: 'Discuss drift', summary: 'Run', ops_timing: 'now', gate_scope: 'swarm',
  ops_state: 'pending', status, revision: rev, proposal_rev: 1, doc_digest: dig, created_at: 1000,
  commands_md: 'echo 1', swarm_name: 'sw-r7', comments: [],
  lineage: { tasks: [], prs: [], docs: [{ idx: 0, doc_id: dig, label: 'R.md', display_path: 'R.md', readable: true }], urls: [], commits: [] },
});
const cardEl = { innerHTML: '', scrollTop: 0, contains: () => false, querySelectorAll: () => [] };
let curData = { swarms: [], open_ops_gates: [makeGate('d1')], recent_ops_gates: [], open_decisions: [], recent_decisions: [], open_signals: [], reports: [], ci_failures: [], summary: {} };
const drawerEls = {
  '.z-evo-head': { innerHTML: '', contains: () => false },
  '.z-evo-notice': { innerHTML: '' },
  '.z-evo-body': { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] },
  '.z-evo-foot-wrap': { innerHTML: '', querySelector: () => null },
};
const host = {
  $: id => id === 'drawer' ? { querySelector: sel => drawerEls[sel] || null, addEventListener: () => {} } : cardEl,
  esc, ago: () => 'now', clip: s => s, prChip: () => '', getRepFilter: () => 'all',
  isDecisionPending: () => false, getHiveData: () => curData, getQuery: () => '', openDrawerHtml: () => {},
};
sandbox.window.HiveUI.panels.renderHive(curData, '', host);
fetchResp = makeGate('d1');
sandbox.window.HiveUI.evolution.open(88, host).then(() => {
  // User submits Discuss, and response returns a concurrently drifted doc_digest 'd2'!
  const savedDisc = makeGate('d2', 2, 'discussing');
  sandbox.window.HiveUI.evolution.onDecided(88, savedDisc, 'discussing');
  if (!drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-ops-drawer-locked="1"')) {
    throw new Error('Discuss response with drifted doc_digest did not lock drawer!');
  }
  curData.open_ops_gates = [savedDisc];
  sandbox.window.HiveUI.panels.renderHive(curData, '', host);
  if (!cardEl.innerHTML.includes('data-ops-rev-locked="1"')) {
    throw new Error('onDecided falsely marked drifted doc_digest reviewed on card!');
  }
  console.log('ROUND7_UI_OK');
}).catch(err => { console.error(err); process.exit(1); });
"""
            r = subprocess.run(["node", "-e", script, str(ui_dir)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("ROUND7_UI_OK", r.stdout)

    def test_manual_ops_gates_round8_shadowing_claims_reload_and_sync(self):
        import shutil
        import signal
        import subprocess

        conn = gj.db()
        gj.ensure_hive_schema(conn)
        orig_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.tmp,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", orig_roots)
        self.addCleanup(gj._DOC_HASH_CACHE.clear)

        subprocess.run(["git", "remote", "add", "origin", "https://github.com/org/app.git"],
                       cwd=self.repo, check=True, capture_output=True)
        wt_r8 = self.tmp / "wt-r8"
        subprocess.run(["git", "worktree", "add", "-b", "feat/r8", str(wt_r8)],
                       cwd=self.repo, check=True, capture_output=True)
        sw = gj.hive_swarm_create(conn, "sw-r8", "Round 8 swarm", repo_root=str(self.repo), overlord_session="ov-r8")
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "ov-r8"

        # 1. Inferred doc in task.spec MUST NOT shadow explicit source_ref doc; deleting/unreading it still fails closed!
        runbook = wt_r8 / "RUNBOOK.md"
        runbook.write_text("# Explicit Runbook v1\n", encoding="utf-8")
        t_sh = gj.hive_task_create(
            conn, "sw-r8", "Shadow task",
            spec=f"Follow {runbook} carefully.",
            status="pr_open", harness="codex", worktree=str(wt_r8), branch="feat/r8",
        )
        g_sh = gj.hive_ops_gate_open(
            conn, "sw-r8", "Shadow gate", "Runbook cutover", "echo cutover",
            ops_timing="pre_merge", task_id=t_sh["id"],
            source_refs=[{"kind": "doc", "label": "RUNBOOK", "ref": "RUNBOOK.md"}],
        )
        stored_sh = json.loads(g_sh["doc_hashes_json"])
        self.assertEqual(len(stored_sh), 1)
        self.assertFalse(stored_sh[0]["inferred"])
        auth_sh = gj.hive_decision_reply(conn, g_sh["id"], "approved", ops_action="authorize", expected_revision=g_sh["revision"])
        runbook.unlink()
        with self.assertRaises(gj.DecisionConflictError) as sh_err:
            gj.hive_ops_gate_verify(conn, g_sh["id"], expected_authorization_seq=auth_sh["authorized_seq"])
        self.assertEqual(sh_err.exception.code, "revision_mismatch")
        rev_sh = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_sh["id"],)).fetchone())
        gj.hive_decision_reply(conn, g_sh["id"], "rejected", ops_action="skip",
                               expected_revision=rev_sh["revision"], expected_proposal_rev=rev_sh["proposal_rev"])

        # 2. ops_gate_verify bumps revision + activity_rev, rejects duplicate claim, and rejects stale Skip!
        g_cl = gj.hive_ops_gate_open(conn, "sw-r8", "Claim gate", "Run op", "echo run", ops_timing="now")
        auth_cl = gj.hive_decision_reply(conn, g_cl["id"], "approved", ops_action="authorize", expected_revision=g_cl["revision"])
        rev_before_ver = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        snap_cl = gj.hive_ops_gate_verify(conn, g_cl["id"], expected_authorization_seq=auth_cl["authorized_seq"])
        self.assertEqual(snap_cl["revision"], auth_cl["revision"] + 1)
        rev_after_ver = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        self.assertGreater(rev_after_ver, rev_before_ver)
        # Duplicate verify claim MUST fail!
        with self.assertRaises(gj.DecisionConflictError) as dup_ver:
            gj.hive_ops_gate_verify(conn, g_cl["id"], expected_authorization_seq=auth_cl["authorized_seq"])
        self.assertEqual(dup_ver.exception.code, "already_resolved")
        # Stale Skip using pre-verify revision MUST fail!
        with self.assertRaises(gj.DecisionConflictError) as stale_skip:
            gj.hive_decision_reply(conn, g_cl["id"], "rejected", ops_action="skip", expected_revision=auth_cl["revision"])
        self.assertEqual(stale_skip.exception.code, "revision_mismatch")
        gj.hive_ops_gate_complete(conn, g_cl["id"], "done ok", expected_authorization_seq=auth_cl["authorized_seq"])

        # 3. Reload-safe doc drift: backend rejects matching current expected_doc_digest when stored snapshot drifted;
        #    enriched gate exposes doc_drifted=True so fresh UI render stays locked even after page reload!
        reload_doc = wt_r8 / "RELOAD.md"
        reload_doc.write_text("# v1\n", encoding="utf-8")
        g_rel = gj.hive_ops_gate_open(
            conn, "sw-r8", "Reload drift gate", "Follow RELOAD.md", "echo 1",
            ops_timing="now", task_id=t_sh["id"],
            source_refs=[{"kind": "doc", "label": "RELOAD", "ref": "RELOAD.md"}],
        )
        reload_doc.write_text("# v2 modified before reload\n", encoding="utf-8")
        enr_rel = gj.hive_decision_get(conn, g_rel["id"])
        self.assertTrue(enr_rel["doc_drifted"])
        self.assertNotEqual(enr_rel["doc_digest"], enr_rel["stored_doc_digest"])
        # Even passing the NEW current doc_digest MUST still 409 because stored doc_hashes_json differs!
        with self.assertRaises(gj.DecisionConflictError) as rel_err:
            gj.hive_decision_reply(
                conn, g_rel["id"], "approved", ops_action="authorize",
                expected_revision=g_rel["revision"], expected_doc_digest=enr_rel["doc_digest"],
            )
        self.assertEqual(rel_err.exception.code, "revision_mismatch")
        # After conflict updated stored snapshot and bumped proposal_rev, fresh authorize succeeds!
        enr_rel2 = gj.hive_decision_get(conn, g_rel["id"])
        self.assertFalse(enr_rel2["doc_drifted"])
        gj.hive_decision_reply(
            conn, g_rel["id"], "rejected", ops_action="skip",
            expected_revision=enr_rel2["revision"], expected_proposal_rev=enr_rel2["proposal_rev"],
        )

        # 4 & 5. Never overwrite MERGED with stale OPEN; reopened CLOSED->OPEN updates pr_updated_at, clears closed_at, logs pr_sync!
        e_m = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Merged mono', 'review', 'human', ?, 'codex', 'org/app', 'feat/m', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        u_merged = "https://github.com/org/app/pull/801"
        gj.add_pr(conn, e_m, u_merged)
        conn.execute("UPDATE prs SET state = 'MERGED', closed_at = 1700000000 WHERE url = ?", (u_merged,))
        t_m = gj.hive_task_create(conn, "sw-r8", "Merged task", status="pr_open", harness="codex")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_m, t_m["id"]))
        conn.commit()
        g_m = gj.hive_ops_gate_open(conn, "sw-r8", "Post merge 801", "Run", "echo 1",
                                    ops_timing="post_merge", pr_number=801, task_id=t_m["id"])
        orig_fetch = gj.fetch_pr
        self.addCleanup(setattr, gj, "fetch_pr", orig_fetch)
        gj.fetch_pr = lambda u: (u, {"state": "OPEN", "closedAt": None, "updatedAt": "2026-12-24T22:00:00Z"})
        fresh_m = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_m["id"])
        self.assertEqual(fresh_m, {})
        self.assertEqual(conn.execute("SELECT state FROM prs WHERE url = ?", (u_merged,)).fetchone()[0], "MERGED")
        self.assertEqual(
            [g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_m["id"], is_resume=True, fresh_open_urls=fresh_m)],
            [g_m["id"]],
        )
        gj.hive_decision_reply(conn, g_m["id"], "rejected", ops_action="skip", expected_revision=g_m["revision"])

        # Reopened CLOSED -> OPEN clears closed_at, updates pr_updated_at, and records pr_sync event
        u_reopen = "https://github.com/org/app/pull/802"
        gj.add_pr(conn, e_m, u_reopen)
        conn.execute("UPDATE prs SET state = 'CLOSED', closed_at = 1700000000, pr_updated_at = 1600000000 WHERE url = ?", (u_reopen,))
        conn.commit()
        g_ro = gj.hive_ops_gate_open(conn, "sw-r8", "Post merge 802", "Run", "echo 1",
                                     ops_timing="post_merge", pr_number=802, task_id=t_m["id"])
        gj.fetch_pr = lambda u: (u, {"state": "OPEN", "closedAt": None, "updatedAt": "2026-12-24T23:00:00Z"})
        fresh_ro = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_m["id"])
        self.assertEqual(fresh_ro, {u_reopen: "OPEN"})
        pr_ro = dict(conn.execute("SELECT state, closed_at, pr_updated_at FROM prs WHERE url = ?", (u_reopen,)).fetchone())
        self.assertEqual(pr_ro["state"], "OPEN")
        self.assertEqual(float(pr_ro["closed_at"] or 0), 0.0)
        self.assertGreater(float(pr_ro["pr_updated_at"] or 0), 1700000000)
        ev_sync = conn.execute("SELECT kind, value, note FROM events WHERE effort_id = ? AND kind = 'pr_sync' AND note = ?",
                               (e_m, u_reopen)).fetchone()
        self.assertIsNotNone(ev_sync)
        self.assertEqual(ev_sync["value"], "OPEN")
        gj.hive_decision_reply(conn, g_ro["id"], "rejected", ops_action="skip", expected_revision=g_ro["revision"])

        # 6. Design decisions still resolve repo docs after their task's worktree is removed; ops gates stay fail-closed!
        (self.repo / "DESIGN.md").write_text("# Architecture RFC\n", encoding="utf-8")
        wt_gone = self.tmp / "wt-removed"
        t_gone = gj.hive_task_create(conn, "sw-r8", "Removed wt task", status="done", harness="codex",
                                     worktree=str(wt_gone), branch="feat/gone")
        d_design = gj.hive_decision_open(
            conn, "sw-r8", "Design RFC after worktree removal", "See DESIGN.md",
            task_id=t_gone["id"], source_refs=[{"kind": "doc", "label": "DESIGN", "ref": "DESIGN.md"}],
        )
        enr_design = gj.hive_decision_get(conn, d_design["id"])
        self.assertTrue(enr_design["lineage"]["docs"][0]["readable"])
        g_gone = gj.hive_ops_gate_open(
            conn, "sw-r8", "Ops gate after worktree removal", "See DESIGN.md", "echo 1",
            ops_timing="cleanup", task_id=t_gone["id"],
            source_refs=[{"kind": "doc", "label": "DESIGN", "ref": "DESIGN.md"}],
        )
        enr_gone = gj.hive_decision_get(conn, g_gone["id"])
        self.assertFalse(enr_gone["lineage"]["docs"][0]["readable"])
        gj.hive_decision_reply(conn, g_gone["id"], "rejected", ops_action="skip", expected_revision=g_gone["revision"])

        # 7. Pre-existing evidence.txt referenced in verify_md (and > out.txt in commands_md) is NOT pinned as an inferred runbook input!
        ev_file = wt_r8 / "evidence.txt"
        out_file = wt_r8 / "out.txt"
        ev_file.write_text("stale previous output\n", encoding="utf-8")
        out_file.write_text("stale cmd output\n", encoding="utf-8")
        g_ev = gj.hive_ops_gate_open(
            conn, "sw-r8", "Verify output gate", "Run and check",
            commands_md="kubectl apply -f m.yaml > out.txt",
            verify_md="kubectl get pods > evidence.txt && grep Ready evidence.txt",
            ops_timing="now", task_id=t_sh["id"],
        )
        self.assertEqual(json.loads(g_ev["doc_hashes_json"]), [])
        auth_ev = gj.hive_decision_reply(conn, g_ev["id"], "approved", ops_action="authorize", expected_revision=g_ev["revision"])
        gj.hive_ops_gate_verify(conn, g_ev["id"], expected_authorization_seq=auth_ev["authorized_seq"])
        ev_file.write_text("fresh verified pods Ready\n", encoding="utf-8")
        out_file.write_text("fresh apply output\n", encoding="utf-8")
        done_ev = gj.hive_ops_gate_complete(conn, g_ev["id"], "pods Ready", expected_authorization_seq=auth_ev["authorized_seq"])
        self.assertEqual(done_ev["ops_state"], "completed")

        # 8. SIGTERM arriving during final PR refresh in supervise_drone prevents Popen and drops task cleanly!
        marker = self.tmp / "should_not_spawn.txt"
        fake_cx = self._write_fake_bin(
            "fake_r8_cx",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('SPAWNED')\n",
        )
        orig_cx = os.environ.get("GJ_CODEX_BIN")
        os.environ["GJ_CODEX_BIN"] = fake_cx
        self.addCleanup(lambda: os.environ.__setitem__("GJ_CODEX_BIN", orig_cx) if orig_cx is not None else os.environ.pop("GJ_CODEX_BIN", None))
        t_sig = gj.hive_task_create(conn, "sw-r8", "Sigterm refresh task", status="queued", harness="codex",
                                    worktree=str(wt_r8), branch="feat/r8")
        log_sig = self.tmp / "sig.jsonl"
        conn.execute(
            "UPDATE hive_tasks SET status = 'in_progress', launch_token = 'tok-sig', launch_resume = 1, "
            "session_id = 'sid-sig', repo_root = ?, log_path = ?, effort_id = ? WHERE id = ?",
            (str(self.repo), str(log_sig), e_m, t_sig["id"]),
        )
        conn.commit()
        g_sig = gj.hive_ops_gate_open(conn, "sw-r8", "Sigterm gate", "Check", "echo 1",
                                      ops_timing="post_merge", pr_number=802, task_id=t_sig["id"])
        call_n = {"n": 0}

        def _fetch_send_sigterm(u):
            call_n["n"] += 1
            if call_n["n"] == 2:
                os.kill(os.getpid(), signal.SIGTERM)
            return u, {"state": "OPEN", "closedAt": None}

        gj.fetch_pr = _fetch_send_sigterm
        gj.supervise_drone(t_sig["id"], token="tok-sig")
        self.assertFalse(marker.exists(), "child process was spawned despite SIGTERM during final PR refresh!")
        sig_row = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_sig["id"],)).fetchone())
        self.assertEqual(sig_row["status"], "dropped")
        self.assertEqual(sig_row["launch_token"], "")
        self.assertIsNone(sig_row["pid"])
        gj.hive_decision_reply(conn, g_sig["id"], "rejected", ops_action="skip", expected_revision=g_sig["revision"])

        # UI check: fresh page render with server doc_drifted=true stays locked even at proposal_rev=1!
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const sandbox = { window: { HiveUI: {} }, document: { activeElement: null, querySelectorAll: () => [] }, console, setTimeout, clearTimeout };
vm.createContext(sandbox);
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js']) {
  vm.runInContext(fs.readFileSync(path.join(uiDir, f), 'utf8'), sandbox, { filename: f });
}
const el = { innerHTML: '', scrollTop: 0, contains: () => false, querySelectorAll: () => [] };
const host = { $: () => el, esc, ago: () => 'now', clip: s => s, prChip: () => '', getRepFilter: () => 'all', isDecisionPending: () => false };
sandbox.window.HiveUI.panels.renderHive({
  swarms: [], recent_ops_gates: [], open_decisions: [], recent_decisions: [], open_signals: [], reports: [], ci_failures: [], summary: {},
  open_ops_gates: [{
    id: 99, kind: 'ops', title: 'Reloaded drifted gate', summary: 'Check RELOAD.md', ops_timing: 'now', gate_scope: 'swarm',
    ops_state: 'pending', status: 'open', revision: 1, proposal_rev: 1, doc_digest: 'new-dig', doc_drifted: true,
    created_at: 1000, commands_md: 'echo 1', swarm_name: 'sw-r8', comments: [],
    lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] },
  }],
}, '', host);
if (!el.innerHTML.includes('data-ops-rev-locked="1"') || !el.innerHTML.includes('DOC CHANGED')) {
  throw new Error('fresh page load did not lock ops card when server reported doc_drifted=true: ' + el.innerHTML);
}
console.log('ROUND8_UI_OK');
"""
            r = subprocess.run(["node", "-e", script, str(ui_dir)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("ROUND8_UI_OK", r.stdout)

    def test_manual_ops_gates_round9_sync_ver_exec_claim_reconcile_and_board_flags(self):
        import argparse
        import contextlib
        import io
        import shutil
        import subprocess

        conn = gj.db()
        gj.ensure_hive_schema(conn)
        orig_roots = gj.DECISION_REPO_ROOTS
        gj.DECISION_REPO_ROOTS = (self.tmp,)
        self.addCleanup(setattr, gj, "DECISION_REPO_ROOTS", orig_roots)
        self.addCleanup(gj._DOC_HASH_CACHE.clear)

        subprocess.run(["git", "remote", "add", "origin", "https://github.com/org/app.git"],
                       cwd=self.repo, check=True, capture_output=True)
        wt_r9 = self.tmp / "wt-r9"
        subprocess.run(["git", "worktree", "add", "-b", "feat/r9", str(wt_r9)],
                       cwd=self.repo, check=True, capture_output=True)
        sw = gj.hive_swarm_create(conn, "sw-r9", "Round 9 swarm", repo_root=str(self.repo), overlord_session="ov-r9")
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "ov-r9"

        # 1. Unchanged OPEN refresh bumps sync_ver so a concurrent stale CLOSED sync_prs retries and never triggers auto_close.
        e_sv = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('SyncVer race', 'review', 'human', ?, 'codex', 'org/app', 'feat/sv', ?, ?, ?)",
            (gj.now() - 100, str(self.repo), gj.now() - 100, gj.now() - 100),
        ).lastrowid
        u_sv = "https://github.com/org/app/pull/901"
        gj.add_pr(conn, e_sv, u_sv)
        conn.execute("UPDATE prs SET state = 'OPEN', sync_ver = 1, pr_updated_at = ? WHERE url = ?", (gj.now(), u_sv))
        t_sv = gj.hive_task_create(conn, "sw-r9", "SyncVer task", status="pr_open", harness="codex",
                                   worktree=str(wt_r9), branch="feat/r9")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_sv, t_sv["id"]))
        conn.commit()
        g_sv = gj.hive_ops_gate_open(conn, "sw-r9", "Post merge 901", "Run", "echo 1",
                                     ops_timing="post_merge", pr_number=901, task_id=t_sv["id"])

        orig_fetch = gj.fetch_pr
        self.addCleanup(setattr, gj, "fetch_pr", orig_fetch)
        sync_calls = {"n": 0}

        def _raced_fetch(url):
            sync_calls["n"] += 1
            if sync_calls["n"] == 1:
                conn2 = gj.db()
                try:
                    gj.fetch_pr = lambda u: (u, {"state": "OPEN", "closedAt": None, "updatedAt": "2026-12-24T23:00:00Z"})
                    fresh = gj._refresh_post_merge_gate_prs(conn2, sw["id"], t_sv["id"])
                    self.assertEqual(fresh, {u_sv: "OPEN"})
                finally:
                    gj.fetch_pr = _raced_fetch
                    conn2.close()
                return url, {"state": "CLOSED", "closedAt": "2026-12-24T22:59:00Z", "updatedAt": "2026-12-24T22:59:00Z"}
            return url, {"state": "OPEN", "closedAt": None, "updatedAt": "2026-12-24T23:01:00Z"}

        gj.fetch_pr = _raced_fetch
        ok_n, tot_n = gj.sync_prs(conn, [u_sv])
        self.assertEqual((ok_n, tot_n), (1, 1))
        self.assertEqual(sync_calls["n"], 2)
        pr_sv = dict(conn.execute("SELECT state, sync_ver FROM prs WHERE url = ?", (u_sv,)).fetchone())
        self.assertEqual(pr_sv["state"], "OPEN")
        self.assertGreaterEqual(int(pr_sv["sync_ver"]), 3)
        self.assertEqual(gj.auto_close(conn), [])
        self.assertEqual(conn.execute("SELECT status FROM efforts WHERE id = ?", (e_sv,)).fetchone()[0], "review")
        gj.hive_decision_reply(conn, g_sv["id"], "rejected", ops_action="skip", expected_revision=g_sv["revision"])

        # 2 & 3. Active execution claim blocks normal Skip/Done/Discuss; post-execution doc drift preserves evidence & keeps claim locked until explicit recovery.
        rb = wt_r9 / "RUNBOOK_R9.md"
        rb.write_text("# Runbook R9 v1\nStep 1: migrate\n", encoding="utf-8")
        g_ex = gj.hive_ops_gate_open(
            conn, "sw-r9", "Claimed gate", "Apply migration",
            commands_md="kubectl apply -f m.yaml", verify_md="kubectl get pods", current_md="v0",
            ops_timing="now", task_id=t_sv["id"],
            source_refs=[{"kind": "doc", "label": "RUNBOOK_R9", "ref": "RUNBOOK_R9.md"}],
        )
        auth_ex = gj.hive_decision_reply(conn, g_ex["id"], "approved", ops_action="authorize", expected_revision=g_ex["revision"])
        auth_seq = auth_ex["authorized_seq"]

        # 6. Stale client expected_doc_digest alone (stored_drifted=False) returns 409 WITHOUT mutating DB or revoking authorization.
        with self.assertRaises(gj.DecisionConflictError) as cd_err:
            gj.hive_decision_reply(
                conn, g_ex["id"], "approved", ops_action="complete",
                expected_revision=auth_ex["revision"], expected_doc_digest="stale-client-digest",
            )
        self.assertEqual(cd_err.exception.code, "revision_mismatch")
        row_after_cd = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_ex["id"],)).fetchone())
        self.assertEqual(row_after_cd["ops_state"], "authorized")
        self.assertEqual(row_after_cd["authorized_seq"], auth_seq)
        self.assertEqual(row_after_cd["revision"], auth_ex["revision"])
        self.assertEqual(row_after_cd["proposal_rev"], auth_ex["proposal_rev"])

        # 4. Plain `gj ops-verify` (without --json) prints the complete verified snapshot (commands, verify, current, docs).
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gj.cmd_ops_verify(argparse.Namespace(decision_id=g_ex["id"], auth_seq=auth_seq, json=False))
        ver_out = buf.getvalue()
        self.assertIn("=== COMMANDS ===", ver_out)
        self.assertIn("kubectl apply -f m.yaml", ver_out)
        self.assertIn("=== VERIFY ===", ver_out)
        self.assertIn("kubectl get pods", ver_out)
        self.assertIn("=== CURRENT / ROLLBACK ===", ver_out)
        self.assertIn("=== DOC:", ver_out)
        self.assertIn("Step 1: migrate", ver_out)

        enr_claimed = gj.hive_decision_get(conn, g_ex["id"])
        self.assertEqual(enr_claimed["verified_auth_seq"], auth_seq)

        # Normal Skip, Done, and Discuss all fail with execution_in_progress while claim is active.
        for st_try, act_try in (("rejected", "skip"), ("approved", "complete"), ("discussing", "discuss")):
            with self.assertRaises(gj.DecisionConflictError) as ex_lock:
                gj.hive_decision_reply(
                    conn, g_ex["id"], st_try, ops_action=act_try,
                    expected_revision=enr_claimed["revision"], expected_doc_digest=enr_claimed["doc_digest"],
                )
            self.assertEqual(ex_lock.exception.code, "execution_in_progress")

        # Post-execution doc drift: ops_gate_complete preserves ops_evidence, keeps claim locked, raises post_execution_drift.
        rb.write_text("# Runbook R9 v2 drifted after verify\n", encoding="utf-8")
        with self.assertRaises(gj.DecisionConflictError) as pe_err:
            gj.hive_ops_gate_complete(conn, g_ex["id"], "applied migration 42, pods Ready", expected_authorization_seq=auth_seq)
        self.assertEqual(pe_err.exception.code, "post_execution_drift")
        enr_pe = gj.hive_decision_get(conn, g_ex["id"])
        self.assertEqual(enr_pe["ops_state"], "authorized")
        self.assertEqual(enr_pe["status"], "discussing")
        self.assertEqual(enr_pe["authorized_seq"], auth_seq)
        self.assertEqual(enr_pe["verified_auth_seq"], auth_seq)
        self.assertEqual(enr_pe["ops_evidence"], "applied migration 42, pods Ready")
        self.assertEqual(enr_pe["comments"][-1]["status"], "reconcile")

        # Duplicate verify remains rejected while locked.
        with self.assertRaises(gj.DecisionConflictError) as dup_pe:
            gj.hive_ops_gate_verify(conn, g_ex["id"], expected_authorization_seq=auth_seq)
        self.assertEqual(dup_pe.exception.code, "already_resolved")

        # Recovery with stale client digest fails 409 without mutating DB.
        with self.assertRaises(gj.DecisionConflictError) as stale_rec:
            gj.hive_decision_reply(
                conn, g_ex["id"], "approved", reply="checked live", ops_action="complete",
                expected_revision=enr_pe["revision"], expected_doc_digest="stale-digest",
                recover_execution=True,
            )
        self.assertEqual(stale_rec.exception.code, "revision_mismatch")
        self.assertEqual(conn.execute("SELECT revision FROM hive_decisions WHERE id = ?", (g_ex["id"],)).fetchone()[0], enr_pe["revision"])

        # Explicit recovery with current digest reconciles cleanly and preserves both Overlord evidence and Overmind note.
        reconciled = gj.hive_decision_reply(
            conn, g_ex["id"], "approved", reply="verified cluster healthy", ops_action="complete",
            expected_revision=enr_pe["revision"], expected_doc_digest=enr_pe["doc_digest"],
            recover_execution=True,
        )
        self.assertEqual(reconciled["ops_state"], "completed")
        self.assertEqual(reconciled["authorized_seq"], 0)
        self.assertEqual(reconciled["verified_auth_seq"], 0)
        self.assertIn("applied migration 42, pods Ready", reconciled["ops_evidence"])
        self.assertIn("Overmind reconciliation: verified cluster healthy", reconciled["ops_evidence"])

        # Also verify `--recover-execution` CLI flag releases a claimed gate into discuss.
        g_relc = gj.hive_ops_gate_open(conn, "sw-r9", "Release claim via CLI", "Run", "echo 2", ops_timing="now")
        a_relc = gj.hive_decision_reply(conn, g_relc["id"], "approved", ops_action="authorize", expected_revision=g_relc["revision"])
        s_relc = gj.hive_ops_gate_verify(conn, g_relc["id"], expected_authorization_seq=a_relc["authorized_seq"])
        with contextlib.redirect_stdout(io.StringIO()):
            gj.cmd_decide(argparse.Namespace(
                decision_id=g_relc["id"], status="discussing", reply="pausing to inspect", ops_action="discuss",
                proposal_rev=None, revision=s_relc["revision"], recover_execution=True,
            ))
        relc_row = dict(conn.execute("SELECT * FROM hive_decisions WHERE id = ?", (g_relc["id"],)).fetchone())
        self.assertEqual(relc_row["ops_state"], "pending")
        self.assertEqual(relc_row["verified_auth_seq"], 0)
        gj.hive_decision_reply(conn, g_relc["id"], "rejected", ops_action="skip", expected_revision=relc_row["revision"])

        # 5. load(), flags(), and board() emit "pre-merge ops required" instead of "approved - merge it" when pre_merge gate is active.
        e_pm = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('PreMerge flag', 'review', 'human', ?, 'codex', 'org/app', 'feat/pm', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        u_pm = "https://github.com/org/app/pull/905"
        gj.add_pr(conn, e_pm, u_pm)
        conn.execute(
            "UPDATE prs SET state = 'OPEN', review = 'APPROVED', checks = 'pass', draft = 0, auto_merge = '' WHERE url = ?",
            (u_pm,),
        )
        conn.commit()
        eff_before = next(e for e in gj.load(conn) if e["id"] == e_pm)
        self.assertIn("#905 approved - merge it", eff_before["flags"])

        g_pm = gj.hive_ops_gate_open(conn, "sw-r9", "Pre-merge migration", "Run before merge", "echo migrate",
                                     ops_timing="pre_merge", pr_number=905)
        eff_blocked = next(e for e in gj.load(conn) if e["id"] == e_pm)
        self.assertIn(f"#905 pre-merge ops required (#{g_pm['id']})", eff_blocked["flags"])
        self.assertNotIn("#905 approved - merge it", eff_blocked["flags"])
        b_eff = next(e for e in gj.board(conn)["efforts"] if e["id"] == e_pm)
        self.assertIn(f"#905 pre-merge ops required (#{g_pm['id']})", b_eff["flags"])
        self.assertNotIn("#905 approved - merge it", b_eff["flags"])

        gj.hive_decision_reply(conn, g_pm["id"], "rejected", ops_action="skip", expected_revision=g_pm["revision"])
        eff_after = next(e for e in gj.load(conn) if e["id"] == e_pm)
        self.assertIn("#905 approved - merge it", eff_after["flags"])

        # 7. Quoted redirect and tee output targets are NOT pinned as inferred runbooks, while explicit source_refs ARE.
        for fname in ("out.txt", "err.txt", "t1.txt", "t2.txt", "explicit.txt"):
            (wt_r9 / fname).write_text(f"initial {fname}\n", encoding="utf-8")
        g_qt = gj.hive_ops_gate_open(
            conn, "sw-r9", "Quoted redir gate", "Run",
            commands_md='kubectl get pods > "out.txt" 2>> \'err.txt\' | tee -a "t1.txt" \'t2.txt\'',
            ops_timing="now", task_id=t_sv["id"],
            source_refs=[{"kind": "doc", "label": "Explicit", "ref": "explicit.txt"}],
        )
        pinned_qt = json.loads(g_qt["doc_hashes_json"])
        self.assertEqual([x["display_path"] for x in pinned_qt], ["explicit.txt"])
        self.assertEqual([x["inferred"] for x in pinned_qt], [False])
        gj.hive_decision_reply(conn, g_qt["id"], "rejected", ops_action="skip", expected_revision=g_qt["revision"])

        # 8. UI check: executing gate hides quick card Done/Skip and locks drawer actions until Unlock Execution Recovery is clicked.
        if shutil.which("node"):
            ui_dir = Path(gj.__file__).resolve().parent / "ui"
            script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const uiDir = process.argv[1];
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const listeners = {};
let fetchResp = null;
const sandbox = {
  window: { HiveUI: {} },
  document: { activeElement: null, querySelectorAll: () => [] },
  AbortController,
  fetch: async () => ({ ok: true, json: async () => fetchResp }),
  console, setTimeout, clearTimeout,
};
vm.createContext(sandbox);
for (const f of ['hive_icons.js', 'hive_topology.js', 'hive_panels.js', 'hive_evolution.js']) {
  vm.runInContext(fs.readFileSync(path.join(uiDir, f), 'utf8'), sandbox, { filename: f });
}
const execGate = {
  id: 109, kind: 'ops', title: 'Claimed cluster op', summary: 'Run op', ops_timing: 'now', gate_scope: 'swarm',
  ops_state: 'authorized', status: 'approved', authorized_seq: 7, verified_auth_seq: 7,
  revision: 3, proposal_rev: 2, doc_digest: 'd1', created_at: 1000, commands_md: 'echo 1', swarm_name: 'sw-r9',
  comments: [], lineage: { tasks: [], prs: [], docs: [], urls: [], commits: [] },
};
const reconcileGate = Object.assign({}, execGate, { id: 110, status: 'discussing', doc_drifted: true });
const cardEl = { innerHTML: '', scrollTop: 0, contains: () => false, querySelectorAll: () => [] };
const curData = { swarms: [], open_ops_gates: [execGate, reconcileGate], recent_ops_gates: [], open_decisions: [], recent_decisions: [], open_signals: [], reports: [], ci_failures: [], summary: {} };
const drawerEls = {
  '.z-evo-head': { innerHTML: '', contains: () => false },
  '.z-evo-notice': { innerHTML: '' },
  '.z-evo-body': { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] },
  '.z-evo-foot-wrap': { innerHTML: '', querySelector: () => null },
};
const host = {
  $: id => id === 'drawer' ? {
    querySelector: sel => drawerEls[sel] || null,
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
  } : cardEl,
  esc, ago: () => 'now', clip: s => s, prChip: () => '', getRepFilter: () => 'all',
  isDecisionPending: () => false, getHiveData: () => curData, getQuery: () => '', openDrawerHtml: () => {},
};
sandbox.window.HiveUI.panels.renderHive(curData, '', host);
if (!cardEl.innerHTML.includes('EXECUTING · CLAIMED') || !cardEl.innerHTML.includes('RECONCILE NEEDED · CLAIM LOCKED')) {
  throw new Error('Missing executing/reconcile card badges: ' + cardEl.innerHTML);
}
if (cardEl.innerHTML.includes('data-dec-quick="1"')) {
  throw new Error('Executing gates must not expose quick Done/Skip buttons on cards!');
}
fetchResp = reconcileGate;
sandbox.window.HiveUI.evolution.open(110, host).then(() => {
  if (!drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-ops-exec-locked="1"')
      || !drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-evo-unlock-recovery="1"')) {
    throw new Error('Drawer did not lock actions while execution claim active!');
  }
  const clickEv = {
    preventDefault: () => {},
    target: { closest: sel => sel === '[data-evo-unlock-recovery]' ? {} : null },
  };
  for (const fn of (listeners.click || [])) fn(clickEv);
  if (!drawerEls['.z-evo-foot-wrap'].innerHTML.includes('data-recover-execution="1"')) {
    throw new Error('Unlock Execution Recovery did not reveal recovery buttons!');
  }
  console.log('ROUND9_UI_OK');
}).catch(err => { console.error(err); process.exit(1); });
"""
            r = subprocess.run(["node", "-e", script, str(ui_dir)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            self.assertIn("ROUND9_UI_OK", r.stdout)

    def test_hive_friction_blackboard_inbox_and_pr_wakes(self):
        import argparse
        import contextlib
        import io
        import sqlite3
        import subprocess

        conn = gj.db()
        gj.ensure_hive_schema(conn)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/org/app.git"],
                       cwd=self.repo, check=True, capture_output=True)
        sw = gj.hive_swarm_create(conn, "sw-fx", "Friction & verification swarm",
                                  repo_root=str(self.repo), overlord_session="ov-fx")

        # 1. swarm-wait wakes on PR MERGED, CHANGES_REQUESTED, CONFLICTING, checks='fail' (both sync_prs & direct SQL)
        #    and ignores routine OPEN->OPEN timestamp bumps.
        e1 = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, session_id, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Multi PR wake', 'review', 'human', ?, 'codex', 'sess-fx-1', 'org/app', 'feat/fx1', ?, ?, ?)",
            (gj.now() + 3600, str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        u1 = "https://github.com/org/app/pull/910"
        u2 = "https://github.com/org/app/pull/911"
        gj.add_pr(conn, e1, u1)
        gj.add_pr(conn, e1, u2)
        conn.execute("UPDATE prs SET state = 'OPEN', checks = 'pass', mergeable = 'MERGEABLE', review = '' WHERE effort_id = ?", (e1,))
        t1 = gj.hive_task_create(conn, "sw-fx", "PR wake task", status="pr_open", harness="codex", assignee="drone-fx")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e1, t1["id"]))
        conn.commit()

        orig_fetch = gj.fetch_pr
        self.addCleanup(setattr, gj, "fetch_pr", orig_fetch)

        # Routine OPEN->OPEN metadata update must NOT wake swarm-wait
        rev0 = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        gj.fetch_pr = lambda u: (u, {
            "state": "OPEN", "title": "Updated title", "isDraft": False, "reviewDecision": "",
            "mergeable": "MERGEABLE", "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
            "updatedAt": "2026-12-29T10:00:00Z", "closedAt": None, "autoMergeRequest": None,
        })
        gj.sync_prs(conn, [u1])
        with self.assertRaises(SystemExit) as no_wake:
            with contextlib.redirect_stdout(io.StringIO()):
                gj.cmd_swarm_wait(argparse.Namespace(
                    swarm="sw-fx", since_rev=rev0, since=None, timeout=-1, interval=0.01, sync_interval=0,
                ))
        self.assertEqual(no_wake.exception.code, 2)

        # CHANGES_REQUESTED wakes swarm-wait (--since-rev & --since)
        rev_cr = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        ts_cr = gj.now() - 0.01
        gj.fetch_pr = lambda u: (u, {
            "state": "OPEN", "title": "Updated title", "isDraft": False, "reviewDecision": "CHANGES_REQUESTED",
            "mergeable": "MERGEABLE", "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
            "updatedAt": "2026-12-29T10:05:00Z", "closedAt": None, "autoMergeRequest": None,
        })
        gj.sync_prs(conn, [u1])
        buf_cr = io.StringIO()
        with contextlib.redirect_stdout(buf_cr):
            gj.cmd_swarm_wait(argparse.Namespace(
                swarm="sw-fx", since_rev=rev_cr, since=None, timeout=-1, interval=0.01, sync_interval=0,
            ))
        self.assertIn("pr #910 [OPEN · changes_requested]", buf_cr.getvalue())
        buf_cr_ts = io.StringIO()
        with contextlib.redirect_stdout(buf_cr_ts):
            gj.cmd_swarm_wait(argparse.Namespace(
                swarm="sw-fx", since_rev=None, since=ts_cr, timeout=-1, interval=0.01, sync_interval=0,
            ))
        self.assertIn("pr #910 [OPEN · changes_requested]", buf_cr_ts.getvalue())

        # CONFLICTING + checks='fail' wakes swarm-wait
        rev_cf = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        gj.fetch_pr = lambda u: (u, {
            "state": "OPEN", "title": "Updated title", "isDraft": False, "reviewDecision": "CHANGES_REQUESTED",
            "mergeable": "CONFLICTING", "statusCheckRollup": [{"name": "ci", "conclusion": "FAILURE"}],
            "updatedAt": "2026-12-29T10:06:00Z", "closedAt": None, "autoMergeRequest": None,
        })
        gj.sync_prs(conn, [u1])
        buf_cf = io.StringIO()
        with contextlib.redirect_stdout(buf_cf):
            gj.cmd_swarm_wait(argparse.Namespace(
                swarm="sw-fx", since_rev=rev_cf, since=None, timeout=-1, interval=0.01, sync_interval=0,
            ))
        self.assertIn("conflicting", buf_cf.getvalue())
        self.assertIn("checks_fail", buf_cf.getvalue())

        # MERGED on u1 wakes swarm-wait even when u2 is still OPEN (auto_close does NOT fire)
        rev_m1 = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        gj.fetch_pr = lambda u: (u, {
            "state": "MERGED", "title": "Updated title", "isDraft": False, "reviewDecision": "APPROVED",
            "mergeable": "UNKNOWN", "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
            "updatedAt": "2026-12-29T10:10:00Z", "closedAt": "2026-12-29T10:10:00Z", "autoMergeRequest": None,
        })
        gj.sync_prs(conn, [u1])
        self.assertEqual(gj.auto_close(conn), [])
        buf_m1 = io.StringIO()
        with contextlib.redirect_stdout(buf_m1):
            gj.cmd_swarm_wait(argparse.Namespace(
                swarm="sw-fx", since_rev=rev_m1, since=None, timeout=-1, interval=0.01, sync_interval=0,
            ))
        self.assertIn("pr #910 [MERGED]", buf_m1.getvalue())

        # Direct SQL UPDATE prs SET state='MERGED' on u2 fires trg_hive_prs_upd_wait_seq and wakes swarm-wait
        rev_m2 = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        conn.execute("UPDATE prs SET state = 'MERGED' WHERE url = ?", (u2,))
        conn.commit()
        buf_m2 = io.StringIO()
        with contextlib.redirect_stdout(buf_m2):
            gj.cmd_swarm_wait(argparse.Namespace(
                swarm="sw-fx", since_rev=rev_m2, since=None, timeout=-1, interval=0.01, sync_interval=0,
            ))
        self.assertIn("pr #911 [MERGED]", buf_m2.getvalue())

        # Periodic sync_interval inside cmd_swarm_wait pulls live PR merge and wakes
        e_sync = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, session_id, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Live sync PR', 'review', 'human', ?, 'codex', 'sess-fx-2', 'org/app', 'feat/fx2', ?, ?, ?)",
            (gj.now() - 10, str(self.repo), gj.now() - 10, gj.now() - 10),
        ).lastrowid
        u_sync = "https://github.com/org/app/pull/912"
        gj.add_pr(conn, e_sync, u_sync)
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = ?", (u_sync,))
        t_sync = gj.hive_task_create(conn, "sw-fx", "Sync poll task", status="pr_open", harness="codex", assignee="drone-sync")
        conn.execute("UPDATE hive_tasks SET effort_id = ? WHERE id = ?", (e_sync, t_sync["id"]))
        conn.commit()
        rev_sp = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
        gj.fetch_pr = lambda u: (u, {
            "state": "MERGED", "title": "Merged via poll", "isDraft": False, "reviewDecision": "APPROVED",
            "mergeable": "UNKNOWN", "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
            "updatedAt": "2026-12-29T10:20:00Z", "closedAt": "2026-12-29T10:20:00Z", "autoMergeRequest": None,
        })
        buf_sp = io.StringIO()
        with contextlib.redirect_stdout(buf_sp):
            gj.cmd_swarm_wait(argparse.Namespace(
                swarm="sw-fx", since_rev=rev_sp, since=None, timeout=0.05, interval=0.01, sync_interval=0.005,
            ))
        self.assertIn("pr #912 [MERGED]", buf_sp.getvalue())

        # 2. Structured Swarm Blackboard (hive_notes): CRUD, validation, MCP tools, SQL protection, hive_status, drone_brief
        n1 = gj.hive_note_set(conn, "sw-fx", "Metrics-Contract", "extract_schema_pass_duration_seconds{mode}", author="overlord")
        self.assertEqual(n1["key"], "metrics-contract")
        n2 = gj.hive_note_set(conn, "sw-fx", "stack-order", "master <- #4246 <- #4252", author="overlord", task_id=t1["id"])
        self.assertEqual([n["key"] for n in gj.hive_notes_list(conn, "sw-fx")], ["metrics-contract", "stack-order"])
        # Upsert updates existing key in place
        n1_upd = gj.hive_note_set(conn, "sw-fx", "metrics-contract", "extract_schema_pass_duration_seconds{mode,reason}")
        self.assertEqual(n1_upd["id"], n1["id"])
        self.assertIn("reason", n1_upd["body"])
        with self.assertRaises(ValueError):
            gj.hive_note_set(conn, "sw-fx", "bad key with spaces!", "nope")
        # MCP note_set + notes_list + SQL write protection on hive_notes
        r_set = gj.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "note_set", "arguments": {"swarm": "sw-fx", "key": "prod-baseline", "body": "260.1s upload->fastmap"},
        }})
        self.assertFalse(r_set["result"]["isError"])
        r_list = gj.mcp_handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "notes_list", "arguments": {"swarm": "sw-fx"},
        }})
        self.assertFalse(r_list["result"]["isError"])
        notes_mcp = json.loads(r_list["result"]["content"][0]["text"])
        self.assertEqual([n["key"] for n in notes_mcp], ["metrics-contract", "prod-baseline", "stack-order"])
        r_sql_deny = gj.mcp_handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "sql", "arguments": {"query": "DELETE FROM hive_notes"},
        }})
        self.assertTrue(r_sql_deny["result"]["isError"])

        # hive_status includes swarm notes; drone_brief injects blackboard + Claude foreground rule
        st_fx = gj.hive_status_data(conn, swarm_ref="sw-fx")
        self.assertEqual([n["key"] for n in st_fx["swarms"][0]["notes"]], ["metrics-contract", "prod-baseline", "stack-order"])
        brief_cl = gj.drone_brief(
            sw, {"id": 99, "assignee": "drone-cl", "harness": "claude", "worktree": "/tmp/wt", "branch": "hive/x"},
            "Build slice.", notes=st_fx["swarms"][0]["notes"],
        )
        self.assertIn("Swarm Blackboard", brief_cl)
        self.assertIn("[stack-order]: master <- #4246 <- #4252", brief_cl)
        self.assertIn("run_in_background: true", brief_cl)
        brief_cx = gj.drone_brief(
            sw, {"id": 100, "assignee": "drone-cx", "harness": "codex", "worktree": "/tmp/wt", "branch": "hive/y"},
            "Build slice.", notes=(),
        )
        self.assertNotIn("Swarm Blackboard", brief_cx)
        self.assertNotIn("Headless Claude rule", brief_cx)

        # Delete via empty body & CLI hive-note / hive-notes
        del_res = gj.hive_note_set(conn, "sw-fx", "prod-baseline", "")
        self.assertTrue(del_res["deleted"])
        self.assertEqual([n["key"] for n in gj.hive_notes_list(conn, "sw-fx")], ["metrics-contract", "stack-order"])

        # Upgrade compatibility: 5-table legacy Hive DB without hive_notes stays initialized and migrates cleanly
        conn.execute("DROP TABLE hive_notes")
        conn.commit()
        self.assertTrue(gj.hive_tables_exist(conn))
        self.assertFalse(gj.hive_notes_table_exists(conn))
        self.assertEqual(gj.hive_status_data(conn, swarm_ref="sw-fx")["swarms"][0]["notes"], [])
        self.assertEqual(gj.hive_notes_list(conn, "sw-fx"), [])
        self.assertNotIn("hive_notes", [t["name"] for t in gj.sql_schema(conn)["hive"]])
        gj.ensure_hive_schema(conn)
        self.assertTrue(gj.hive_notes_table_exists(conn))

        # 3. Overlord -> running Drone redirect inbox (META_REDIRECT / QUEEN_FIX)
        #    Surfaces on gj stage, gj pr, task_update, hive-inbox, and interrupts ci-wait / codex-wait with exit 4.
        #    BLOCKED / DESIGN / to_agent='overlord' signals do NOT trigger Drone inbox.
        gj.hive_signal_post(conn, "sw-fx", "drone-fx", "overlord", "BLOCKED", "waiting on creds", task_id=t1["id"])
        gj.hive_signal_post(conn, "sw-fx", "queen", "overlord", "QUEEN_FIX", "fixed CI flake", task_id=t1["id"])
        self.assertEqual(gj.pending_task_directives(conn, task_id=t1["id"]), [])

        sig_dir = gj.hive_signal_post(
            conn, "sw-fx", "overlord", "drone-fx", "META_REDIRECT",
            "Fold docs update into this PR and skip remote_test.py", task_id=t1["id"],
        )
        dirs = gj.pending_task_directives(conn, effort_id=e1)
        self.assertEqual([d["id"] for d in dirs], [sig_dir["id"]])

        # task_update returns pending_directives when present
        upd_t1 = gj.hive_task_update(conn, t1["id"], result_summary="in progress check")
        self.assertEqual([d["id"] for d in upd_t1["pending_directives"]], [sig_dir["id"]])

        # cmd_stage prints [HIVE DIRECTIVE] banner
        buf_st = io.StringIO()
        with contextlib.redirect_stdout(buf_st):
            gj.cmd_stage(argparse.Namespace(stage="verify", note="local ok", id=e1))
        self.assertIn("[HIVE DIRECTIVE", buf_st.getvalue())
        self.assertIn("Fold docs update into this PR", buf_st.getvalue())

        # cmd_hive_inbox prints JSON + text
        buf_in = io.StringIO()
        with contextlib.redirect_stdout(buf_in):
            gj.cmd_hive_inbox(argparse.Namespace(task_id=t1["id"], json=True))
        self.assertEqual(len(json.loads(buf_in.getvalue())["pending_directives"]), 1)

        # cmd_ci_wait and cmd_codex_wait exit 4 immediately when META_REDIRECT is pending
        buf_ci = io.StringIO()
        with self.assertRaises(SystemExit) as ci_red:
            with contextlib.redirect_stdout(buf_ci):
                gj.cmd_ci_wait(argparse.Namespace(pr=u1, timeout=1, interval=0.01, id=None))
        self.assertEqual(ci_red.exception.code, 4)
        self.assertIn("[HIVE DIRECTIVE", buf_ci.getvalue())

        buf_cx = io.StringIO()
        with self.assertRaises(SystemExit) as cx_red:
            with contextlib.redirect_stdout(buf_cx):
                gj.cmd_codex_wait(argparse.Namespace(pr=u1, request=False, timeout=1, interval=0.01, id=None))
        self.assertEqual(cx_red.exception.code, 4)
        self.assertIn("[HIVE DIRECTIVE", buf_cx.getvalue())

        # Resolving the directive clears the inbox cleanly
        gj.hive_signal_resolve(conn, sig_dir["id"], resolution="Applied redirect")
        self.assertEqual(gj.pending_task_directives(conn, task_id=t1["id"]), [])
        upd_t1_clean = gj.hive_task_update(conn, t1["id"], result_summary="redirect applied")
        self.assertNotIn("pending_directives", upd_t1_clean)

        # 4. gate_scope='task' + ops_timing='post_merge' allows resume_drone while PR is freshly OPEN,
        #    and fails closed once MERGED or when GitHub lookup fails (Task #33 / PR #4134 fix).
        wt_t = self.tmp / "wt-fx-task-scope"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-b", "feat/fx-task", str(wt_t), "HEAD"],
                       check=True, capture_output=True)
        e_ts = conn.execute(
            "INSERT INTO efforts(title, status, stage, stage_at, agent, repo, branch, cwd, created_at, updated_at) "
            "VALUES ('Task scope PR', 'review', 'human', ?, 'codex', 'org/app', 'feat/fx-task', ?, ?, ?)",
            (gj.now(), str(self.repo), gj.now(), gj.now()),
        ).lastrowid
        u_ts = "https://github.com/org/app/pull/920"
        gj.add_pr(conn, e_ts, u_ts)
        conn.execute("UPDATE prs SET state = 'OPEN' WHERE url = ?", (u_ts,))
        t_ts = gj.hive_task_create(conn, "sw-fx", "Task-scope post_merge", status="pr_open", harness="codex",
                                   worktree=str(wt_t), branch="feat/fx-task", session_id="sid-fx-ts")
        conn.execute("UPDATE hive_tasks SET effort_id = ?, repo_root = ? WHERE id = ?",
                     (e_ts, str(self.repo), t_ts["id"]))
        conn.commit()
        g_ts = gj.hive_ops_gate_open(conn, "sw-fx", "Post-merge task gate", "Cleanup after merge", "echo clean",
                                     ops_timing="post_merge", gate_scope="task", pr_number=920, task_id=t_ts["id"])
        # Freshly confirmed OPEN -> resume allowed!
        gj.fetch_pr = lambda u: (u, {"state": "OPEN", "closedAt": None})
        fresh_ts = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_ts["id"])
        self.assertEqual(fresh_ts, {u_ts: "OPEN"})
        self.assertEqual(
            gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_ts["id"], is_resume=True, fresh_open_urls=fresh_ts),
            [],
        )
        # Lookup failure -> fails closed!
        gj.fetch_pr = lambda u: (u, None)
        fresh_fail = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_ts["id"])
        self.assertEqual(
            [g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_ts["id"], is_resume=True, fresh_open_urls=fresh_fail)],
            [g_ts["id"]],
        )
        # MERGED -> blocks resume until post-merge ops complete!
        gj.fetch_pr = lambda u: (u, {"state": "MERGED", "closedAt": "2026-12-29T11:00:00Z"})
        fresh_m = gj._refresh_post_merge_gate_prs(conn, sw["id"], t_ts["id"])
        self.assertEqual(
            [g["id"] for g in gj._blocking_ops_gates_tx(conn, sw["id"], task_id=t_ts["id"], is_resume=True, fresh_open_urls=fresh_m)],
            [g_ts["id"]],
        )
        gj.hive_decision_reply(conn, g_ts["id"], "rejected", ops_action="skip", expected_revision=g_ts["revision"])

        # 5. Skills contain Pre-Handoff Gate, anti-blocking, and headless Claude foreground rules
        root = Path(gj.__file__).resolve().parent
        ov_md = (root / "skills/overlord/SKILL.md").read_text(encoding="utf-8")
        dr_md = (root / "skills/drone/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Mandatory Pre-Handoff Gate", ov_md)
        self.assertIn("gh stack link", ov_md)
        self.assertIn("infra/gcp/gke", ov_md)
        self.assertIn("run_in_background: true", dr_md)
        self.assertIn("notes_list", dr_md)
        self.assertIn("infra/gcp/gke", dr_md)

    def test_judge_schema_migrations_authorizer_and_triggers(self):
        import sqlite3
        conn = gj.db()
        try:
            sw = gj.hive_swarm_create(conn, "sw-jschema", goal="judge schema", repo_root=str(self.repo))
            t = gj.hive_task_create(conn, "sw-jschema", "Subject slice", harness="codex", status="done")

            # Table, indexes, triggers, and new hive_tasks columns exist
            self.assertTrue(gj.hive_judgements_table_exists(conn))
            tcols = {r[1] for r in conn.execute("PRAGMA table_info(hive_tasks)")}
            for col in ("task_kind", "subject_task_id", "judge_harness", "judge_model", "judge_rubric", "keep_worktree"):
                self.assertIn(col, tcols)
            idx_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertIn("idx_hive_judgements_task", idx_names)
            self.assertIn("idx_hive_judgements_swarm_wait", idx_names)
            trg_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            self.assertIn("trg_hive_judgements_ins_seq", trg_names)
            self.assertIn("trg_hive_judgements_upd_seq", trg_names)

            # SQL authorizer blocks writes/DDL on hive_judgements and its indexes while allowing SELECT
            sc = gj.sql_conn(readonly=False)
            try:
                for bad_sql in (
                    f"INSERT INTO hive_judgements(swarm_id, task_id, created_at) VALUES ({sw['id']}, {t['id']}, 1)",
                    "UPDATE hive_judgements SET verdict = 'pass'",
                    "DELETE FROM hive_judgements",
                    "DROP TABLE hive_judgements",
                    "DROP INDEX idx_hive_judgements_task",
                ):
                    with self.assertRaises(sqlite3.DatabaseError):
                        gj.execute_sql(sc, bad_sql)
                rows, _, _ = gj.execute_sql(sc, "SELECT COUNT(*) AS n FROM hive_judgements")
                self.assertEqual(rows[0][1][0][0], 0)
            finally:
                sc.close()

            # Direct SQL insert/update triggers set wait_seq and bump swarm activity_rev
            rev0 = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
            jid_ins = conn.execute(
                "INSERT INTO hive_judgements(swarm_id, task_id, round, head_sha, verdict, summary, evidence_md, created_at, completed_at) "
                "VALUES (?, ?, 1, 'abc1234', 'pass', 'ok', 'pytest ok', 100.0, 101.0)",
                (sw["id"], t["id"]),
            ).lastrowid
            conn.commit()
            rev1 = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
            wseq1 = int(conn.execute("SELECT wait_seq FROM hive_judgements WHERE id = ?", (jid_ins,)).fetchone()[0])
            self.assertGreater(rev1, rev0)
            self.assertEqual(wseq1, rev1)

            jid_pend = conn.execute(
                "INSERT INTO hive_judgements(swarm_id, task_id, round, head_sha, verdict, created_at) "
                "VALUES (?, ?, 2, 'def5678', 'pending', 102.0)",
                (sw["id"], t["id"]),
            ).lastrowid
            conn.commit()
            self.assertEqual(int(conn.execute("SELECT wait_seq FROM hive_judgements WHERE id = ?", (jid_pend,)).fetchone()[0]), 0)
            conn.execute(
                "UPDATE hive_judgements SET verdict = 'fail', summary = 'bug', completed_at = 103.0 WHERE id = ?",
                (jid_pend,),
            )
            conn.commit()
            rev2 = int(conn.execute("SELECT activity_rev FROM hive_swarms WHERE id = ?", (sw["id"],)).fetchone()[0])
            wseq2 = int(conn.execute("SELECT wait_seq FROM hive_judgements WHERE id = ?", (jid_pend,)).fetchone()[0])
            self.assertGreater(rev2, rev1)
            self.assertEqual(wseq2, rev2)

            # Legacy DB without hive_judgements stays readable read-only, then migrates cleanly & idempotently
            conn.execute("DROP TABLE hive_judgements")
            conn.commit()
            self.assertTrue(gj.hive_tables_exist(conn))
            self.assertFalse(gj.hive_judgements_table_exists(conn))
            st_leg = gj.hive_status_data(conn, swarm_ref="sw-jschema")
            self.assertIsNone(st_leg["swarms"][0]["tasks"][0]["latest_judgement"])
            self.assertEqual(st_leg["swarms"][0]["tasks"][0]["judgements"], [])
            self.assertEqual(st_leg["summary"]["pending_judgements"], 0)
            self.assertEqual(st_leg["summary"]["failed_judgements"], 0)
            self.assertEqual(gj.hive_judgements_list(conn, swarm_ref="sw-jschema"), [])
            self.assertNotIn("hive_judgements", [tb["name"] for tb in gj.sql_schema(conn)["hive"]])

            gj.ensure_hive_schema(conn)
            gj.ensure_hive_schema(conn)  # idempotent
            self.assertTrue(gj.hive_judgements_table_exists(conn))
            self.assertIn("hive_judgements", [tb["name"] for tb in gj.sql_schema(conn)["hive"]])
        finally:
            conn.close()

    def test_judge_cmd_brief_worktree_and_verdict_guards(self):
        import subprocess
        conn = gj.db()
        try:
            sw = gj.hive_swarm_create(conn, "sw-jguard", goal="verify guards", repo_root=str(self.repo), max_supply=3)
            gj.hive_note_set(conn, "sw-jguard", "api-contract", "v2 response must include request_id")

            # Create a subject worktree with a committed change
            wt_subj, br_subj = gj.ensure_worktree(str(self.repo), "subj-guard", branch="hive/subj-guard")
            (Path(wt_subj) / "feature.py").write_text("def run():\n    return 42\n")
            self._git(wt_subj, "add", "feature.py")
            self._git(wt_subj, "commit", "-m", "Add feature")
            sha1 = self._git(wt_subj, "rev-parse", "HEAD")

            t_subj = gj.hive_task_create(
                conn, "sw-jguard", "Add feature", spec="Implement feature.py returning 42.",
                harness="codex", status="done", worktree=wt_subj, branch=br_subj, session_id="builder-sess-123",
            )
            conn.execute("UPDATE hive_tasks SET repo_root = ?, result_summary = ? WHERE id = ?",
                         (str(self.repo), "BUILDER_SECRET_RATIONALE_DO_NOT_LEAK", t_subj["id"]))
            conn.commit()
            t_subj = dict(conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (t_subj["id"],)).fetchone())

            # 1. build_drone_cmd tool restrictions for judge vs build
            cl_judge = gj.build_drone_cmd("claude", "/bin/claude", wt_subj, "sid-j", Path("/tmp/last"), role="judge")
            allowed_j = cl_judge[cl_judge.index("--allowedTools") + 1]
            disallowed_j = cl_judge[cl_judge.index("--disallowedTools") + 1]
            self.assertEqual(allowed_j, "Bash,Read,Glob,Grep,mcp__gj__*")
            for forbidden in (
                "Edit", "Write", "MultiEdit", "NotebookEdit",
                "Bash(git commit*)", "Bash(git push*)", "Bash(gh pr merge*)", "Bash(gh pr edit*)",
                "Bash(gj ops-verify*)", "Bash(gj ops-complete*)",
                "mcp__gj__ops_gate_verify", "mcp__gj__ops_gate_complete",
                "mcp__gj__spawn_drone", "mcp__gj__resume_drone", "mcp__gj__kill_drone",
            ):
                self.assertIn(forbidden, disallowed_j)

            cl_build = gj.build_drone_cmd("claude", "/bin/claude", wt_subj, "sid-b", Path("/tmp/last"), role="build")
            disallowed_b = cl_build[cl_build.index("--disallowedTools") + 1]
            self.assertIn("mcp__gj__judge_verdict", disallowed_b)
            self.assertIn("Bash(gj judge-verdict*)", disallowed_b)

            os.environ["GJ_JUDGE_CODEX_SANDBOX"] = "read-only"
            cx_judge = gj.build_drone_cmd("codex", "/bin/codex", wt_subj, "", Path("/tmp/last"), role="judge")
            self.assertIn("-s", cx_judge)
            self.assertEqual(cx_judge[cx_judge.index("-s") + 1], "read-only")
            os.environ.pop("GJ_JUDGE_CODEX_SANDBOX", None)
            cx_judge_def = gj.build_drone_cmd("codex", "/bin/codex", wt_subj, "", Path("/tmp/last"), role="judge")
            self.assertIn("--approve-for-me", cx_judge_def)

            # 2. judge_brief withholds builder result_summary and includes spec, blackboard, diff range, PR, rubric, 5-point gate
            notes = gj.hive_notes_list(conn, "sw-jguard")
            brief = gj.judge_brief(
                sw, t_subj,
                {"id": 99, "harness": "claude", "worktree": "/tmp/detached-j"},
                {"id": 7, "round": 1, "base_ref": "master", "head_sha": sha1, "rubric": "Verify return value == 42"},
                notes=notes, pr_urls=["https://github.com/org/repo/pull/55"],
            )
            self.assertNotIn("BUILDER_SECRET_RATIONALE_DO_NOT_LEAK", brief)
            self.assertIn("Implement feature.py returning 42.", brief)
            self.assertIn("[api-contract]: v2 response must include request_id", brief)
            self.assertIn(f"master..{sha1}", brief)
            self.assertIn("https://github.com/org/repo/pull/55", brief)
            self.assertIn("Verify return value == 42", brief)
            for gate_key in ("diff_seams", "live_verify", "merge_order", "roi", "human_copy"):
                self.assertIn(gate_key, brief)
            self.assertIn("judgement_id=7", brief)
            self.assertIn("run_in_background: true", brief)

            # 3. ensure_judge_worktree + verify_worktree + _cleanup_judge_worktree
            jwt, vsha = gj.ensure_judge_worktree(str(self.repo), "det-test-1", sha1)
            self.assertEqual(vsha, sha1)
            self.assertTrue(Path(jwt).is_dir())
            self.assertEqual(self._git(jwt, "branch", "--show-current"), "")
            self.assertEqual(self._git(jwt, "rev-parse", "HEAD"), sha1)
            with self.assertRaises(ValueError):
                gj.verify_worktree(str(self.repo), jwt, allow_detached=False)
            gj.verify_worktree(str(self.repo), jwt, allow_detached=True, expected_sha=sha1)
            with self.assertRaises(ValueError):
                gj.verify_worktree(str(self.repo), jwt, allow_detached=True, expected_sha="0" * 40)
            # Cleanup refuses non-detached builder worktree, removes detached judge worktree
            self.assertFalse(gj._cleanup_judge_worktree(str(self.repo), wt_subj))
            self.assertTrue(Path(wt_subj).is_dir())
            self.assertTrue(gj._cleanup_judge_worktree(str(self.repo), jwt))
            self.assertFalse(Path(jwt).exists())

            # 4. hive_spawn_judge validation: dirty worktree rejected, gemini rejected, rollback cleans up worktree & rows
            fake_cx = self._write_fake_bin("fake_j_cx", "import sys\nsys.exit(0)\n")
            prev_cx = os.environ.get("GJ_CODEX_BIN")
            os.environ["GJ_CODEX_BIN"] = fake_cx
            self.addCleanup(lambda: os.environ.pop("GJ_CODEX_BIN", None) if prev_cx is None else os.environ.__setitem__("GJ_CODEX_BIN", prev_cx))

            with self.assertRaises(ValueError):
                gj.hive_spawn_judge(conn, t_subj["id"], "gemini")
            with self.assertRaises(ValueError):
                gj.hive_spawn_judge(conn, t_subj["id"], "")

            (Path(wt_subj) / "dirty.tmp").write_text("uncommitted\n")
            with self.assertRaises(ValueError) as dirty_err:
                gj.hive_spawn_judge(conn, t_subj["id"], "codex")
            self.assertIn("uncommitted changes", str(dirty_err.exception))
            (Path(wt_subj) / "dirty.tmp").unlink()

            # Rollback on _launch_supervisor failure removes detached worktree and deletes pending rows
            orig_launch = gj._launch_supervisor
            seen_wt = []

            def boom_launch(tid, tok, env):
                row = conn.execute("SELECT worktree FROM hive_tasks WHERE id = ?", (tid,)).fetchone()
                seen_wt.append(row["worktree"])
                raise ValueError("synthetic launch failure")

            gj._launch_supervisor = boom_launch
            try:
                with self.assertRaises(ValueError):
                    gj.hive_spawn_judge(conn, t_subj["id"], "codex")
            finally:
                gj._launch_supervisor = orig_launch
            self.assertEqual(len(seen_wt), 1)
            self.assertFalse(Path(seen_wt[0]).exists(), "detached worktree must be removed on spawn rollback")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM hive_judgements").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM hive_tasks WHERE task_kind = 'judge'").fetchone()[0], 0)

            # 5. Anti-rubber-stamp & self-grading guards on hive_judge_verdict
            # Builder self-grading via $GJ_TASK_ID
            os.environ["GJ_TASK_ID"] = str(t_subj["id"])
            with self.assertRaises(ValueError) as sg1:
                gj.hive_judge_verdict(conn, "pass", "looks good", task_id=t_subj["id"], evidence_md="ran tests")
            self.assertIn("self-grading forbidden", str(sg1.exception))
            os.environ.pop("GJ_TASK_ID", None)

            # Builder self-grading via matching session_id
            os.environ["CODEX_THREAD_ID"] = "builder-sess-123"
            with self.assertRaises(ValueError) as sg2:
                gj.hive_judge_verdict(conn, "pass", "looks good", task_id=t_subj["id"], evidence_md="ran tests")
            self.assertIn("self-grading forbidden", str(sg2.exception))
            os.environ.pop("CODEX_THREAD_ID", None)

            # Pass without evidence_md rejected
            with self.assertRaises(ValueError):
                gj.hive_judge_verdict(conn, "pass", "lgtm", task_id=t_subj["id"], evidence_md="")
            # Fail without evidence_md or without findings rejected
            with self.assertRaises(ValueError):
                gj.hive_judge_verdict(conn, "fail", "broken", task_id=t_subj["id"], evidence_md="cmd", findings=[])
            with self.assertRaises(ValueError):
                gj.hive_judge_verdict(
                    conn, "fail", "broken", task_id=t_subj["id"], evidence_md="",
                    findings=[{"severity": "blocker", "detail": "missing null check"}],
                )
            with self.assertRaises(ValueError):
                gj.hive_judge_verdict(
                    conn, "fail", "broken", task_id=t_subj["id"], evidence_md="pytest failed",
                    findings=[{"severity": "catastrophic", "detail": "bad sev"}],
                )

            # Valid standalone fail verdict (native fresh Gemini Judge path)
            j_fail = gj.hive_judge_verdict(
                conn, "fail", "Missing edge-case validation", task_id=t_subj["id"],
                evidence_md="pytest tests/test_feature.py -> 1 failed",
                findings=[
                    {"severity": "blocker", "category": "diff_seams", "file": "feature.py:2", "detail": "No input check"},
                    {"severity": "major", "category": "live_verify", "detail": "No parity check run"},
                ],
                checks=json.dumps({"diff_seams": "fail", "live_verify": "fail", "human_copy": "pass"}),
                judge_agent="gemini:judge-1",
            )
            self.assertEqual(j_fail["round"], 1)
            self.assertEqual(j_fail["head_sha"], sha1)
            self.assertFalse(j_fail["stale"])
            self.assertEqual(len(j_fail["findings"]), 2)
            self.assertEqual(j_fail["checks"]["diff_seams"], "fail")

            # Finalized verdict cannot be overwritten
            with self.assertRaises(ValueError) as ow:
                gj.hive_judge_verdict(
                    conn, "pass", "trying to overwrite", judgement_id=j_fail["id"], evidence_md="pytest ok",
                )
            self.assertIn("already finalized", str(ow.exception))

            # Commit a new commit on subject worktree -> previous judgement becomes stale=True!
            (Path(wt_subj) / "feature.py").write_text("def run(x=1):\n    return 42 if x else 0\n")
            self._git(wt_subj, "add", "feature.py")
            self._git(wt_subj, "commit", "-m", "Add input guard")
            sha2 = self._git(wt_subj, "rev-parse", "HEAD")
            self.assertNotEqual(sha1, sha2)
            listed = gj.hive_judgements_list(conn, task_id=t_subj["id"])
            self.assertEqual(len(listed), 1)
            self.assertTrue(listed[0]["stale"])

            # Round 2 standalone pass on new HEAD clears stale on latest_judgement
            j_pass = gj.hive_judge_verdict(
                conn, "pass", "All 5 Pre-Handoff Gate checks verified", task_id=t_subj["id"],
                evidence_md="python3 -c 'import feature; assert feature.run() == 42' -> exit 0",
                checks={"diff_seams": "pass", "live_verify": "pass", "merge_order": "pass", "roi": "pass", "human_copy": "pass"},
                judge_agent="gemini:judge-2",
            )
            self.assertEqual(j_pass["round"], 2)
            self.assertEqual(j_pass["head_sha"], sha2)
            self.assertFalse(j_pass["stale"])
        finally:
            conn.close()

    def test_judge_supervisor_auto_finalize_cleanup_and_auto_judge(self):
        import subprocess
        conn = gj.db()
        try:
            sw = gj.hive_swarm_create(conn, "sw-jsup", goal="supervisor judge e2e", repo_root=str(self.repo), max_supply=4)
            wt_subj, br_subj = gj.ensure_worktree(str(self.repo), "subj-sup", branch="hive/subj-sup")
            (Path(wt_subj) / "mod.py").write_text("VALUE = 10\n")
            self._git(wt_subj, "add", "mod.py")
            self._git(wt_subj, "commit", "-m", "Add mod.py")
            sha1 = self._git(wt_subj, "rev-parse", "HEAD")

            t_subj = gj.hive_task_create(
                conn, "sw-jsup", "Add mod", spec="Add mod.py with VALUE=10",
                harness="codex", status="done", worktree=wt_subj, branch=br_subj,
            )
            conn.execute("UPDATE hive_tasks SET repo_root = ? WHERE id = ?", (str(self.repo), t_subj["id"]))
            conn.commit()

            def _wait_task_done(tid, timeout_s=15.0):
                end = time.time() + timeout_s
                while time.time() < end:
                    r = conn.execute("SELECT * FROM hive_tasks WHERE id = ?", (tid,)).fetchone()
                    if r and r["pid"] is None and r["launch_token"] == "":
                        return dict(r)
                    time.sleep(0.05)
                self.fail(f"task #{tid} supervisor did not exit within {timeout_s}s")

            # 1. Judge records verdict via CLI inside detached worktree -> verdict saved, worktree cleaned up
            gj_script = str(HERE / "gj")
            fake_pass = self._write_fake_bin(
                "fake_judge_pass",
                f"""import os, subprocess, sys
sys.stdin.read()
assert os.environ.get("GJ_JUDGEMENT_ID")
assert os.environ.get("GJ_SUBJECT_TASK_ID") == {str(t_subj["id"])!r}
p = subprocess.run([
    sys.executable, {gj_script!r}, "judge-verdict",
    "--verdict", "pass", "--summary", "Verified mod.py cleanly",
    "--evidence", "python3 -c 'import mod; assert mod.VALUE == 10' -> exit 0",
    "--checks", '{{"diff_seams":"pass","human_copy":"pass"}}',
], capture_output=True, text=True)
if p.returncode != 0:
    sys.stderr.write(p.stderr + p.stdout)
    sys.exit(p.returncode)
print('{{"type":"thread.started","thread_id":"j-pass-1"}}')
""",
            )
            prev_cx = os.environ.get("GJ_CODEX_BIN")
            os.environ["GJ_CODEX_BIN"] = fake_pass
            self.addCleanup(lambda: os.environ.pop("GJ_CODEX_BIN", None) if prev_cx is None else os.environ.__setitem__("GJ_CODEX_BIN", prev_cx))

            res1 = gj.hive_spawn_judge(conn, t_subj["id"], "codex", rubric="Check VALUE==10")
            jtid1 = res1["judge_task"]["id"]
            jid1 = res1["judgement"]["id"]
            wt1 = res1["judge_task"]["worktree"]
            self.assertEqual(res1["judgement"]["head_sha"], sha1)
            self.assertEqual(res1["judge_task"]["task_kind"], "judge")
            self.assertEqual(res1["judge_task"]["subject_task_id"], t_subj["id"])
            # Duplicate pending judgement rejected while first is active (or test right after if quick; check resume ban too)
            fin1 = _wait_task_done(jtid1)
            self.assertEqual(fin1["status"], "done")
            self.assertTrue(fin1["result_summary"].startswith("[PASS]"), fin1["result_summary"])
            self.assertFalse(Path(wt1).exists(), "ephemeral judge worktree must be removed after judge exits")
            jrow1 = dict(conn.execute("SELECT * FROM hive_judgements WHERE id = ?", (jid1,)).fetchone())
            self.assertEqual(jrow1["verdict"], "pass")
            self.assertGreater(int(jrow1["wait_seq"]), 0)
            # Judge task cannot be resumed
            with self.assertRaises(ValueError):
                gj.hive_resume_drone(conn, jtid1, "re-check")

            # 2. Silent judge exit without calling judge_verdict -> auto-finalized to 'inconclusive' + cleanup
            fake_silent = self._write_fake_bin(
                "fake_judge_silent",
                "import sys\nsys.stdin.read()\nprint('silent judge output')\n",
            )
            os.environ["GJ_CODEX_BIN"] = fake_silent
            res2 = gj.hive_spawn_judge(conn, t_subj["id"], "codex")
            jtid2, jid2, wt2 = res2["judge_task"]["id"], res2["judgement"]["id"], res2["judge_task"]["worktree"]
            _wait_task_done(jtid2)
            self.assertFalse(Path(wt2).exists())
            jrow2 = dict(conn.execute("SELECT * FROM hive_judgements WHERE id = ?", (jid2,)).fetchone())
            self.assertEqual(jrow2["verdict"], "inconclusive")
            self.assertIn("without recording verdict", jrow2["summary"])
            self.assertIn("silent judge output", jrow2["evidence_md"])
            self.assertGreater(int(jrow2["wait_seq"]), 0)

            # 3. keep_worktree=True preserves detached worktree even on failing exit
            fake_crash = self._write_fake_bin(
                "fake_judge_crash",
                "import sys\nsys.stdin.read()\nprint('judge exploded')\nsys.exit(2)\n",
            )
            os.environ["GJ_CODEX_BIN"] = fake_crash
            res3 = gj.hive_spawn_judge(conn, t_subj["id"], "codex", keep_worktree=True)
            jtid3, jid3, wt3 = res3["judge_task"]["id"], res3["judgement"]["id"], res3["judge_task"]["worktree"]
            _wait_task_done(jtid3)
            self.assertTrue(Path(wt3).exists(), "keep_worktree=True must retain judge worktree")
            jrow3 = dict(conn.execute("SELECT * FROM hive_judgements WHERE id = ?", (jid3,)).fetchone())
            self.assertEqual(jrow3["verdict"], "inconclusive")
            gj._cleanup_judge_worktree(str(self.repo), wt3)

            # 4. Opt-in auto-judge chaining when builder finishes cleanly with judge_harness='codex'
            #    Use one fake binary that branches on GJ_JUDGEMENT_ID: builder commits a file; judge grades it PASS.
            fake_auto = self._write_fake_bin(
                "fake_auto_both",
                f"""import os, pathlib, subprocess, sys
sys.stdin.read()
if os.environ.get("GJ_JUDGEMENT_ID"):
    p = subprocess.run([
        sys.executable, {gj_script!r}, "judge-verdict",
        "--verdict", "pass", "--summary", "Auto-judge verified clean commit",
        "--evidence", "checked auto.txt exists",
    ], capture_output=True, text=True)
    sys.exit(p.returncode)
else:
    pathlib.Path("auto.txt").write_text("built cleanly\\n")
    subprocess.run(["git", "add", "auto.txt"], check=True)
    subprocess.run(["git", "commit", "-m", "Add auto.txt"], check=True)
    print('{{"type":"thread.started","thread_id":"b-auto-1"}}')
""",
            )
            os.environ["GJ_CODEX_BIN"] = fake_auto
            b_task = gj.hive_spawn_drone(
                conn, "sw-jsup", "Auto-judged builder", "Create auto.txt", "codex",
                assignee="drone-auto", judge_harness="codex", judge_rubric="Verify auto.txt",
            )
            self.assertEqual(b_task["judge_harness"], "codex")
            self.assertEqual(b_task["judge_rubric"], "Verify auto.txt")
            fin_b = _wait_task_done(b_task["id"])
            self.assertEqual(fin_b["status"], "done")
            # Wait for auto-spawned judge task to finish
            deadline = time.time() + 15.0
            j_auto = None
            while time.time() < deadline:
                jrows = gj.hive_judgements_list(conn, task_id=b_task["id"])
                if jrows and jrows[0]["verdict"] == "pass":
                    j_auto = jrows[0]
                    break
                time.sleep(0.05)
            self.assertIsNotNone(j_auto, "opt-in auto-judge did not complete with pass verdict")
            self.assertEqual(j_auto["summary"], "Auto-judge verified clean commit")
            self.assertEqual(j_auto["rubric"], "Verify auto.txt")
            self.assertFalse(j_auto["stale"])
        finally:
            conn.close()

    def test_judge_status_wait_mcp_api_cli_and_ui(self):
        import argparse, contextlib, io, shutil, subprocess, threading, urllib.request
        from http.server import ThreadingHTTPServer
        conn = gj.db()
        try:
            sw = gj.hive_swarm_create(conn, "sw-jwire", goal="judge wiring", repo_root=str(self.repo), max_supply=4)
            wt_w, br_w = gj.ensure_worktree(str(self.repo), "subj-wire", branch="hive/subj-wire")
            (Path(wt_w) / "app.py").write_text("x = 1\n")
            self._git(wt_w, "add", "app.py")
            self._git(wt_w, "commit", "-m", "Add app.py")

            # Link an open human-gate PR to test overlord_has_work & waiting_on_overmind interaction
            e1 = conn.execute(
                "INSERT INTO efforts(title, status, stage, stage_at, agent, session_id, repo, branch, cwd, created_at, updated_at) "
                "VALUES ('App PR', 'review', 'human', ?, 'codex', 'sid-w1', 'org/app', ?, ?, ?, ?)",
                (gj.now() - 20, br_w, wt_w, gj.now() - 20, gj.now() - 20),
            ).lastrowid
            u1 = "https://github.com/org/app/pull/701"
            gj.add_pr(conn, e1, u1)
            conn.execute("UPDATE prs SET state = 'OPEN', checks = 'pass', review = 'REVIEW_REQUIRED' WHERE url = ?", (u1,))
            t1 = gj.hive_task_create(conn, "sw-jwire", "Ship app.py", status="pr_open", harness="codex",
                                     assignee="drone-w", worktree=wt_w, branch=br_w)
            conn.execute("UPDATE hive_tasks SET effort_id = ?, repo_root = ? WHERE id = ?", (e1, str(self.repo), t1["id"]))
            conn.commit()

            # Before fail judgement: parked waiting on Overmind at human PR gate
            st0 = gj.hive_status_data(conn, swarm_ref="sw-jwire")
            self.assertTrue(st0["swarms"][0]["report_gate"]["waiting_on_overmind"])

            # Capture rev before recording FAIL via MCP judge_verdict
            rev_before_fail = int(st0["swarms"][0]["activity_rev"])
            ts_before_fail = gj.now()
            r_fail = gj.mcp_handle({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {
                "name": "judge_verdict",
                "arguments": {
                    "task_id": t1["id"],
                    "verdict": "fail",
                    "summary": "Dropped fallback path without live check",
                    "evidence_md": "git diff master..HEAD shows removed fallback in app.py",
                    "findings": [
                        {"severity": "blocker", "category": "diff_seams", "file": "app.py:1", "detail": "Fallback removed"},
                        {"severity": "major", "category": "live_verify", "detail": "No live check"},
                    ],
                    "checks": json.dumps({"diff_seams": "fail", "live_verify": "fail"}),
                    "judge_agent": "gemini:judge-wire",
                },
            }})
            self.assertFalse(r_fail["result"]["isError"], r_fail)
            j_fail = json.loads(r_fail["result"]["content"][0]["text"])
            self.assertEqual(j_fail["verdict"], "fail")

            # hive_status_data reflects failed_judgements=1 and waiting_on_overmind=False (Overlord still has work!)
            st1 = gj.hive_status_data(conn, swarm_ref="sw-jwire")
            self.assertEqual(st1["summary"]["failed_judgements"], 1)
            self.assertEqual(st1["summary"]["pending_judgements"], 0)
            self.assertEqual(st1["swarms"][0]["tasks"][0]["latest_judgement"]["verdict"], "fail")
            self.assertFalse(st1["swarms"][0]["report_gate"]["waiting_on_overmind"])

            # cmd_swarm_wait wakes on finalized fail judgement (--since-rev and --since)
            buf_w1 = io.StringIO()
            with contextlib.redirect_stdout(buf_w1):
                gj.cmd_swarm_wait(argparse.Namespace(
                    swarm="sw-jwire", since_rev=rev_before_fail, since=None, timeout=-1, interval=0.01, sync_interval=0,
                ))
            out_w1 = buf_w1.getvalue()
            self.assertIn(f"- judge #{j_fail['id']} [FAIL · r1 · ", out_w1)
            self.assertIn("1 blocker, 1 major", out_w1)
            self.assertIn("Dropped fallback path", out_w1)

            buf_w2 = io.StringIO()
            with contextlib.redirect_stdout(buf_w2):
                gj.cmd_swarm_wait(argparse.Namespace(
                    swarm="sw-jwire", since_rev=None, since=ts_before_fail - 1.0, timeout=-1, interval=0.01, sync_interval=0,
                ))
            self.assertIn(f"- judge #{j_fail['id']} [FAIL", buf_w2.getvalue())

            # cmd_hive prints [judge:fail] tag; after advancing HEAD, prints [judge:stale]
            buf_h1 = io.StringIO()
            with contextlib.redirect_stdout(buf_h1):
                gj.cmd_hive(argparse.Namespace(swarm="sw-jwire", json=False))
            self.assertIn("[judge:fail]", buf_h1.getvalue())

            (Path(wt_w) / "app.py").write_text("x = 2\n")
            self._git(wt_w, "add", "app.py")
            self._git(wt_w, "commit", "-m", "Restore fallback")
            buf_h2 = io.StringIO()
            with contextlib.redirect_stdout(buf_h2):
                gj.cmd_hive(argparse.Namespace(swarm="sw-jwire", json=False))
            self.assertIn("[judge:stale]", buf_h2.getvalue())

            # Round 2 PASS via MCP -> waiting_on_overmind returns to True, judge_list returns newest-first
            r_pass = gj.mcp_handle({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {
                "name": "judge_verdict",
                "arguments": {
                    "task_id": t1["id"],
                    "verdict": "pass",
                    "summary": "Fallback restored and verified",
                    "evidence_md": "python3 app.py -> exit 0",
                    "checks": json.dumps({"diff_seams": "pass", "live_verify": "pass"}),
                    "judge_agent": "gemini:judge-wire-2",
                },
            }})
            self.assertFalse(r_pass["result"]["isError"], r_pass)
            r_list = gj.mcp_handle({"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {
                "name": "judge_list", "arguments": {"swarm": "sw-jwire", "task_id": t1["id"]},
            }})
            self.assertFalse(r_list["result"]["isError"], r_list)
            jlist = json.loads(r_list["result"]["content"][0]["text"])
            self.assertEqual([j["round"] for j in jlist], [2, 1])
            self.assertEqual([j["verdict"] for j in jlist], ["pass", "fail"])
            self.assertFalse(jlist[0]["stale"])
            self.assertTrue(jlist[1]["stale"])

            st2 = gj.hive_status_data(conn, swarm_ref="sw-jwire")
            self.assertEqual(st2["summary"]["failed_judgements"], 0)
            self.assertTrue(st2["swarms"][0]["report_gate"]["waiting_on_overmind"])

            # HTTP /api/hive and /api/drone/log expose latest_judgement and judgements
            srv = ThreadingHTTPServer(("127.0.0.1", 0), gj.Handler)
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hive?swarm=sw-jwire", timeout=5) as resp:
                    api_hive = json.loads(resp.read().decode())
                self.assertEqual(api_hive["swarms"][0]["tasks"][0]["latest_judgement"]["verdict"], "pass")
                self.assertEqual(len(api_hive["swarms"][0]["tasks"][0]["judgements"]), 2)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/drone/log?id={t1['id']}", timeout=5) as resp:
                    api_log = json.loads(resp.read().decode())
                self.assertEqual(api_log["task"]["latest_judgement"]["verdict"], "pass")
                self.assertEqual(len(api_log["task"]["judgements"]), 2)
            finally:
                srv.shutdown()
                srv.server_close()

            # Skills & install metadata include judge skill and Claude ML hard ban
            self.assertIn("judge", gj.HIVE_SKILLS)
            root = Path(gj.__file__).resolve().parent
            j_md = (root / "skills/judge/SKILL.md").read_text(encoding="utf-8")
            ov_md = (root / "skills/overlord/SKILL.md").read_text(encoding="utf-8")
            self.assertIn("judge_verdict", j_md)
            self.assertIn("Claude ML hard ban", j_md)
            self.assertIn("spawn_judge", ov_md)

            # UI Node VM check: Spawning Pool badges + Drone Inspector Judge verdicts + XSS escaping
            node = shutil.which("node")
            if node:
                ui_script = r"""
const fs = require('fs'), vm = require('vm');
const page = fs.readFileSync(process.argv[1], 'utf8').split('PAGE = r\"\"\"')[1].split('\"\"\"')[0];
const els = {}, hooks = {};
const mkNode = () => ({
  value: '', style: {}, innerHTML: '', hidden: false, scrollTop: 0, scrollHeight: 100, clientHeight: 100, disabled: false,
  classes: new Set(),
  get classList() { const c = this.classes; return { add(...a){a.forEach(x=>c.add(x));}, remove(...a){a.forEach(x=>c.delete(x));}, toggle(k,b){if(b)c.add(k);else c.delete(k);} }; },
  setAttribute() {}, addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; }, contains() { return false; },
});
const elem = (id) => {
  if (els[id]) return els[id];
  const node = mkNode();
  if (id === 'drawer') {
    const parts = {
      '.z-insp-head': mkNode(), '.z-insp-info': mkNode(), '.z-insp-notes': mkNode(),
      '.z-insp-notice': mkNode(), '.z-insp-tabs': mkNode(), '.z-insp-log': mkNode(), '[data-runtime]': mkNode(),
    };
    parts['.z-insp-tabs'].parentElement = mkNode();
    parts['.z-insp-log'].firstElementChild = mkNode();
    const body = Object.assign(mkNode(), { querySelector: s => parts[s] || null });
    node.querySelector = s => s === '.dbody' ? body : (parts[s] || null);
    node.parts = parts;
  }
  return (els[id] = node);
};
const xss = '<img src=x onerror=alert(1)>';
const sample = {
  summary: { total_supply: 1, max_supply: 10, open_decisions: 0, open_signals: 0, merge_gate_prs: 0, unread_reports: 0, pending_judgements: 1, failed_judgements: 1 },
  open_decisions: [], recent_decisions: [], open_ops_gates: [], recent_ops_gates: [], open_signals: [], reports: [], ci_failures: [],
  swarms: [{
    id: 1, name: 'judge-ui', active_supply: 1, max_supply: 10, status: 'active', open_signals: [], open_decisions: [], open_ops_gates: [],
    tasks: [
      { id: 1, title: 'Pass task', status: 'pr_open', harness: 'codex', updated_at: 100, latest_judgement: { id: 1, round: 1, verdict: 'pass', stale: false, head_sha: 'abcdef1234', summary: 'good' }, judgements: [] },
      { id: 2, title: 'Fail task', status: 'pr_open', harness: 'codex', updated_at: 100, latest_judgement: { id: 2, round: 1, verdict: 'fail', stale: false, head_sha: '1234567890', summary: xss }, judgements: [] },
      { id: 3, title: 'Pend task', status: 'in_progress', harness: 'claude', updated_at: 100, latest_judgement: { id: 3, round: 1, verdict: 'pending', stale: false, head_sha: 'aaaaaaa', summary: '' }, judgements: [] },
      { id: 4, title: 'Stale task', status: 'pr_open', harness: 'codex', updated_at: 100, latest_judgement: { id: 4, round: 1, verdict: 'pass', stale: true, head_sha: 'bbbbbbb', summary: 'old' }, judgements: [] },
    ],
  }],
};
const logPayload = {
  id: 2, title: 'Fail task', log_path: '/tmp/t2.jsonl', log: '', events: [],
  task: {
    id: 2, swarm_id: 1, swarm_name: 'judge-ui', title: 'Fail task', status: 'pr_open', harness: 'codex',
    live: { pid_alive: false }, prs: [],
    latest_judgement: { id: 2, round: 1, verdict: 'fail', stale: false, head_sha: '1234567890', summary: xss },
    judgements: [{
      id: 2, round: 1, verdict: 'fail', stale: false, head_sha: '1234567890', judge_agent: 'codex:' + xss,
      summary: xss,
      checks: { diff_seams: 'fail', custom: xss },
      findings: [{ severity: 'blocker', category: 'diff_seams', file: 'a.py:' + xss, detail: 'Bad ' + xss, evidence: 'ev ' + xss }],
      evidence_md: 'cmd ' + xss,
    }],
  },
};
const sandbox = {
  console, AbortController,
  document: { getElementById: elem, querySelector: () => null, querySelectorAll: () => [], addEventListener: (n, fn) => { (hooks[n] ||= []).push(fn); }, body: elem('body'), activeElement: null },
  location: { hash: '#hive' }, history: { replaceState() {} }, setInterval() {}, clearInterval() {}, setTimeout() {},
  fetch: async (url) => ({
    ok: true, status: 200,
    json: async () => url.includes('board') ? { efforts: [] } : url.includes('/api/drone/log') ? logPayload : sample,
  }),
};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const tag of page.matchAll(/<script(?: src="\/static\/hive\/([^"]+)")?>([\s\S]*?)<\/script>/g)) {
  vm.runInContext(tag[1] ? fs.readFileSync(process.argv[2] + '/' + tag[1], 'utf8') : tag[2], sandbox);
}
(async () => {
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  const h = els.hive.innerHTML;
  for (const lbl of ['Judge pass', 'Judge fail', 'Judging', 'Judge stale', 'judge failed']) {
    if (!h.includes(lbl)) throw new Error('missing panel label ' + lbl + ' in: ' + h);
  }
  if (h.includes(xss)) throw new Error('XSS unescaped in panels HTML');
  await sandbox.openDroneLog(2);
  const notes = els.drawer.parts['.z-insp-notes'].innerHTML;
  const head = els.drawer.parts['.z-insp-head'].innerHTML;
  if (!head.includes('Judge fail')) throw new Error('missing inspector header judge badge: ' + head);
  if (!notes.includes('Judge verdicts (1)')) throw new Error('missing inspector judge section: ' + notes);
  if (!notes.includes('data-sec="judge" open')) throw new Error('fail judgement should auto-open inspector section: ' + notes);
  if (!notes.includes('1234567') || !notes.includes('diff_seams')) throw new Error('missing sha/checks in inspector: ' + notes);
  if (notes.includes(xss) || head.includes(xss)) throw new Error('XSS unescaped in inspector HTML');
  if (!notes.includes('&lt;img src=x onerror=alert(1)&gt;')) throw new Error('escaped payload missing in inspector');
  console.log('OK');
})().catch(e => { console.error(e); process.exit(1); });
"""
                p_ui = subprocess.run([node, "-e", ui_script, str(HERE / "gj"), str(HERE / "ui")],
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(p_ui.returncode, 0, p_ui.stderr + p_ui.stdout)
                self.assertEqual(p_ui.stdout.strip(), "OK")
        finally:
            conn.close()

    def test_judge_cli_and_mcp_stdio_smoke(self):
        import subprocess, sys
        gj_bin = str(HERE / "gj")
        smoke_db = self.tmp / "smoke_cli_mcp.db"
        smoke_repo = self.tmp / "smoke-repo"
        smoke_repo.mkdir()
        self._git(smoke_repo, "init", "-b", "master")
        self._git(smoke_repo, "config", "user.email", "smoke@example.com")
        self._git(smoke_repo, "config", "user.name", "Smoke")
        (smoke_repo / "base.txt").write_text("base\n")
        self._git(smoke_repo, "add", "base.txt")
        self._git(smoke_repo, "commit", "-m", "initial")

        wt_b = self.tmp / "smoke-repo-worktrees" / "builder-1"
        wt_b.parent.mkdir(parents=True, exist_ok=True)
        self._git(smoke_repo, "worktree", "add", "-b", "hive/builder-1", str(wt_b), "HEAD")
        (wt_b / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        self._git(wt_b, "add", "calc.py")
        self._git(wt_b, "commit", "-m", "Add calc.py")
        head_sha = self._git(wt_b, "rev-parse", "HEAD")

        fake_codex = self._write_fake_bin(
            "fake_smoke_judge",
            f"""import os, subprocess, sys
sys.stdin.read()
assert os.environ.get("GJ_JUDGEMENT_ID")
p = subprocess.run([
    sys.executable, {gj_bin!r}, "judge-verdict",
    "--verdict", "fail",
    "--summary", "Missing type check in calc.add",
    "--evidence", "python3 -c 'import calc; assert calc.add(2, 3) == 5' -> exit 0",
    "--findings", '[{{"severity":"major","category":"spec","file":"calc.py:1","detail":"Add input validation"}}]',
    "--checks", '{{"diff_seams":"pass","live_verify":"pass","human_copy":"pass"}}',
], capture_output=True, text=True)
if p.returncode != 0:
    sys.stderr.write(p.stderr + p.stdout)
    sys.exit(p.returncode)
print('{{"type":"thread.started","thread_id":"smoke-j1"}}')
""",
        )

        env = {k: v for k, v in os.environ.items() if k not in gj.HIVE_STRIP_ENV and k not in ("GJ_TASK_ID", "GJ_SWARM")}
        env["GJ_DB"] = str(smoke_db)
        env["GJ_CODEX_BIN"] = fake_codex

        def run_cli(*cli_args):
            return subprocess.run(
                [sys.executable, gj_bin, *cli_args],
                capture_output=True, text=True, env=env, timeout=20,
            )

        # 1. MCP stdio creates swarm + subject builder task
        reqs_init = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "swarm_create", "arguments": {"name": "smoke-sw", "goal": "cli smoke", "repo_root": str(smoke_repo)},
            }},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "task_create", "arguments": {
                    "swarm": "smoke-sw", "title": "Add calc", "spec": "Implement calc.add with validation",
                    "harness": "codex", "status": "pr_open", "worktree": str(wt_b), "branch": "hive/builder-1",
                },
            }},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "hive_status", "arguments": {"swarm": "smoke-sw"},
            }},
        ]
        p_mcp1 = subprocess.run(
            [sys.executable, gj_bin, "mcp"],
            input="\n".join(json.dumps(r) for r in reqs_init) + "\n",
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(p_mcp1.returncode, 0, p_mcp1.stderr)
        resps1 = [json.loads(line) for line in p_mcp1.stdout.splitlines()]
        subj_task = json.loads(resps1[2]["result"]["content"][0]["text"])
        rev0 = int(json.loads(resps1[3]["result"]["content"][0]["text"])["swarms"][0]["activity_rev"])

        # 2. CLI `gj spawn-judge` launches fake codex Judge in detached worktree which records FAIL via `gj judge-verdict`
        p_sj = run_cli("spawn-judge", str(subj_task["id"]), "--harness", "codex", "--rubric", "Check calc.add")
        self.assertEqual(p_sj.returncode, 0, p_sj.stderr + p_sj.stdout)
        sj_data = json.loads(p_sj.stdout)
        self.assertEqual(sj_data["judgement"]["head_sha"], head_sha)
        j_wt = sj_data["judge_task"]["worktree"]

        # 3. CLI `gj swarm-wait` wakes on finalized FAIL judgement from the supervised judge
        p_sw = run_cli("swarm-wait", "smoke-sw", "--since-rev", str(rev0), "--timeout", "1", "--interval", "1", "--sync-interval", "0")
        self.assertEqual(p_sw.returncode, 0, p_sw.stderr + p_sw.stdout)
        self.assertIn("FAIL · r1 · " + head_sha[:7], p_sw.stdout)
        self.assertIn("1 major", p_sw.stdout)
        self.assertIn("Missing type check in calc.add", p_sw.stdout)

        # Wait briefly for supervisor final cleanup if wake happened right when verdict committed
        end = time.time() + 10.0
        while time.time() < end and Path(j_wt).exists():
            time.sleep(0.05)
        self.assertFalse(Path(j_wt).exists())

        # 4. CLI `gj judgements` and `gj hive` show the FAIL verdict
        p_jl = run_cli("judgements", "--swarm", "smoke-sw", "--json")
        self.assertEqual(p_jl.returncode, 0, p_jl.stderr)
        jl = json.loads(p_jl.stdout)
        self.assertEqual(len(jl), 1)
        self.assertEqual(jl[0]["verdict"], "fail")

        p_hv = run_cli("hive", "smoke-sw")
        self.assertEqual(p_hv.returncode, 0, p_hv.stderr)
        self.assertIn("[judge:fail]", p_hv.stdout)

        # 5. CLI `gj judge-verdict` standalone PASS (round 2) + MCP stdio `judge_list` verification
        p_pass = run_cli(
            "judge-verdict", "--task-id", str(subj_task["id"]), "--verdict", "pass",
            "--summary", "Validated cleanly in round 2",
            "--evidence", "python3 -c 'import calc; assert calc.add(2, 3) == 5' -> ok",
            "--checks", '{"diff_seams":"pass","live_verify":"pass","human_copy":"pass"}',
            "--judge-agent", "gemini:smoke-judge",
        )
        self.assertEqual(p_pass.returncode, 0, p_pass.stderr + p_pass.stdout)
        p_mcp2 = subprocess.run(
            [sys.executable, gj_bin, "mcp"],
            input=json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {
                "name": "judge_list", "arguments": {"swarm": "smoke-sw", "task_id": subj_task["id"]},
            }}) + "\n",
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(p_mcp2.returncode, 0, p_mcp2.stderr)
        mcp_list = json.loads(json.loads(p_mcp2.stdout.splitlines()[0])["result"]["content"][0]["text"])
        self.assertEqual([(x["round"], x["verdict"]) for x in mcp_list], [(2, "pass"), (1, "fail")])

        p_hv2 = run_cli("hive", "smoke-sw")
        self.assertEqual(p_hv2.returncode, 0, p_hv2.stderr)
        self.assertIn("[judge:pass]", p_hv2.stdout)


class DashboardPerfTests(unittest.TestCase):
    def setUp(self):
        self.prev_db = gj.DB_PATH
        self.tmp = Path(tempfile.mkdtemp())
        gj.DB_PATH = self.tmp / "perf.db"

    def tearDown(self):
        gj.DB_PATH = self.prev_db

    def _git(self, cwd, *args):
        import subprocess
        p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
        if p.returncode != 0:
            raise AssertionError(f"git {args} failed: {p.stderr or p.stdout}")
        return p.stdout.strip()

    def test_background_shells_concurrent_and_stale_cutoff(self):
        import threading
        d = Path(tempfile.mkdtemp())
        log = d / "conc.jsonl"
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        lines = [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu1", "name": "Bash",
             "input": {"command": "pytest", "description": "Run pytest", "run_in_background": True}}]}},
            {"type": "user", "timestamp": ts, "toolUseResult": {"backgroundTaskId": "b99"},
             "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "running"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Running tests."}]}},
        ]
        # Pad file so concurrent threads overlap inside background_shells.
        pad = json.dumps({"type": "progress", "pad": "x" * 1024}) + "\n"
        log.write_text("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in lines) + pad * 400)
        file_size = log.stat().st_size

        barrier = threading.Barrier(8)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait()
                results.append(gj.background_shells(log))
            except Exception as ex:
                errors.append(ex)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        for r in results:
            self.assertEqual(len(r), 1)
            self.assertEqual(r[0][1], "Run pytest")
        st = gj._shells[str(log)]
        self.assertEqual(st[0], file_size, "concurrent calls must never overshoot file size")

        # Subsequent call on unchanged file must not reset offset or re-read.
        self.assertEqual(len(gj.background_shells(log)), 1)
        self.assertEqual(gj._shells[str(log)][0], file_size)

        # Atomic replacement with a new inode of equal or larger size resets state cleanly.
        tmp_new = d / "conc.jsonl.tmp"
        tmp_new.write_text(pad * 500)
        os.replace(tmp_new, log)
        self.assertEqual(gj.background_shells(log), [])
        self.assertEqual(gj._shells[str(log)][0], log.stat().st_size)

        # Logs older than 6h are skipped without caching in _shells.
        stale = d / "stale.jsonl"
        stale.write_text("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in lines))
        old_t = time.time() - 7 * 3600
        os.utime(stale, (old_t, old_t))
        self.assertEqual(gj.background_shells(stale), [])
        self.assertNotIn(str(stale), gj._shells)

    def test_liveness_cache_and_session_log_negative_cache(self):
        d = Path(tempfile.mkdtemp())
        log = d / "cached.jsonl"
        log.write_text(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"description": "Step 1"}}]}}) + "\n")
        gj._log_paths[("claude", "cache-sid")] = log
        e = effort(agent="claude", session_id="cache-sid")

        reads = []
        orig_tail = gj.tail_lines
        orig_now = gj.now
        cur_t = [log.stat().st_mtime + 10]
        gj.tail_lines = lambda p, *a, **kw: (reads.append(p), orig_tail(p, *a, **kw))[1]
        gj.now = lambda: cur_t[0]
        try:
            lv1 = gj.liveness(e)
            self.assertEqual((lv1["state"], lv1["doing"]), ("working", "Bash: Step 1"))
            self.assertEqual(len(reads), 1)

            # Second call hits cache with zero tail reads.
            lv2 = gj.liveness(e)
            self.assertEqual((lv2["state"], lv2["doing"]), ("working", "Bash: Step 1"))
            self.assertEqual(len(reads), 1)

            # Advancing time transitions working -> stalled without re-reading the file.
            cur_t[0] += gj.WORKING_SECS + 5
            lv3 = gj.liveness(e)
            self.assertEqual(lv3["state"], "stalled")
            self.assertEqual(len(reads), 1)

            # Appending to the file invalidates the cache immediately.
            with open(log, "a") as f:
                f.write(json.dumps({"type": "assistant", "message": {"content": [
                    {"type": "text", "text": "Finished."}]}}) + "\n")
            lv4 = gj.liveness(e)
            self.assertEqual((lv4["state"], lv4["doing"]), ("done", "Finished."))
            self.assertEqual(len(reads), 2)

            # Negative cache suppresses repeated globs for missing codex logs until TTL expires.
            fake_home = Path(tempfile.mkdtemp())
            (fake_home / ".codex/sessions/2026/12/31").mkdir(parents=True)
            (fake_home / ".codex/archived_sessions").mkdir(parents=True)
            prev_home = gj.HOME
            gj.HOME = fake_home
            try:
                miss_e = effort(agent="codex", session_id="neg-sid-1", cwd=str(fake_home))
                self.assertIsNone(gj.session_log(miss_e))
                # Create the file while miss cache is warm -> still cached miss until TTL.
                rollout = fake_home / ".codex/sessions/2026/12/31/rollout-neg-sid-1.jsonl"
                rollout.write_text("{}\n")
                self.assertIsNone(gj.session_log(miss_e))
                cur_t[0] += gj._LOG_MISS_TTL + 1
                self.assertEqual(gj.session_log(miss_e), rollout)
            finally:
                gj.HOME = prev_home
        finally:
            gj.tail_lines = orig_tail
            gj.now = orig_now

    def test_batched_ps_and_hive_status_single_ps_call(self):
        my_pid = os.getpid()
        batch = gj._batch_pid_cmdlines([my_pid])
        self.assertIsInstance(batch, dict)
        self.assertIn(my_pid, batch)
        self.assertTrue(batch[my_pid].strip())

        self.assertEqual(
            gj.supervisor_pid_state(my_pid, 7, "tok-abc", {my_pid: "python gj _supervise 7 --token tok-abc"}),
            "owned",
        )
        self.assertEqual(
            gj.supervisor_pid_state(my_pid, 7, "tok-abc", {my_pid: "python unrelated.py"}),
            "dead",
        )
        self.assertEqual(
            gj.supervisor_pid_state(my_pid, 7, "tok-abc", {}),
            "unknown",
        )

        # hive_status_data with 2 active PIDs invokes ps once instead of twice.
        conn = gj.db()
        ps_calls = []
        orig_run = gj.run
        gj.run = lambda cmd, *a, **kw: (ps_calls.append(cmd) if cmd and cmd[0] == "ps" else None, orig_run(cmd, *a, **kw))[1]
        try:
            gj.hive_swarm_create(conn, "sw-batch-ps", goal="batch ps", max_supply=4)
            t1 = gj.hive_task_create(conn, "sw-batch-ps", "Task 1", harness="codex", status="in_progress")
            t2 = gj.hive_task_create(conn, "sw-batch-ps", "Task 2", harness="codex", status="in_progress")
            conn.execute("UPDATE hive_tasks SET pid = ?, launch_token = 'tok1' WHERE id = ?", (my_pid, t1["id"]))
            conn.execute("UPDATE hive_tasks SET pid = ?, launch_token = 'tok2' WHERE id = ?", (os.getppid(), t2["id"]))
            conn.commit()
            ps_calls.clear()
            gj.hive_status_data(conn, swarm_ref="sw-batch-ps")
            self.assertEqual(len(ps_calls), 1, f"expected 1 batched ps call, got: {ps_calls}")
        finally:
            gj.run = orig_run
            conn.close()

    def test_fast_worktree_head_sha_and_repo_remote_cache(self):
        tmp = Path(tempfile.mkdtemp())
        repo = tmp / "repo"
        repo.mkdir()
        self._git(repo, "init", "-b", "master")
        self._git(repo, "config", "user.email", "perf@example.com")
        self._git(repo, "config", "user.name", "Perf")
        self._git(repo, "remote", "add", "origin", "git@github.com:org/repo-one.git")
        (repo / "a.txt").write_text("v1\n")
        self._git(repo, "add", "a.txt")
        self._git(repo, "commit", "-m", "v1")
        sha1 = self._git(repo, "rev-parse", "HEAD")

        wt = tmp / "wt-branch"
        self._git(repo, "worktree", "add", "-b", "feat/x", str(wt), "HEAD")
        (wt / "b.txt").write_text("b1\n")
        self._git(wt, "add", "b.txt")
        self._git(wt, "commit", "-m", "b1")
        sha_wt = self._git(wt, "rev-parse", "HEAD")

        wt_det = tmp / "wt-detach"
        self._git(repo, "worktree", "add", "--detach", str(wt_det), sha1)

        git_calls = []
        orig_run = gj.run
        gj.run = lambda cmd, *a, **kw: (git_calls.append(cmd) if cmd and cmd[0] == "git" else None, orig_run(cmd, *a, **kw))[1]
        try:
            # Loose refs & detached HEAD resolve with zero git subprocesses.
            self.assertEqual(gj._worktree_head_sha(str(repo)), sha1)
            self.assertEqual(gj._worktree_head_sha(str(wt)), sha_wt)
            self.assertEqual(gj._worktree_head_sha(str(wt_det)), sha1)
            self.assertEqual(git_calls, [])

            # New commit is seen immediately with zero git subprocesses.
            (wt / "b.txt").write_text("b2\n")
            orig_run(["git", "add", "b.txt"], cwd=str(wt))
            orig_run(["git", "commit", "-m", "b2"], cwd=str(wt))
            sha_wt2 = orig_run(["git", "rev-parse", "HEAD"], cwd=str(wt))
            self.assertNotEqual(sha_wt2, sha_wt)
            self.assertEqual(gj._worktree_head_sha(str(wt)), sha_wt2)
            self.assertEqual(git_calls, [])

            # Packed refs fall back cleanly to git rev-parse HEAD.
            orig_run(["git", "pack-refs", "--all"], cwd=str(repo))
            self.assertEqual(gj._worktree_head_sha(str(wt)), sha_wt2)
            self.assertEqual(len(git_calls), 1)
            self.assertEqual(git_calls[0][:2], ["git", "rev-parse"])

            # Subdirectory falls back cleanly to git rev-parse HEAD.
            sub = repo / "sub"
            sub.mkdir()
            git_calls.clear()
            self.assertEqual(gj._worktree_head_sha(str(sub)), sha1)
            self.assertEqual(len(git_calls), 1)

            # _swarm_github_repo caches origin slug by .git/config stat and invalidates on remote change.
            git_calls.clear()
            self.assertEqual(gj._swarm_github_repo(str(repo)), "org/repo-one")
            self.assertEqual(gj._swarm_github_repo(str(repo)), "org/repo-one")
            self.assertEqual(len(git_calls), 1)
            orig_run(["git", "remote", "set-url", "origin", "https://github.com/org/repo-two.git"], cwd=str(repo))
            self.assertEqual(gj._swarm_github_repo(str(repo)), "org/repo-two")
            self.assertEqual(len(git_calls), 2)
        finally:
            gj.run = orig_run

    def test_handler_closes_db_connections_and_gzip(self):
        import gzip as gzip_mod, threading, urllib.error, urllib.request
        from http.server import ThreadingHTTPServer

        opened = []
        closed = []
        orig_db = gj.db

        class TrackedConn:
            def __init__(self, inner):
                self._inner = inner
                opened.append(self)

            def close(self):
                closed.append(self)
                return self._inner.close()

            def __getattr__(self, name):
                return getattr(self._inner, name)

        # Populate enough Hive data so /api/hive exceeds the 2 KB gzip threshold.
        c0 = orig_db()
        try:
            gj.hive_swarm_create(c0, "sw-gzip", goal="x" * 3000, max_supply=4)
            gj.hive_task_create(c0, "sw-gzip", "Big task", spec="detail " * 600, harness="codex", status="queued")
        finally:
            c0.close()

        gj.db = lambda: TrackedConn(orig_db())
        srv = ThreadingHTTPServer(("127.0.0.1", 0), gj.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            # Plain GET /api/hive
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hive?swarm=sw-gzip", timeout=5) as r_plain:
                self.assertIsNone(r_plain.headers.get("Content-Encoding"))
                plain_bytes = r_plain.read()
                plain_obj = json.loads(plain_bytes.decode())
            self.assertGreaterEqual(len(plain_bytes), 2048)

            # Gzipped GET /api/hive
            req_gz = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/hive?swarm=sw-gzip",
                headers={"Accept-Encoding": "deflate, gzip, br"},
            )
            with urllib.request.urlopen(req_gz, timeout=5) as r_gz:
                self.assertEqual(r_gz.headers.get("Content-Encoding"), "gzip")
                self.assertIn("Accept-Encoding", r_gz.headers.get("Vary", ""))
                gz_bytes = r_gz.read()
            self.assertLess(len(gz_bytes), len(plain_bytes))
            self.assertEqual(json.loads(gzip_mod.decompress(gz_bytes).decode())["swarms"][0]["name"],
                             plain_obj["swarms"][0]["name"])

            # Accept-Encoding: gzip;q=0 opts out of compression.
            req_no = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/hive?swarm=sw-gzip",
                headers={"Accept-Encoding": "gzip;q=0"},
            )
            with urllib.request.urlopen(req_no, timeout=5) as r_no:
                self.assertIsNone(r_no.headers.get("Content-Encoding"))
                self.assertEqual(json.loads(r_no.read().decode())["swarms"][0]["name"], "sw-gzip")

            # Early-return 404 GET and 400 POST also close their DB connections.
            for url in (f"http://127.0.0.1:{port}/api/board", f"http://127.0.0.1:{port}/api/decision?id=999999"):
                try:
                    with urllib.request.urlopen(url, timeout=5) as resp:
                        resp.read()
                except urllib.error.HTTPError as he:
                    he.read()
                    he.close()
            req_post = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/unknown",
                data=b'{"id": 1}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req_post, timeout=5) as resp:
                    resp.read()
            except urllib.error.HTTPError as he:
                he.read()
                he.close()
        finally:
            srv.shutdown()
            srv.server_close()
            gj.db = orig_db

        self.assertGreaterEqual(len(opened), 6)
        self.assertEqual(len(closed), len(opened), "every Handler DB connection must be closed")

    def test_ui_refresh_single_flight_and_tick_connecting(self):
        import shutil, subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        ui_script = r"""
const fs = require('fs'), vm = require('vm');
const page = fs.readFileSync(process.argv[1], 'utf8').split('PAGE = r\"\"\"')[1].split('\"\"\"')[0];
const els = {};
const mkNode = () => ({
  value: '', title: '', style: {}, innerHTML: '', hidden: false, scrollTop: 0, disabled: false,
  classes: new Set(),
  get classList() { const c = this.classes; return { add(...a){a.forEach(x=>c.add(x));}, remove(...a){a.forEach(x=>c.delete(x));}, toggle(k,b){if(b)c.add(k);else c.delete(k);} }; },
  setAttribute() {}, removeAttribute() {}, addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; }, contains() { return false; },
});
const elem = id => (els[id] ||= mkNode());
let nowMs = 1_700_000_000_000;
const FakeDate = { now: () => nowMs };
const intervals = [];
const pending = [];
const fetched = [];
const sandbox = {
  console, Date: FakeDate, AbortController,
  document: { hidden: false, getElementById: elem, querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, body: elem('body'), activeElement: null },
  location: { hash: '#hive' }, history: { replaceState() {} },
  setInterval(fn, ms) { intervals.push({fn, ms}); return intervals.length; },
  clearInterval() {}, setTimeout() {},
  fetch(url) {
    fetched.push(url);
    return new Promise(resolve => pending.push({url, resolve}));
  },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const tag of page.matchAll(/<script(?: src="\/static\/hive\/([^"]+)")?>([\s\S]*?)<\/script>/g)) {
  if (tag[1]) continue;
  vm.runInContext(tag[2], sandbox);
}
(async () => {
  const tickIv = intervals.find(x => x.ms === 1000);
  const pollIv = intervals.find(x => x.ms === 5000);
  if (!tickIv || !pollIv) throw new Error('missing tick/poll intervals');
  if (fetched.length !== 2) throw new Error('expected 2 initial fetches, got ' + fetched.length);

  // At t=+5s with no response yet: connecting, NOT red dot (.off).
  nowMs += 5000;
  tickIv.fn();
  if (els.live.classes.has('off')) throw new Error('dot turned red during cold connect at 5s');
  if (els.live.title !== 'connecting…') throw new Error('unexpected title at 5s: ' + els.live.title);

  // Periodic polls while in flight do not stack requests.
  pollIv.fn();
  pollIv.fn();
  pollIv.fn();
  if (fetched.length !== 2) throw new Error('poll stacked fetches while in flight: ' + fetched.length);

  // At t=+25s with still no response: dot turns red.
  nowMs += 20000;
  tickIv.fn();
  if (!els.live.classes.has('off')) throw new Error('dot did not turn red after 25s without response');
  if (els.live.title !== 'disconnected, retrying') throw new Error('unexpected title at 25s: ' + els.live.title);

  // Explicit refresh() (e.g. post-mutation) runs immediately without blocking behind a slow poll,
  // and periodic polling resumes once all in-flight refreshes finish.
  const finishAll = () => {
    while (pending.length) {
      const p = pending.shift();
      const body = p.url.includes('board')
        ? { efforts: [], synced: 0 }
        : { summary: { open_decisions: 0, open_signals: 0, open_ops_gates: 0, unread_reports: 0 }, swarms: [], open_decisions: [], open_ops_gates: [], recent_decisions: [], recent_ops_gates: [], open_signals: [], reports: [] };
      p.resolve({ ok: true, status: 200, json: async () => body });
    }
  };
  const manualP = sandbox.refresh();
  if (fetched.length !== 4) throw new Error('explicit refresh did not start immediately: ' + fetched.length);
  pollIv.fn();
  if (fetched.length !== 4) throw new Error('poll stacked while explicit refresh was pending: ' + fetched.length);
  finishAll();
  await manualP;
  await new Promise(r => setImmediate(r));
  if (els.live.classes.has('off')) throw new Error('dot stayed red after successful refresh');
  pollIv.fn();
  if (fetched.length !== 6) throw new Error('poll did not resume after in-flight refreshes settled: ' + fetched.length);
  finishAll();
  await new Promise(r => setImmediate(r));
  console.log('OK');
})().catch(e => { console.error(e); process.exit(1); });
"""
        p = subprocess.run([node, "-e", ui_script, str(HERE / "gj")], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "OK")


if __name__ == "__main__":
    unittest.main()
