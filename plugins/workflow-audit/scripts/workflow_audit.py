#!/usr/bin/env python3
"""workflow_audit — an incremental audit of how you work with Claude Code.

Each run reads only the transcript activity recorded since the previous run (a
time watermark kept in the state directory), turns it into aggregate facts —
prompts, waits, cost, tool errors, hook and classifier blocks, repeated setup,
compactions, hook latency — derives findings with stable ids, and compares them
with the findings ledger so the report says what is new, worse, better or gone.

Standard library only. Reads ~/.claude/projects; writes only to its state
directory (default ~/.local/share/workflow-audit, %LOCALAPPDATA%\\workflow-audit
on Windows: outside ~/.claude, which Claude Code protects from unattended
writes). Persisted files hold aggregates, never prompt text. Runs on macOS,
Linux and Windows.

    python3 workflow_audit.py run [--json] [--dry-run] [--force] [--since DATE] [--full]
    python3 workflow_audit.py launch [--json]     # the audit in a detached `claude -p` session
    python3 workflow_audit.py open [PATH]         # the last report (or PATH) in the browser
    python3 workflow_audit.py status [--json]
    python3 workflow_audit.py dismiss ID | reopen ID
    python3 workflow_audit.py reset
"""
import argparse
import glob
import json
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import uuid
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_VERSION = 1
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
# Records younger than this are left for the next run: a live session may still
# be writing them.
SETTLE = timedelta(minutes=15)
# A run closer than this to the previous one is skipped unless forced.
MIN_GAP = timedelta(days=1)
# A session with no activity for this long counts as closed.
IDLE = timedelta(hours=12)
DEFAULT_LOOKBACK_DAYS = 30

PRICING = {  # USD per 1M tokens: (input, output)
    "opus": (5.0, 25.0),
    "sonnet": (3.0, 15.0),
    "haiku": (1.0, 5.0),
    "fable": (10.0, 50.0),
}

META_PREFIXES = (
    "<command-name>", "<command-message>", "<command-args>", "<local-command",
    "<system-reminder>", "<task-notification>", "<user-prompt-submit-hook>",
    "Caveat:", "[Request interrupted", "This session is being continued",
    "<bash-input>", "<bash-stdout>", "<bash-stderr>",
)

SPAN_BINS = [("<8h", timedelta(hours=8)), ("8h-2d", timedelta(days=2)),
             ("2-5d", timedelta(days=5)), (">=5d", None)]

SETUP_PATTERNS = [
    ("npm ci", re.compile(r"\bnpm\s+ci\b")),
    ("npm install", re.compile(r"\bnpm\s+(?:i|install)\b")),
    ("link node_modules", re.compile(r"\bln\b[^|;&]*node_modules")),
    ("copy model files", re.compile(r"\b(?:cp|ln)\b[^|;&]*\.(?:gguf|safetensors|onnx)\b")),
    ("nvm node PATH", re.compile(r"PATH=[^;&|]*\.nvm/versions/node/")),
    ("uv sync", re.compile(r"\buv\s+sync\b")),
    ("pip install", re.compile(r"\bpip3?\s+install\b")),
]
PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|~|/)[^\s'\"`:]*[\\/][^\s'\"`:]*")
SLEEP_RE = re.compile(r"(?:^|[;&|(]\s*|\bdo\s+)sleep\s+\d")
# The error itself ("cp: x: No space…", "[Errno 28] No space…", "ENOSPC: no
# space…", "errno=28 (No space…"), not a file or a question that quotes the phrase.
DISK_FULL_RE = re.compile(r"[:\](]\s*no space left on device", re.I)
HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?=\n|$)",
                        re.S)
REDIRECT_RE = re.compile(r"\d*[<>]&-?\d*|&>>?")
ASSIGN_RE = re.compile(r"(?:^|(?<=[\s;&|(]))([A-Za-z_]\w*)="
                       r"((?:\"[^\"]*\"|'[^']*'|\$\([^)]*\)|[^\s;&|()\"'])+)")
VAR_RE = re.compile(r"\$\{?([A-Za-z_]\w*)\}?")
SHELL_OPS = ";&|()\n"
SQL_WRITE_RE = re.compile(r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|VACUUM)\b", re.I)
SHELL_WRITE_RE = re.compile(r"(?:^|[;&|]\s*)(?:rm|mv|cp|truncate)\s|>\s*\S")
TWO_WORD = {"git", "cargo", "npm", "npx", "pnpm", "yarn", "uv", "docker", "brew",
            "kubectl", "go", "pip", "pip3", "python3", "make"}
# Not what a call is for: navigation, shell syntax and helpers (`echo`, `[`,
# `seq`, `readlink`) that only glue the real commands together.
SKIP_WORDS = {"cd", "export", "source", ".", "set", "unset", "pushd", "popd",
              "true", ":", "env", "for", "case", "select", "function", "done", "fi",
              "esac", "}", "echo", "printf", "break", "continue", "[", "[[", "test",
              "seq", "false", "exit", "return", "read", "wait", "readlink", "realpath",
              "dirname", "basename", "date"}
# Words that open a compound command: the command they run follows them.
LEAD_WORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "time"}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


# --------------------------------------------------------------------------- #
# Small pure helpers
# --------------------------------------------------------------------------- #
def parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def slug(text, limit=60):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit].rstrip("-")


def model_family(model):
    m = (model or "").lower()
    for fam in ("opus", "sonnet", "haiku"):
        if fam in m:
            return fam
    if "fable" in m or "mythos" in m:
        return "fable"
    return None


def usage_parts(model, usage):
    """USD cost of one response's usage, split by component; None if unpriced."""
    fam = model_family(model)
    if fam is None or not isinstance(usage, dict):
        return None
    inp, out = PRICING[fam]
    created = usage.get("cache_creation_input_tokens") or 0
    split = usage.get("cache_creation")
    if isinstance(split, dict):
        w5 = split.get("ephemeral_5m_input_tokens") or 0
        w1 = split.get("ephemeral_1h_input_tokens") or 0
    else:
        w5, w1 = created, 0
    return {
        "input": (usage.get("input_tokens") or 0) * inp / 1e6,
        "output": (usage.get("output_tokens") or 0) * out / 1e6,
        "cache_read": (usage.get("cache_read_input_tokens") or 0) * inp * 0.1 / 1e6,
        "cache_write": (w5 * 1.25 + w1 * 2.0) * inp / 1e6,
        "family": fam,
    }


