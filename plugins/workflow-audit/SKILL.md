---
name: workflow-audit
description: Audit how you work with Claude Code, incrementally, from your local transcripts, and report what is new, worse, better or resolved since the last run — numbered answers that are nearly always "1", hook and classifier blocks, repeated manual setup, sleep-polling, full disks, slow hooks, long sessions, cost. Use when asked to review or improve how you work with Claude Code or your agents, to find what to automate, bottlenecks or prompting inefficiencies, or to run the periodic workflow audit.
context: fork
background: false
allowed-tools:
  - Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/workflow_audit.py" *)
  - Bash(py -3 "${CLAUDE_SKILL_DIR}/scripts/workflow_audit.py" *)
  - Bash(python "${CLAUDE_SKILL_DIR}/scripts/workflow_audit.py" *)
  - Read
  - Glob
  - Grep
---

# Workflow audit

Answer "**how do I work with Claude Code, and what should I change?**" from the
transcripts Claude Code keeps on disk (`~/.claude/projects`), and keep answering it
over time. Each run reads only the activity recorded since the previous run (a
time watermark), turns it into aggregate facts, derives findings with stable ids,
and compares them with a findings ledger. The report leads with what changed
since last time; nothing is analysed twice.

Script: `${CLAUDE_SKILL_DIR}/scripts/workflow_audit.py` (Python 3.8+, standard
library only, no network).

## Privacy rules (always)

- Everything stays on this machine: the state directory and the reports are
  local files. Never upload, publish or paste a report, its figures or its
  findings into an issue, a PR, a chat with others or any web service.
- Never quote prompt text. The one exception is `facts.prompts.top_short`:
  prompts of at most 40 characters that the person typed three or more times
  (commands such as "commit and push"). They may appear in the report, because
  they are what a slash command or a standing rule would replace.
- Never copy content out of transcripts, and never copy secrets, tokens, email
  addresses or names out of settings or hook commands. Cite a setting by its key
  and file, not by its value.
- Work from the script's output. Open a transcript only to confirm one specific
  finding, with a targeted search for its pattern; never read one whole.

## Procedure

