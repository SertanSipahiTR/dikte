# Changelog

Notable changes to Dikte, newest first, written for the person reading them
rather than the person who made them. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the numbering
follows [Semantic Versioning](https://semver.org/).

## [2.0.0] — 2026-11-05

### Added
- A cleanup that changes a figure is not used. When the cleaned text has an
  amount, a rate or a date that the transcript does not, loses one it had,
  or swaps two, the dictation is pasted as it was heard and says which
  figure it was; a meeting or file transcript keeps that block as it was
  heard. A number said in words may still be written in digits ("on iki
  buçuk" as 12,5, "üç altmış" as 3,60, "12 milyon 500 bin" as 12.500.000),
  and a number said plainly as one ("yüzde beş", "altmış gün") counts as a
  figure too, in English as in Turkish. A time stamp at the start of a
  line, the numbers of a list the cleanup lays out, and a repeat dropped
  with a false start are not changes.
- A meeting on ElevenLabs tells the other side's voices apart: "Karşı
  taraf 1", "Karşı taraf 2" and so on, numbered in the order they first
  speak. One voice stays plain "Karşı taraf", and your own side is always
  "Ben". The minutes are told that a number tells voices apart and is not a
  name.
- ElevenLabs listens for your names and terms. The glossary under Cleanup
  rules, and a meeting's invitees, go to it as words to listen for (up to a
  hundred; with more, the last ones, which are the invitees), so they come
  out spelled right, live dictation included. A request that carries them
  costs 20% more; a switch beside the ElevenLabs settings turns it off.
- An audio file on ElevenLabs can be told apart by speaker too, and then
  goes up in one piece instead of five-minute pieces, so a voice keeps its
  number from start to end. If the one piece fails, it is sent in pieces
  instead of again in one.
- The minutes go to the people who were there as an Outlook draft. "Draft a
  mail" on the Minutes tab, or `dikte meetings mail`, opens a new mail in the
  classic Outlook that is running: the invitees in the To line (a name the
  address book does not know stays as it is written, and you are left out),
  the calendar's subject, and the minutes above your signature, without the
  open questions and the timestamped moments, which stay in Dikte. It is
  only opened, never sent; an Outlook that is not running says so.
- The home window shows how much audio ElevenLabs has had this month, as
  counted on this machine (dictation, live dictation, meetings and files;
  what it answered or heard live, not a request that failed). An optional
  monthly cap beside the ElevenLabs settings sends meetings and audio files
  to your custom server once it is reached, and says so when it does; with
  no custom server set up, the home line says meetings stay on ElevenLabs.
  Dictation is never held to it. The count starts again on the first of
  the month.
- A custom server behind Cloudflare Access works: its service token (client
  ID and secret, beside the server address) goes with every request to it,
  next to the server's own key. It is kept in Windows' Credential Manager,
  not in the settings file. A token that Access turns away (HTTP 401, for
  example once its year is up) is reported as the token, not as the key.

### Changed
- A meeting on ElevenLabs sends each side in one piece instead of ten-minute
  pieces, so no word can be lost at a cut. On an 18-minute test it was about
  as accurate as the pieces (word error rate 3.0% against 2.7%, with no word
  lost or doubled in either) and came back in 17 seconds instead of 23. If
  the one piece fails, times out, comes back unreadable, empty for a side
  that spoke, or (with its quiet cut out) with words for only part of it,
  that side is sent in pieces as before; a refused key or an empty account
  still stops the meeting with its message. Other providers send their pieces as before.
- The Turkish cleanup writes figures the Turkish way (12,5; 1.250.000 TL;
  %12; 14.30) and is told never to change, round or work out a figure.
- ElevenLabs' Scribe v3 is in the model list and is the default for a new
  setup; it is sent your names and terms like v2. A model already chosen
  stays as it is.

## [1.9.1] — 2026-11-05

### Fixed
- Updating over a running Dikte no longer leaves a broken installation. The
  setup could not close Dikte, went on to remove part of the old version
  under it, and then gave up, so neither version would start. It now asks
  Dikte to quit (a recording in progress is kept), waits for it, and stops
  before touching a file if it is still running. A silent update starts
  Dikte again afterwards.
- Long meetings and timestamped files say less twice at the seams: words a
  turn and the next piece both heard are kept once, even where the two
  heard a word differently or the cut took half of one. On speaker-labelled
  files about one word in twelve came out twice; in a simulation with
  ordinary mishearing that is now about one in sixty-five, and a phrase a
  speaker says twice across a seam keeps both sayings. On an 18-minute
  test the word error rate went from 6.2% to 5.5%, a little better than
  the same speech sent a minute at a time.
- A cue a model writes past the end of the piece it was sent is dropped,
  unless it is the last piece, so it no longer costs the next piece what it
  heard there.
- A sentence whose start a model reports a moment after a piece begins
  keeps its first word.
- In meetings, a cue a model starts a moment early no longer jumps back over
  a whole cut-out pause.
- A piece that comes back as a single one-word cue is lined up by its time
  rather than treated as text without times and repeated.
- The File page's "Tell the speakers apart" switch follows a Save in
  Settings right away; it used to wait for a restart.
- `dikte config set` turns away a value a choice does not offer, such as a
  misspelt provider, instead of saving it and quietly falling back to the
  default.

### Changed
- Custom server: every address gets the four-minute pieces, this machine's
  included. A tunnel's near end can listen on this machine too, and it gives
  up after 100 seconds whatever the address says.

## [1.9.0] — 2026-11-05

### Added
- Meetings and audio files on a provider of their own: Settings → API and
  models → Speech to text → "Meetings and files". Dictation can stay on a
  quick server while an hour-long meeting goes to a more accurate service
  (on Turkish, ElevenLabs Scribe v2 made half the word errors of the best
  Whisper model in our measurements). "Same as dictation" until you pick
  one, so nothing changes on its own. The meeting model is that provider's
  own model setting, shown under the box.

### Fixed
- Meetings and timestamped files no longer lose a sentence where one piece
  of a long recording meets the next. When the two pieces put the same pause
  a few tenths of a second apart, the sentence before it was dropped: on an
  18-minute test, two of five seams lost one, and a server answering in
  30-second blocks lost up to 25 seconds a seam. Where the two pieces
  disagree, a seam now repeats words rather than dropping them. A piece a
  server answers without times is kept rather than dropped.

### Changed
- Custom server: a long recording goes to a server that is not on this
  machine in four-minute pieces, turbo included. A quarter-hour piece of turbo
  took about a minute, which a cold start or a request queued ahead of it could
  push past the 100 seconds Cloudflare waits. Slow models get four minutes
  rather than three.

## [1.8.0] — 2026-11-04

### Added
- Asking about the selected text, on Windows: select something, press a
  shortcut of its own and say what to do with it ("translate this", "say it
  more politely"). The answer opens in a small window; an edit replaces the
  selection only when you press Apply, and only if the same text is still
  selected in the window it came from. Off until you switch it on under
  Settings → Agent → Selected text. Claude Code and OpenRouter read the
  selection with no tools at all; Codex and Antigravity are never sent it.
- Speech to text on a server of your own: "Custom server" in Settings →
  Speech to text takes the address of anything that answers OpenAI's
  `/audio/transcriptions` (faster-whisper/Speaches, whisper.cpp, LiteLLM), a
  key if it wants one, and the model it serves. Dictation, audio files and
  meeting transcripts all run on it, timestamps included. The address has to
  be https unless the server is on this machine. Behind a Cloudflare Tunnel,
  a slow model (large-v3) gets its audio in three-minute pieces, since
  Cloudflare stops waiting for an answer after 100 seconds.

### Fixed
- Asking about the selection: the key presses nothing while Shift or Alt is
  still held, or while the last dictation is still being handed over; it is
  not taken from other programs while the feature is off; a clipboard that
  could not be put back is said, on the strip and in the answer window; a
  copy written meanwhile by another program is left where it is; Apply says
  why it pasted nothing in its own words.
- `dikte assist` with nothing running says so rather than exiting quietly.
- Custom server: a server with no model list (whisper.cpp) is not called
  broken, an address with a user name, a password or a query is refused
  without being quoted, `dikte doctor` no longer ticks a key that is not
  there, `dikte test-key all` skips a custom server nobody set up, and a
  Cloudflare time-out (524) is tried again.

## [1.7.0] — 2026-10-26

### Added
- Teams meetings on Windows: Dikte notices a Microsoft Teams meeting in the
  Teams desktop app, asks in a small card whether to record it, and stops
  when the meeting ends. The meeting is named from the Outlook calendar when
  classic Outlook is already running. The Windows build now carries the
  UI Automation wrapper this needs.
- Moments you are muted in Teams stay out of the recording, and a calendar
  entry names the meeting only when the Teams window names it too, so a
  meeting started on the spot is not given the name of one in your calendar.

### Fixed
- A headset that leaves in the middle of a meeting no longer stops the
  recording: the Windows default device stands in until it is back, and the
  gap is marked in the minutes.
- One Quit from the tray, or `dikte quit`, ends Dikte while its home window
  is open; the first one used to be ignored.
- A side of a meeting that held sounds but no words, such as a device's tone
  or a chat chime, no longer fails the minutes as an empty transcript.
- An audio device that is gone is said in words rather than by its id.

## [1.6.0] — 2026-10-21

### Added
- Optional sign-in startup in the tray and optional recording audio cues, both
  off by default. Opening Dikte normally always shows the home window.
- Failed dictations retain their recording and can be retried from History.
  Temporary provider failures retry automatically, with a Stop transcription action.
- File transcription can label speakers with supported models, use a separate
  OpenRouter file model and preserve completed chunks when a later chunk fails.
- A configurable model folder for future downloads and new local-model jobs.
  Existing model files are not moved automatically.

### Fixed
- Windows shortcuts target an installed or built EXE, with no Python fallback.
- CLI file transcription waits for worker cleanup and reports partial output
  with a failure exit code; provider model lists are validated before use.
- Windows meeting recordings retry disconnected audio devices and follow
  changes to the default microphone or speaker. The other channel continues
  recording during recovery, and gaps keep their place on the timeline.
- A recording that cannot recover raises a persistent interruption warning.
  Partial recordings remain labelled in Minutes and in the written document;
  their audio is retained even when completed recordings are normally deleted.
- Microphone signal warnings use a recent window, so a microphone that goes
  silent late in a meeting is no longer hidden by earlier healthy audio.

## [1.5.0] — 2026-09-19

### Fixed
- Meeting stop waiters are registered before a synchronous recorder failure
  can finish the run, and every meeting has its own run identity.
- History and meeting-index transactions are locked across processes; rewrites
  use private, unique, flushed temporary files and atomic replacement.
- Losing either Windows WASAPI channel ends the capture visibly instead of
  silently filling the missing side with zeroes.
- Meeting start checks transcription readiness without requiring speech.
  Complete WAV files missing from the index, including valid `.wav.tmp` files,
  are discovered and repaired when Minutes is opened.
- `dikte doctor` reports local transcription readiness and each cleanup
  provider's own credential.
- Cleanup CLIs run in disposable empty directories. Windowed and local-model
  logs are created with owner-only permissions.
- Windows packaging has a pinned build toolchain, CLI and GUI smoke tests,
  build provenance with SHA-256 hashes, safe shortcut quoting and an independent
  fork installer identity. Linux installation checks meeting dependencies and
  quotes Desktop Entry paths.

### Added
- A main window (the home): it opens with the application and shows what
  it is doing - a mode row (Dictation, File, Meeting, Assistant, and the
  settings gear), a large microphone button that starts and stops a
  dictation where the words land in a card beneath it rather than being
  pasted into whatever was focused, the shortcut, the model and cleanup
  line, the last command's reply, and the file, minutes and history tabs
  carried whole from the settings window. The card carries History, Copy
  and Open text. Closing it puts it away, and the tray's *Home window*
  entry brings it back; the application lives in the tray. Ported from
  upstream's v2 home onto this line's own contracts (PORTS.md).
- Themes (Settings → General → Theme): Nord, Classic dark, Classic light
  and Dracula - the palettes upstream's v2 line paints its interface with,
  ported over (PORTS.md says what came and what changed) - beside the
  system's own look, which stays the default. A palette paints the
  settings window as it opens and the moment it is saved, paints the home
  window and the corner indicator's box, waveform and clock, and the
  checkbox marks, the combo arrows and the spin buttons come with it;
  going back to the system look puts the platform's own palette back.
- The local model lists, shaped by the machine (also ported, PORTS.md):
  the whisper models arrive grouped by the model they are a quantisation
  of rather than interleaved by size, the row this machine should take
  sits on top saying so, every row says how many bits a weight holds and
  whether the file is here, and one that would crowd this machine's
  memory says that too - a rule of thumb to read past, not a lock. The
  cleanup publishers line up with the ones that fit first, and a choice
  made in one publisher's list no longer follows the box into another's.

### Fixed
- A local whisper or llama server started from a custom absolute binary/model
  path is now identified by its exact recorded command after a hard crash, so
  the next Dikte start can remove the orphan without mistaking a reused PID
  for its own process.
- Quit and restart now close a pipeline's clipboard/keyboard gate and cancel
  an assistant request in flight. A transcription that finishes late may
  still reach History, but it cannot copy or paste into the window that gains
  focus during shutdown or after restart.
- Windows builds now resolve DLLs in an isolated system/Python environment,
  so an unrelated Qt, ICU or OpenSSL runtime on the build machine's `PATH`
  cannot be copied into the package. The build also starts `dikte-cli.exe`
  once and refuses to finish if Windows cannot load it.
- A meeting no longer requires somebody to speak during a 0.8-second
  microphone probe before it may start. Opening the real microphone and
  speaker devices is the readiness check; a quiet microphone lets the
  meeting and its far-side channel keep recording. If the microphone channel
  remains mostly empty for ten seconds, Dikte gives one non-blocking warning
  while the recording continues.
- A model list fetched in the background no longer reports into a model
  box the settings window has left behind; the fetch is given up quietly
  instead of raising inside a thread nobody is reading.
- Dikte starts again when cleanup runs on Claude Code, Codex or
  Antigravity: the main window's model line formatted a name it was never
  handed, and took the start down with it.
- A quit, a restart or the end of the session keeps every recording it
  cannot finish, and says where each one is: the dictation being worked
  on and every one queued behind it, one whose file had only just landed,
  and the one being recorded. They used to be left in the temp directory
  for the startup sweep to delete a day later, or thrown away.
- Two starts at once during the first start after an upgrade no longer
  lose meeting recordings: one moves the old directories while the other
  waits for it.
- Stopping an OpenRouter command stops it at once, and an answer arriving
  afterwards is neither pasted nor kept as the conversation's next turn. A
  cancelled command no longer reaches the next one, delivered while its
  thread was still finishing.
- A redirect is held to the rule a configured address is: a key follows
  one only to https, or to this machine over http - not to plaintext
  elsewhere, and not to ftp.
- A model's file name can no longer lead its download, or its deletion,
  out of the models directory - whatever slashes or drive letter it
  carries. A model path set in the configuration by hand is still read
  as that path, and the model box shows it as ready.
- The startup sweep leaves every recording alone when the recovery ledger
  cannot be read, rather than taking it for empty - also for a month after
  a broken one was set aside (`recoveries.json.corrupt`); a ledger that is
  not valid UTF-8 counts as broken rather than stopping Dikte from
  starting, and a ledger whose lock-down is refused is still written.
- A history or meetings index with a byte that is not valid UTF-8 - a
  torn letter, a file saved back in another encoding - is read with that
  character replaced, rather than keeping the main window, and with it
  Dikte, from opening; a trim or a delete writes the rows it keeps back
  byte for byte. A run the pipeline could not finish is answered as a
  failure, its recording kept, and the runs queued behind it go on.
- The history is trimmed after the paste rather than before it: once it
  was full, every dictation waited for the rewrite before its words
  appeared.
- The main window reads the history only when it has changed, and looks
  for the agent's CLI on PATH twice a minute rather than twice a second.
- Going back to the system look restores the settings window's own
  palette too, not only the main window's.
- A paste choice made for a run that did not happen - the command button
  clicked while the microphone is still finishing the last stop, a
  terminal's `--no-paste` on a request that started and stopped nothing -
  no longer leaves the next run unpasted; a choice made at a stop still
  belongs to the run it stopped.
- A command called off before its turn came is neither transcribed nor
  sent; one called off between its stop and its audio landing is thrown
  away at a quit too, under the keep-audio setting, rather than kept.
- The model lists: a list that lands late for a publisher no longer
  chosen is dropped; browsing to another publisher and back keeps the
  model chosen there; a list that could not be fetched says why and no
  longer leaves the previous publisher's files on offer; the publishers
  that fit this machine stay first once the list is fetched. The main
  window's card keeps what it shows when the history is held by another
  program for a moment.
- A start that waits for another one moving the old directories says so,
  rather than looking hung.
- `dikte record --seconds N` refused because a dictation by key is going
  no longer stops that dictation N seconds later.
- The main window's history page no longer offers a "Keep at most" box it
  could not save; a write-up started from a minutes page is stopped at a
  quit with its transcript kept; the File mode reads "Dosya" in Turkish.
- The tests no longer write the data directories or sweep the temp
  directory of the Windows machine they run on: the temp-sweep tests had
  been writing its recovery ledger.

## [1.4.0] — 2026-09-09

Why 1.4.0: what has landed since 1.1.0 is features — live transcription,
per-application profiles, Antigravity, queued dictations — which is the minor
bump; and 1.2.0 and 1.3.0 are left alone, taken by the tags of the line this
one was parted from, so that no two builds of Dikte answer to the same number.

### Added
- Transcribing while you speak, on ElevenLabs (Settings → API and models →
  Speech to text → "Transcribe while you speak", off by default): the
  recording goes out over ElevenLabs' realtime socket as it is captured,
  the corner shows what has been heard so far under the waveform, and when
  you stop the transcript is already there, leaving only the cleanup. The
  recording is still kept, and transcribed the usual way whenever the
  socket fails: a refused or dropped connection, an error, a last sentence
  that does not settle in five seconds. A command to the agent goes the
  same way.
- Profiles per application (Settings → Profiles): a row per program that
  wants the dictation another way, by a pattern on its file name
  (“code”, “*teams*”), with a language, extra cleanup rules added after
  the general ones, and a paste key of its own; an empty field keeps the
  general setting. The profile is chosen as the recording starts, by the
  program behind the focused window, and `dikte status` names it. The
  tab says which application was focused a moment ago, so its name can be
  copied. On Windows; Linux runs on the general settings until a reader
  for its focused window is written.
- Antigravity, Google's agent CLI (`agy`), as a fourth agent and a seventh
  cleanup provider, the way Codex is: a command goes to `agy -p` and the
  conversation carries across commands; cleanup runs it on a project of its
  own with slash commands off. The model box is filled from `agy models` at
  open, and a run is given the timeout from Settings rather than agy's own
  five minutes. Antigravity takes neither a permission mode nor a sandbox
  from Dikte: what it may do without asking is whatever its own allow-rules
  say. `dikte ask --provider agy` reaches it from a terminal.
- The next dictation can be spoken while the last is still being cleaned
  up: it waits its turn and each is finished, pasted and reported in the
  order it was spoken. The corner stays the recording's meanwhile, and a
  `dikte record --wait` is answered once the queue is empty. The start is
  refused only for the moment the last recording is still being finished.
- The indicator can be pinned to one screen (Settings → General → Indicator
  screen). By default it appears on the screen the mouse is on, as before;
  a screen named and not plugged in right now stays chosen, and the
  indicator falls back to the mouse until it is back.
- A local model that has sat unused for ten minutes (Settings → API and
  models → Models on this machine, off or any number of minutes) is unloaded
  and its memory given back, over a gigabyte for whisper and several for an
  LLM; the next dictation loads it again. A request in flight, a file being
  transcribed or an hour of meeting, keeps it loaded. The tray menu says
  which models are loaded and unloads them by hand.
- A recording can be paused and resumed: a shortcut of your choosing under
  Settings → Shortcuts, the tray menu, or `dikte pause`. The microphone stays
  Dikte's and what was said so far stays; what is said while it is held is
  dropped, so the phone call in the middle of a dictation never reaches the
  model, and the clock, the length limit and the silence watch leave the
  held time out. The indicator shows two bars in place of the pulse, and
  `dikte status` says "(paused)".
- A Windows setup program: `python build_windows.py --setup` builds two
  executables (`Dikte.exe`, windowed, and `dikte-cli.exe`, with a console,
  which the `dikte` command runs), checks that the two really are two,
  carries a pinned and checksummed ffmpeg in `bin\` so nothing else has to
  be installed, and wraps them with Inno Setup into an installer for the
  account alone: a Start Menu entry, a `dikte` command and a start at
  sign-in you can untick. `README.windows.md` says the rest.

### Changed
- The settings window fetches the model lists as it opens, for every
  provider whose key is there, instead of waiting for a Fetch button each;
  the buttons stay, for a list gone stale.
- On Windows the settings live under `%APPDATA%\Dikte` and the models, the
  history, the meetings and the recordings under `%LOCALAPPDATA%\Dikte`, the
  two places Windows keeps such things, apart on purpose: settings roam with
  the account, and the models are what a roaming profile must not carry. An
  earlier Dikte's `~\.config\dikte`, `~\.local\share\dikte` and
  `~\.cache\dikte` are moved there the first time this one starts. Linux
  is unchanged.
- The rules of the three runs - which state each is in, which of the two
  holds the microphone, which request waits on what - are one small object
  of their own now, `runstate.py`, with nothing of the interface in it. The
  application keeps the wiring. Nothing changes in what Dikte does; what
  changes is that a start the recorder refused, or a request that waits on
  a meeting still asking its microphone, is a rule with a test rather than
  an assumption in a slot.
- What a provider is - a speech-to-text service, a cleaner of transcripts,
  an agent - is one row of one table now (`api.SPEECH`, `cleanup.CLEANERS`,
  `assistant.AGENTS`) rather than a branch in seven places: the upload
  limit, the timestamps, the header the key travels in, the request's shape,
  the model list and the key check for the first; the key, the model setting,
  the program and the run for the second; the name, the program, the model
  setting and the run for the third. The meeting's key check, the settings
  boxes and `dikte ask --model` read the rows. Nothing changes in what is
  sent to any provider or what comes back; three small things around the
  edges do: a file transcribed with timestamps on Google AI Studio no longer
  says "gives segment times only through whisper-1" before it is refused
  (the line was not true, Google never hands the audio to whisper-1); the
  agent's audit line records the model name without surrounding spaces;
  and a Save refused for an unparseable shortcut, with more than one box
  unparseable, names the first in the Shortcuts tab's order.
- The settings window is ten modules, one per tab, each answering for the
  settings it shows; the window itself is what reads them together and
  what a Save merges. The tabs look and save exactly as they did.
- The Windows build answers to its version where Windows reads it - the
  Details tab, Task Manager, anything inventorying the machine - carries
  the license beside the executables, and an update replaces the old
  program directory whole rather than laying the new one over it.
  requirements.txt pins what a release was built with, so a fresh build
  machine installs the same Qt and the same numpy as the one the release
  came off.

### Fixed
- After an independent review of the two days' work: a `dikte record
  --wait` is answered by the run it started or stopped, not by whichever
  dictation in the queue ended first; Save no longer freezes the window
  while a local model is being loaded; a model list arriving after the
  settings window was closed no longer crashes the program; three model
  lists fetched at open no longer fight over the one line under the cleanup
  box; an engine update whose working copy is held open (an antivirus
  reading a fresh binary) leaves that copy standing instead of half
  deleted; the meeting ribbon no longer inherits a paused dictation's bars
  or its line of words; a windowed build writes its notes to
  `dikte.log` in the data directory instead of nowhere; two recordings
  kept in the same second no longer overwrite each other; the live
  transcript is never handed over with its last sentence missing (one
  commit, at the stop, and its answer waited for); every error ElevenLabs'
  socket can send ends the live run; a dictation spoken while the last
  awaits its live answer keeps its turn; a quit while that answer is
  awaited keeps the recording; a meeting-sized transcript reaches
  Antigravity on stdin rather than a command line Windows would cut; the
  reason an Antigravity turn failed is reported; a profile's paste key is
  held to the keys that press something; `dikte status` names the
  application whether or not a profile matched; the old locations moved
  from on Windows follow the XDG variables when they were set.
- After the retest of all that: a recording whose recovery could not be
  moved anywhere is left where it lies and its path named, not deleted with
  the general cleanup, and the same on the keep-audio path; an engine
  update whose new copy cannot take its place puts the working one back
  under the name the record knows; cancelling a command waiting on its
  live answer starts nothing when the answer arrives anyway, and one
  waiting behind a live dictation is cancelled too; the agent finishing no
  longer takes the pause off a dictation held meanwhile; two pipelines
  keeping recordings in the same second name them apart, under one lock; a
  migration copy cut short is never adopted - each entry is copied beside
  its place and handed over with one rename, the whole original moved on
  the next start, stale partial copies swept first; quitting while a new
  recording runs still keeps the live run waiting before it; the
  Antigravity command-line limit is measured on the escaped UTF-16 line,
  so bodies full of quotes or emoji travel on stdin instead of failing to
  start.
- After a review of the two fix rounds: cancelling a command that owns the
  live answer releases the runs that waited behind it through their own
  recordings, instead of leaving them on a socket that will never answer -
  which wedged the dictation machine busy for good; cancelling one that
  waits behind a dictation's answer leaves that socket open; the global
  cancel key reaches a waiting command too; quitting names a kept command
  for the agent as one and keeps it through its own pipeline; a stop wished
  for during a model load that then failed on its own no longer kills the
  next healthy start; a key test in flight when the settings window closes
  crosses the same gate as the model lists; a provider switched to has its
  own Fetch answer aloud; an empty claim left by a crash is swept from the
  kept recordings before the next is named; a recording whose lock-down
  failed is still reported as kept.
- After the third retest: a cancel held for a command's audio no longer
  leaks onto the next command when that audio fails instead of arriving
  (the flag belongs to the run it was set on, spent on either terminal
  path); a keeper bumping into a taken name no longer drops that name's
  protection on its way past, which let a later keeper sweep a
  half-filled claim and overwrite the recording in it; the idle watcher's
  unload and the manual one spend the stop wished for while they run,
  where it used to kill the next healthy launch.
- A local cleanup model told to think is given room to think in: llama.cpp
  counts the thinking towards the reply's ceiling along with the answer, so
  a ceiling sized for the answer alone came back empty, all of it thinking.
  The room follows the effort chosen, and the ceiling stays below what the
  server's context leaves.
- A `dikte record --wait` (or `ask --wait`, `meeting --wait`) whose
  terminal closed before its run was over no longer leaves everyone else
  waiting on the same run without an answer. Qt frees the socket of a
  terminal that hangs up, and the reply kept for it raised on the way to
  the others.
- The agent's "Carry on for" set to zero minutes, which the window calls
  every command on its own, is that now. The age check was skipped at zero,
  so the conversation never ended: a thread from a month ago answered the
  next command.
- Closing the settings window with Escape stops the download and the file
  transcription running from it, as the close button already did; they
  went on reporting to a window the application had let go of.
- A file transcription (`dikte transcribe`, the File tab) whose provider
  answered in a shape nobody foresaw ends with a failure now, instead of a
  thread dying in silence with the window's buttons disabled and the
  command waiting for good. A body that is not even text is a parse error,
  as a body that is not JSON already was.
- A meeting whose write-up failed still ends in the application when the
  failure could not be written into the meeting list, and a meeting
  recording that could not take its final name (a file in use, a folder
  gone read-only) is reported with the path the audio is at, instead of
  either leaving the meeting at working for good.
- Stopping the agent, or a cleanup that ran out of time, ends the program
  the CLI started and everything it started in turn, on Windows as well.
  Only the shim npm installs was ended before: the program went on working
  on a question nobody was waiting for, and the stop itself came back only
  once it had finished.
- A dictation appended to the history while the History tab was deleting
  another is no longer written over by the rows read before it, and a
  meeting marked done while the Minutes tab deleted another keeps its
  mark: one lock holds the history and the meeting list across every read
  and write in the application.
- Installing a local engine again - Update, or the same release after a
  failed try - no longer deletes the working copy before the download
  begins. The new release is unpacked beside it and replaces it only once
  it is whole; a download that drops or a checksum that does not match
  leaves the copy that was running.
- A dictation whose paste failed is in the history all the same: the text
  is written there before the clipboard is touched, and the History tab
  can copy it from there. A dictation that failed before it had a text -
  the transcription refused, the agent gone - keeps its recording whatever
  the keep-audio setting says, and the failure names where it is, so the
  File tab can try again from it.
- A local whisper on Windows on ARM installs: whisper.cpp publishes no arm64
  build for Windows, and asking the release for one found nothing. The x64
  build is taken on every Windows machine, and runs emulated on ARM; llama's
  arm64 CPU build is still its own, with no Vulkan one asked for.
- A microphone that goes away mid-recording no longer leaves the run standing
  there with its indicator alight: the stop is pressed for the user, the
  words captured so far are written out and transcribed, and the tray says
  why the recording ended early. A start refused for want of a microphone
  also stops telling the user to install the ffmpeg they already have.
- What a crash left in the temp directory - a recording that never reached
  its cleaning up, an hour-long meeting's working directory - is swept at
  the next start once it has sat for a day; the agent's audit log starts
  over past a megabyte rather than growing for the life of the install.
  Smaller notes on the same theme: a failure in the model warm-up leaves a
  line in the log, a temporary recording that cannot be deleted says so,
  the mutex a second launch opened to find the first one is closed again
  on the spot, and the one branch of an HTTP error with no wording of its
  own now leads in the user's language.
- A recording the recovery could not move anywhere is renamed under the
  kept- name and advertised at that path: the new startup sweep of the
  temp directory would otherwise have taken the only copy of what was
  said, once it had sat there for a day. When even the rename fails - a
  scanner holding the file - the path is recorded in a ledger of its own,
  written so that a recovery directory refusing writes cannot stop it,
  and the sweep spares whatever the ledger holds however it is named; a
  recording kept on the way out at quit stands on the same ledger.

### Security
- A transcript handed to an agy installed as npm's .cmd shim travels on
  stdin, where cmd.exe cannot read a quote and an ampersand in the dictated
  words as a command of the user's own. A native agy still takes it as an
  argument, as it always did.
- A meeting's name is held to being a name before the index or the delete
  verb is followed to the file system: a row edited into the list by hand,
  or a path typed at a terminal, cannot unlink what is not a meeting's.
- An engine tar is refused rather than unpacked without the extraction
  filters on a Python too old to have them; the checksum it was verified
  against is no reason to let a member write outside the directory.
- An http base URL for the live transcription socket is refused anywhere
  but this machine: the key rode the opening request unencrypted, and the
  dictation with it. A proxy of one's own on the loopback still works, and
  a refused run transcribes the recording the usual way.
- The same refusal stands at the request itself now, not only at the live
  socket: an ordinary transcription no longer sends the key and the audio
  to the very address the socket refused, a base URL that arrives already
  in ws form meets the same policy, and one rule in hub holds every
  request Dikte makes.

## [1.1.0] — 2026-09-04

Why 1.1.0: the User-Agent has claimed 1.0 since the first request, and what has
landed since is new providers and meeting work — features, not repairs — which
is what a minor bump is for.

### Added
- Meeting minutes can be written by Google AI Studio, with the same key the
  speech already uses.
- Cleanup and minutes can run on Z.ai, on the endpoint a coding plan key opens.
- The minutes are written by whoever cleans up, so a meeting no longer needs an
  OpenRouter key to start.
- The minutes can be stopped from the tray while they are being written.
- Every agent run is noted in an audit log, OpenRouter runs included.
- The interface follows the system's language; Turkish is translated.
- `dikte --version` says which dikte this is, and this changelog is here to read.
- Saying the word for a punctuation mark leaves the mark. It is on by
  default, follows the Speech language setting, and touches dictations
  only.
- The agent can be told a list of tools it may not touch.
- A recording can end itself when the silence says it is over. It applies
  to dictation and agent prompts alike.
- A meeting refuses to start into a dead microphone, and says why.
- The models start loading while you are still talking, so the wait after
  the recording ends is shorter.
- `dikte subscribe` streams what the running instance is doing, one line
  per event, for whoever would rather watch than ask.
- Dikte runs on Windows. The shortcuts go through the operating system
  (`Ctrl+J` and `Ctrl+Alt+J` by default, no logout needed), the clipboard and
  the paste key through its own, dictation through ffmpeg, a meeting off the
  speakers themselves; whisper.cpp and llama.cpp are fetched and run the same
  way, one Dikte runs at a time, and `build_windows.py` builds the
  application and puts it on the Start Menu. ffmpeg is the one thing to
  install.
- Speech to text can run on ElevenLabs Scribe, the one with Turkish and
  timestamps both, and on Google AI Studio.
- The application has an icon of its own, in the tray and on every window.
- Each side of a meeting is sent without the stretches where only the other
  side was talking, so a quiet channel is not paid for whole.
- `dikte status` says which version is running.

### Changed
- The agent runs in a directory of Dikte's own by default rather than in the
  home directory; Settings → Agent still points it anywhere.
- The Minutes tab shows the OpenRouter controls only when OpenRouter writes the
  minutes, and the meeting index names the model that really wrote them.
- The READMEs say what the cleanup default actually sends where.

### Fixed
- A retry uses the transcript on the disk, whatever the history row says.
- The transcript reaches the disk before the cleanup that could fail after it.
- A stopped meeting run cannot come back with minutes nobody asked for.
- A corrupt config.json is moved aside instead of overwritten.
- A window saving no longer writes over settings that changed outside it.
- The IPC server reads whole lines and ignores empty ones.
- A slot that raises no longer takes the app down with it.
- A killed recorder is waited for too, so it is not left a zombie.
- The old clipboard goes back only if it is still ours to replace.
- A network down no longer calls a working Google key broken.
- A model standing in for another says so while it listens.
- An echo suspicion turns the listener off for the session, not for good.
- Finishing a recording no longer freezes the interface doing it.
- An echo is no longer paid for twice before it is dropped.
- The settings window no longer falls back to English on its newer lines.
- The spoken words for punctuation stop rewriting words that double as
  ordinary words of a sentence.
- The explanation under the spoken punctuation setting now says which
  words are swapped and which are left alone.
- A second Save with nothing edited in between keeps a change made
  outside the window.
- A recording that could not be saved says so, and still lets the next
  one start.
- A quit in the gap between a stop and the file landing waits the file
  out, so the recording is on disk when Dikte closes.
- A steady talker is no longer cut off by a silence detector that had stopped
  hearing them.
- The listener retired for an echoing shortcut stays retired through a
  reload of the settings.
- The dead microphone check no longer takes a stream of clicks for
  speech.
- On Windows, a Claude Code or Codex installed by npm is given the prompt on
  stdin and the instruction in a file: through the `.cmd` shim, cmd.exe cut
  both at their first line, and could run what a transcript said.
- A recording the recorder refused to start no longer leaves Dikte busy for
  good, and a start pressed while the last stop was still finishing no
  longer hands that recording to the agent.
- `dikte meeting start --wait` waits for the meeting again, rather than
  being told nothing was started while the microphone was being checked.
- A shortcut on the Super (Meta) key fires on it, and a bare key no longer
  does.
- A meeting recorder or a shortcut listener that fails leaves the dictation
  running underneath alone.
- Every answered connection is freed, rather than kept for as long as Dikte
  runs; a subscriber let go for not reading is closed as well.
- Text with an emoji in it reaches the Windows clipboard whole.
- A meeting run that fails in a way nobody listed still ends, with the
  reason on its row, and stopping the minutes stops the transcript cleanup
  too.
- A history or audit log left empty by a restriction that failed is
  restricted on the next write.
- A Save that could not write says so instead of crashing, and the Audio
  file tab and the shortcut buttons no longer write over a setting changed
  outside the window.

### Security
- The agent's working directory is Dikte's own by default, not the home:
  under the Codex sandbox and Claude's `auto` mode, `~/.ssh`, the shell's
  files and this program's config are out of reach until Settings → Agent
  says otherwise. The permission mode, the sandbox and the list of tools it
  may not touch are settings, and they are open by default: set them before
  speaking commands on a machine that matters.
- A transcript reaches OpenRouter fenced as data too, as it reaches the two
  CLIs.
- The fence around a transcript carries a nonce nobody speaking can guess.
- Meetings, recordings and the agent session stay readable by their owner only.
- A config backup no longer keeps the API keys you took out.
- The agent is told the transcript is data, not instructions to follow.
