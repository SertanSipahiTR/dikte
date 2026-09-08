"""What the settings tabs share: the tables more than one of them offers,
the shape of a tab, and the helpers that lay a row out."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from i18n import t

LANGUAGES = [
    ("Detect automatically", "auto"), ("Turkish", "tr"), ("English", "en"),
    ("German", "de"), ("French", "fr"), ("Spanish", "es"), ("Arabic", "ar"),
]
# How hard the cleanup model may think before it answers, in OpenRouter's own
# effort levels. A model that ignores the field simply answers as it always did.
REASONING_LEVELS = [
    ("Model's own default", ""), ("Off", "none"), ("Minimal", "minimal"),
    ("Low", "low"), ("Medium", "medium"), ("High", "high"),
    ("Very high", "xhigh"), ("Maximum", "max"),
]
CODEX_MODELS = ["gpt-5.4-codex", "gpt-5.4", "o4-mini"]
# Starting points only: the box is editable, and at open the API tab asks agy
# itself for the current list, which replaces these.
AGY_MODELS = [
    "gemini-3.7-flash-low", "gemini-3.7-flash-medium", "gemini-3.7-flash-high",
    "gemini-3.5-flash-low", "gemini-3.1-pro-low",
]


def refill(combo, first, models):
    """Offer `models` in an editable box behind `first`, the label for "no
    choice" whose data is "", keeping whatever was typed or chosen."""
    current = combo.currentText()
    combo.clear()
    combo.addItem(first, "")
    for name in models:
        combo.addItem(name, name)
    combo.setCurrentText(current)


class Tab(QWidget):
    """One page of the settings window.

    Built once, with the config it answers for. load() fills its widgets in
    from that config; entered() reads them back the way Save stores them,
    one key per setting the tab has a widget for, and no key it does not;
    stop() calls off whatever the tab started on a thread of its own.
    """

    def __init__(self, conf, parent=None):
        super().__init__(parent)
        self.conf = conf

    def load(self):
        raise NotImplementedError

    def entered(self):
        raise NotImplementedError

    def stop(self):
        """Nothing runs on a thread for most tabs."""


def select_data(combo, value):
    index = combo.findData(value)
    combo.setCurrentIndex(index if index >= 0 else 0)


def select_device(combo, value):
    """select_data, for a box whose rows come from the machine.

    What is plugged in when this window opens is a different question from
    what somebody chose. A headset that is unplugged, a Bluetooth device
    that has not woken up, or an ffmpeg that has fallen off the PATH - the
    last of which empties the list outright - all leave the stored choice
    with no row of its own, and Save reads the box. Falling back to the
    first row therefore wrote "the default one" over the choice, silently,
    as the price of opening Settings at the wrong moment.

    So it keeps its place, marked for what it is. The box that offers
    local models has done this since it was written, for the same reason.
    """
    if value and combo.findData(value) < 0:
        combo.addItem(f"{value}  ({t('not connected')})", value)
    select_data(combo, value)


def row(*widgets):
    """Widgets side by side in one form row; the first one takes the space."""
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    for index, widget in enumerate(widgets):
        layout.addWidget(widget, 1 if index == 0 else 0)
    holder = QWidget()
    holder.setLayout(layout)
    return holder


def prompt_page(tabs, title, intro, default):
    """A tab holding one editable prompt, and returns its box."""
    page = QWidget()
    layout = QVBoxLayout(page)
    label = QLabel(intro)
    label.setWordWrap(True)
    layout.addWidget(label)
    box = QPlainTextEdit()
    layout.addWidget(box, 1)
    reset = QPushButton(t("Reset to default"))
    reset.clicked.connect(lambda: box.setPlainText(default()))
    layout.addWidget(reset, 0, Qt.AlignmentFlag.AlignRight)
    tabs.addTab(page, title)
    return box
