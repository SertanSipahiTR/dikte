# Dikte on Windows

Press `Ctrl+J`, talk, press again: what you said is transcribed, cleaned up
and pasted where your cursor is.

## Installing

`Dikte-<version>-x64-setup.exe` installs for your account alone, so no
administrator is asked for, and puts down a Start Menu entry, a `dikte`
command for any terminal and, unless you untick it, a start at sign-in. It
carries its own ffmpeg, so nothing else has to be installed. It is signed with
a release certificate before public distribution. A locally built unsigned
copy may trigger SmartScreen or endpoint protection; use it only for local
testing. Add/Remove Programs uninstalls it and leaves your settings and
dictations alone. This fork installs under `Dikte-sertansipahitr`, so it does not
overwrite an upstream installation, while both intentionally share the
existing Dikte settings and data directories during migration.

From a checkout instead, with Python 3.11+ and ffmpeg on the PATH
(`winget install Gyan.FFmpeg`):

```powershell
pip install -r requirements.txt
python dikte.py                            # run it
python build_windows.py --no-build --shortcut   # or a Start Menu entry for the checkout
```

## Building the setup

```powershell
winget install JRSoftware.InnoSetup
pip install -r requirements.txt -r requirements-build.txt
python build_windows.py --setup            # dist\Dikte-<version>-x64-setup.exe
```

`build_windows.py` draws the icon, builds two executables with PyInstaller
(`Dikte.exe`, windowed, and `dikte-cli.exe`, with a console, for the `dikte`
command), checks that the two really are two, downloads a pinned ffmpeg
release and checks it against the checksum in the script, and hands the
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

- **Meetings record the speakers themselves** through WASAPI loopback, so the
  far side of a call is on the right channel and the microphone on the left.
- **The shortcut is swallowed**: while Dikte holds `Ctrl+J`, the focused
  application does not see it, unlike the Linux listener, which shares the key.
- No external tools for the clipboard or the key press: both go straight
  through the Windows API.
- Settings live under `%APPDATA%\Dikte`; models, history, meetings and
  recordings under `%LOCALAPPDATA%\Dikte`. An earlier Dikte's
  `~\.config\dikte` and `~\.local\share\dikte` are moved there the first time
  this one starts.
- A local whisper is the x64 build on every machine; on Windows on ARM it runs
  emulated, slow but the only local option whisper.cpp publishes.
