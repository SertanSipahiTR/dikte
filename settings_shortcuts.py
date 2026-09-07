"""The Shortcuts tab, and every global shortcut's row wherever it is shown.

The Agent and Meeting tabs each show the shortcut that starts them next to
the settings it starts; the rows are all kept here, so that install, remove,
the status line, loading and saving are written once rather than once per
key.
"""

from PyQt6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout

import hotkey
import ipc
from i18n import t
from settings_widgets import Tab, row

# Offered for every global shortcut, which keeps them one kind of field rather
# than four. The boxes stay editable: this is a shortlist of combinations that
# are usually free, not the set of ones that work. The two the application
# defaults to come from hotkey rather than being spelled again here, so that
# the list cannot end up offering everything except what is actually set.
SHORTCUTS = list(dict.fromkeys([
    hotkey.DEFAULT_TOGGLE, hotkey.DEFAULT_CANCEL,
    "Ctrl+Space", "Ctrl+Alt+Space", "Ctrl+Shift+Space", "Meta+Space",
    "Ctrl+Alt+A", "Ctrl+Alt+D", "Ctrl+Alt+M", "Ctrl+Alt+Q",
    "Meta+A", "Meta+D", "Meta+M",
    "Ctrl+Alt+F1", "Ctrl+Alt+F2", "Ctrl+Alt+F3",
]))


def shortcut_box(placeholder=""):
    """The field a global shortcut is typed or picked in."""
    box = QComboBox()
    box.setEditable(True)
    box.addItems(SHORTCUTS)
    box.setCurrentText("")
    if placeholder:
        box.lineEdit().setPlaceholderText(placeholder)
    return box