### 1. Run the audit

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/workflow_audit.py" run --json
```

The script runs on macOS, Linux and Windows. On Windows `python3` is usually
missing: use `py -3`, or `python`, wherever these commands say `python3`.

- `"skipped": true` means the last run covered activity up to less than a day
  ago. Tell the person when the last run was and where its report is
  (`last_run.report`), and stop, unless they asked for a fresh run; then add
  `--force`.
- The first run covers the last 30 days (`--lookback-days N` to change it).
  `--since YYYY-MM-DD` re-analyses from a date; `--full` analyses every
  transcript on disk. `--dry-run` computes and prints but writes nothing.
- `--sensitive-path PATH` (repeatable, or `"sensitive_paths": [...]` in
  `<state dir>/config.json`) counts commands that touch a path the person wants
  watched, such as a production database, and how many of them write.

When the prompt says this is the **dedicated session** (started by `launch` or by
the reminder band), the script has already run and its JSON output is in the
prompt: start at step 2. That session is headless: it has no shell, can read
anywhere with Read, Glob and Grep, writes only inside the state directory,
launches the reviewer of step 5 with the Agent tool, and nobody can answer a
question. Make the reasonable choice and say in the report which one you made.

### 2. Read what changed

The output carries:

- `findings`: the comparison with the ledger — `new`, `worse` and `better` (the
  value moved by 25% or more), `unchanged`, `resolved` (gone this run), and
  `dismissed_hidden` (dismissed findings that did not get much worse). Each item
  has `id`, `title`, `value`, `unit`, `previous` and `raw` (the count behind a
  per-week rate).
- `facts`: the aggregates for the window — `activity` (interactive and headless
  sessions, launch roots, agent hours), `prompts` (count, median length, numbered
  picks, `top_short`), `waits` (time from the end of an agent turn to the next
  prompt), `cost` (API-equivalent; by model family, subagents, headless),
  `subagents` by type, `tools` (calls and errors by tool and class), `blocks`
  (hook blocks by message, classifier denials by reason), `environment` (full
  disk: tool results that carry the error, not a file or a question that
  quotes it; API errors, missing tools), `commands` (top families, counting
  every command in a chain, so `git add … && git commit …` counts both; sleep
  polls and `sleep_waits_on`, the commands that share a call with `sleep`;
  repeated setup), `context` (tokens before the first prompt, per turn,
  compactions), `hooks_latency_s`, `sensitive`, and `closed_sessions` (sessions
  idle for 12 h or more, by span and cost).
- `previous_run`, `report_path` and `state_dir`.

Headless sessions (`claude -p`, SDK hosts, tools that drive Claude) are kept
apart: they count for cost and tool behaviour, never for the person's prompts,
waits or session habits.

### 3. Find the cause of each new or worse finding

For every `new` and `worse` finding (and, when there are none, the largest
`unchanged` ones), find out why it happens before recommending anything. Read
only what the finding points to, a handful of files at most:

| Finding | Where the cause usually is | Typical change |
|---|---|---|
| `hook-block:*` | the hook in `~/.claude/settings.json` or the project's `.claude/settings.json`, and the rule it enforces | Tell the agent the rule up front (CLAUDE.md or memory), so it stops trying; or have the hook rewrite the command instead of blocking it |
| `classifier-denials` | the denied categories in `detail`; the permission mode; CLAUDE.md rules about those actions | A narrow allow rule for an action that is intended and safe; otherwise an instruction so the agent asks first |
| `setup:*` | the launch roots' `Makefile`, `scripts/`, CLAUDE.md, and how worktrees are created | One setup script or target that new worktrees run once (a SessionStart or worktree hook) |
| `option-picks-first` | the decisions the person keeps answering with "1" | A standing authorization in CLAUDE.md for that kind of decision, so the agent goes ahead with its recommendation |
| `repeated-short-prompts` | `facts.prompts.top_short` | A slash command or skill, or a standing rule that makes the prompt unnecessary |
| `sleep-polls` | what the sleeps wait on (`commands.sleep_waits_on`) | Match the change to that share: a watch command such as `gh pr checks --watch` covers only the sleeps that wait on CI; a dev server, an app or a UI check needs a readiness check or a background task with a monitor that wakes the agent |
| `slow-hook:*` | the hook command in settings | Remove a leftover integration with every key it left (its hooks, `statusLine`, plugins), or make the hook cheaper or asynchronous |
| `disk-full` | the size of build and cache directories under the launch roots, and whether worktrees still share build output as intended (a script that matches a worktree path stops sharing when the worktree layout changes) | Restore the sharing first; then a cleanup target, and an instruction to run it before builds |
| `long-sessions`, `auto-compactions`, `heavy-baseline` | session spans; the size of CLAUDE.md files, memory and MCP tool lists | `/clear` between tasks, shorter always-loaded context, fewer MCP servers per project |
| `tool-missing` | instructions that name a tool this setup does not have | Fix the instruction or install the tool |
| `sensitive:*` | the commands behind `facts.sensitive`; `writes` is an upper bound (the path and a write keyword anywhere in the command), so confirm each one: a variable that points elsewhere, a copy in a temporary directory or a guard that refuses the path is not a write | A hook that blocks writes to that path, checked against how the existing hooks read commands (quoted text, writes through a script or the app's own CLI), or an instruction to use a copy |
| `api-errors` | network or sleep of the machine | Usually nothing to change; mention it only if it grows |

Name the evidence for every cause: the file and line, the setting key, or the
figure from the facts. If you could not confirm a cause, say so.

Check every change you are about to propose against the person's standing rules:
their CLAUDE.md files and their memory (the `MEMORY.md` index under
`~/.claude/projects/<project>/memory/` and the files it points to). Never propose
what they have ruled out (a scheduled job when they keep automation inside the
agent's own flow, say); adapt the change to fit the rule, and cite the rule.
Personal working rules (when to push, merge or ask) go in the person's own
files, `~/.claude/CLAUDE.md` or memory, never in a repository's tracked files
unless they asked for that. Before proposing to run an existing script or
target, read what it does: what it deletes, what it filters on, what it needs.

### 4. Write the report

One self-contained HTML file (inline CSS, no external resources, readable in
light and dark mode) at `report_path`, in the person's language (that of the
conversation, or of their CLAUDE.md); identifiers stay as they are. Tables are
static HTML, readable without scripts. Name each figure for what it is: the
waits are medians and percentiles, never averages. Sections:

1. **Header**: the window, the previous run, and a one-line verdict.
2. **What changed**: new, worse, better and resolved findings, each with
   `previous → value unit` and the raw count.
3. **Do these next**: three to five actions, most valuable first. Each names its
   finding, the evidence, the concrete change (the exact CLAUDE.md line, hook,
   target or setting to add) and what it should move in the next run.
4. **Facts**: compact tables of activity and cost (interactive vs headless, by
   model family, subagents by type), closed sessions by span, prompts, picks and
   waits, blocks, environment, commands, context and hook latency.
5. **Unchanged and dismissed**: a short list, and how to dismiss a finding that
   is accepted as it is.
6. **Method and limits**: cost is the API-equivalent list price, not a bill; the
   window is incremental; headless sessions are counted apart; only Claude Code
   transcripts are read, so other agents on the machine are out of scope; what
   the reviewer contested and what you did with each (step 5); what you did
   not verify.

### 5. Have the report challenged

Before replying, launch the `workflow-audit:report-reviewer` agent (Agent tool)
on the draft. Give it the report path and the run file,
`<state_dir>/runs/<run_id>.json`; a dry run writes no run file, so paste the
facts into its prompt instead. It starts from a clean context and tries to
refute every figure, cause and proposed change.

For each claim it contests, correct the claim, narrow it to what the evidence
shows, or remove it. Keep a claim as it was only when you can show evidence the
reviewer missed, and cite that evidence in the report. One round: do not send
the report back. Record what was contested in **Method and limits**. If the
agent cannot be launched, apply its brief yourself (`agents/report-reviewer.md`,
next to this file) and say there that the review was not independent.

### 6. Reply

Lead with the verdict, then the actions (one line each), then the report's path.
In the dedicated session, end with the command that resumes it (`resume` in
`<state dir>/launch.json`), so the person can ask follow-up questions there.

## Other commands

```bash
S="${CLAUDE_SKILL_DIR}/scripts/workflow_audit.py"
python3 "$S" status --json        # last run, watermark and the findings ledger
python3 "$S" dismiss <finding-id> # accept a finding: hidden until it gets 50% worse
python3 "$S" reopen <finding-id>
python3 "$S" launch               # the whole audit in a detached `claude -p` session
python3 "$S" open [path]          # the last report, or path, in the browser
python3 "$S" reset                # forget the watermark and the ledger (keeps runs and reports)
```

`launch` runs the audit, then a headless session (`claude -p --session-id <id>
--permission-mode acceptEdits --allowedTools Read Glob Grep`) in the state
directory, which writes the report there and has the reviewer agent challenge
it; when it ends, `launch.json` records
how, and the report opens in the browser. Resume that session with the
`resume` command `launch.json` records (`cd <state dir> && claude --resume
<id>`). The audit never counts its own sessions.

## State directory

`~/.local/share/workflow-audit` (or `$XDG_DATA_HOME/workflow-audit`) on macOS
and Linux, `%LOCALAPPDATA%\workflow-audit` on Windows, or `$WORKFLOW_AUDIT_DIR`
anywhere. It sits outside `~/.claude` on purpose: Claude Code
asks before any write there, and nobody can answer in a headless session.

| File | Holds |
|---|---|
| `state.json` | the watermark and the last run (`last_run.at`, `last_run.report`) |
| `findings.json` | the ledger: each finding's status (`open`, `resolved`, `dismissed`), first and last seen, last value, history |
| `runs/<date>.json` | each run's facts and findings, without prompt text |
| `reports/<date>.html` | the reports |
| `launch.json`, `run.log` | the last dedicated session: status, session id, exit code, log |
| `config.json` | optional: `{"sensitive_paths": ["~/path"]}` |

## The reminder band

The plugin that ships this skill also carries a mod that draws a one-line band
above the prompt, in one interactive session only each time:

- **The reminder**, when the last audit is at least `intervalDays` old (7 by
  default) or there has never been one: **Run audit** calls `launch`. The first
  session to start claims it, and claiming it postpones the next reminder by 7
  days, so an audit left unrun comes back a week later.
- **The audit running**, only in the session that started it, which follows it
  to the end.
- **The outcome**, in that session, or in the first session to start after the
  audit ends if it was closed: **open report** opens the report in the browser
  (**open log** the log, when it failed), **Copy resume** copies the command
  that resumes the audit session.

**X** hides the band and **?** explains it in three dim lines in the
transcript. The band never adds anything to the model's context.

## Verification

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/test_workflow_audit.py"   # offline tests
```

The tests synthesise transcripts and state in temporary directories and launch
a fake `claude`; nothing reads the real `~/.claude`.
