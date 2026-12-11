# Dikte

> This is a fork of [yusufipk/dikte](https://github.com/yusufipk/dikte).
> Dikte was created by Yusuf İpek; this fork builds on his work, mainly for
> Windows 11, and stays under the same GPL-3.0 license. Thank you, Yusuf.

Press `Ctrl+Space`, talk, press again. The recording is transcribed on this
machine by default, a model cleans it up (dropping the *uh*s, the restarts, the
missing punctuation), and the result lands in your clipboard and is pasted into
whatever window you were typing in.

Built for KDE Plasma 6 on Wayland, and runs on Windows 11. No dependencies
beyond system packages: the Python standard library and PyQt6, plus
`soundcard` and `numpy` on Windows for recording the speakers in a meeting.

*[Türkçe README](README.tr.md)*

## What this fork adds: Teams meetings, recorded by themselves

The biggest difference from the original is on Windows: join a Microsoft
Teams meeting and Dikte records it and writes the minutes, without a bot in
the call or any IT permission.

- **It notices the meeting.** While the Teams desktop app runs, Dikte reads
  its window through Windows' UI Automation: read-only, nothing is clicked or
  changed. At Teams' join screen a small card asks whether to record. Under
  Settings → Meeting it can be *Ask*, *Start automatically* or *Off*; a call,
  as opposed to a meeting, is always asked about.
- **Both sides are recorded.** Your microphone goes on one channel, and the
  far side on the other, taken from the speakers through WASAPI loopback. The
  original Windows build cannot record the far side at all.
- **Only what should be in it.** Moments you are muted in Teams stay out of
  the recording. A headset that drops out mid-meeting does not stop it: the
  Windows default device stands in, and the gap is marked in the minutes.
- **It stops when the meeting ends**, after a short grace period, so a brief
  microphone blip does not cut it.
- **The meeting has a name.** If classic Outlook is already open, the meeting
  is named from your calendar, and its participants help the transcription
  spell names right. Otherwise the name comes from the Teams window.
- **Minutes, not just a transcript.** The recording is transcribed, the
  speakers are told apart, and the minutes are written for you; they can be
  opened as an Outlook mail draft. Back-to-back meetings are fine: the next
  one records while the previous one is written up.

See [README.windows.md](README.windows.md) for installing on Windows.

<p align="center">
  <img src="docs/settings-general.webp" width="820" alt="Dikte settings, General tab">
</p>

|  |  |
|---|---|
| <img src="docs/settings-api.webp" width="410" alt="API and models"> | <img src="docs/settings-cleanup.webp" width="410" alt="Cleanup rules"> |
| <img src="docs/settings-agent.webp" width="410" alt="Agent"> | <img src="docs/settings-meeting.webp" width="410" alt="Meeting"> |
| <img src="docs/settings-audio-file.webp" width="410" alt="Audio file"> | <img src="docs/settings-shortcuts.webp" width="410" alt="Shortcuts"> |

## Install

```sh
sudo pacman -S --needed pipewire-audio wl-clipboard ydotool ffmpeg python-pyqt6
systemctl --user enable --now ydotool     # needed for auto-paste

./install.sh                 # or:  ./install.sh "Meta+Space" "Meta+Shift+Space"
  dikte-sertansipahitr                # the main window opens; settings too, on first run
```

On Ubuntu/GNOME X11, recording uses PulseAudio and clipboard/paste use the X11
tools instead:

```sh
sudo apt install pulseaudio-utils xclip xdotool ffmpeg
```

On Windows, take the setup from the releases, which carries its own ffmpeg,
or put [ffmpeg](https://ffmpeg.org/) on the PATH and run the checkout:

```powershell
pip install -r requirements.txt
python dikte.py                       # or build the setup (needs Inno Setup):
python -m pip install --require-hashes -r requirements-windows-build.lock  # Python 3.11 x64 build
python build_windows.py --setup       # dist\Dikte-<version>-x64-setup.exe
```

[README.windows.md](README.windows.md) has the rest.

The shortcuts are `Ctrl+J` and `Ctrl+Alt+J` there, registered with the
operating system when Dikte starts, so nothing below about logging out
applies; the clipboard and the paste key are the operating system's own, and
a meeting records the speakers themselves. The settings live under
`%APPDATA%\Dikte`, and the models, the history, the meetings and the
recordings under `%LOCALAPPDATA%\Dikte`, readable by your account alone; an
earlier Dikte's `~\.config\dikte` and `~\.local\share\dikte` are moved
there the first time this one starts.

`install.sh` adds the `dikte-sertansipahitr` command, a menu entry, an autostart entry and the
two global shortcuts, whose keys are its two arguments. `./update.sh` pulls and
puts all of that back, keeping the keys you chose; `./uninstall.sh` takes it away
again and leaves your settings and dictations alone unless you pass `--purge`.
It also adds the short `dikte` command when that name is free. Existing
launchers for another checkout or application are preserved. Move one aside
yourself before installing if you deliberately want to replace it.
On a fork branch without tracking, choose the release channel explicitly:

```sh
DIKTE_UPDATE_REMOTE=fork DIKTE_UPDATE_BRANCH=release ./update.sh
```

Both variables are required together. The updater fetches and fast-forwards to
that exact remote branch; it never merges the upstream project implicitly.

Speech to text and cleanup each pick a provider in the settings window. Speech
to text runs here by default, on a model of your own; cleanup defaults to
OpenRouter (`google/gemini-3.5-flash-lite`), so the transcript text leaves the
machine whenever an OpenRouter key is set, and llama.cpp here is the option
that keeps it in. Speech to text can instead run on **OpenAI**, **Groq** or
**OpenRouter** (`gpt-4o-transcribe`), on **Google AI Studio**, or on
**ElevenLabs** Scribe, the one with Turkish and timestamps both; cleanup on
Claude Code, Codex or Antigravity when one is installed, on Google AI Studio with the
Google key speech to text already uses, or on Z.ai, on the OpenAI-compatible
endpoint a GLM coding plan key opens. The keys fall back to `OPENAI_API_KEY`,
`GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GOOGLE_API_KEY`, `ELEVENLABS_API_KEY`
and `ZAI_API_KEY`, and are stored in `~/.config/dikte/config.json`
(`%APPDATA%\Dikte\config.json` on Windows), mode 600. Beside it in the same directory a
`config.json.bak` holds the previous save — a key you removed or replaced is
left out of it — and a `config.json.corrupt` the last settings that could not
be read. Cleanup can be switched off, in which
case the raw transcript is pasted, and a thinking model's effort can be set next
to it.

## Using it

| What | How |
| --- | --- |
| Start / stop recording | `Ctrl+Space` (`Ctrl+J` on Windows), the window's microphone, or click the tray icon |
| Discard the recording | `Ctrl+Alt+Space` (`Ctrl+Alt+J` on Windows), tray menu, or `dikte cancel` |
| Pause and resume | a shortcut of your choosing under Settings → Shortcuts, tray menu, or `dikte pause` |
| Speak a command to an agent | Tray menu → *Ask Claude*, the window's Assistant tab, or `dikte ask` |
| Start / end a meeting | Tray menu → *Record a meeting*, the window's Meeting tab, or `dikte meeting` |
| Read what was dictated | the window's *Latest text* card, or the History tab |
| Pick a theme | Settings → General → Theme (the window and the indicator follow it) |
| Settings | Tray menu → *Settings*, or `dikte settings` |
| Reload after an update | Tray menu → *Restart*, or `dikte restart` |
| Quit | Tray menu → *Quit*, or `dikte quit` |
| Watch what it is doing | the window shows it; `dikte subscribe`, one JSON line per event |

The main window opens with the application and is the face of it: the modes
across the top (Dictation, File, Meeting, Assistant), a large microphone, and
the last thing dictated in a card of its own. Closing it leaves Dikte in the
tray; the tray's *Home window* entry brings it back.

An indicator in the screen corner shows a red dot, a live waveform and the
elapsed time, then the stage it is on. It never takes focus. The next dictation
can be spoken while the last is still being cleaned up: it waits its turn, and
each is finished, pasted and reported in the order it was spoken. The start is
refused only for the moment the previous recording is still being finished.
A dictation and a command to the agent do wait on each other for the microphone,
which is one device, but for nothing else: each has its own indicator, and the
second one stacks above the first while both are up.

Everything the settings window holds has a verb of its own too, so a script or
an agent can work the whole thing: `dikte record --seconds 8` says back what was
said, `dikte transcribe talk.mp4 --srt` writes subtitles, and the settings, the
history and the meetings are there beside them. `dikte --help` lists them, they
all take `--json`, and only the ones needing the microphone need the application
running.

## What it does

- **Speech to text runs on this machine by default.** On whisper.cpp, nothing
  installed beforehand: the settings window fetches the program and the model,
  verifies the sha256 and refuses a download published without one, then keeps
  a server alive while you dictate. The build it downloads runs on the
  processor; a whisper.cpp of your own built for CUDA, ROCm or Vulkan
  reaches the graphics card. Cleanup, though, defaults to
  OpenRouter: the transcript text leaves the machine when its key is set. On
  llama.cpp here, fetched and verified the same way, there is no key, no
  account and nothing leaving the machine.
- **Silence never reaches the API.** Handed near-silence, a transcription model
  invents a sentence instead of returning nothing ("Thanks for watching", or in
  Turkish "Altyazı M.K."). A recording is dropped when nothing rose 10 dB above
  *that recording's own* noise floor for at least 0.3 s, which is also what
  removes steady fan noise however loud, or when its loud end sits below
  -55 dBFS. The indicator reports the level it measured, which is what you
  calibrate the threshold against.
- **Misheard words are repaired.** Speech models fail phonetically on proper
  nouns, so the cleanup model is asked to fix those from context, and to leave
  the word alone when the context does not make the intended one clear. The names
  you list under Cleanup rules go to the transcription model as a hint and to the
  cleanup model as a glossary, which is what lets it recognise "kuber netis":

  ```
  raw    ıı bugün şey kuber netis üzerinde çalışan servisleri güncelledim
         yani sonra grafanada bir panel açtım hani ve pay kut ile arayüzü
         şey bitirdim işte

  result Bugün Kubernetes üzerinde çalışan servisleri güncelledim. Sonra
         Grafana'da bir panel açtım ve PyQt ile arayüzü bitirdim.
  ```
- **A failed cleanup is never silent.** The raw transcript is still pasted so the
  dictation is not lost, but the indicator turns amber with the reason instead of
  looking like a normal run.
- **A dictation can be a command instead.** Its own shortcut sends the
  transcript to Claude Code (`claude -p`) rather than pasting it, and pastes back
  what comes of it: the answer, or a sentence saying what was done. It is the
  session you would have opened yourself, so your skills and connected services
  are there, which is what makes "put that in my calendar on Thursday at three"
  a thing you can say to a window that is not Claude. Codex (`codex exec`) and
  Antigravity (`agy -p`) run the same way, though Antigravity takes neither a
  permission mode nor a sandbox from Dikte: what it may do without asking is
  whatever its own allow-rules say. OpenRouter is there as a plain
  question-and-answer fallback for a machine with no CLI on it. Provider,
  model, permissions and working directory are under Settings → Agent, and
  commands close together stay in one conversation.
- **Transcribing while you speak**, on ElevenLabs: switched on under
  Settings → API and models, the recording goes out over ElevenLabs'
  realtime socket as it is captured and the corner shows what has been heard
  so far; when you stop, the transcript is already there and only the
  cleanup is left. The recording is kept and transcribed the usual way
  whenever the socket fails.
- **Profiles per application.** Settings → Profiles holds a row per program
  that wants the dictation another way, by a pattern on its file name
  (“code”, “*teams*”): a language, extra cleanup rules after the general
  ones, a paste key of its own. The profile is chosen as the recording
  starts, by the program behind the focused window; an empty field keeps the
  general setting. Windows for now; Linux runs on the general settings.
- **Meetings** are recorded from the microphone and the speaker output at the
  same time, which settles who said what by the channel a voice arrived on
  instead of guessing at it. The two sides are transcribed separately and
  interleaved into one timestamped transcript, and a second model, configured
  under Settings → Meeting along with its own instruction, turns that into
  minutes: decisions, action items, open questions. They land in
  `~/.local/share/dikte/meetings` (`%LOCALAPPDATA%\Dikte\meetings` on
  Windows) and in Settings → Minutes. A run that fails
  keeps its recording, and a retry resumes from the transcript it already paid
  for.
- **Audio and video files** run through the same models under Settings → Audio
  file, optionally with `[mm:ss]` timestamps, chunked through ffmpeg when long,
  and saved as `.txt` or as `.srt` subtitles; their cleanup follows its own rules,
  written for subtitles, so the lines keep their place and nothing is shortened.
- **History** of every dictation under Settings → History and in the main
  window's card, with a size limit and right-click to delete.
- **A theme of your own** for the windows and the indicator - Nord, Classic
  dark, Classic light, Dracula, or the system's own look - and model lists
  grouped by the model, with the one this machine can hold marked.
- **Turkish and English interface**, following the system locale by default.

## The global shortcuts need one logout

KWin only reads `kglobalshortcutsrc` at startup, so the shortcuts `install.sh`
writes will not fire until you log out and back in. Until then, Settings →
Shortcuts → **built-in listener** reads `/dev/input` and catches the combination
itself. The difference: it does not swallow the key, so `Ctrl+Space` also reaches
the focused application (some editors will pop up autocomplete). The listener
needs your user in the `input` group: `sudo usermod -aG input $USER`.

## Layout

```
dikte.py          entry point, tray icon, the wiring around the runs
home_ui.py        the main window: modes, the microphone, the latest text
runstate.py       the three runs' states, the microphone's owner, who waits on what
focus.py          the program behind the focused window, and the profile written for it
cli.py            the command line: every verb, and what it answers with
ipc.py            one request and one reply over the local socket, or named pipe
config.py         the settings, the history and the meeting index on disk
paths.py          where those live on each system, and the move from where they were
audio.py          PCM capture: pw-record or ffmpeg for dictation, ffmpeg and the speakers for a meeting
stream.py         transcribing while you speak, over ElevenLabs' realtime socket
meeting.py        channel split, speaker labelling, cleanup, minutes
meetingcontrol.py the meeting and Teams controls of the running app
assistant.py      running a dictation through Claude Code, Codex, Antigravity or OpenRouter
api.py            transcription and cleanup requests (stdlib only)
cleanup.py        who rewrites the transcript: OpenRouter, Google, Z.ai, here, Claude, Codex or Antigravity
ggml.py           whisper.cpp and llama.cpp here: fetch, verify, keep serving
hub.py            what GitHub and Hugging Face have on offer today
worker.py         transcribe → clean up → clipboard → paste
vad.py            deciding whether a recording holds speech at all
filetranscribe.py file transcription: ffmpeg, chunking, timestamps
overlay.py        the corner indicator
theme.py          the palettes the windows and the indicator are painted in
settings_ui.py    the settings window: the tabs together, one Save
settings_*.py     one tab each: general, api, rules, agent, meeting, minutes, file, shortcuts, history, profiles
modelbox.py       the box that lists, downloads and deletes a local model
hotkey.py         shortcut installation (KDE, GNOME, Windows) and the evdev and RegisterHotKey listeners
paste.py          the clipboard and the paste key: wl-clipboard/ydotool, xclip/xdotool or Win32
trayicon.py       the icon, drawn rather than shipped
spawn.py          starting programs without a console window, and where a build keeps its own
i18n.py           the string table
```

The indicator is drawn through XWayland, because a Wayland client cannot place a
window in a screen corner; `dikte.py` sets `QT_QPA_PLATFORM=xcb` for that.

## License

GPL-3.0, see [LICENSE](LICENSE).
