# CLAUDE.md

Guidance for working in this repo. See `README.md` for the human-facing overview.

## What this repo is

A collection of **Claude Code Agent Skills** and plugins for software development.
Each skill is a self-contained folder under `skills/<name>/` with a `SKILL.md`
(frontmatter + agent-facing instructions) and optional `scripts/`; a plugin is a
folder under `plugins/<name>/`. Claude loads a skill's full instructions only when
a task matches its `description`.

## Layout

```
skills/
├── _template/                     # starting point for a new skill (not installed)
└── <skill-name>/
    ├── SKILL.md                   # frontmatter (name, description) + usage reference
    └── scripts/
        ├── <skill>.py             # the tool the skill drives
        └── test_<skill>.py        # offline tests, next to the script
plugins/
└── <plugin-name>/                 # a plugin, laid out like a skill plus the parts below
install-local.sh                   # symlinks skills and plugins into ~/.claude/skills
.claude-plugin/marketplace.json    # lists the plugins
```

A plugin (`workflow-audit`) has `.claude-plugin/plugin.json` with
`"skills": ["./"]`, so its own `SKILL.md` is its skill, and `hooks/` with a hooks
module (a mod) and its `*.test.ts(x)` files. Check one with
`claude plugin validate plugins/<name>` and `claude plugin test plugins/<name>`;
the engine writes `.claude-plugin/types/` when it loads the folder (gitignored).

## Editing skills locally

`install-local.sh` **symlinks** each skill and plugin into `~/.claude/skills`, so
edits in this repo are **live immediately** — no reinstall. The installed skill at
`~/.claude/skills/<name>` is the same file as `skills/<name>` (or
`plugins/<name>`); edit the repo copy.

```bash
./install-local.sh                 # link every skill (skips _template)
./install-local.sh --list          # preview what would be linked
```

## Conventions (follow these when changing or adding a skill)

- **Stdlib-only Python** where practical — scripts must run anywhere with no install
  step. If a dependency is unavoidable, document it in the skill's `SKILL.md`.
  (Note: this user prefers `uv` for any Python that *does* need dependencies.)
- **Offline tests live next to the script** and stub all I/O (no network; synthesise
  transcripts in tempdirs). **Run the test suite before and after every change:**
  ```bash
  python3 skills/<name>/scripts/test_<name>.py     # or plugins/<name>/scripts/…
  ```
- **`--json` on anything that reports data**, so the model parses a contract rather
  than scraping a table. Keep the human table and the JSON in sync.
- **Keep `SKILL.md` in sync with the script.** Flags, defaults, column names, and
  behaviour described in `SKILL.md` must match what the code actually does — the
  model acts on `SKILL.md`.
- **Present tool output verbatim.** When reporting a skill's results to the user,
  paste the actual output in a code block — don't re-render it into a different
  table format or collapse/aggregate rows.

## Gotchas learned from Claude Code transcripts

`analyze-claude-sessions` parses `~/.claude/projects/**/*.jsonl`. Two non-obvious
facts about that format, already handled in the code — preserve them:

- **Streaming duplicates:** each assistant API response is re-written across several
  JSONL lines as it streams, all carrying the identical final `usage`. Summing
  every record double-counts tokens/cost ~2×. De-duplicate by `message.id`.
- **Subagents are separate transcripts:** a subagent (Task) conversation lives in
  its own `agent-*.jsonl` file whose `sessionId` field points at the **parent**
  session. Fold these into the parent rather than listing them separately. A
  `type: "agent-name"` record inside a normal transcript is just a relabel of that
  same session — it is **not** a subagent.
- **Headless sessions:** a record's `entrypoint` is `cli` for an interactive
  session and `sdk-*` for `claude -p` and SDK hosts. Tools that drive Claude can
  write far more headless sessions than the person starts by hand; keep them
  apart from the person's prompts and habits (`workflow-audit` does).

## Shell note

This environment rewrites some shell commands through a proxy (RTK). If `grep` /
`python3` heredocs return garbled output, prefix with `rtk proxy <cmd>` to bypass it.
