# Dikte release gate

A public build is released only when every item below is recorded against the
same clean commit. The Windows packaging workflow intentionally labels its
artifact `internal-unsigned`; it is a reproducibility check, not a public file.

- Tag the clean release commit as `v<version>` and confirm `dikte --version`
  and `CHANGELOG.md` carry the same version.
- Run the full test suite on Linux and Windows, `pip check`, and `pip-audit -r
  requirements.txt`.
- Build with `python build_windows.py --clean --setup`. Confirm both packaged
  smoke tests pass and archive `dist/Dikte/build-manifest.json` with the setup.
- Authenticode-sign `Dikte.exe`, `dikte-cli.exe`, and the setup with the release
  certificate. Verify all three show `Status: Valid` with
  `Get-AuthenticodeSignature` before publication.
- Install over the previous fork release and from a clean account. Verify the
  Start Menu entry, terminal command, autostart choice, upgrade and uninstall.
- On real Windows audio hardware, record dictation and a 15-minute meeting with
  microphone and loopback. Change or disconnect the output during a second run
  and confirm Dikte warns and keeps the captured WAV.
- On the supported Linux desktops, exercise dictation and meeting recording on
  X11 and Wayland/PipeWire, including paste and both global shortcuts.
- Confirm the configured release branch for `update.sh` points at this fork;
  upstream remains an input for selected ports, not the update channel.