class ShortcutsTab(Tab):

    def __init__(self, conf):
        super().__init__(conf)
        # Filled in by add() as the tabs are built: which combination box,
        # status label and "nothing installed" line belong to each of the
        # global shortcuts.
        self.rows = {}
        # Empty where there is no register to install into, which is what
        # keeps the two buttons off a window that has nothing for them to do.
        self.buttons = {}
        layout = QVBoxLayout(self)
        # Both keys in one form, the way the Meeting and Agent tabs already lay
        # theirs out. Two forms would give each row a label column of its own,
        # and two combination boxes starting at different places read as two
        # unrelated settings rather than the pair they are.
        form = QFormLayout()
        self.add(
            form, "toggle", t("Start and stop"),
            t("No global shortcut installed."), placeholder="Ctrl+Space",
        )
        # Stopping is what sends the recording off to be transcribed, and that
        # is the step there is no taking back. By the time the tray menu is
        # open the sentence you did not mean to dictate is already on its way.
        self.add(
            form, "cancel", t("Discard the recording"),
            t("No global shortcut installed. The tray menu discards it too."),
            tooltip=t("Throws the recording away without transcribing it. Works "
                      "on a dictation and on a command for the agent alike, "
                      "whichever is running."),
        )
        self.add(
            form, "pause", t("Pause and resume"),
            t("No global shortcut installed. The tray menu pauses it too."),
            tooltip=t("Holds the recording without ending it. Nothing said "
                      "while it is paused is kept, and the clock stops with it."),
        )
        layout.addLayout(form)

        self.evdev_enabled = QCheckBox(t(
            "Use the built-in listener (/dev/input), for when the KDE shortcut is "
            "not active yet"
        ))
        self.evdev_enabled.setToolTip(t(
            "Works immediately, no session restart. The only difference: the key "
            "combination also reaches the focused application."
        ))
        if hotkey.listener_required():
            # Nothing to fall back to here, so there is no choice to offer: the
            # box would turn the shortcuts off and nothing else.
            self.evdev_enabled.setText(t("The shortcuts are held by Dikte itself "
                                         "while it is running"))
            self.evdev_enabled.setToolTip("")
            self.evdev_enabled.setChecked(True)
            self.evdev_enabled.setEnabled(False)
        layout.addWidget(self.evdev_enabled)

        if hotkey.installable():
            note = QLabel(t(
                "KWin only reads shortcut settings at startup. After 'Install' the "
                "shortcut shows up under System Settings → Shortcuts, but it will not "
                "fire until you log out and back in. Until then, use the built-in listener."
            ))
            note.setWordWrap(True)
            layout.addWidget(note)
        layout.addStretch(1)

    def add(self, form, which, label, missing, placeholder="", tooltip=""):
        """One global shortcut: the combination, Install, Remove, and a line
        saying what the desktop has registered. `missing` is what that line
        says when nothing is."""
        box = shortcut_box(placeholder or t("none"))
        if tooltip:
            box.setToolTip(tooltip)
        # Only where there is a register to install into. On Windows the
        # shortcut is held by this process and goes away with it, so the
        # buttons had nothing to do: one showed an empty message box and the
        # other removed something that was never there.
        if hotkey.installable():
            install = QPushButton(t("Install as a {desktop} shortcut",
                                    desktop=hotkey.desktop_name()))
            install.clicked.connect(lambda: self.install(which))
            remove = QPushButton(t("Remove"))
            remove.clicked.connect(lambda: self.remove(which))
            self.buttons[which] = (install, remove)
            form.addRow(label, row(box, install, remove))
        else:
            form.addRow(label, box)
        status = QLabel("")
        status.setWordWrap(True)
        form.addRow(status)
        self.rows[which] = (box, status, missing)
        return box

    def load(self):
        for which, (box, _status, _missing) in self.rows.items():
            box.setCurrentText(self.conf[hotkey.SHORTCUTS[which].setting])
        self.evdev_enabled.setChecked(self.conf["evdev_hotkey"])
        for which in self.rows:
            self.refresh(which)

    def entered(self):
        entered = {}
        # Left empty, only the toggle falls back to a default: the application
        # is unusable without it. The other three stay empty, which is what
        # turns them off.
        for which, (box, _status, _missing) in self.rows.items():
            spec = hotkey.SHORTCUTS[which]
            entered[spec.setting] = box.currentText().strip() or spec.fallback
        entered["evdev_hotkey"] = self.evdev_enabled.isChecked()
        return entered

    def unparseable(self):
        """The first combination typed that Dikte cannot listen for here,
        or "" when every box holds one it can."""
        for box, _status, _missing in self.rows.values():
            typed = box.currentText().strip()
            if typed and not hotkey.parses(typed):
                return typed
        return ""

    def install(self, which):
        spec = hotkey.SHORTCUTS[which]
        box, _status, _missing = self.rows[which]
        combo = box.currentText().strip() or spec.fallback
        if not combo:
            QMessageBox.information(self, t("Shortcut"),
                                    t("Type a key combination first."))
            return
        clashes = hotkey.conflicting_shortcuts(combo, spec.desktop_id)
        if clashes:
            answer = QMessageBox.question(
                self, t("Shortcut conflict"),
                t("{shortcut} is also used by:\n\n{list}\n\nInstall anyway?",
                  shortcut=combo, list="\n".join(clashes[:6])),
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        ok, message = hotkey.install_shortcut(
            combo, ipc.command_for(spec.verb), name=spec.name,
            desktop_id=spec.desktop_id,
        )
        QMessageBox.information(self, t("Shortcut"), message)
        if ok:
            self.conf.merge({spec.setting: combo}, {})   # this key alone
            self.conf.save()
        self.refresh(which)

    def remove(self, which):
        hotkey.remove_shortcut(hotkey.SHORTCUTS[which].desktop_id)
        self.refresh(which)

    def refresh(self, which):
        box, status, missing = self.rows[which]
        if not hotkey.installable():
            # There is nothing registered anywhere to report, and saying so
            # read as a shortcut that was not working while it worked fine.
            combination = box.currentText().strip()
            status.setText(
                t("Held by Dikte while it is running: {shortcut}",
                  shortcut=combination) if combination
                else t("Not set.")
            )
            return
        current = hotkey.shortcut_status(hotkey.SHORTCUTS[which].desktop_id)
        status.setText(
            t("Registered in {desktop}: {shortcut}",
              desktop=hotkey.desktop_name(), shortcut=current) if current
            else missing
        )
