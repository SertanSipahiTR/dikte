# Dikte on Windows

Press `Ctrl+J`, talk, press again: what you said is transcribed, cleaned up
and pasted where your cursor is.

## Installing

`Dikte-<version>-x64-setup.exe` installs for your account alone, so no
administrator is asked for, and puts down a Start Menu entry, a
`dikte-sertansipahitr` command for any terminal and, unless you untick it, a start at
sign-in. It also adds the short `dikte` command if that name is unused or
already belongs to this installation. It
carries its own ffmpeg, so nothing else has to be installed. It is signed with
a release certificate before public distribution. A locally built unsigned
copy may trigger SmartScreen or endpoint protection; use it only for local
testing. Add/Remove Programs uninstalls it and leaves your settings and
dictations alone. An update asks a running Dikte to quit first, keeping a
recording in progress, and stops without changing anything if it does not.
This fork installs under `Dikte-sertansipahitr`, so it does not
overwrite an upstream installation's autostart or command, while both
intentionally share the existing Dikte settings and data directories during
migration. On uninstall, only launchers still owned by this fork are removed.

From a checkout instead, with Python 3.11+ and ffmpeg on the PATH
(`winget install Gyan.FFmpeg`):

```powershell
pip install -r requirements.txt
python dikte.py                            # run it
python build_windows.py --no-build --shortcut   # a Start Menu entry for an existing EXE
```

## Building the setup

```powershell
winget install JRSoftware.InnoSetup
python -m pip install --require-hashes -r requirements-windows-build.lock
python build_windows.py --setup            # dist\Dikte-<version>-x64-setup.exe
```

`build_windows.py` draws the icon, builds two executables with PyInstaller
(`Dikte.exe`, windowed, and `dikte-cli.exe`, with a console, for the `dikte`
command), checks that the two really are two, downloads a pinned ffmpeg
9.0.2 essentials archive and checks its published checksum, and hands the
result to Inno Setup with `dikte.iss`. Without `--setup` it stops at
`dist\Dikte`, which runs as it is. The build is refused if either the CLI or a
minimal Qt window cannot start. `dist\Dikte\build-manifest.json` records the
source commit, dirty-tree state and SHA-256 of every shipped file. A release
candidate must be built from a clean tagged commit and its executables and
setup must be Authenticode-signed before publication.

## First run

1. The tray icon appears and the main window opens; on a first run, with
   nothing able to transcribe yet, the Settings window opens beside it.
2. Under **API and models**, download a local whisper model (the whisper.cpp
   Windows build is fetched for you) or enter a key for one of the hosted
   providers.
3. The shortcuts default to `Ctrl+J` and `Ctrl+Alt+J` and are changed under
   Shortcuts. While Dikte runs, Windows' own hotkey service listens for them:
   nothing to install and no permission to grant.

## What is different from Linux

Settings → General offers **Start in the tray when I log in** and recording
audio cues. Both are off by default. The tray option applies only to sign-in
startup; launching the Start Menu shortcut always opens the home window.
Whether Windows starts Dikte at sign-in is a separate installer choice.

History can retry a failed dictation from its saved recording and copy the
result. File transcription can label speakers on supported models and keeps
completed chunks if a later chunk fails. Under API and models, a model folder
can be selected for downloads and new runs; existing models are not moved.

- **Meetings record the speakers themselves** through WASAPI loopback, so the
  far side of a call is on the right channel and the microphone on the left.
- **Teams meetings are noticed** while the Teams desktop app is running, by
  reading its window through Windows' UI Automation: read-only, nothing is
  clicked or changed. A card asks whether to record. Recording needs the
  microphone permission (Settings → Privacy → Microphone). Classic Outlook, if
  it is already open, names the meeting from its calendar; Dikte never starts
  it, and without it the meeting is named from the Teams window.
- **The shortcut is swallowed**: while Dikte holds `Ctrl+J`, the focused
  application does not see it, unlike the Linux listener, which shares the key.
- **A speech server of your own**: pick "Custom server" under Settings →
  Speech to text, then fill in the server address (ending in `/v1`), its key
  and the model. The address has to be `https://`; a plain `http://` address
  on the local network is refused, since the key and the audio would cross it
  unencrypted (only `http://127.0.0.1`, `[::1]` and `localhost` are allowed).
  A long recording goes to it in four-minute pieces, whatever the model
  and whatever the address: through a Cloudflare Tunnel, Cloudflare stops
  waiting for an answer after 100 seconds, and a tunnel's near end can
  listen on this machine too.
- **Meetings and files elsewhere**: "Meetings and files" under Settings →
  Speech to text sends meetings and audio files to another provider than
  dictation, for example dictation on your own server and meetings on
  ElevenLabs. Its key goes in the keys list as usual; the model box under it
  is that provider's own model.
- **Asking about the selected text** is Windows-only. Switch it on and pick a
  key under Settings → Agent → Selected text, select some text anywhere, press
  the key and say what to do with it. The selection is read by pressing
  `Ctrl+Insert` in that window, with the clipboard saved first and put back
  after with every format it held, so copied cells, formatted text, pictures
  and files paste as they did. A password a password manager marked private,
  or something that cannot be copied out of the clipboard, is left alone, and
  then no selection is read. The
  answer opens in its own window and is pasted over the selection only when you
  press Apply. Windows' clipboard history (`Win+V`) may keep the selection,
  since the copy is the other application's own.
- No external tools for the clipboard or the key press: both go straight
  through the Windows API.
- Settings live under `%APPDATA%\Dikte`; models, history, meetings and
  recordings under `%LOCALAPPDATA%\Dikte`. An earlier Dikte's
  `~\.config\dikte` and `~\.local\share\dikte` are moved there the first time
  this one starts.
- A local whisper is the x64 build on every machine; on Windows on ARM it runs
  emulated, slow but the only local option whisper.cpp publishes.
