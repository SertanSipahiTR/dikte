# Upstream port log

Every piece taken from upstream (yusufipk/dikte's v2 line) into this line,
with where it came from, why it came, what changed on the way, and the tests
that hold it here. Written so that a later merge or a later port knows what
is shared and what has grown apart.

## v2.3 custom speech server, adopted on 2026-11-04

- **Source:** upstream v2.3.0 (`e5791c6`), #136: a "custom server" provider
  whose address, key and model are typed in.
- **Taken as it was:** the provider name, `custom_base`'s refusal of an empty
  or non-HTTP(S) address, an optional key (no header when empty), the model
  list from `/models`, and the timestamp model being the one chosen.
- **Adapted:** one row each in `config.TRANSCRIBERS` and `api.SPEECH` rather
  than upstream's branches. The plaintext policy still holds, so a LAN
  `http://` address is refused. An empty model is refused before the upload
  (Speaches answers it with a 422 only after the whole file), the timeout is
  the local one (`LOCAL_TIMEOUT`), and the model defaults to Speaches' turbo
  large-v3. The address has its own row in Settings, shown only for this
  provider, and a changed address cancels a list or a key check on its way.
- **Not taken:** cleanup on a custom server (`cleanup_custom_model`); the
  server this was added for does speech only.
- **Held here by:** `test_api.CustomServer`, `test_config.TranscribeTarget`,
  `test_settings_api_audit`, `test_ui`, `test_cli.EveryProviderIsAsked`.

## v2.3 asking about the selected text, adopted on 2026-11-03

- **Source:** upstream v2.3.0 (`e5791c6`), #139 (`625e322`): select text,
  press a key of its own, say what to do with it; the selection goes to the
  agent fenced as data, and the answer opens in a window with Apply, Copy and
  Cancel. Design: `docs/superpowers/specs/2026-11-03-selection-assist-design.md`.
- **Taken as it was:** the prompt and its random marker, the `[[replace]]` /
  `[[answer]]` reply tags and their parsing, the 20 000-character cut, the
  instruction used in place of the Settings one, tool-free runs (Claude Code:
  `--tools "" --strict-mcp-config --no-session-persistence`; OpenRouter), no
  kept conversation, and Codex and Antigravity never being sent a selection.
- **Adapted:** Windows only (`selection.supported()`); the Linux PRIMARY and
  macOS reads were not taken. The clipboard is read under the same lock as
  dictation (`paste.effects_lock`), and goes back with every format it held
  (memory blocks as bytes, the enhanced metafile as its bits). Claude Code's
  hooks are switched off too (`--settings` with `disableAllHooks`), which upstream does
  not do. Apply brings back the window the text came from and pastes only if
  it is in front and the same text is still selected; upstream pastes into
  whatever has focus. The window reports through its own signals rather than
  upstream's AnswerBridge tokens. The one-second preview hold before a stop is
  not taken: the read is over before an instruction can be said.
- **Held here by:** `test_selection`, `test_answer_window`, the
  `AskWithoutTools` and tool-free `AskClaude` cases in `test_assistant`,
  `AssistRuns` in `test_worker`, `SelectionAssist` in `test_dikte`, and the
  shortcut table in `test_hotkey` and `test_cli`.

## v2.2 reliability and options adopted on 2026-10-21

- **Source:** upstream v2.2.0 (`18566bb`), compared with the previous v2.0.0
  baseline (`b6a15fd`): startup and cue options, history retry, transient
  provider retries, file speakers and partial results, model folder selection,
  separate OpenRouter file model, and model catalogue validation.
- **Adapted:** tray startup and cues default to off. Only the installer
  `--autostart` launch honours the tray option; ordinary launch opens Home.
  Pending cues are cancelled before meeting capture. Shortcuts only target an
  installed or built EXE, preserving this fork's installer identity.
- **Adapted:** saved-recording retries use independent terminal signals so
  they cannot consume an ordinary dictation's waiting CLI reply. Retried rows
  are atomically replaced, never resurrected after deletion. Cancellation
  preserves recoverable audio and is checked again before clipboard access.
  File CLI failures return completed text with a failure status and join worker
  cleanup. Meeting participant names are excluded from file speaker prompts.
- **Adapted:** model directories and file models travel with each job's frozen
  settings; changing the folder does not move or delete existing models.
  Strict HTTPS checks, streaming local chunks, shared-server leases and the
  provider registry remain this fork's implementations.
- **Held here by:** `test_upstream_integration`, `test_history_retry`,
  `test_file_features`, `test_model_directory`, `test_general_options`,
  `test_cues`, `test_install_entrypoints`, and existing provider, worker,
  packaging and CLI suites. Remote Whisper and additional providers remain
  a separate research item.

## meeting microphone warning — record first, warn without blocking

- **Source:** upstream `v2.0.0` (`b6a15fd`), `dikte/app.py:965-990` and
  `dikte/audio.py:332-604`. Upstream opens the actual meeting devices without
  asking for speech first. For split-device capture it counts exact zeroes in
  the microphone channel; after a recording of at least ten seconds that is
  more than half empty, it keeps the far-side recording and emits a warning.
- **Why:** this line's 0.8-second preflight mistook a quiet user for a dead
  device and refused a valid meeting. It also sampled only the microphone, so
  the other participants could already be speaking and still be discarded.
- **Adapted:** the hard preflight and its `starting` state are removed. This
  line's recorder already receives interleaved stereo on every platform, so it
  counts exact zeroes in the left/microphone channel for both Windows WASAPI
  and PulseAudio. The one warning arrives after ten seconds **while recording
  continues**, rather than after the meeting has ended. Real device-open
  failures remain blocking and travel through `MeetingRecorder.failed`.
- **Held here by:** `tests/test_dikte.py::MeetingsStartWithoutSpeech`,
  `MeetingStartRequests`, `MeetingAudioWarnings`, and
  `tests/test_audio.py::MeetingToWav` (remote-only audio warns but is kept;
  a live microphone does not warn).

## home_ui.py — the main window

- **Source:** upstream `v2.0.0` (`b6a15fd`), `dikte/home_ui.py` - the mode
  tabs, the circular capture button, the shortcut hint, the model line,
  the latest-text card, the assistant page, the transcript dialog.
- **Why:** this is the interface change the port is for - a window that
  opens at startup, shows what the application is doing, and lets a
  dictation be started and read without opening anything else.
- **Adapted:**
  - Upstream's home reaches into its settings window for the file, minutes
    and history pages (`settings.task_pages[...]`). This line's tabs are
    widgets of their own, so the home builds its own `FileTab`,
    `MinutesTab` and `HistoryTab` and owns them outright.
  - The controller surface is this line's, and public: `conf`,
    `runs.state`/`ask_state`/`meeting_state`/`recorder_owner`/`paused`/
    `recording`, `start`/`stop`/`start_ask`/`stop_ask`/`cancel_ask`/
    `cancel`/`toggle_pause`/`toggle_meeting`/`cancel_meeting`/
    `acknowledge_meeting_warning`, `recorded_seconds`,
    `meeting.meeting_elapsed`, `meeting.meetings`, `open_settings(tab=)`,
    and `runs.paste_override` - a capture started from the home sets its
    owner's override to False, so the text lands in the card instead of
    being pasted into whatever the click left focused; a start that is
    refused drops it again (RunState does, for every caller).
  - A capture or a command clicked here never pastes; the card and the
    assistant page are where the words are read and copied from.
  - The system look keeps the platform's window but gives the microphone
    its circle and the card its border in this module's own colours, so
    the two pieces the window is about survive a light native paint.
  - The window opens at startup, and closing it puts it away: the
    application lives in the tray.
- **Held here by:** `tests/test_home.py` (the mic drives the app's own
  start/stop, the paste stays out of the focused window, the status
  follows the runs, the card and the assistant output read the history,
  the palette is taken, close only hides, the model line; every control
  clicked and held to the public method it reaches, `TheControlSurface`).

## theme.py + icons/ — the desktop palettes

- **Source:** upstream `v2.0.0` (`b6a15fd`), `dikte/theme.py` and
  `dikte/icons/*.svg` (6 files: chevron-down/up, check, each with a
  `-light` variant for the light palette's QSS).
- **Why:** the theme system is the backbone of v2's interface look - one
  palette painting every window and indicator - and the first agreed port
  (comparison 2026-09-10 rev.2, Astra §7.4).
- **Adapted:**
  - The default here is **`system`** - the native platform look this line
    has always shipped - with Nord, Classic dark, Classic light and Dracula
    as choices. Upstream defaults to Nord; this line has no Nord
    installations to stay consistent with, and an upgrade that repaints
    the settings window unasked is not this line's way.
  - Applied to the settings window **and the recording indicator**: the
    window on open and on Save (a palette that only landed after a close
    and a reopen read as a setting that did nothing - reported exactly so
    from this window), the indicator through upstream's `set_theme` shape,
    base colour at this module's translucency and the verdict colours as
    upstream spells them, lighter on the light palette. The tray menu
    keeps the platform's own look.
  - The QSS template is carried as upstream wrote it, home-window
    selectors included: a selector with no widget to match is a no-op, and
    staying close to the original keeps the next port a diff rather than a
    rewrite.
  - The icons ride in the frozen build through a datas entry in
    dikte.spec; at runtime `Path(__file__).parent / "icons"` is the
    PyInstaller bundle root in a frozen build, as upstream's spec relies on
    too.
- **Held here by:** `tests/test_theme.py` (palette fallback, stylesheet
  roles all filled, icon files present and named by the stylesheet, apply
  paints a window, config's allowed names are the palettes' names),
  `tests/test_overlay.py::TheTheme` (the system look is the module's own
  colours, a palette paints the ribbon, the light verdicts, the accent of
  a state), the settings round-trip and the Save-repaints-the-open-window
  test (`ui_theme` in test_ui), and `tests/test_build_windows.py` (the
  spec carries the icons). Rendered before/after shots of the window and
  the indicator were verified pixel-exact against the palette by a vision
  pass (2026-09-10).

## ggml machine-fit + modelbox grouping — the list shaped by the machine

- **Source:** upstream `v2.0.0` (`b6a15fd`), `dikte/ggml.py` (memory reading,
  `memory_budget`/`fits`, `suggested_whisper`, `suggested_llm`,
  `recommended`, `bit_depth`, `whisper_family`, `whisper_groups`, the
  constants behind them) and the model-list half of its `settings_ui.py`
  (sections, headings, the marks on a row, the publisher-scoped selection).
- **Why:** the model list arrived sorted by size and nothing else, which
  interleaves the families and offers a 400 GB frontier file as innocently
  as a 200 MB one; grouping puts the choice of model above the choice of
  quantisation, the recommendation on top, and a rule-of-thumb mark on what
  the machine can hold (comparison 2026-09-10 rev.2, Astra §7.4).
- **Adapted:**
  - `vulkan_missing()` and the backend record it reads were **not** ported:
    they belong to upstream's self-published Vulkan whisper build, which
    this line does not ship. On this line's processor builds a Vulkan
    runtime is never a card in play, so `suggested_whisper()`'s `graphics`
    argument defaults to `""` and the one caller passes it explicitly - the
    accurate-model branch is reachable only by hand until this line ships a
    graphics build.
  - `accelerator()` was not ported for the same reason; nothing on this
    line asks it.
  - `suggested_llm()`'s size table covers this line's four suggested
    repositories, at the quantisation worth taking.
  - The memory mark is advice, not a lock - the row stays choosable (the
    tests say so in so many words).
  - Left out at first and brought over after the review of 2026-09-11:
    upstream's check that a list answers for the publisher it was asked
    for, a failed list emptying the box of the publisher before and its
    reason staying on screen, and the fit-first order surviving the
    fetched list. Added here and not upstream's: each publisher keeps the
    model chosen in it.
  - Still left out: the typing debounce on the publisher box and the
    "This machine" row.
- **Held here by:** `tests/test_ggml.py::MachineFit` (budget math with the
  floor, the negative-sysconf floor, bit depths, families, grouping order,
  the three-machine suggestion, `recommended`'s four cases, repo ordering)
  and `tests/test_modelbox.py` (the recommendation on top, what a heading
  is and cannot be, the too-big mark, the marks a row carries, the
  publisher-scoped selection).
