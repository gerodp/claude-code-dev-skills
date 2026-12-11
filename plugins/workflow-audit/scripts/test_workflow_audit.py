#!/usr/bin/env python3
"""Offline unit tests for workflow_audit — no network, no shared state.

Transcripts are synthesised in tempdirs and the state directory is a tempdir
too, so nothing reads or writes the developer's real ~/.claude. Run:
    python3 test_workflow_audit.py
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

import workflow_audit as wa

NOW = datetime(2026, 6, 30, 12, 0, tzinfo=timezone.utc)
HOME = "/home/u"


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def user(ts, text, sid="s1", cwd=HOME + "/proj", **extra):
    rec = {"type": "user", "timestamp": iso(ts), "sessionId": sid, "cwd": cwd,
           "origin": {"kind": "human"},
           "message": {"role": "user", "content": text}}
    rec.update(extra)
    return rec


def assistant(ts, mid, tools=(), sid="s1", model="claude-opus-4-8", text="ok",
              usage=None, cwd=HOME + "/proj", **extra):
    content = [{"type": "text", "text": text}]
    for tid, name, inp in tools:
        content.append({"type": "tool_use", "id": tid, "name": name, "input": inp})
    rec = {"type": "assistant", "timestamp": iso(ts), "sessionId": sid, "cwd": cwd,
           "message": {"id": mid, "role": "assistant", "model": model,
                       "content": content,
                       "usage": usage or {"input_tokens": 10, "output_tokens": 100,
                                          "cache_read_input_tokens": 1000,
                                          "cache_creation_input_tokens": 0}}}
    rec.update(extra)
    return rec


def result(ts, tid, text, is_error=True, sid="s1"):
    return {"type": "user", "timestamp": iso(ts), "sessionId": sid,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": text,
                 "is_error": is_error}]}}


def system(ts, subtype, sid="s1", **extra):
    rec = {"type": "system", "subtype": subtype, "timestamp": iso(ts), "sessionId": sid}
    rec.update(extra)
    return rec


def write_jsonl(path, records, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")
    if mtime is not None:
        os.utime(path, (mtime.timestamp(), mtime.timestamp()))


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #
class TestClassifyError(unittest.TestCase):
    def test_classes(self):
        cases = [
            ("PreToolUse:Bash hook error: guard-bash: gate output must not be cut", "hook_block"),
            ("Permission for this action was denied by the Claude Code auto mode classifier. Reason: [CI Bypass].", "classifier"),
            ("Permission for this command was denied by a built-in Claude Code safety check, not by the user.", "safety_check"),
            ("The user doesn't want to proceed with this tool use.", "user_rejected"),
            ("<tool_use_error>Error: No such tool available: Grep.</tool_use_error>", "tool_missing"),
            ("<tool_use_error>Blocked: sleep 60 followed by: cat x", "sleep_blocked"),
            ("Exit code 2\nboom", "exit_code"),
            ("something odd", "other"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(wa.classify_error(text), want)


class TestHookBlockKey(unittest.TestCase):
    def test_inline_message_cut_at_parenthesis(self):
        text = ("PreToolUse:Bash hook error: guard-bash: gate output must not be cut "
                "or masked (| tail, | head): it hides failures")
        self.assertEqual(wa.hook_block_key(text),
                         "guard-bash: gate output must not be cut or masked")

    def test_script_path_reduced_to_basename(self):
        text = ("PreToolUse:Bash hook error: [/home/u/.claude/hooks/no-coauthor.sh]: "
                "Blocked: commit message contains a trailer. Remove it.")
        self.assertEqual(wa.hook_block_key(text),
                         "no-coauthor.sh: Blocked: commit message contains a trailer")

    def test_not_a_hook(self):
        self.assertIsNone(wa.hook_block_key("Exit code 1"))

    def test_paths_are_masked(self):
        a = wa.hook_block_key("PreToolUse:Write hook error: /home/u/notes/a.md is outside the docs dir")
        b = wa.hook_block_key("PreToolUse:Write hook error: /tmp/x/b.md is outside the docs dir")
        self.assertEqual(a, "<path> is outside the docs dir")
        self.assertEqual(a, b)


class TestHookLabel(unittest.TestCase):
    def test_labels(self):
        cases = [
            ('"${CLAUDE_PLUGIN_ROOT}/hooks/run-hook.cmd" session-start', "<plugin>/hooks/run-hook.cmd"),
            ('if [ -f "${HOME-}/.tool/hooks/claude-hook.sh" ]; then /bin/sh x; fi',
             "~/.tool/hooks/claude-hook.sh"),
            ("python3 /home/u/.claude/hooks/guard.py", "~/.claude/hooks/guard.py"),
            ("/opt/x/y/z/check.sh --fast", "y/z/check.sh"),
            ("command hook 4", "command hook"),
        ]
        for cmd, want in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(wa.hook_label(cmd, HOME), want)


class TestOptionPick(unittest.TestCase):
    def test_picks(self):
        self.assertEqual(wa.option_pick("1"), "1")
        self.assertEqual(wa.option_pick(" 2, liberado"), "2")
        self.assertEqual(wa.option_pick("3."), "3")
        self.assertIsNone(wa.option_pick("12"))
        self.assertIsNone(wa.option_pick("1 is not an answer to anything here at all, honestly"))
        self.assertIsNone(wa.option_pick("crea pr"))


class TestCommandFamilies(unittest.TestCase):
    def test_families(self):
        cases = [
            ("cd /x && make gates SET=commit", ["make gates"]),
            ("FOO=1 git commit -m x", ["git commit"]),
            ("gh pr create --fill", ["gh pr create"]),
            ("npx vitest run", ["npx vitest"]),
            ("ls -la", ["ls"]),
            ("/usr/bin/grep -n x f", ["grep"]),
            ('export PATH="/a:$PATH" && cargo test -q', ["cargo test"]),
        ]
        for cmd, want in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(wa.command_families(cmd), want)

    def test_every_command_in_a_chain(self):
        cases = [
            ("git add -A && git commit -m 'a; b && c'", ["git add", "git commit"]),
            ('GIT_SSH_COMMAND="ssh -o ServerAliveInterval=30" git push origin x',
             ["git push"]),
            ("git -C /a/b commit -m x; git -c k=v push", ["git commit", "git push"]),
            ("make lint 2>&1 | tail -5\ncargo test", ["make lint", "cargo test"]),
            ("until curl -s localhost:1; do sleep 1; done", ["curl", "sleep"]),
            ("git commit -m \"$(cat <<'EOF'\nfix: x\n\nbody; with && more\nEOF\n)\"",
             ["git commit"]),
            ("python3 - <<'EOF'\nimport x\nprint(1)\nEOF\nls -la", ["python3", "ls"]),
            ("git add x && git add y", ["git add"]),
            ('ls "unbalanced && git push', ["ls", "git push"]),
        ]
        for cmd, want in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(wa.command_families(cmd), want)

    def test_shell_helpers_are_not_commands_and_variables_resolve(self):
        cases = [
            ("for i in $(seq 1 30); do if curl -s x; then break; fi; echo .; sleep 1; done",
             ["curl", "sleep"]),
            ('[ -f x ] && printf ok', ["(empty)"]),
            ("V=/opt/tools/verify.sh; $V shot", ["verify.sh"]),
            ('V="$(readlink -f ~/s/verify-emailops)/verify.sh"; sleep 2; "$V" click',
             ["sleep", "verify.sh"]),
            ("V=$(readlink -f ~/s/v)/verify.sh; ${V} click", ["verify.sh"]),
            ("$UNSET_TOOL run", ["$UNSET_TOOL"]),
        ]
        for cmd, want in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(wa.command_families(cmd), want)

    def test_setup_families(self):
        self.assertEqual(wa.setup_families("npm ci && npm test"), {"npm ci"})
        self.assertEqual(wa.setup_families("ln -sfn /a/node_modules node_modules"),
                         {"link node_modules"})
        self.assertEqual(wa.setup_families("cp -c /a/m.gguf /b/"), {"copy model files"})
        self.assertEqual(
            wa.setup_families('export PATH="$HOME/.nvm/versions/node/v22/bin:$PATH" && npx tsc'),
            {"nvm node PATH"})
        self.assertEqual(wa.setup_families("git status"), set())


class TestLaunchRoot(unittest.TestCase):
    def test_worktrees_collapse(self):
        self.assertEqual(wa.launch_root(HOME + "/repo/.claude/worktrees/T-1-x", HOME),
                         "~/repo/.claude/worktrees/*")
        self.assertEqual(wa.launch_root(HOME + "/repo", HOME), "~/repo")
        self.assertEqual(wa.launch_root(None, HOME), "(unknown)")


class TestCost(unittest.TestCase):
    def test_opus_parts(self):
        usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000,
                 "cache_read_input_tokens": 1_000_000,
                 "cache_creation_input_tokens": 1_000_000}
        # 5 + 25 + 0.5 + 6.25 (all cache creation priced as 5-minute writes)
        self.assertAlmostEqual(wa.usage_cost("claude-opus-4-8", usage), 36.75)

    def test_one_hour_cache_split(self):
        usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                 "cache_creation_input_tokens": 1_000_000,
                 "cache_creation": {"ephemeral_5m_input_tokens": 0,
                                    "ephemeral_1h_input_tokens": 1_000_000}}
        self.assertAlmostEqual(wa.usage_cost("claude-sonnet-4-5", usage), 6.0)

    def test_unknown_model(self):
        self.assertIsNone(wa.usage_cost("gpt-x", {"output_tokens": 5}))


class TestPlanWindow(unittest.TestCase):
    def test_first_run_uses_lookback(self):
        w = wa.plan_window({}, NOW, lookback_days=30)
        self.assertEqual(w["start"], NOW - timedelta(days=30))
        self.assertEqual(w["end"], NOW - wa.SETTLE)
        self.assertIsNone(w["skip"])

    def test_continues_from_watermark(self):
        state = {"watermark": iso(NOW - timedelta(days=7))}
        w = wa.plan_window(state, NOW)
        self.assertEqual(w["start"], NOW - timedelta(days=7))

    def test_too_soon_is_skipped_unless_forced(self):
        state = {"watermark": iso(NOW - timedelta(hours=2))}
        self.assertIsNotNone(wa.plan_window(state, NOW)["skip"])
        self.assertIsNone(wa.plan_window(state, NOW, force=True)["skip"])

    def test_since_and_full(self):
        state = {"watermark": iso(NOW - timedelta(days=7))}
        since = datetime(2026, 6, 1, tzinfo=timezone.utc)
        self.assertEqual(wa.plan_window(state, NOW, since=since)["start"], since)
        self.assertEqual(wa.plan_window(state, NOW, full=True)["start"], wa.EPOCH)


# --------------------------------------------------------------------------- #
# Scanning synthetic transcripts
# --------------------------------------------------------------------------- #
class ScanCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.projects = os.path.join(self.tmp.name, "projects")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.proj = os.path.join(self.projects, "-home-u-proj")
        os.makedirs(self.proj)

    def tearDown(self):
        self.tmp.cleanup()

    def window(self, days=30):
        return NOW - timedelta(days=days), NOW - wa.SETTLE

    def scan(self, **kw):
        start, end = self.window()
        kw.setdefault("sensitive_paths", [])
        return wa.scan(self.projects, start, end, home=HOME, state_dir=self.state_dir, **kw)

    def busy_session(self, sid="s1", day=NOW - timedelta(days=2)):
        t = day
        recs = [
            # an old record outside the window: must not be counted
            user(NOW - timedelta(days=60), "old prompt outside window", sid=sid),
            user(t, "please build the feature and run the gates", sid=sid),
            assistant(t + timedelta(seconds=5), "m1", sid=sid, tools=[
                ("t1", "Bash", {"command": "sleep 30 && gh pr checks 12"}),
                ("t2", "Bash", {"command": "npm ci"}),
                ("t3", "Bash", {"command": "git push"}),
            ]),
            result(t + timedelta(seconds=6), "t1",
                   "PreToolUse:Bash hook error: guard-bash: gate output must not be cut "
                   "or masked (| tail)", sid=sid),
            result(t + timedelta(seconds=7), "t2", "write failed: No space left on device",
                   sid=sid),
            result(t + timedelta(seconds=8), "t3",
                   "Permission for this action was denied by the Claude Code auto mode "
                   "classifier. Reason: [CI Bypass]. Try something else.", sid=sid),
            # the streaming duplicate of m1 must not double the cost
            assistant(t + timedelta(seconds=9), "m1", sid=sid),
            system(t + timedelta(seconds=10), "turn_duration", sid=sid, durationMs=60_000),
            user(t + timedelta(minutes=6), "1", sid=sid),
            assistant(t + timedelta(minutes=6, seconds=5), "m2", sid=sid),
            system(t + timedelta(minutes=7), "compact_boundary", sid=sid,
                   compactMetadata={"trigger": "auto", "preTokens": 950_000}),
            user(t + timedelta(minutes=8), "crea pr", sid=sid),
            user(t + timedelta(minutes=9), "crea pr", sid=sid),
            user(t + timedelta(minutes=10), "Crea PR!", sid=sid),
            user(t + timedelta(minutes=11), "<command-name>/clear</command-name>", sid=sid),
            user(t + timedelta(minutes=12), "This session is being continued from a "
                 "previous conversation that ran out of context.", sid=sid),
        ]
        return recs


class TestScan(ScanCase):
    def test_counts_only_records_inside_window(self):
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), self.busy_session())
        facts = self.scan()["facts"]
        p = facts["prompts"]
        # 1 long + "1" + 3x "crea pr"; meta, continuation and the old prompt excluded
        self.assertEqual(p["count"], 5)
        self.assertEqual(p["option_picks"], {"1": 1})
        self.assertEqual(p["top_short"], [["crea pr", 3]])
        self.assertEqual(facts["activity"]["assistant_turns"], 2)

    def test_errors_blocks_and_environment(self):
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), self.busy_session())
        facts = self.scan()["facts"]
        self.assertEqual(facts["blocks"]["hooks"],
                         {"guard-bash: gate output must not be cut or masked": 1})
        self.assertEqual(facts["blocks"]["classifier"], {"CI Bypass": 1})
        self.assertEqual(facts["environment"]["disk_full"], 1)
        self.assertEqual(facts["commands"]["sleep_polls"], 1)
        self.assertEqual(facts["commands"]["setup"], {"npm ci": 1})
        self.assertEqual(facts["context"]["compactions_auto"], 1)

    def test_disk_full_counts_the_error_not_a_mention(self):
        t = NOW - timedelta(days=1)
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), [
            user(t, "push it"),
            assistant(t, "m1", tools=[
                ("t1", "Read", {"file_path": HOME + "/notes/push.md"}),
                ("t2", "Bash", {"command": "cargo build"}),
                ("t3", "Bash", {"command": "npm ci"}),
                ("t4", "Bash", {"command": "python3 gen.py"}),
                ("t5", "AskUserQuestion", {"questions": []}),
                ("t6", "Bash", {"command": "git push"}),
            ]),
            result(t, "t6", "fatal: sha1 file write error, errno=28 (No space left on device)"),
            result(t, "t1", 'A hook that dies with "No space left on device" means '
                   "the build volume is full.", is_error=False),
            result(t, "t5", 'Push stopped with "No space left on device". Clean up?',
                   is_error=False),
            result(t, "t2", "error: failed to write x: No space left on device "
                   "(os error 28)", is_error=False),
            result(t, "t3", "npm ERR! ENOSPC: no space left on device, write"),
            result(t, "t4", "OSError: [Errno 28] No space left on device: '/x'"),
        ])
        self.assertEqual(self.scan()["facts"]["environment"]["disk_full"], 4)

    def test_commands_count_every_command_and_what_sleep_waits_on(self):
        t = NOW - timedelta(days=1)
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), [
            user(t, "ship"),
            assistant(t, "m1", tools=[
                ("t1", "Bash", {"command": "git add -A && git commit -m x"}),
                ("t2", "Bash", {"command": "sleep 30 && gh pr checks 12"}),
                ("t3", "Bash", {"command": "sleep 5; curl -s localhost:1420 | head -1"}),
                ("t4", "Bash", {"command": "sleep 60"}),
            ]),
        ])
        cmds = self.scan()["facts"]["commands"]
        families = dict(cmds["top_families"])
        self.assertEqual(families["git add"], 1)
        self.assertEqual(families["git commit"], 1)
        self.assertEqual(families["sleep"], 3)
        self.assertEqual(cmds["sleep_polls"], 3)
        self.assertEqual(dict(cmds["sleep_waits_on"]),
                         {"gh pr checks": 1, "curl": 1, "(nothing else)": 1})

    def test_shell_escape_output_is_not_a_prompt(self):
        t = NOW - timedelta(days=1)
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), [
            user(t, "fix it"),
            user(t + timedelta(minutes=1), "<bash-input>git status</bash-input>"),
            user(t + timedelta(minutes=1), "<bash-stdout>clean</bash-stdout>"
                 "<bash-stderr></bash-stderr>"),
        ])
        self.assertEqual(self.scan()["facts"]["prompts"]["count"], 1)

    def test_user_reply_wait(self):
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), self.busy_session())
        waits = self.scan()["facts"]["waits"]
        # turn ended at t+10s, next human prompt at t+6min
        self.assertEqual(waits["user_reply_median_s"], 350)

    def test_streaming_duplicates_cost_once(self):
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), self.busy_session())
        cost = self.scan()["facts"]["cost"]
        one = wa.usage_cost("claude-opus-4-8", {"input_tokens": 10, "output_tokens": 100,
                                                "cache_read_input_tokens": 1000,
                                                "cache_creation_input_tokens": 0})
        self.assertAlmostEqual(cost["total_usd"], round(2 * one, 4))

    def test_unchanged_files_are_skipped(self):
        path = os.path.join(self.proj, "s1.jsonl")
        write_jsonl(path, self.busy_session(day=NOW - timedelta(days=40)),
                    mtime=NOW - timedelta(days=40))
        out = self.scan()
        self.assertEqual(out["facts"]["files"]["skipped_unchanged"], 1)
        self.assertEqual(out["facts"]["prompts"]["count"], 0)

    def test_own_audit_sessions_are_excluded(self):
        cwd = self.state_dir
        recs = [user(NOW - timedelta(days=1), "/workflow-audit", sid="a1", cwd=cwd),
                assistant(NOW - timedelta(days=1), "x1", sid="a1", cwd=cwd)]
        write_jsonl(os.path.join(self.projects, "-state", "a1.jsonl"), recs)
        facts = self.scan()["facts"]
        self.assertEqual(facts["prompts"]["count"], 0)
        self.assertEqual(facts["files"]["excluded_own"], 1)

    def test_subagents_by_type_and_folded_session(self):
        t = NOW - timedelta(days=2)
        write_jsonl(os.path.join(self.proj, "s1.jsonl"),
                    [user(t, "go"), assistant(t, "m1")])
        sub = os.path.join(self.proj, "s1", "subagents", "agent-abc.jsonl")
        write_jsonl(sub, [
            user(t, "review this", isSidechain=True),
            assistant(t + timedelta(minutes=1), "sm1", model="claude-sonnet-4-5",
                      tools=[("u1", "Bash", {"command": "ls nope"})], isSidechain=True),
            result(t + timedelta(minutes=1), "u1", "Exit code 1\nls: nope: No such file"),
        ])
        with open(sub[:-6] + ".meta.json", "w") as fh:
            json.dump({"agentType": "reviewer"}, fh)
        facts = self.scan()["facts"]
        self.assertEqual(facts["subagents"]["reviewer"]["runs"], 1)
        self.assertGreater(facts["subagents"]["reviewer"]["usd"], 0)
        self.assertEqual(facts["tools"]["errors"], {"Bash:exit_code": 1})
        # the subagent's sidechain prompt is not a typed prompt
        self.assertEqual(facts["prompts"]["count"], 1)

    def test_headless_sessions_kept_apart(self):
        t = NOW - timedelta(days=1)
        write_jsonl(os.path.join(self.proj, "h1.jsonl"), [
            user(t, "summarise this diff for the tool", sid="h1", entrypoint="sdk-cli"),
            assistant(t, "h1m", sid="h1", entrypoint="sdk-cli"),
            system(t + timedelta(seconds=1), "turn_duration", sid="h1", durationMs=1000),
            user(t + timedelta(minutes=1), "1", sid="h1", entrypoint="sdk-cli"),
        ])
        write_jsonl(os.path.join(self.proj, "i1.jsonl"), [
            user(t, "fix the bug", sid="i1", entrypoint="cli"),
            assistant(t, "i1m", sid="i1", entrypoint="cli"),
        ])
        facts = self.scan()["facts"]
        self.assertEqual(facts["activity"]["sessions"], 1)
        self.assertEqual(facts["activity"]["headless_sessions"], 1)
        self.assertEqual(facts["prompts"]["count"], 1)
        self.assertEqual(facts["prompts"]["option_picks"], {})
        self.assertEqual(facts["waits"]["samples"], 0)
        self.assertGreater(facts["cost"]["headless_usd"], 0)
        self.assertAlmostEqual(facts["cost"]["headless_usd"] * 2, facts["cost"]["total_usd"],
                               places=3)
        self.assertEqual(facts["closed_sessions"]["count"], 1)
        self.assertEqual(list(facts["activity"]["launch_roots"]), ["~/proj"])

    def test_sensitive_path_reads_and_writes(self):
        t = NOW - timedelta(days=1)
        db = HOME + "/Library/App/data.db"
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), [
            user(t, "check"),
            assistant(t, "m1", tools=[
                ("t1", "Bash", {"command": f'sqlite3 "{db}" "SELECT count(*) FROM t"'}),
                ("t2", "Bash", {"command": f"sqlite3 '{db}' \"UPDATE t SET x=1\""}),
                ("t3", "Bash", {"command": "ls /tmp"}),
            ]),
        ])
        facts = self.scan(sensitive_paths=["~/Library/App"])["facts"]
        self.assertEqual(facts["sensitive"], {"~/Library/App": {"commands": 2, "writes": 1}})

    def test_closed_sessions_by_span(self):
        start = NOW - timedelta(days=10)
        write_jsonl(os.path.join(self.proj, "long.jsonl"), [
            user(start, "a", sid="long"), assistant(start, "l1", sid="long"),
            user(start + timedelta(days=6), "b", sid="long"),
            assistant(start + timedelta(days=6), "l2", sid="long"),
        ])
        recent = NOW - timedelta(hours=1)
        write_jsonl(os.path.join(self.proj, "open.jsonl"), [
            user(recent, "c", sid="open"), assistant(recent, "o1", sid="open")])
        out = self.scan()
        closed = out["facts"]["closed_sessions"]
        self.assertEqual(closed["count"], 1)
        self.assertEqual(closed["bins"][">=5d"]["sessions"], 1)
        self.assertEqual(closed["open"], 1)


# --------------------------------------------------------------------------- #
# Findings and the ledger
# --------------------------------------------------------------------------- #
def facts_with(**over):
    base = {
        "window": {"days": 7.0},
        "prompts": {"option_picks": {}},
        "blocks": {"hooks": {}, "classifier": {}, "user_rejections": 0},
        "environment": {"disk_full": 0, "api_errors": 0, "tool_missing": 0,
                        "sleep_blocked": 0},
        "commands": {"sleep_polls": 0, "setup": {}},
        "context": {"first_turn_median_tokens": 0, "compactions_auto": 0},
        "closed_sessions": {"count": 0, "bins": {}},
        "hooks_latency_s": {},
        "sensitive": {},
    }
    for k, v in over.items():
        base[k] = {**base.get(k, {}), **v} if isinstance(v, dict) else v
    return base


class TestDeriveFindings(unittest.TestCase):
    def test_option_picks_first(self):
        f = wa.derive_findings(facts_with(prompts={"option_picks": {"1": 9, "2": 1}}))
        self.assertEqual(f["option-picks-first"]["value"], 90)

    def test_too_few_picks_is_no_finding(self):
        f = wa.derive_findings(facts_with(prompts={"option_picks": {"1": 3}}))
        self.assertNotIn("option-picks-first", f)

    def test_hook_block_and_disk_per_week(self):
        f = wa.derive_findings(facts_with(
            window={"days": 14.0},
            blocks={"hooks": {"guard-bash: gate output must not be cut": 6},
                    "classifier": {}, "user_rejections": 0},
            environment={"disk_full": 4, "api_errors": 0, "tool_missing": 0,
                         "sleep_blocked": 0}))
        self.assertEqual(f["hook-block:guard-bash-gate-output-must-not-be-cut"]["value"], 3.0)
        self.assertEqual(f["disk-full"]["value"], 2.0)
        self.assertEqual(f["disk-full"]["raw"], 4)


class TestLedger(unittest.TestCase):
    def F(self, value, fid="disk-full"):
        return {fid: {"title": "t", "unit": "per week", "value": value, "raw": value}}

    def test_lifecycle(self):
        ledger = {}
        ledger, diff = wa.update_ledger(ledger, self.F(4), "r1", NOW)
        self.assertEqual([d["id"] for d in diff["new"]], ["disk-full"])
        ledger, diff = wa.update_ledger(ledger, self.F(4.5), "r2", NOW)
        self.assertEqual([d["id"] for d in diff["unchanged"]], ["disk-full"])
        ledger, diff = wa.update_ledger(ledger, self.F(8), "r3", NOW)
        self.assertEqual([d["id"] for d in diff["worse"]], ["disk-full"])
        ledger, diff = wa.update_ledger(ledger, self.F(2), "r4", NOW)
        self.assertEqual([d["id"] for d in diff["better"]], ["disk-full"])
        ledger, diff = wa.update_ledger(ledger, {}, "r5", NOW)
        self.assertEqual([d["id"] for d in diff["resolved"]], ["disk-full"])
        self.assertEqual(ledger["disk-full"]["status"], "resolved")
        ledger, diff = wa.update_ledger(ledger, self.F(3), "r6", NOW)
        self.assertEqual(diff["new"][0]["id"], "disk-full")
        self.assertTrue(diff["new"][0]["reappeared"])

    def test_dismissed_stays_hidden_until_much_worse(self):
        ledger, _ = wa.update_ledger({}, self.F(4), "r1", NOW)
        ledger = wa.set_status(ledger, "disk-full", "dismissed")
        ledger, diff = wa.update_ledger(ledger, self.F(5), "r2", NOW)
        self.assertEqual(diff["dismissed_hidden"], 1)
        self.assertEqual(sum(len(diff[k]) for k in ("new", "worse", "better", "unchanged")), 0)
        ledger, diff = wa.update_ledger(ledger, self.F(7), "r3", NOW)
        self.assertEqual([d["id"] for d in diff["worse"]], ["disk-full"])
        self.assertEqual(ledger["disk-full"]["status"], "open")


# --------------------------------------------------------------------------- #
# End to end through main()
# --------------------------------------------------------------------------- #
class TestRunEndToEnd(ScanCase):
    def main(self, *args, now=NOW):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = wa.main(["--projects-dir", self.projects, "--state-dir", self.state_dir,
                            "--home", HOME, "--now", iso(now), *args])
        return code, buf.getvalue()

    def test_first_run_then_incremental(self):
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), self.busy_session())
        code, out = self.main("run", "--json")
        self.assertEqual(code, 0)
        first = json.loads(out)
        self.assertFalse(first["skipped"])
        self.assertTrue(any(d["id"] == "disk-full" for d in first["findings"]["new"]))
        state = json.load(open(os.path.join(self.state_dir, "state.json")))
        self.assertEqual(state["watermark"], iso(NOW - wa.SETTLE))
        # the persisted run keeps aggregates only: no prompt text
        run_file = os.path.join(self.state_dir, "runs", first["run_id"] + ".json")
        persisted = json.load(open(run_file))
        self.assertNotIn("top_short", persisted["facts"]["prompts"])
        self.assertNotIn("crea pr", open(run_file).read())

        # same moment again: too soon, nothing is analysed twice
        code, out = self.main("run", "--json")
        self.assertTrue(json.loads(out)["skipped"])

        # a week later with no new activity: the old records are not re-counted
        code, out = self.main("run", "--json", now=NOW + timedelta(days=7))
        second = json.loads(out)
        self.assertEqual(second["facts"]["prompts"]["count"], 0)
        self.assertTrue(any(d["id"] == "disk-full" for d in second["findings"]["resolved"]))

    def test_dry_run_writes_nothing(self):
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), self.busy_session())
        code, _ = self.main("run", "--json", "--dry-run")
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(os.path.join(self.state_dir, "state.json")))

    def test_status_and_dismiss(self):
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), self.busy_session())
        self.main("run", "--json")
        code, _ = self.main("dismiss", "disk-full")
        self.assertEqual(code, 0)
        code, out = self.main("status", "--json")
        status = json.loads(out)
        self.assertEqual(status["findings"]["disk-full"]["status"], "dismissed")
        self.assertIsNotNone(status["last_run"])
        code, _ = self.main("dismiss", "no-such-finding")
        self.assertEqual(code, 2)

    def test_config_file_adds_sensitive_paths(self):
        os.makedirs(self.state_dir)
        with open(os.path.join(self.state_dir, "config.json"), "w") as fh:
            json.dump({"sensitive_paths": ["~/Library/App"]}, fh)
        t = NOW - timedelta(days=1)
        write_jsonl(os.path.join(self.proj, "s1.jsonl"), [
            user(t, "x"),
            assistant(t, "m1", tools=[("t1", "Bash", {
                "command": "sqlite3 ~/Library/App/d.db 'DELETE FROM t'"})])])
        _, out = self.main("run", "--json")
        facts = json.loads(out)["facts"]
        self.assertEqual(facts["sensitive"]["~/Library/App"]["writes"], 1)



# --------------------------------------------------------------------------- #
# The dedicated session: launch and supervise
# --------------------------------------------------------------------------- #
FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, re, sys, time
time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
prompt = sys.stdin.read()
cwd = os.getcwd()
with open(os.path.join(cwd, "fake-call.json"), "w") as fh:
    json.dump({"argv": sys.argv[1:], "cwd": cwd, "nested": os.environ.get("CLAUDECODE"),
               "prompt": prompt}, fh)
code = int(os.environ.get("FAKE_EXIT", "0"))
if code == 0:
    report = re.search(r"REPORT_PATH: (\\S+)", prompt).group(1)
    os.makedirs(os.path.dirname(report), exist_ok=True)
    open(report, "w").write("<html></html>")
sys.exit(code)
"""