def usage_cost(model, usage):
    parts = usage_parts(model, usage)
    if parts is None:
        return None
    return sum(v for k, v in parts.items() if k != "family")


def context_tokens(usage):
    return sum((usage or {}).get(k) or 0 for k in
               ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def classify_error(text):
    if re.search(r"hook error:", text):
        return "hook_block"
    if "auto mode classifier" in text:
        return "classifier"
    if "safety check" in text:
        return "safety_check"
    if "doesn't want to proceed" in text or "user rejected" in text.lower():
        return "user_rejected"
    if "No such tool available" in text:
        return "tool_missing"
    if "Blocked: sleep" in text:
        return "sleep_blocked"
    if re.match(r"\s*Exit code \d+", text):
        return "exit_code"
    return "other"


def hook_block_key(text):
    m = re.search(r"hook error:\s*(.*)", text, re.S)
    if not m:
        return None
    rest = m.group(1).strip()
    path = re.match(r"\[([^\]]+)\]:\s*(.*)", rest, re.S)
    if path:
        rest = os.path.basename(path.group(1).strip()) + ": " + path.group(2)
    rest = PATH_RE.sub("<path>", rest)
    rest = re.split(r"\(|\n|\.\s", rest, maxsplit=1)[0]
    return rest.strip().rstrip(".:;,")[:80] or "(empty)"


def classifier_reason(text):
    m = re.search(r"Reason:\s*\[([^\]]{1,60})\]", text)
    return m.group(1).strip() if m else "unspecified"


def option_pick(text):
    m = re.match(r"\s*([1-9])\s*(?:[.,:)\-]\s*.{0,40})?\s*$", text, re.S)
    return m.group(1) if m else None


def _shell_tokens(cmd):
    """Words and operators of a shell command; quoted text stays one word."""
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=SHELL_OPS)
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:  # unbalanced quotes: split on whitespace and operators
        return re.findall(r"[;&|()\n]+|[^\s;&|()]+", cmd)


def _family(toks, assigned):
    while toks and (toks[0] in LEAD_WORDS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0])):
        toks = toks[1:]
    if not toks or toks[0] in SKIP_WORDS:
        return None
    var = VAR_RE.fullmatch(toks[0])
    tool = assigned.get(var.group(1)) if var else None
    tool = tool or os.path.basename(toks[0])
    rest = toks[1:]
    if tool in ("git", "make"):  # `git -C dir commit`, `make -C dir target`
        while rest and rest[0] in ("-C", "-c") and len(rest) > 1:
            rest = rest[2:]
    args = [t for t in rest if not t.startswith("-") and "=" not in t]
    if tool == "gh":
        return " ".join(["gh"] + args[:2])
    if tool in TWO_WORD and args:
        return f"{tool} {args[0]}"
    return tool


def command_families(cmd):
    """Short, stable names of the commands a shell call runs, each once, in
    order: `git add x && git commit` runs both. A pipeline counts by its
    first stage; heredoc bodies and quoted text are not commands; `$V` is
    named after what the same call assigned to V."""
    text = REDIRECT_RE.sub(" ", HEREDOC_RE.sub("", cmd or ""))
    assigned = {name: os.path.basename(value.strip("\"'"))
                for name, value in ASSIGN_RE.findall(text)}
    families, segment, piped = [], [], False
    for tok in _shell_tokens(text) + [";"]:
        if tok and all(ch in SHELL_OPS for ch in tok):
            fam = None if piped else _family(segment, assigned)
            if fam and fam not in families:
                families.append(fam)
            segment, piped = [], tok in ("|", "|&")
        else:
            segment.append(tok)
    return families or ["(empty)"]


def setup_families(cmd):
    return {name for name, rx in SETUP_PATTERNS if rx.search(cmd or "")}


def tilde(path, home):
    if not path or not home:
        return path
    base = home.rstrip("/\\")
    if path == base or (path.startswith(base) and path[len(base)] in "/\\"):
        return "~" + path[len(base):]
    return path


def launch_root(cwd, home):
    if not cwd:
        return "(unknown)"
    path = tilde(cwd, home)
    m = re.match(r"(.*?[\\/][^\\/]*worktrees?)([\\/])[^\\/]+(?:[\\/].*)?$", path)
    return m.group(1) + m.group(2) + "*" if m else path


def hook_label(cmd, home):
    cmd = re.sub(r"\$\{HOME-?\}|\$HOME\b", "~", cmd or "")
    cmd = re.sub(r"\$\{CLAUDE_PLUGIN_ROOT\}|\$CLAUDE_PLUGIN_ROOT\b", "<plugin>", cmd)
    m = re.search(r"[~<>\w.:/\\-]*[\w-]+\.(?:sh|py|js|mjs|ts|cmd|bat|ps1|rb)\b", cmd)
    if m:
        path = tilde(m.group(0), home)
        if path.startswith(("~", "<plugin>")):
            return path
        return "/".join(path.split("/")[-3:])
    return re.sub(r"\s+\d+$", "", re.sub(r"\s+", " ", cmd).strip())[:40] or "(inline)"


def user_text(message):
    """The typed text of a user message, or None for tool results."""
    content = (message or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        texts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(texts) if texts else None
    return None


def is_typed_prompt(rec):
    if rec.get("type") != "user" or rec.get("isSidechain") or rec.get("isMeta"):
        return None
    origin = rec.get("origin")
    if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        return None
    text = user_text(rec.get("message"))
    if text is None:
        return None
    stripped = text.strip()
    if not stripped or stripped.startswith(META_PREFIXES):
        return None
    return stripped


def normalise_prompt(text):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", text.lower())).strip()


def result_text(block):
    content = block.get("content")
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return content if isinstance(content, str) else ""


def median(values):
    return statistics.median(values) if values else None


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))]


