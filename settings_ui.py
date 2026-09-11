"""The settings window: ten tabs, one Save.

Each tab is a module of its own and answers for the settings it shows -
load() fills it in, entered() reads it back - and the window is what reads
them all together: the snapshot taken when the window is filled in, the
merge a Save writes, and the threads a close calls off.
"""

import sys

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QMessageBox, QTabWidget, QVBoxLayout

import config as cfg
import theme
import trayicon
from i18n import t
from settings_agent import AgentTab
from settings_api import ApiTab
from settings_file import FileTab
from settings_general import GeneralTab
from settings_history import HistoryTab
from settings_meeting import MeetingTab
from settings_minutes import MinutesTab
from settings_profiles import ProfilesTab
from settings_rules import RulesTab
from settings_shortcuts import ShortcutsTab


class SettingsWindow(QDialog):
    applied = pyqtSignal()

    # The tabs by name, in the order they are added: what a caller that
    # means a tab by name is held to, here and in the home window.
    TAB_NAMES = ("general", "api", "rules", "profiles", "agent", "meeting",
                 "minutes", "file", "shortcuts", "history")

    def __init__(self, conf, meetings=None, parent=None):
        super().__init__(parent)
        self.conf = conf
        self.setWindowTitle(t("Dikte Settings"))
        # A palette chosen under General paints this window; "system" - the
        # default - is the platform's own look, applied by not applying
        # anything. The platform palette is kept so a Save that goes back to
        # it can put it back.
        self._native_palette = self.palette()
        self._paint()
        # On the window itself rather than only on the application, so it is
        # right whoever opened it. Nothing set either, so the title bar and
        # the taskbar button both showed the stock icon Windows gives a
        # program that never said - the icon on the executable is a different
        # thing and never reaches a running window.
        self.setWindowIcon(trayicon.application())
        self.resize(680, 640)

        # First, because the Agent and Meeting tabs each put a shortcut row
        # of theirs on it.
        self.shortcuts = ShortcutsTab(conf)
        self.general = GeneralTab(conf)
        self.api = ApiTab(conf)
        self.rules = RulesTab(conf)
        self.profiles = ProfilesTab(conf)
        self.agent = AgentTab(conf, self.shortcuts)
        self.meeting = MeetingTab(conf, self.shortcuts)
        self.minutes = MinutesTab(conf, meetings)
        self.file = FileTab(conf)
        self.history = HistoryTab(conf)
        # What the window loads, reads and stops, in the order they are shown.
        self.pages = (self.general, self.api, self.rules, self.profiles,
                      self.agent, self.meeting, self.minutes, self.file,
                      self.shortcuts, self.history)

        tabs = self.tabs = QTabWidget(self)
        tabs.addTab(self.general, t("General"))
        self.api_tab_index = tabs.addTab(self.api, t("API and models"))
        tabs.addTab(self.rules, t("Cleanup rules"))
        tabs.addTab(self.profiles, t("Profiles"))
        tabs.addTab(self.agent, t("Agent"))
        tabs.addTab(self.meeting, t("Meeting"))
        tabs.addTab(self.minutes, t("Minutes"))
        tabs.addTab(self.file, t("Audio file"))
        tabs.addTab(self.shortcuts, t("Shortcuts"))
        tabs.addTab(self.history, t("History"))
        # Where a caller that means a tab by name - the home window's gear
        # and deep links - lands. The add order above is the truth; this
        # names it, against TAB_NAMES which holds the order.
        self.tab_index = dict(zip(self.TAB_NAMES, range(self.tabs.count())))

        # The minutes follow the cleanup provider, and the one OpenRouter
        # list serves both boxes that offer its models.
        self.api.cleaner_changed.connect(self.meeting.follow_cleaner)
        self.api.openrouter_models.connect(self.meeting.offer_models)
        # And the one answer from agy serves both boxes that offer its models.
        self.api.agy_models.connect(self.agent.offer_agy_models)

        # Save keeps the window open, so the window is closed with the titlebar
        # cross (or Escape) instead. A "Cancel" next to it would be a lie: the
        # settings are already on disk by then.
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("Save"))
        buttons.accepted.connect(self._save)

        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)

        self._load()
        # On a machine where nothing can transcribe yet, this window was opened
        # because of that, so open it on the tab that fixes it.
        if not conf.transcribe_ready():
            self.tabs.setCurrentIndex(self.api_tab_index)

    # ---- load / save ----------------------------------------------------

    def _load(self):
        for page in self.pages:
            page.load()
        # What the widgets were filled with, read the same way Save reads
        # them: the two readings side by side are how Save tells the keys the
        # user changed in this window from the ones to pass through from
        # disk. Taken last, so nothing after this populates a widget.
        self._snapshot = self._entered()

    def _paint(self):
        """This window in the chosen palette, or back in the platform's own
        when the choice is the system look."""
        name = self.conf["ui_theme"]
        if name == theme.SYSTEM:
            # The stylesheet goes first and the platform's palette over it:
            # a stylesheet removed re-polishes the window, and removed after
            # the palette came back it clobbered it - the window kept the
            # theme the user had just left, its labels black on it.
            self.setStyleSheet("")
            self.setPalette(self._native_palette)
        else:
            theme.apply(self, name)

    def _entered(self):
        """Every setting the window has a widget for, as Save stores it.

        One reading of it is taken when the window is filled in and another
        when Save is pressed; a key that moved between the two is a key the
        user edited, and no other key is the window's to write.
        """
        entered = {}
        for page in self.pages:
            entered.update(page.entered())
        return entered

    def _save(self):
        # Before anything is written down, so a combination that is turned
        # away leaves the settings exactly as they were rather than half
        # changed. Nothing checked at all before: a combination naming a key
        # this platform has no code for saved, said it had saved, and then
        # never fired.
        typed = self.shortcuts.unparseable()
        if typed:
            QMessageBox.warning(
                self, t("Dikte Settings"),
                t("{shortcut} is not a combination Dikte can listen for "
                  "here, so nothing was saved.", shortcut=typed),
            )
            return

        # The keys whose widgets moved since the window was filled in are
        # written over the file as it stands now; the rest pass through from
        # it, so a setting changed outside the window meanwhile - on the
        # command line, say - survives this Save. The shared conf ends up
        # holding the merged state.
        conf = self.conf
        entered = self._entered()
        conf.merge(entered, self._snapshot)
        # The line on the Meeting tab names the model that writes the
        # minutes, which what was just saved may have changed. Reads only:
        # nothing here decides what a Save writes.
        self.api.show_cleaner()
        try:
            conf.save()
        except OSError as exc:
            # A disk that is full or a list that could not be set: said
            # here, where the Save was pressed. The merged values stay in
            # this conf and in the widgets, for the next press to write.
            QMessageBox.warning(self, t("Dikte Settings"),
                                t("Could not save the settings: {error}",
                                  error=exc))
            return
        # The edits this Save wrote are on disk now, so they are what the
        # window was filled with as far as the next Save is concerned: read
        # against them, and a Save that touches nothing further leaves a
        # change made outside the window in between alone.
        self._snapshot = entered
        # The theme a Save chose paints the window it was chosen in, not the
        # next one: a setting that only lands after a close and a reopen
        # reads as a setting that does nothing.
        self._paint()
        # A lowered limit should bite now, not on the next dictation.
        try:
            cfg.trim_history(conf["history_limit"])
        except OSError as exc:
            print(f"dikte: could not trim the history ({exc})", file=sys.stderr)
        self.history.reload()  # the trim may just have dropped rows from the list
        self.applied.emit()
        QMessageBox.information(self, t("Dikte Settings"), t("Saved successfully."))

    def done(self, result):
        """Call off the threads that are reporting back to this window.

        A download and a file transcription each run on one, and each holds a
        signal belonging to a tab of this window. The application drops its
        reference when the window closes, which deletes what is underneath
        that signal, so the next report raises from inside the worker.
        Telling them to stop is both how the thread ends tidily and how the
        part file it was filling gets thrown away rather than left there.

        Here rather than in closeEvent because every way a dialog closes
        ends here - the close button through closeEvent and reject(), Escape
        through reject() alone - and the finished signal the application
        lets go of the window on is emitted below this line.
        """
        for page in self.pages:
            page.stop()
        super().done(result)