class TestDedicatedSession(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.projects = os.path.join(self.tmp.name, "projects")
        os.makedirs(os.path.join(self.projects, "-home-u-proj"))
        self.fake = os.path.join(self.tmp.name, "claude")
        with open(self.fake, "w") as fh:
            fh.write(FAKE_CLAUDE)
        os.chmod(self.fake, 0o755)
        if os.name == "nt":  # Windows runs no shebang file: a .cmd hands it to Python
            script, self.fake = self.fake, self.fake + ".cmd"
            with open(self.fake, "w") as fh:
                fh.write(f'@"{sys.executable}" "{script}" %*\n')
        self.env = mock.patch.dict(os.environ, {"CLAUDECODE": "1", "FAKE_EXIT": "0",
                                                "FAKE_DELAY": "0"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def main(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = wa.main(["--projects-dir", self.projects, "--state-dir", self.state_dir,
                            "--home", HOME, *args])
        return code, buf.getvalue()

    def supervise(self):
        return self.main("_supervise", "--session-id", "sid-1", "--claude-bin", self.fake,
                         "--no-open")

    def launch_file(self):
        with open(os.path.join(self.state_dir, "launch.json")) as fh:
            return json.load(fh)

    def test_claude_argv_allows_reading_only(self):
        argv = wa.claude_argv("claude", "abc")
        self.assertEqual(argv[:2], ["claude", "-p"])
        self.assertEqual(argv[argv.index("--session-id") + 1], "abc")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "acceptEdits")
        allowed = argv[argv.index("--allowedTools") + 1:]
        self.assertEqual(sorted(allowed), ["Glob", "Grep", "Read"])

    def test_supervise_runs_the_audit_then_the_session(self):
        code, _ = self.supervise()
        self.assertEqual(code, 0)
        launch = self.launch_file()
        self.assertEqual(launch["status"], "done")
        self.assertEqual(launch["exit_code"], 0)
        self.assertTrue(os.path.exists(launch["report"]))
        self.assertEqual(launch["session_id"], "sid-1")
        call = json.load(open(os.path.join(self.state_dir, "fake-call.json")))
        self.assertEqual(os.path.realpath(call["cwd"]), os.path.realpath(self.state_dir))
        self.assertIsNone(call["nested"])
        self.assertIn("SKILL.md", call["prompt"])
        self.assertIn('"facts"', call["prompt"])
        self.assertIn("no shell", call["prompt"])
        self.assertIn("workflow-audit:report-reviewer", call["prompt"])
        # the audit itself ran: the watermark moved
        self.assertTrue(os.path.exists(os.path.join(self.state_dir, "state.json")))

    def test_supervise_opens_the_report_as_a_file_uri(self):
        with mock.patch.object(wa.webbrowser, "open") as opener:
            self.main("_supervise", "--session-id", "sid-3", "--claude-bin", self.fake)
        report = self.launch_file()["report"]
        opener.assert_called_once_with(wa.Path(report).resolve().as_uri())

    def test_supervise_records_failure(self):
        os.environ["FAKE_EXIT"] = "3"
        self.supervise()
        launch = self.launch_file()
        self.assertEqual(launch["status"], "failed")
        self.assertEqual(launch["exit_code"], 3)
        self.assertIsNone(launch["report"])

    def test_supervise_skips_without_a_session_when_too_soon(self):
        self.supervise()
        os.remove(os.path.join(self.state_dir, "fake-call.json"))
        self.supervise()
        self.assertEqual(self.launch_file()["status"], "skipped")
        self.assertFalse(os.path.exists(os.path.join(self.state_dir, "fake-call.json")))

    def test_launch_detaches_once(self):
        os.environ["FAKE_DELAY"] = "1"
        args = ("launch", "--json", "--claude-bin", self.fake, "--no-open")
        code, out = self.main(*args)
        self.assertEqual(code, 0)
        first = json.loads(out)
        self.assertTrue(first["launched"])
        self.assertIn("claude --resume " + first["session_id"], first["resume"])
        _, out = self.main(*args)
        self.assertFalse(json.loads(out)["launched"])
        deadline = time.time() + 20
        while time.time() < deadline and self.launch_file().get("status") != "done":
            time.sleep(0.2)
        self.assertEqual(self.launch_file()["status"], "done")
        if os.name == "nt":  # Windows deletes no file a live process holds open
            pid = self.launch_file()["pid"]
            while time.time() < deadline and wa._alive(pid):
                time.sleep(0.2)
            self.assertFalse(wa._alive(pid))

    def test_launch_without_claude_on_path(self):
        code, out = self.main("launch", "--json", "--claude-bin", "/nonexistent/claude")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["launched"])


# --------------------------------------------------------------------------- #
# Windows, Linux and macOS
# --------------------------------------------------------------------------- #
class TestPlatforms(unittest.TestCase):
    def test_default_state_dir(self):
        cases = [
            ({}, False, os.path.join(HOME, ".local", "share", "workflow-audit")),
            ({"XDG_DATA_HOME": "/x"}, False, os.path.join("/x", "workflow-audit")),
            ({"LOCALAPPDATA": r"C:\Users\u\AppData\Local"}, True,
             os.path.join(r"C:\Users\u\AppData\Local", "workflow-audit")),
            ({"WORKFLOW_AUDIT_DIR": "/custom", "LOCALAPPDATA": "/l"}, True, "/custom"),
        ]
        for env, windows, want in cases:
            with self.subTest(env=env, windows=windows):
                self.assertEqual(wa.default_state_dir(env, HOME, windows=windows), want)

    def test_resume_command(self):
        self.assertEqual(wa.resume_command("/s/my dir", "abc", windows=False),
                         "cd '/s/my dir' && claude --resume abc")
        self.assertEqual(wa.resume_command(r"C:\s\my dir", "abc", windows=True),
                         'cd "C:\\s\\my dir"; claude --resume abc')

    def test_windows_paths(self):
        home = r"C:\Users\u"
        self.assertEqual(wa.tilde(r"C:\Users\u\proj", home), r"~\proj")
        self.assertEqual(wa.tilde(r"C:\Users\uv\proj", home), r"C:\Users\uv\proj")
        self.assertEqual(wa.launch_root(r"C:\Users\u\repo\.claude\worktrees\T-1", home),
                         r"~\repo\.claude\worktrees\*")
        self.assertEqual(
            wa.hook_block_key(r"PreToolUse:Write hook error: C:\Users\u\a.md is outside the docs dir"),
            "<path> is outside the docs dir")
        self.assertEqual(wa.hook_label(r"powershell -File C:\Users\u\.claude\hooks\guard.ps1", home),
                         r"~\.claude\hooks\guard.ps1")

    def test_detach(self):
        self.assertEqual(wa.detach_kwargs(windows=False), {"start_new_session": True})
        # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW: no console pops up for claude
        self.assertEqual(wa.detach_kwargs(windows=True), {"creationflags": 0x00000200 | 0x08000000})

    def test_text_output_survives_a_windows_pipe(self):
        # A piped stdout on Windows encodes as cp1252; a profile path can hold
        # letters cp1252 lacks.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = os.path.join(tmp, "Paweł", "workflow-audit")
            os.makedirs(state_dir)
            report = os.path.join(state_dir, "reports", "r.html")
            with open(os.path.join(state_dir, "state.json"), "w", encoding="utf-8") as fh:
                json.dump({"last_run": {"at": "2026-06-30T12:00:00Z", "report": report}}, fh)
            env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
            proc = subprocess.run([sys.executable, wa.__file__, "--state-dir", state_dir, "status"],
                                  capture_output=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        self.assertIn(report, proc.stdout.decode("utf-8"))

    def test_alive_never_signals_on_windows(self):
        # On Windows os.kill(pid, 0) terminates the process instead of probing it.
        with mock.patch.object(wa, "_windows_alive", return_value=True) as probe, \
                mock.patch.object(wa.os, "kill", side_effect=AssertionError("os.kill on Windows")):
            self.assertTrue(wa._alive(123, windows=True))
        probe.assert_called_once_with(123)
        if os.name != "nt":  # there os.kill(pid, 0) would end this very process
            self.assertTrue(wa._alive(os.getpid(), windows=False))


class TestOpen(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")

    def tearDown(self):
        self.tmp.cleanup()

    def main(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch.object(wa.webbrowser, "open", return_value=True) as opener:
            code = wa.main(["--state-dir", self.state_dir, *args])
        return code, buf.getvalue(), opener

    def test_opens_the_last_report_in_the_browser(self):
        report = os.path.join(self.state_dir, "reports", "r.html")
        os.makedirs(os.path.dirname(report))
        open(report, "w").close()
        with open(os.path.join(self.state_dir, "state.json"), "w") as fh:
            json.dump({"last_run": {"report": report}}, fh)
        code, out, opener = self.main("open", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["opened"])
        opener.assert_called_once_with(wa.Path(report).resolve().as_uri())

    def test_opens_a_given_path(self):
        log = os.path.join(self.tmp.name, "run.log")
        open(log, "w").close()
        code, _, opener = self.main("open", log, "--json")
        self.assertEqual(code, 0)
        opener.assert_called_once_with(wa.Path(log).resolve().as_uri())

    def test_nothing_to_open(self):
        code, out, opener = self.main("open", "--json")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["opened"])
        opener.assert_not_called()

if __name__ == "__main__":
    unittest.main(verbosity=1)