# --------------------------------------------------------------------------- #
# Planning the window
# --------------------------------------------------------------------------- #
def plan_window(state, now, *, lookback_days=DEFAULT_LOOKBACK_DAYS, since=None,
                full=False, force=False):
    end = now - SETTLE
    watermark = parse_ts((state or {}).get("watermark"))
    if full:
        start = EPOCH
    elif since is not None:
        start = since
    elif watermark is not None:
        start = watermark
    else:
        start = now - timedelta(days=lookback_days)
    skip = None
    if watermark is not None and not (full or since or force) and end - start < MIN_GAP:
        hours = (end - start).total_seconds() / 3600
        skip = (f"the previous run covered activity up to {hours:.1f} h ago; "
                f"pass --force to run anyway")
    return {"start": start, "end": end, "skip": skip}


# --------------------------------------------------------------------------- #
# Scanning transcripts
# --------------------------------------------------------------------------- #
def _read_records(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec
    except OSError:
        return


def _first_cwd(records):
    for rec in records:
        if rec.get("cwd"):
            return rec["cwd"]
    return None


def _agent_type(path):
    meta = path[:-len(".jsonl")] + ".meta.json"
    try:
        with open(meta, encoding="utf-8") as fh:
            return json.load(fh).get("agentType") or "(unknown)"
    except (OSError, ValueError):
        return "(unknown)"


def _under(path, root):
    if not path or not root:
        return False
    a = os.path.normcase(os.path.realpath(path))
    b = os.path.normcase(os.path.realpath(root))
    return a == b or a.startswith(b.rstrip("/\\") + os.sep)


class _Scan:
    def __init__(self, start, end, home, sensitive):
        self.start, self.end, self.home = start, end, home
        self.sensitive = sensitive  # [(display, [needles])]
        self.seen_msgs = set()
        self.c = Counter()
        self.families = Counter()
        self.cost_parts = Counter()
        self.cost_family = Counter()
        self.prompt_lengths = []
        self.picks = Counter()
        self.shorts = Counter()
        self.waits = []
        self.errors = Counter()
        self.hooks = Counter()
        self.classifier = Counter()
        self.setup = Counter()
        self.bash = Counter()
        self.sleep_waits_on = Counter()
        self.hook_runs = defaultdict(lambda: {"runs": 0, "ms": 0, "events": set()})
        self.subagents = defaultdict(lambda: {"runs": 0, "usd": 0.0})
        self.sens = defaultdict(lambda: {"commands": 0, "writes": 0})
        self.roots = Counter()
        self.first_turns = []
        self.turn_contexts = []
        self.first_in_window = None
        self.sub_usd = 0.0
        self.headless_usd = 0.0
        # per main-session totals over every record (for closed-session metrics)
        self.sessions = defaultdict(lambda: {"first": None, "last": None, "usd": 0.0,
                                             "active": False, "headless": False})

    def in_window(self, ts):
        return ts is not None and self.start <= ts < self.end

    def _touch_session(self, sid, ts):
        s = self.sessions[sid]
        if ts is not None:
            s["first"] = ts if s["first"] is None else min(s["first"], ts)
            s["last"] = ts if s["last"] is None else max(s["last"], ts)

    def file(self, records, sid, agent_type=None, headless=False):
        """Fold one transcript into the scan. Headless sessions (`claude -p`,
        SDK hosts) count for cost and agent behaviour, never for the person's
        prompts, waits or session habits."""
        is_sub = agent_type is not None
        if headless:
            self.sessions[sid]["headless"] = True
        tool_uses = {}
        counted_sub = False
        last_prompt_ts = None
        turn_end_ts = None
        seen_first_turn = is_sub or headless
        for rec in records:
            ts = parse_ts(rec.get("timestamp"))
            self._touch_session(sid, ts)
            win = self.in_window(ts)
            if win:
                self.sessions[sid]["active"] = True
                if self.first_in_window is None or ts < self.first_in_window:
                    self.first_in_window = ts
                if is_sub and not counted_sub:
                    self.subagents[agent_type]["runs"] += 1
                    counted_sub = True
            rtype = rec.get("type")
            if rtype == "assistant":
                usage = self._assistant(rec, sid, ts, win, agent_type, tool_uses)
                if usage and not seen_first_turn:
                    seen_first_turn = True
                    if win and context_tokens(usage):
                        self.first_turns.append(context_tokens(usage))
            elif rtype == "user":
                self._user(rec, ts, win, is_sub, tool_uses)
                prompt = None if is_sub or headless else is_typed_prompt(rec)
                if prompt is not None:
                    if win and turn_end_ts is not None and last_prompt_ts is not None \
                            and turn_end_ts >= last_prompt_ts:
                        self.waits.append((ts - turn_end_ts).total_seconds())
                    last_prompt_ts = ts
                    turn_end_ts = None
                    if win:
                        self._prompt(prompt)
            elif rtype == "system":
                sub = rec.get("subtype")
                if sub == "turn_duration":
                    turn_end_ts = ts
                    if win:
                        self.c["agent_ms"] += rec.get("durationMs") or 0
                if not win:
                    continue
                if sub == "compact_boundary":
                    trig = (rec.get("compactMetadata") or {}).get("trigger") or "auto"
                    self.c["compact_" + ("manual" if trig == "manual" else "auto")] += 1
                elif sub == "api_error":
                    self.c["api_errors"] += 1
            elif rtype == "attachment" and win:
                att = rec.get("attachment") or {}
                if att.get("type") == "hook_success" and att.get("command"):
                    h = self.hook_runs[hook_label(att["command"], self.home)]
                    h["runs"] += 1
                    h["ms"] += att.get("durationMs") or 0
                    if att.get("hookEvent"):
                        h["events"].add(att["hookEvent"])

    def _prompt(self, text):
        self.c["prompts"] += 1
        self.prompt_lengths.append(len(text))
        pick = option_pick(text)
        if pick is not None:
            self.picks[pick] += 1
        elif len(text) <= 40:
            self.shorts[normalise_prompt(text)] += 1

    def _assistant(self, rec, sid, ts, win, agent_type, tool_uses):
        """Count one assistant record; returns its usage the first time its
        message id is seen, else None (streaming re-writes carry the same usage)."""
        is_sub = agent_type is not None
        msg = rec.get("message") or {}
        if rec.get("isApiErrorMessage") and win:
            self.c["api_errors"] += 1
        for block in msg.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                tool_uses[block.get("id")] = (block.get("name"), block.get("input") or {})
                if win and block.get("id") not in self.seen_msgs:
                    self._tool_use(block.get("name"), block.get("input") or {})
                    self.seen_msgs.add(block.get("id"))
        mid = msg.get("id")
        if not mid or mid in self.seen_msgs:
            return None
        self.seen_msgs.add(mid)
        usage = msg.get("usage") or {}
        parts = usage_parts(msg.get("model"), usage)
        usd = 0.0 if parts is None else sum(v for k, v in parts.items() if k != "family")
        self.sessions[sid]["usd"] += usd
        if not win:
            return usage
        self.c["subagent_turns" if is_sub else "assistant_turns"] += 1
        if not is_sub and not self.sessions[sid]["headless"] and context_tokens(usage):
            self.turn_contexts.append(context_tokens(usage))
        if self.sessions[sid]["headless"]:
            self.headless_usd += usd
        if parts is None:
            self.c["unpriced"] += 1
        else:
            for k in ("input", "output", "cache_read", "cache_write"):
                self.cost_parts[k] += parts[k]
            self.cost_family[parts["family"]] += usd
        if is_sub:
            self.sub_usd += usd
            self.subagents[agent_type]["usd"] += usd
        return usage

    def _tool_use(self, name, inp):
        self.c["tool_calls"] += 1
        if name == "Bash":
            cmd = inp.get("command") or ""
            self.c["bash"] += 1
            families = command_families(cmd)
            self.bash.update(families)
            if SLEEP_RE.search(cmd):
                self.c["sleep_polls"] += 1
                self.sleep_waits_on.update(
                    [f for f in families if f != "sleep"] or ["(nothing else)"])
            for fam in setup_families(cmd):
                self.setup[fam] += 1
            self._sensitive(cmd, write=bool(SQL_WRITE_RE.search(cmd) or SHELL_WRITE_RE.search(cmd)))
        elif name in WRITE_TOOLS or name == "Read":
            path = inp.get("file_path") or inp.get("notebook_path") or ""
            self._sensitive(path, write=name in WRITE_TOOLS)

    def _sensitive(self, text, write):
        for display, needles in self.sensitive:
            if any(n in text for n in needles):
                self.sens[display]["commands"] += 1
                if write:
                    self.sens[display]["writes"] += 1

    def _user(self, rec, ts, win, is_sub, tool_uses):
        if not win:
            return
        content = (rec.get("message") or {}).get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if not (isinstance(block, dict) and block.get("type") == "tool_result"):
                continue
            text = result_text(block)
            if DISK_FULL_RE.search(text):
                self.c["disk_full"] += 1
            if not block.get("is_error"):
                continue
            name = (tool_uses.get(block.get("tool_use_id")) or ("?", {}))[0] or "?"
            cls = classify_error(text)
            self.errors[f"{name}:{cls}"] += 1
            if cls == "hook_block":
                self.hooks[hook_block_key(text)] += 1
            elif cls == "classifier":
                self.classifier[classifier_reason(text)] += 1
            elif cls in ("user_rejected", "tool_missing", "sleep_blocked", "safety_check"):
                self.c[cls] += 1

    def facts(self, files):
        days = max((self.end - max(self.start, self.first_in_window or self.end))
                   .total_seconds() / 86400, 0.0)
        closed_bins = {name: {"sessions": 0, "usd": 0.0} for name, _ in SPAN_BINS}
        closed = open_ = 0
        for s in self.sessions.values():
            if s["last"] is None or s["headless"]:
                continue
            if self.start - IDLE <= s["last"] < self.end - IDLE:
                closed += 1
                span = s["last"] - s["first"]
                for name, limit in SPAN_BINS:
                    if limit is None or span < limit:
                        closed_bins[name]["sessions"] += 1
                        closed_bins[name]["usd"] = round(closed_bins[name]["usd"] + s["usd"], 4)
                        break
            elif s["active"] and s["last"] >= self.end - IDLE:
                open_ += 1
        waits = self.waits
        total_usd = sum(self.cost_parts.values())
        return {
            "window": {"start": iso(self.start), "end": iso(self.end), "days": round(days, 2)},
            "files": files,
            "activity": {
                "sessions": sum(1 for s in self.sessions.values()
                                if s["active"] and not s["headless"]),
                "headless_sessions": sum(1 for s in self.sessions.values()
                                         if s["active"] and s["headless"]),
                "assistant_turns": self.c["assistant_turns"],
                "subagent_turns": self.c["subagent_turns"],
                "agent_hours": round(self.c["agent_ms"] / 3.6e6, 1),
                "launch_roots": dict(self.roots.most_common()),
            },
            "prompts": {
                "count": self.c["prompts"],
                "median_chars": median(self.prompt_lengths),
                "option_picks": dict(sorted(self.picks.items())),
                "top_short": [[t, n] for t, n in self.shorts.most_common(10) if n >= 3],
            },
            "waits": {
                "samples": len(waits),
                "user_reply_median_s": None if not waits else round(median(waits)),
                "user_reply_p75_s": None if not waits else round(percentile(waits, 0.75)),
                "over_1h": sum(1 for w in waits if w > 3600),
            },
            "cost": {
                "total_usd": round(total_usd, 4),
                "parts": {k: round(v, 4) for k, v in self.cost_parts.items()},
                "by_family": {k: round(v, 4) for k, v in self.cost_family.most_common()},
                "subagents_usd": round(self.sub_usd, 4),
                "headless_usd": round(self.headless_usd, 4),
                "unpriced_responses": self.c["unpriced"],
            },
            "subagents": {k: {"runs": v["runs"], "usd": round(v["usd"], 4)}
                          for k, v in sorted(self.subagents.items(),
                                             key=lambda kv: -kv[1]["usd"])},
            "tools": {
                "calls": self.c["tool_calls"],
                "errors": dict(self.errors.most_common()),
                "error_rate": round(sum(self.errors.values()) / self.c["tool_calls"], 4)
                if self.c["tool_calls"] else 0.0,
            },
            "blocks": {
                "hooks": dict(self.hooks.most_common()),
                "classifier": dict(self.classifier.most_common()),
                "safety_check": self.c["safety_check"],
                "user_rejections": self.c["user_rejected"],
            },
            "environment": {
                "disk_full": self.c["disk_full"],
                "api_errors": self.c["api_errors"],
                "tool_missing": self.c["tool_missing"],
                "sleep_blocked": self.c["sleep_blocked"],
            },
            "commands": {
                "bash": self.c["bash"],
                "top_families": [[f, n] for f, n in self.bash.most_common(15)],
                "sleep_polls": self.c["sleep_polls"],
                "sleep_waits_on": [[f, n] for f, n in self.sleep_waits_on.most_common(10)],
                "setup": dict(self.setup.most_common()),
            },
            "context": {
                "first_turn_median_tokens": median(self.first_turns),
                "turn_median_tokens": median(self.turn_contexts),
                "compactions_auto": self.c["compact_auto"],
                "compactions_manual": self.c["compact_manual"],
            },
            "hooks_latency_s": {
                k: {"runs": v["runs"], "total_s": round(v["ms"] / 1000, 1),
                    "events": sorted(v["events"])}
                for k, v in sorted(self.hook_runs.items(), key=lambda kv: -kv[1]["ms"])},
            "sensitive": {k: dict(v) for k, v in self.sens.items()},
            "closed_sessions": {"count": closed, "open": open_, "bins": closed_bins},
        }


def scan(projects_dir, start, end, *, home, state_dir, sensitive_paths=()):
    """Aggregate the activity recorded in [start, end) under projects_dir."""
    sensitive = []
    for raw in sensitive_paths:
        display = tilde(os.path.expanduser(raw) if not raw.startswith("~") else
                        raw.replace("~", home, 1), home)
        absolute = display.replace("~", home, 1) if display.startswith("~") else display
        sensitive.append((display, sorted({display, absolute})))
    sc = _Scan(start, end, home, sensitive)
    threshold = (start - IDLE).timestamp()
    files = Counter()
    for path in sorted(glob.glob(os.path.join(projects_dir, "*", "*.jsonl"))):
        name = os.path.basename(path)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            files["unreadable"] += 1
            continue
        if mtime < threshold:
            files["skipped_unchanged"] += 1
            continue
        records = list(_read_records(path))
        if _under(_first_cwd(records), state_dir):
            files["excluded_own"] += 1
            continue
        if name.startswith("agent-"):  # legacy layout: subagent next to its parent
            parent = next((r.get("sessionId") for r in records if r.get("sessionId")), name)
            sc.file(records, parent, agent_type=_agent_type(path))
            files["read"] += 1
            continue
        sid = name[:-len(".jsonl")]
        entry = next((r.get("entrypoint") for r in records if r.get("entrypoint")), "")
        headless = entry.startswith("sdk")
        before = sc.sessions[sid]["active"]
        sc.file(records, sid, headless=headless)
        files["read"] += 1
        if sc.sessions[sid]["active"] and not before and not headless:
            sc.roots[launch_root(_first_cwd(records), home)] += 1
        for sub in sorted(glob.glob(os.path.join(path[:-len(".jsonl")], "subagents", "*.jsonl"))):
            sc.file(list(_read_records(sub)), sid, agent_type=_agent_type(sub),
                    headless=headless)
            files["read"] += 1
    return {"facts": sc.facts(dict(files))}


# --------------------------------------------------------------------------- #
# Findings and the ledger
# --------------------------------------------------------------------------- #
def derive_findings(facts):
    weeks = max(facts["window"]["days"] / 7.0, 1 / 7.0)
    found = {}

    def per_week(fid, title, raw, minimum, detail=None):
        if raw >= minimum:
            found[fid] = {"title": title, "unit": "per week",
                          "value": round(raw / weeks, 1), "raw": raw}
            if detail:
                found[fid]["detail"] = detail

    picks = facts["prompts"].get("option_picks") or {}
    total = sum(picks.values())
    if total >= 5:
        pct = round(100 * picks.get("1", 0) / total)
        if pct >= 60:
            found["option-picks-first"] = {
                "title": "Numbered answers almost always pick option 1",
                "unit": "% of picks", "value": pct, "raw": total}
    for key, n in (facts["blocks"].get("hooks") or {}).items():
        per_week("hook-block:" + slug(key), f"Hook blocks: {key}", n, 3)
    classifier = facts["blocks"].get("classifier") or {}
    per_week("classifier-denials", "Auto-mode classifier denials",
             sum(classifier.values()), 3, detail=classifier)
    env = facts["environment"]
    per_week("disk-full", "Commands failing with a full disk", env.get("disk_full", 0), 1)
    per_week("tool-missing", "Calls to tools that are not available", env.get("tool_missing", 0), 3)
    per_week("api-errors", "API errors that cut a response", env.get("api_errors", 0), 3)
    cmds = facts["commands"]
    per_week("sleep-polls", "Shell commands that sleep to wait for something",
             cmds.get("sleep_polls", 0), 10)
    for fam, n in (cmds.get("setup") or {}).items():
        per_week("setup:" + slug(fam), f"Repeated manual setup: {fam}", n, 5)
    shorts = facts["prompts"].get("top_short") or []
    per_week("repeated-short-prompts", "Short prompts typed again and again",
             sum(n for _, n in shorts), 10)
    ctx = facts["context"]
    per_week("auto-compactions", "Automatic compactions", ctx.get("compactions_auto", 0), 5)
    baseline = ctx.get("first_turn_median_tokens") or 0
    if baseline >= 40_000:
        found["heavy-baseline"] = {"title": "Context already loaded before the first prompt",
                                   "unit": "k tokens", "value": round(baseline / 1000, 1),
                                   "raw": baseline}
    for label, h in (facts.get("hooks_latency_s") or {}).items():
        minutes = h["total_s"] / 60
        if minutes / weeks >= 5:
            found["slow-hook:" + slug(label)] = {
                "title": f"Time spent running the hook {label}", "unit": "min per week",
                "value": round(minutes / weeks, 1), "raw": h["runs"]}
    closed = facts.get("closed_sessions") or {}
    bins = closed.get("bins") or {}
    total_usd = sum(b.get("usd", 0) for b in bins.values())
    long_usd = sum(bins.get(k, {}).get("usd", 0) for k in ("2-5d", ">=5d"))
    long_n = sum(bins.get(k, {}).get("sessions", 0) for k in ("2-5d", ">=5d"))
    if long_n >= 2 and total_usd > 0 and long_usd / total_usd >= 0.3:
        found["long-sessions"] = {"title": "Share of cost in sessions open for 2+ days",
                                  "unit": "% of cost", "value": round(100 * long_usd / total_usd),
                                  "raw": long_n}
    for display, s in (facts.get("sensitive") or {}).items():
        per_week("sensitive:" + slug(display), f"Commands touching {display}",
                 s.get("commands", 0), 1, detail={"writes": s.get("writes", 0)})
    return found


def update_ledger(ledger, findings, run_id, now):
    ledger = json.loads(json.dumps(ledger or {}))
    diff = {"new": [], "worse": [], "better": [], "unchanged": [], "resolved": [],
            "dismissed_hidden": 0}
    stamp = iso(now)
    for fid, f in sorted(findings.items()):
        entry = ledger.get(fid)
        item = {"id": fid, "title": f["title"], "unit": f["unit"], "value": f["value"],
                "raw": f.get("raw")}
        if "detail" in f:
            item["detail"] = f["detail"]
        if entry is None or entry["status"] == "resolved":
            item["reappeared"] = entry is not None
            item["previous"] = None
            diff["new"].append(item)
            entry = {"first_seen": stamp, "history": [],
                     **({} if entry is None else {"first_seen": entry["first_seen"],
                                                  "history": entry["history"]})}
            entry["status"] = "open"
        elif entry["status"] == "dismissed":
            item["previous"] = entry["last_value"]
            if f["value"] > entry.get("dismissed_value", entry["last_value"]) * 1.5:
                entry["status"] = "open"
                diff["worse"].append(item)
            else:
                diff["dismissed_hidden"] += 1
        else:
            prev = entry["last_value"]
            item["previous"] = prev
            if f["value"] >= prev * 1.25 and f["value"] > prev:
                diff["worse"].append(item)
            elif f["value"] <= prev * 0.75 and f["value"] < prev:
                diff["better"].append(item)
            else:
                diff["unchanged"].append(item)
        entry.update({"title": f["title"], "unit": f["unit"], "last_seen": stamp,
                      "last_value": f["value"]})
        entry["history"] = (entry.get("history") or [])[-11:] + [[run_id, f["value"]]]
        ledger[fid] = entry
    for fid, entry in sorted(ledger.items()):
        if fid not in findings and entry["status"] == "open":
            entry["status"] = "resolved"
            entry["resolved_at"] = stamp
            diff["resolved"].append({"id": fid, "title": entry["title"], "unit": entry["unit"],
                                     "value": None, "previous": entry["last_value"]})
    return ledger, diff


def set_status(ledger, fid, status):
    if fid not in ledger:
        raise KeyError(fid)
    ledger = json.loads(json.dumps(ledger))
    ledger[fid]["status"] = status
    if status == "dismissed":
        ledger[fid]["dismissed_value"] = ledger[fid].get("last_value")
    else:
        ledger[fid].pop("dismissed_value", None)
    return ledger


# --------------------------------------------------------------------------- #
# State files
# --------------------------------------------------------------------------- #
def _load(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def _run_id(state_dir, now):
    base = now.astimezone().strftime("%Y-%m-%d")
    run_id, n = base, 1
    while os.path.exists(os.path.join(state_dir, "runs", run_id + ".json")):
        n += 1
        run_id = f"{base}-{n}"
    return run_id


def _strip_private(facts):
    clean = json.loads(json.dumps(facts))
    clean["prompts"].pop("top_short", None)
    return clean


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def do_run(args, now):
    """Run the audit and persist it (unless dry-run); returns the output dict."""
    state_path = os.path.join(args.state_dir, "state.json")
    state = _load(state_path, {})
    config = _load(os.path.join(args.state_dir, "config.json"), {})
    since = None
    if args.since:
        since = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    plan = plan_window(state, now, lookback_days=args.lookback_days, since=since,
                       full=args.full, force=args.force)
    if plan["skip"]:
        return {"skipped": True, "reason": plan["skip"], "last_run": state.get("last_run")}
    sensitive = list(config.get("sensitive_paths") or []) + list(args.sensitive_path or [])
    facts = scan(args.projects_dir, plan["start"], plan["end"], home=args.home,
                 state_dir=args.state_dir, sensitive_paths=sensitive)["facts"]
    findings = derive_findings(facts)
    run_id = _run_id(args.state_dir, now)
    ledger_path = os.path.join(args.state_dir, "findings.json")
    ledger, diff = update_ledger(_load(ledger_path, {}), findings, run_id, now)
    report = os.path.join(args.state_dir, "reports", run_id + ".html")
    previous = state.get("last_run")
    out = {"run_id": run_id, "skipped": False, "dry_run": args.dry_run,
           "previous_run": previous, "facts": facts, "findings": diff,
           "report_path": report, "state_dir": args.state_dir}
    if not args.dry_run:
        _save(os.path.join(args.state_dir, "runs", run_id + ".json"),
              {**out, "facts": _strip_private(facts)})
        _save(ledger_path, ledger)
        _save(state_path, {"version": STATE_VERSION, "watermark": iso(plan["end"]),
                           "last_run": {"id": run_id, "at": iso(now), "report": report},
                           "runs": int(state.get("runs") or 0) + 1})
    return out


def cmd_run(args, now):
    out = do_run(args, now)
    if out["skipped"]:
        _emit(out, args.json, lambda o: print(f"Skipped: {o['reason']}"))
    else:
        _emit(out, args.json, _print_run)
    return 0


def _print_run(out):
    f = out["facts"]
    print(f"Run {out['run_id']}: {f['window']['start']} -> {f['window']['end']} "
          f"({f['window']['days']} days){' [dry run]' if out['dry_run'] else ''}")
    print(f"  sessions {f['activity']['sessions']}, prompts {f['prompts']['count']}, "
          f"cost ${f['cost']['total_usd']:.2f} API-equivalent")
    for kind in ("new", "worse", "better", "unchanged", "resolved"):
        for item in out["findings"][kind]:
            print(f"  [{kind}] {item['id']}: {item['value']} {item['unit']} "
                  f"(was {item['previous']})")
    if out["findings"]["dismissed_hidden"]:
        print(f"  {out['findings']['dismissed_hidden']} dismissed finding(s) hidden")
    print(f"Report: {out['report_path']}")


def cmd_status(args, _now):
    state = _load(os.path.join(args.state_dir, "state.json"), {})
    ledger = _load(os.path.join(args.state_dir, "findings.json"), {})
    out = {"state_dir": args.state_dir, "watermark": state.get("watermark"),
           "last_run": state.get("last_run"), "runs": state.get("runs", 0), "findings": ledger}

    def text(o):
        last = o["last_run"] or {}
        print(f"Last run: {last.get('at', 'never')}  report: {last.get('report', '-')}")
        for fid, e in sorted(o["findings"].items()):
            print(f"  {e['status']:<9} {fid}: {e['last_value']} {e['unit']}")
    _emit(out, args.json, text)
    return 0


def cmd_set(args, _now, status):
    path = os.path.join(args.state_dir, "findings.json")
    try:
        ledger = set_status(_load(path, {}), args.id, status)
    except KeyError:
        print(f"error: no finding with id {args.id!r} (see `status`)", file=sys.stderr)
        return 2
    _save(path, ledger)
    print(f"{args.id}: {status}")
    return 0


def cmd_reset(args, _now):
    for name in ("state.json", "findings.json"):
        path = os.path.join(args.state_dir, name)
        if os.path.exists(path):
            os.remove(path)
    print("Watermark and findings ledger cleared; runs/ and reports/ kept.")
    return 0


NESTED_ENV = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID",
              "CLAUDE_CODE_CHILD_SESSION")


def claude_argv(claude_bin, session_id):
    """The dedicated session: headless, resumable by id, allowed to read
    anywhere and to write only inside its working directory (acceptEdits).
    The prompt goes on stdin."""
    return [claude_bin, "-p", "--session-id", session_id, "--permission-mode", "acceptEdits",
            "--allowedTools", "Read", "Glob", "Grep"]


def dedicated_prompt(out):
    skill_md = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "SKILL.md")
    return (
        "This is the dedicated session of the periodic workflow audit.\n"
        f"Read {skill_md} and follow it from step 2: the script has already run, and "
        "its JSON output is below. Do not run the script again and do not invoke the "
        "skill through the Skill tool. This session has no shell: use Read, Glob and "
        "Grep, write only the report, and have it challenged by the "
        "workflow-audit:report-reviewer agent (Agent tool) as step 5 says.\n"
        f"REPORT_PATH: {out['report_path']}\n\n"
        + json.dumps(out, indent=1, sort_keys=True, default=str))


