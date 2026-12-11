# claude-code-dev-skills

A collection of [Claude Code](https://claude.com/claude-code) **Agent Skills** and
**plugins** for software development — self-contained tools Claude can discover and
drive from the terminal.

Each skill is a folder with a `SKILL.md` (frontmatter + agent-facing instructions)
and, optionally, supporting `scripts/`. Claude reads a skill's short description up
front and loads the full instructions only when the task calls for it.

## Skills

| Skill | What it does |
|---|---|
| [`analyze-claude-sessions`](skills/analyze-claude-sessions/) | Analyze your Claude Code sessions for any time window — duration, token usage, API-equivalent cost, and an A–D cost-efficiency grade — from the local transcripts. Stdlib-only, 57 offline tests. |

## Plugins

| Plugin | What it does |
|---|---|
| [`workflow-audit`](plugins/workflow-audit/) | Audit how you work with Claude Code, incrementally: each run reads only what happened since the last one and reports which findings are new, worse, better or resolved (blocked commands, repeated setup, sleep-polling, numbered answers that are always "1", slow hooks, long sessions, cost). Its skill runs the audit, a reviewer agent tries to refute the report before it is final, and a reminder band runs it all in a dedicated, resumable `claude -p` session. Stdlib-only. |

## Layout

```
skills/
└── <skill-name>/
    ├── SKILL.md            # frontmatter (name, description) + usage reference
    └── scripts/            # optional helper scripts the skill drives
        ├── <skill>.py
        └── test_<skill>.py # offline tests next to the script
plugins/
└── <plugin-name>/
    ├── .claude-plugin/plugin.json
    ├── SKILL.md            # the plugin's skill
    ├── scripts/
    └── hooks/              # hooks or a mod, with its tests
```

A plugin's `.claude-plugin/plugin.json` has `"skills": ["./"]`, which makes the
folder's own `SKILL.md` the plugin's skill, and its `hooks/` folder adds hooks
or a mod (`workflow-audit` carries a reminder band). The repository's
`.claude-plugin/marketplace.json` lists the plugins.

`SKILL.md` frontmatter is minimal:

```markdown
---
name: my-skill
description: One line that tells Claude when to reach for this skill.
---

# My Skill

Instructions Claude follows when the skill is active…
```

## Install

Use the bundled installer to symlink skills into your personal skills directory
(`~/.claude/skills`), so edits in this repo are live immediately:

```bash
./install-local.sh                        # install every skill (skips _template)
./install-local.sh analyze-claude-sessions   # only the named skill(s)
./install-local.sh --list                 # preview what would be linked
./install-local.sh --uninstall            # remove links that point back here
```

It never clobbers a real directory of the same name, and re-running is safe
(idempotent). Prefer `--force` to replace a stale symlink that points elsewhere.
Override the target with `CLAUDE_SKILLS_DIR=/path ./install-local.sh`.

Or link one by hand:

```bash
ln -s "$PWD/skills/my-skill" ~/.claude/skills/my-skill
```

Then in Claude Code, `/skills` lists it and the model invokes it on demand.

The installer links the plugins in `plugins/` too: Claude Code loads one from
`~/.claude/skills/<name>` as a plugin (`<name>@skills-dir`), so it is enough.
To install it as a plugin from GitHub instead, type at the Claude Code prompt:

```
/plugin install workflow-audit --marketplace gerodp/claude-code-dev-skills
```

Answer `y` to add the marketplace, then pick a scope (user is the usual one).

`workflow-audit` needs:

- Claude Code with plugin hook modules (tested on 2.1.337), logged in: its
  dedicated session is an ordinary `claude -p` run on your account, so `claude`
  must be on the PATH that Claude Code sees.
- Python 3.8 or later, standard library only: `python3` on macOS and Linux,
  `py -3` or `python` on Windows. CI runs the script's tests on Windows, macOS
  and Linux; the band has been tried on macOS only.
- Transcripts in `~/.claude/projects`; set `CLAUDE_PROJECTS_DIR` if yours live
  elsewhere.
- A default browser for **open report** (on Linux, `xdg-open` and a desktop);
  without one the report stays in the state directory.

## Conventions

- **Scripts are stdlib-only** where practical, so they run anywhere with no install
  step. If a skill needs dependencies, document them in its `SKILL.md`.
- **Offline tests** live next to each script and stub I/O (no network, tempdirs for
  the filesystem). Run them before and after every change.
- **`--json` output** on anything that reports data, so the model can parse a
  contract rather than scrape a table.

## License

[MIT](LICENSE)
