---
name: _template
description: Copy this folder to start a new software-development skill. Rename it and rewrite this description to say exactly when Claude should use the skill.
---

# Skill template

Use this as the starting point for a new skill in this repo. Duplicate the
`_template/` folder, rename it to your skill's kebab-case name, and edit the
frontmatter `name` (must match the folder) and `description` (one line — this is
what Claude reads to decide *when* to reach for the skill).

## When to use

Describe the concrete triggers, e.g.:

- "Do X to the current repo" → run `scripts/example.py do-x`
- "Report Y for this project" → run `scripts/example.py report --json`

## Commands

```bash
SCRIPT="$CLAUDE_PLUGIN_ROOT/scripts/example.py"   # or a relative ./scripts path
python3 "$SCRIPT" --help
```

Document each subcommand: what it does, its flags, and its output. Anything that
reports data should support `--json` so Claude parses a stable contract instead of
scraping the human table.

## Conventions this repo follows

- **Stdlib-only** scripts where practical (no install step). List any deps here.
- **Offline tests** next to the script (`scripts/test_example.py`) — stub network,
  subprocess, and filesystem (tempdirs). Run before and after every change.
- **Never print secrets**; use a user-facing error class whose messages are safe.

## Verification

```bash
python3 scripts/test_example.py
```

Delete this file's guidance and replace it with your skill's real reference once
you've copied the template.
