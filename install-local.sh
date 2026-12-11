#!/usr/bin/env bash
#
# install-local.sh — symlink each skill in this repo into your personal Claude
# Code skills directory (~/.claude/skills), so edits here are live immediately.
# Plugins under plugins/ that carry a SKILL.md are linked too: Claude Code loads
# them from the skills directory as plugins (<name>@skills-dir).
#
# Usage:
#   ./install-local.sh                 # install every skill (skips _template)
#   ./install-local.sh analyze-claude-sessions   # install only named skill(s)
#   ./install-local.sh --force         # replace existing symlinks (never real dirs)
#   ./install-local.sh --uninstall     # remove symlinks that point back into this repo
#   ./install-local.sh --list          # show what would be installed, do nothing
#
# A skill folder that already exists in ~/.claude/skills as a REAL directory is
# never touched (so a hand-authored skill of the same name is safe). An existing
# symlink is left alone unless --force is given; if it points somewhere else you
# get a warning.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILLS_SRC="$REPO_DIR/skills"
PLUGINS_SRC="$REPO_DIR/plugins"
SKILLS_DST="${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}"

FORCE=0
UNINSTALL=0
LIST=0
NAMES=()

for arg in "$@"; do
  case "$arg" in
    --force)     FORCE=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --list)      LIST=1 ;;
    -h|--help)
      sed -n '2,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    -*)
      echo "unknown flag: $arg" >&2; exit 2 ;;
    *)           NAMES+=("$arg") ;;
  esac
done

if [ ! -d "$SKILLS_SRC" ]; then
  echo "error: no skills/ directory found at $SKILLS_SRC" >&2
  exit 1
fi

# Where a name lives: skills/<name>, else plugins/<name>.
src_of() {
  if [ ! -d "$SKILLS_SRC/$1" ] && [ -d "$PLUGINS_SRC/$1" ]; then
    echo "$PLUGINS_SRC/$1"
  else
    echo "$SKILLS_SRC/$1"
  fi
}

# Collect the skill names to act on: explicit args, else every folder with a
# SKILL.md, excluding templates (names starting with '_').
declare -a SKILLS=()
if [ "${#NAMES[@]}" -gt 0 ]; then
  SKILLS=("${NAMES[@]}")
else
  for dir in "$SKILLS_SRC"/*/ "$PLUGINS_SRC"/*/; do
    [ -d "$dir" ] || continue  # no plugins/: the pattern stays unexpanded
    name="$(basename "$dir")"
    case "$name" in _*) continue ;; esac
    [ -f "$dir/SKILL.md" ] && SKILLS+=("$name")
  done
fi

if [ "${#SKILLS[@]}" -eq 0 ]; then
  echo "No skills to install."
  exit 0
fi

installed=0 skipped=0 removed=0 warned=0

for name in "${SKILLS[@]}"; do
  src="$(src_of "$name")"
  dst="$SKILLS_DST/$name"

  if [ ! -d "$src" ] || [ ! -f "$src/SKILL.md" ]; then
    echo "  ! skip $name — not a skill folder (missing SKILL.md)"
    warned=$((warned + 1))
    continue
  fi

  if [ "$LIST" -eq 1 ]; then
    echo "  • $name  ->  $dst"
    continue
  fi

  if [ "$UNINSTALL" -eq 1 ]; then
    if [ -L "$dst" ] && [ "$(readlink "$dst")" = "$src" ]; then
      rm "$dst"; echo "  - removed $name"; removed=$((removed + 1))
    else
      skipped=$((skipped + 1))
    fi
    continue
  fi

  # Install.
  if [ -L "$dst" ]; then
    target="$(readlink "$dst")"
    if [ "$target" = "$src" ]; then
      echo "  = $name already linked"; skipped=$((skipped + 1)); continue
    fi
    if [ "$FORCE" -eq 1 ]; then
      rm "$dst"
    else
      echo "  ! skip $name — symlink points elsewhere ($target); use --force"
      warned=$((warned + 1)); continue
    fi
  elif [ -e "$dst" ]; then
    echo "  ! skip $name — a real file/dir already exists at $dst (not clobbering)"
    warned=$((warned + 1)); continue
  fi

  mkdir -p "$SKILLS_DST"
  ln -s "$src" "$dst"
  echo "  + linked $name"
  installed=$((installed + 1))
done

if [ "$LIST" -eq 1 ]; then
  exit 0
fi

echo
if [ "$UNINSTALL" -eq 1 ]; then
  echo "Done. $removed removed, $skipped left in place."
else
  echo "Done. $installed linked, $skipped already present, $warned skipped."
  echo "Skills dir: $SKILLS_DST"
  echo "In Claude Code, run /skills to confirm, then just ask for a session report."
fi
