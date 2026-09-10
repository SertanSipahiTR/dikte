# Upstream port log

Every piece taken from upstream (yusufipk/dikte's v2 line) into this line,
with where it came from, why it came, what changed on the way, and the tests
that hold it here. Written so that a later merge or a later port knows what
is shared and what has grown apart.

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
  - Applied to the settings window only, on open, per window the way
    upstream applies it (`theme.apply(widget, name)`); the indicator and
    the tray keep their own drawing for now - theming those is the next
    wave, not this port.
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
  paints a window), the settings round-trip (`ui_theme` in test_ui's
  CHANGED), and `tests/test_build_windows.py` (the spec carries the icons).
