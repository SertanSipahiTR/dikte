#!/usr/bin/env bash
# Dikte uninstaller: takes back what install.sh put down, and nothing else
# unless asked. Your settings and your dictations survive a plain run; --purge
# is the word that deletes them.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$(command -v python3 || true)"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/applications"
AUTOSTART_DIR="$HOME/.config/autostart"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/dikte"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/dikte"

PURGE=0
ASSUME_YES=0

say()  { printf '  %s\n' "$1"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1"; }
gone() { printf '  \033[90m·\033[0m %s\n' "$1"; }
# "1 dictation", "3 dictations": how many is the point of printing it at all.
count() {
  if (( $1 == 1 )); then printf '%s %s' "$1" "$2"; else printf '%s %s' "$1" "$3"; fi
}

usage() {
  cat <<EOF
Usage: ./uninstall.sh [--purge] [--yes]

  --purge   also delete the settings ($CONFIG_DIR)
            and the dictations, meetings and recordings ($DATA_DIR)
  --yes     do not ask before deleting those

Without --purge nothing you have written is touched, and the source directory
is left alone either way.
EOF
}

for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    --yes|-y) ASSUME_YES=1 ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'uninstall.sh: unknown option: %s\n' "$arg" >&2; usage >&2; exit 2 ;;
  esac
done

# A symlink whose target is gone is still a file to remove, hence -L.
remove() {
  if [[ -e "$1" || -L "$1" ]]; then
    rm -f "$1"
    ok "Removed $1"
  else
    gone "Was not there: $1"
  fi
}

echo
echo "Uninstalling Dikte"
echo "──────────────────"

# 1. Global shortcuts ------------------------------------------------------
# Handed to Dikte while it can still run, because it is the half that knows
# whether they went into KDE's kglobalshortcutsrc or GNOME's gsettings.
if [[ -n "$PY" ]] && python3 -c 'import PyQt6.QtWidgets' 2>/dev/null; then
  for which in toggle cancel ask meeting pause; do
    "$PY" "$DIR/dikte.py" shortcut remove "$which" >/dev/null 2>&1 || true
  done
  ok "Global shortcuts unregistered"
  say "KWin reads that file at startup, so the keys are free after your next login."
else
  warn "PyQt6 is missing, so the shortcuts were left registered."
  say  "Remove them in your desktop's shortcut settings."
fi

# 2. Running instances -----------------------------------------------------
# The IPC socket is shared by Dikte checkouts. A generic `pgrep dikte.py`
# cannot prove which checkout owns it, and sending `quit` could stop upstream.
# A running window can be closed from its own tray menu after uninstall.
say "If this checkout is running, close it from its tray menu."

# 3. Launchers -------------------------------------------------------------
# Only a symlink to this checkout belongs to this uninstaller. A foreign or
# broken symlink to another checkout must survive.
remove_owned_command() {
  local path="$BIN_DIR/$1"
  if [[ -L "$path" && "$(readlink "$path")" == "$DIR/dikte.py" ]]; then
    remove "$path"
  elif [[ -e "$path" || -L "$path" ]]; then
    warn "$path is not our symlink, leaving it alone"
  else
    gone "Was not there: $path"
  fi
}
remove_owned_command dikte-sertansipahitr
remove_owned_command dikte
owns_desktop() {
  local file="$1" line
  [[ -f "$file" && ! -L "$file" ]] || return 1
  grep -Fqx "X-Dikte-Source=$DIR" "$file" && return 0
  if grep -Fqx "X-Dikte-Owner=io.github.sertansipahitr.dikte" "$file" \
     && grep -Fqx "X-Dikte-Source=$DIR" "$file"; then
    return 0
  fi
  # Legacy entries had no marker. Only an Exec line naming this checkout is
  # enough to establish ownership; comments and labels are not.
  while IFS= read -r line; do
    if [[ "$line" == Exec=* && "$line" == *"$DIR/dikte.py"* ]]; then
      return 0
    fi
  done < "$file"
  return 1
}
remove_owned_desktop() {
  if owns_desktop "$1"; then
    remove "$1"
  elif [[ -e "$1" || -L "$1" ]]; then
    warn "Foreign launcher at $1 preserved"
  else
    gone "Was not there: $1"
  fi
}
remove_owned_desktop "$APP_DIR/io.github.sertansipahitr.dikte.desktop"
remove_owned_desktop "$AUTOSTART_DIR/io.github.sertansipahitr.dikte.desktop"
remove_owned_desktop "$APP_DIR/dikte.desktop"
remove_owned_desktop "$AUTOSTART_DIR/dikte.desktop"
# Removing the shortcut takes its desktop file with it, but an install from
# before this script existed may have left one behind on a desktop that never
# used them.
for id in dikte-toggle dikte-cancel dikte-ask dikte-meeting dikte-pause \
          io.github.sertansipahitr.dikte-toggle io.github.sertansipahitr.dikte-cancel \
          io.github.sertansipahitr.dikte-ask io.github.sertansipahitr.dikte-meeting \
          io.github.sertansipahitr.dikte-pause; do
  if [[ -e "$APP_DIR/$id.desktop" || -L "$APP_DIR/$id.desktop" ]]; then
    remove_owned_desktop "$APP_DIR/$id.desktop"
  fi
done

# 4. Settings and dictations -----------------------------------------------
echo
if ((PURGE)); then
  warn "--purge also deletes:"
  if [[ -f "$CONFIG_DIR/config.json" ]]; then
    say "$CONFIG_DIR/config.json  (your API keys and every setting)"
  fi
  # Removed by the same rm -rf as the directory they sit in; listed so the
  # keys are not thought to survive a purge inside one of them.
  for extra in config.json.bak config.json.corrupt; do
    if [[ -f "$CONFIG_DIR/$extra" ]]; then
      say "$CONFIG_DIR/$extra"
    fi
  done
  if [[ -f "$DATA_DIR/history.jsonl" ]]; then
    # grep -c rather than wc -l: a last line with no newline is still a dictation.
    say "$DATA_DIR/history.jsonl  ($(count "$(grep -c '' "$DATA_DIR/history.jsonl" 2>/dev/null || echo 0)" dictation dictations))"
  fi
  if [[ -d "$DATA_DIR/meetings" ]]; then
    say "$DATA_DIR/meetings  ($(count "$(find "$DATA_DIR/meetings" -name '*.md' | wc -l)" meeting meetings))"
  fi
  if [[ -d "$DATA_DIR/recordings" ]]; then
    say "$DATA_DIR/recordings  ($(du -sh "$DATA_DIR/recordings" | cut -f1) of audio)"
  fi

  if ((!ASSUME_YES)); then
    if [[ -t 0 ]]; then
      printf '  Type yes to delete them: '
      read -r reply
      [[ "$reply" == "yes" ]] || { PURGE=0; say "Kept."; }
    else
      PURGE=0
      warn "Not a terminal, so nothing was deleted. Pass --yes if you meant it."
    fi
  fi
fi

if ((PURGE)); then
  rm -rf "$CONFIG_DIR" "$DATA_DIR"
  ok "Settings and dictations deleted"
else
  say "Settings kept:     $CONFIG_DIR"
  say "Dictations kept:   $DATA_DIR"
  say "Delete them too with:  ./uninstall.sh --purge"
fi

echo
ok "Done."
say "The source directory is untouched: $DIR"
echo