def _launch_path(state_dir):
    return os.path.join(state_dir, "launch.json")


def _alive(pid, windows=None):
    windows = os.name == "nt" if windows is None else windows
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if windows:  # os.kill(pid, 0) would terminate it there
        return _windows_alive(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _windows_alive(pid):
    import ctypes  # Windows only: probe the process without touching it

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel32.CloseHandle(handle)


def detach_kwargs(windows=None):
    """Popen options for a child that outlives the session that started it."""
    windows = os.name == "nt" if windows is None else windows
    if windows:  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        return {"creationflags": 0x00000200 | 0x08000000}
    return {"start_new_session": True}


def resume_command(state_dir, session_id, windows=None):
    windows = os.name == "nt" if windows is None else windows
    if windows:  # PowerShell, the default Windows shell
        return f'cd "{state_dir}"; claude --resume {session_id}'
    return f"cd {shlex.quote(state_dir)} && claude --resume {session_id}"


def default_state_dir(env, home, windows=None):
    windows = os.name == "nt" if windows is None else windows
    if env.get("WORKFLOW_AUDIT_DIR"):
        return env["WORKFLOW_AUDIT_DIR"]
    if windows:
        base = env.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    else:
        base = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, "workflow-audit")


def open_in_browser(path):
    return bool(webbrowser.open(Path(path).resolve().as_uri()))


