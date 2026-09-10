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
- **Held here by:** `tests/test_ggml.py::MachineFit` (budget math with the
  floor, the negative-sysconf floor, bit depths, families, grouping order,
  the three-machine suggestion, `recommended`'s four cases, repo ordering)
  and `tests/test_modelbox.py` (the recommendation on top, what a heading
  is and cannot be, the too-big mark, the marks a row carries, the
  publisher-scoped selection).
