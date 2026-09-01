# Changelog

Notable changes to Dikte, newest first, written for the person reading them
rather than the person who made them. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the numbering
follows [Semantic Versioning](https://semver.org/).

## [1.1.0] — unreleased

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

### Changed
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

### Security
- The fence around a transcript carries a nonce nobody speaking can guess.
- Meetings, recordings and the agent session stay readable by their owner only.
- A config backup no longer keeps the API keys you took out.
- The agent is told the transcript is data, not instructions to follow.