def cmd_supervise(args, now):
    """Run the audit, then the dedicated session on its output; record how
    it ended in launch.json. Started detached by `launch`."""
    path = _launch_path(args.state_dir)
    record = {"session_id": args.session_id, "pid": os.getpid(), "started_at": iso(now),
              "log": os.path.join(args.state_dir, "run.log"), "report": None,
              "resume": resume_command(args.state_dir, args.session_id)}
    _save(path, {**record, "status": "running"})
    out = do_run(args, now)
    if out["skipped"]:
        _save(path, {**record, "status": "skipped", "reason": out["reason"]})
        return 0
    env = {k: v for k, v in os.environ.items() if k not in NESTED_ENV}
    proc = subprocess.run(claude_argv(args.claude_bin, args.session_id),
                          input=dedicated_prompt(out), text=True, encoding="utf-8",
                          cwd=args.state_dir, env=env)
    report = out["report_path"] if os.path.exists(out["report_path"]) else None
    status = "done" if proc.returncode == 0 and report else "failed"
    _save(path, {**record, "status": status, "exit_code": proc.returncode, "report": report,
                 "finished_at": iso(datetime.now(timezone.utc))})
    if report and args.open:
        open_in_browser(report)
    return proc.returncode


def cmd_launch(args, now):
    current = _load(_launch_path(args.state_dir), {})
    started = parse_ts(current.get("started_at")) or EPOCH
    if (current.get("status") == "running" and _alive(current.get("pid"))) or \
            (current.get("status") == "starting" and now - started < timedelta(minutes=2)):
        out = {"launched": False, "reason": "an audit session is already running",
               **current}
        _emit(out, args.json, lambda o: print(o["reason"]))
        return 0
    claude = shutil.which(args.claude_bin)
    if claude is None:
        out = {"launched": False, "reason": f"{args.claude_bin} not found on PATH"}
        _emit(out, args.json, lambda o: print(f"error: {o['reason']}", file=sys.stderr))
        return 1
    session_id = str(uuid.uuid4())
    os.makedirs(args.state_dir, exist_ok=True)
    log = os.path.join(args.state_dir, "run.log")
    argv = [sys.executable, os.path.abspath(__file__), "--projects-dir", args.projects_dir,
            "--state-dir", args.state_dir, "--home", args.home, "_supervise",
            "--session-id", session_id, "--claude-bin", claude]
    if not args.open:
        argv.append("--no-open")
    if args.force:
        argv.append("--force")
    # Written before the supervisor starts, which rewrites it: guards a second
    # launch in the moment before it does, and never overwrites its outcome.
    _save(_launch_path(args.state_dir),
          {"status": "starting", "session_id": session_id, "started_at": iso(now),
           "log": log, "report": None})
    with open(log, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=fh,
                                stderr=subprocess.STDOUT, **detach_kwargs())
    out = {"launched": True, "pid": proc.pid, "session_id": session_id, "log": log,
           "resume": resume_command(args.state_dir, session_id)}
    _emit(out, args.json, lambda o: print(f"Audit started in a dedicated session.\n"
                                          f"Resume it with: {o['resume']}"))
    return 0


