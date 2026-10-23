#!/usr/bin/env bash
# Dikte installer: dependency check, launchers, global shortcuts.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$(command -v python3)"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/applications"
AUTOSTART_DIR="$HOME/.config/autostart"
SHORTCUT="${1:-Ctrl+Space}"
# Without the colon, so that a second argument given as "" stays empty. That is
# how update.sh says "this one was turned off", as against not saying anything.
CANCEL_SHORTCUT="${2-Ctrl+Alt+Space}"

say()  { printf '  %s\n' "$1"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1"; }

echo
echo "Installing Dikte"
echo "────────────────"

# 1. Dependencies ----------------------------------------------------------
missing=()
# ffmpeg records meetings from PulseAudio and pactl discovers the monitor
# source. Dictation can use parec or pw-record, but that alone is not a
# successful meeting installation.
audio_cmds=(ffmpeg pactl)
if command -v parec >/dev/null || command -v pw-record >/dev/null; then
  :
else
  missing+=("pulseaudio-utils-or-pipewire-audio")
fi
if [[ "${XDG_SESSION_TYPE:-}" == "x11" || ( -n "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ) ]]; then
  USE_X11=1
  desktop_cmds=(xclip xdotool)
else
  USE_X11=0
  desktop_cmds=(wl-copy wl-paste ydotool)
fi
for cmd in "${audio_cmds[@]}" "${desktop_cmds[@]}"; do
  command -v "$cmd" >/dev/null || missing+=("$cmd")
done
python3 -c 'import PyQt6.QtWidgets' 2>/dev/null || missing+=("python-pyqt6")

if ((${#missing[@]})); then
  warn "Missing: ${missing[*]}"
  say  "Ubuntu X11:    sudo apt install pulseaudio-utils xclip xdotool ffmpeg"
  say  "Arch Wayland:  sudo pacman -S --needed pipewire-audio libpulse wl-clipboard ydotool ffmpeg python-pyqt6"
  echo
else
  ok "All dependencies present"
fi

# 2. ydotoold --------------------------------------------------------------
if (( ! USE_X11 )) && command -v ydotool >/dev/null; then
  if systemctl --user is-active --quiet ydotool 2>/dev/null \
     || systemctl --user is-active --quiet ydotoold 2>/dev/null; then
    ok "ydotoold is running (auto-paste ready)"
  else
    warn "ydotoold is not running, auto-paste will not work"
    say  "systemctl --user enable --now ydotool"
  fi
fi

# 3. Launchers -------------------------------------------------------------
mkdir -p "$BIN_DIR" "$APP_DIR" "$AUTOSTART_DIR"
# An existing same-name launcher may belong to upstream or another install.
# Preserve it. To replace one intentionally, move it aside yourself and rerun
# this script; there is no automatic overwrite or backup to lose on uninstall.
install_command() {
  local path="$BIN_DIR/$1"
  if [[ ! -e "$path" && ! -L "$path" ]]; then
    ln -s "$DIR/dikte.py" "$path"
  elif [[ -L "$path" && "$(readlink "$path")" == "$DIR/dikte.py" ]]; then
    :
  else
    warn "Foreign command at $path preserved; move it aside to replace intentionally"
  fi
}
install_command dikte-sertansipahitr
install_command dikte
chmod +x "$DIR/dikte.py"
if [[ -L "$BIN_DIR/dikte-sertansipahitr" && "$(readlink "$BIN_DIR/dikte-sertansipahitr")" == "$DIR/dikte.py" ]]; then
  ok "Command installed: $BIN_DIR/dikte-sertansipahitr"
fi
if [[ -L "$BIN_DIR/dikte" && "$(readlink "$BIN_DIR/dikte")" == "$DIR/dikte.py" ]]; then
  ok "Short command installed: $BIN_DIR/dikte"
  start_command=dikte
elif [[ -L "$BIN_DIR/dikte-sertansipahitr" && "$(readlink "$BIN_DIR/dikte-sertansipahitr")" == "$DIR/dikte.py" ]]; then
  start_command=dikte-sertansipahitr
else
  start_command="\"$PY\" \"$DIR/dikte.py\""
fi
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) warn "$BIN_DIR is not on your PATH. For fish: fish_add_path $BIN_DIR" ;;
esac

owns_desktop() {
  [[ -f "$1" && ! -L "$1" ]] || return 1
  grep -Fqx "X-Dikte-Source=$DIR" "$1" \
    || grep -Fqx "Exec=\"$PY\" \"$DIR/dikte.py\"" "$1"
}

write_desktop() {
  local destination="$1" kind="$2"
  if [[ -L "$destination" ]]; then
    warn "Foreign launcher at $destination preserved; move it aside to replace intentionally"
    return
  fi
  if [[ -e "$destination" && ! -f "$destination" ]]; then
    warn "Foreign launcher at $destination preserved; move it aside to replace intentionally"
    return
  fi
  if [[ -f "$destination" ]] && ! owns_desktop "$destination"; then
    warn "Foreign launcher at $destination preserved; move it aside to replace intentionally"
    return
  fi
  if [[ "$kind" == menu ]]; then
    cat > "$destination" <<EOF
[Desktop Entry]
Type=Application
Name=Dikte (sertansipahitr)
Comment=Voice dictation: record, transcribe, clean up, paste
Exec="$PY" "$DIR/dikte.py"
Icon=audio-input-microphone
Categories=Utility;AudioVideo;
StartupNotify=false
X-Dikte-Source=$DIR
EOF
    ok "Application menu entry added"
  else
    cat > "$destination" <<EOF
[Desktop Entry]
Type=Application
Name=Dikte (sertansipahitr)
Exec="$PY" "$DIR/dikte.py"
Icon=audio-input-microphone
X-GNOME-Autostart-enabled=true
StartupNotify=false
X-Dikte-Source=$DIR
EOF
    ok "Will start automatically on login"
  fi
}

MENU_LAUNCHER="$APP_DIR/io.github.sertansipahitr.dikte.desktop"
AUTOSTART_LAUNCHER="$AUTOSTART_DIR/io.github.sertansipahitr.dikte.desktop"
write_desktop "$MENU_LAUNCHER" menu
write_desktop "$AUTOSTART_LAUNCHER" autostart
# Migrate this checkout's old generic entries only after its namespaced
# replacement exists. An upstream entry at the old name remains untouched.
if owns_desktop "$MENU_LAUNCHER" && owns_desktop "$APP_DIR/dikte.desktop"; then
  rm -f "$APP_DIR/dikte.desktop"
fi
if owns_desktop "$AUTOSTART_LAUNCHER" && owns_desktop "$AUTOSTART_DIR/dikte.desktop"; then
  rm -f "$AUTOSTART_DIR/dikte.desktop"
fi

# 4. Global shortcuts ------------------------------------------------------
# Two of them: one to start and stop, one to throw the recording away. The
# second is worth a key of its own because stopping is the step there is no
# taking back, being what sends the audio off to be transcribed.
#
# Dikte registers them rather than this script writing the files itself: it
# knows which desktop it is on, and it stores the combination in the settings
# as well, which is where the built-in listener reads it from. A key written
# to only one of the two places is a key that half works.
if [[ "$SHORTCUT" == "$CANCEL_SHORTCUT" ]]; then
  warn "Both arguments are $SHORTCUT, so the discard key was left out."
  say  "Pass two different combinations, or set it in Settings → Shortcuts."
  CANCEL_SHORTCUT=""
fi

register() {   # which  combination  label
  if out="$("$PY" "$DIR/dikte.py" shortcut install "$1" --combo "$2" 2>&1)"; then
    ok "$3: $2"
  else
    # One line: the rest of what it has to say about KWin is printed below.
    warn "${out%%$'\n'*}"
  fi
}

if python3 -c 'import PyQt6.QtWidgets' 2>/dev/null; then
  register toggle "$SHORTCUT" "Start and stop"
  if [[ -n "$CANCEL_SHORTCUT" ]]; then
    register cancel "$CANCEL_SHORTCUT" "Discard the recording"
  fi
  if [[ "${XDG_CURRENT_DESKTOP:-}" != *[Gg][Nn][Oo][Mm][Ee]* ]]; then
    warn "KWin only reads these at startup, so they go live after your next"
    say  "login. Until then open Settings → Shortcuts and turn on the"
    say  "built-in listener to use them right away."
  fi
else
  warn "PyQt6 is missing, so no shortcut was registered. Install it, then run:"
  say  "dikte-sertansipahitr shortcut install toggle --combo '$SHORTCUT'"
fi

echo
ok "Done. Start it with:  $start_command"
say "The settings window opens on first run: download a speech model, or add"
say "an OpenAI or OpenRouter key instead."
echo
