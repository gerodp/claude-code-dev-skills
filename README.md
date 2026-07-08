# claude-code-dev-skills

A collection of [Claude Code](https://claude.com/claude-code) **Agent Skills** for
software development — self-contained tools Claude can discover and drive from the
terminal.

Each skill is a folder with a `SKILL.md` (frontmatter + agent-facing instructions)
and, optionally, supporting `scripts/`. Claude reads a skill's short description up
front and loads the full instructions only when the task calls for it.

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

Symlink (or copy) a skill into your personal skills directory so Claude Code picks
it up:

```bash
# Personal skills live under ~/.claude/skills/<name>/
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