def cmd_open(args, _now):
    path = args.path or (_load(os.path.join(args.state_dir, "state.json"), {})
                         .get("last_run") or {}).get("report")
    if not path or not os.path.exists(path):
        out = {"opened": False, "reason": f"nothing to open: {path or 'no report yet'}"}
        _emit(out, args.json, lambda o: print(o["reason"], file=sys.stderr))
        return 1
    out = {"opened": open_in_browser(path), "path": path}
    _emit(out, args.json, lambda o: print(("Opened " if o["opened"] else "Could not open ")
                                          + o["path"]))
    return 0 if out["opened"] else 1


def _emit(obj, as_json, text):
    if as_json:
        print(json.dumps(obj, indent=2, sort_keys=True, default=str))
    else:
        text(obj)


def _run_options(p):
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="compute and print, write nothing")
    p.add_argument("--force", action="store_true", help="run even if the last run was recent")
    p.add_argument("--since", help="start at YYYY-MM-DD instead of the watermark")
    p.add_argument("--full", action="store_true", help="analyse every transcript on disk")
    p.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS,
                   help="window of the first run (default 30)")
    p.add_argument("--sensitive-path", action="append",
                   help="count commands that touch this path (repeatable)")


def build_parser():
    home = os.path.expanduser("~")
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--projects-dir", default=os.environ.get("CLAUDE_PROJECTS_DIR")
                   or os.path.join(home, ".claude", "projects"))
    p.add_argument("--state-dir", default=default_state_dir(os.environ, home))
    p.add_argument("--home", default=home, help=argparse.SUPPRESS)
    p.add_argument("--now", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="analyse activity since the last run")
    _run_options(run)
    launch = sub.add_parser("launch", help="run the audit in a detached, resumable "
                            "`claude -p` session")
    launch.add_argument("--json", action="store_true")
    launch.add_argument("--force", action="store_true", help="run even if the last run was recent")
    supervise = sub.add_parser("_supervise")
    _run_options(supervise)
    supervise.add_argument("--session-id", required=True)
    for lp in (launch, supervise):
        lp.add_argument("--claude-bin", default="claude")
        lp.add_argument("--no-open", dest="open", action="store_false",
                        help="do not open the report when the session ends")
    op = sub.add_parser("open", help="open the last report, or PATH, in the browser")
    op.add_argument("path", nargs="?")
    op.add_argument("--json", action="store_true")
    st = sub.add_parser("status", help="last run and the findings ledger")
    st.add_argument("--json", action="store_true")
    for name in ("dismiss", "reopen"):
        sp = sub.add_parser(name, help=f"{name} a finding by id")
        sp.add_argument("id")
    sub.add_parser("reset", help="forget the watermark and the findings ledger")
    return p


def main(argv=None):
    # A piped stdout on Windows encodes as cp1252, which lacks letters a path
    # can hold; whoever reads this output reads UTF-8.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    args.state_dir = os.path.abspath(os.path.expanduser(args.state_dir))
    now = parse_ts(args.now) if args.now else datetime.now(timezone.utc)
    if args.command == "run":
        return cmd_run(args, now)
    if args.command == "launch":
        return cmd_launch(args, now)
    if args.command == "_supervise":
        return cmd_supervise(args, now)
    if args.command == "status":
        return cmd_status(args, now)
    if args.command == "open":
        return cmd_open(args, now)
    if args.command == "dismiss":
        return cmd_set(args, now, "dismissed")
    if args.command == "reopen":
        return cmd_set(args, now, "open")
    return cmd_reset(args, now)


if __name__ == "__main__":
    sys.exit(main())
