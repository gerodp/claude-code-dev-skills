# claude-code-dev-skills

A collection of [Claude Code](https://claude.com/claude-code) **Agent Skills** for
software development — self-contained tools Claude can discover and drive from the
terminal.

Each skill is a folder with a `SKILL.md` (frontmatter + agent-facing instructions)
and, optionally, supporting `scripts/`. Claude reads a skill's short description up
front and loads the full instructions only when the task calls for it.

## Skills

| Skill | What it does |
|---|---|
| [`analyze-claude-sessions`](skills/analyze-claude-sessions/) | Analyze your Claude Code sessions for any time window — duration, token usage, API-equivalent cost, and an A–D cost-efficiency grade — from the local transcripts. Stdlib-only, 57 offline tests. |

## Layout

```
skills/
└── <skill-name>/
    ├── SKILL.md            # frontmatter (name, description) + usage reference
    └── scripts/            # optional helper scripts the skill drives
        ├── <skill>.py
        └── test_<skill>.py # offline tests next to the script
```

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

## Conventions

- **Scripts are stdlib-only** where practical, so they run anywhere with no install
  step. If a skill needs dependencies, document them in its `SKILL.md`.
- **Offline tests** live next to each script and stub I/O (no network, tempdirs for
  the filesystem). Run them before and after every change.
- **`--json` output** on anything that reports data, so the model can parse a
  contract rather than scrape a table.

## License

[MIT](LICENSE)
