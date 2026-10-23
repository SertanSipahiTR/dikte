"""The box on the API tab that lists, downloads and deletes a local model.

One class for whisper.cpp and llama.cpp, because the job is the same one
twice: say whether the program is here, offer the models somebody publishes,
fetch the chosen one, and stay usable while a gigabyte arrives.
"""

import os
import pathlib
import threading

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QWidget,
)

import ggml
from i18n import t


class LocalModelBox(QGroupBox):
    """The program, the model, and the two downloads that put them there.

    One class for whisper.cpp and llama.cpp, because the job is the same one
    twice: say whether the program is here, offer the models somebody publishes,
    fetch the chosen one, and stay usable while a gigabyte arrives. Nothing is
    listed in the source; `repos` and `models` are asked at the moment the box is
    opened, so a model published this morning is in the list this afternoon.
    """

    _listed = pyqtSignal(list, str)
    _quants = pyqtSignal(list, str)
    # qint64 rather than int, which is C++'s 32-bit one: a 2.3 GB model is more
    # than fits in it, and the count comes out the far side negative.
    _progress = pyqtSignal("qint64", "qint64")
    _finished = pyqtSignal(str, str)
    _installed = pyqtSignal(str, str)

    changed = pyqtSignal()

    def __init__(self, program, title, models, model_path, repos=None, parent=None):
        super().__init__(title, parent)
        self.program = program
        self._models = models          # () -> [hub.Item], or (repo) -> [hub.Item]
        self._path_of = model_path     # (name, directory) -> Path
        self._models_dir = ""          # this window's choice, never a global
        self._repos = repos            # None, or () -> [repo id]
        self._downloading = False
        self._pending = False
        self._stop = False
        self._wanted = ""              # the model to select once a list arrives
        self._chosen_in = ""           # the publisher the selected model is from
        self._chosen_for = {}          # publisher -> the model chosen in it
        self._model_fetch_number = 0   # rejects older lists for the same publisher

        form = QFormLayout(self)

        self.program_label = QLabel("")
        self.program_label.setWordWrap(True)
        self.install_button = QPushButton(t("Download"))
        self.install_button.clicked.connect(self._install_program)
        form.addRow(t("Program"), self._side_by_side(self.program_label,
                                                     self.install_button))

        if self._repos is not None:
            self.repo = QComboBox()
            self.repo.setEditable(True)
            self.repo.setToolTip(t("A Hugging Face repository of GGUF files. The "
                                   "list is fetched; any other one can be typed in."))
            self.repo.currentTextChanged.connect(self._repo_changed)
            form.addRow(t("Publisher"), self.repo)

        self.model = QComboBox()
        self.download_button = QPushButton(t("Download"))
        self.download_button.clicked.connect(self._download)
        self.delete_button = QPushButton(t("Delete"))
        self.delete_button.clicked.connect(self._delete)
        form.addRow(t("Model"), self._side_by_side(self.model,
                                                   self.download_button,
                                                   self.delete_button))
        self.model.currentIndexChanged.connect(self._model_changed)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        form.addRow(self.status)

        self._listed.connect(self._on_listed)
        self._quants.connect(self._on_listed)
        self._progress.connect(self._on_progress)
        self._finished.connect(self._on_finished)
        self._installed.connect(self._on_installed)

    @staticmethod
    def _fit_popup(combo):
        """Let the list that drops down be as wide as its longest row.

        A combo box hands its own width to the list under it and elides
        whatever does not fit, which lands in the middle of the name:
        `ggml-org/Qwen....7B-Base-GGUF` is not a model anybody can choose
        between. The box itself stays the width the form gave it.
        """
        view = combo.view()
        view.setTextElideMode(Qt.TextElideMode.ElideNone)
        metrics = combo.fontMetrics()
        widest = max((metrics.horizontalAdvance(combo.itemText(row))
                      for row in range(combo.count())), default=0)
        # Room for the frame and for a scroll bar, which a long list will have.
        view.setMinimumWidth(widest + view.verticalScrollBar().sizeHint().width() + 24)

    @staticmethod
    def _side_by_side(*widgets):
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        for index, widget in enumerate(widgets):
            layout.addWidget(widget, 1 if index == 0 else 0)
        holder = QWidget()
        holder.setLayout(layout)
        return holder

    # ---- what is here ----------------------------------------------------

    def selected(self):
        return self.model.currentData() or ""

    def repository(self):
        return self.repo.currentText().strip() if self._repos is not None else ""

    def _model_path(self, name):
        return self._path_of(name, self._models_dir)

    @property
    def downloading(self):
        return self._downloading

    def set_models_dir(self, directory=""):
        """Preview this folder without moving files or changing running jobs."""
        chosen = str(ggml.models_dir(directory))
        if self._downloading:
            return False
        self._models_dir = chosen
        self._fill_models_from_current()
        return True

    def load(self, model, repo=""):
        """Show what is stored. What else is on offer is asked for on the way up.

        Nothing is fetched here: building the settings window is not the same as
        opening it, and a list nobody is looking at is not worth a request. What
        is already on this disk is shown straight away either way.
        """
        self._model_fetch_number += 1
        self._wanted = model
        self._pending = True
        self._show_program()
        if self._repos is not None:
            self.repo.blockSignals(True)
            self.repo.clear()
            # The ones that fit this machine first (PORTS.md): a machine that
            # cannot hold the best one is shown the one it can.
            self.repo.addItems(list(ggml.suggested_llm()))
            self.repo.setCurrentText(repo or ggml.SUGGESTED_LLM[0])
            self.repo.blockSignals(False)
            self._fit_popup(self.repo)
        # The stored choice is the stored publisher's: browsing to another
        # one and back brings it back rather than the recommendation.
        self._chosen_for = {self.repository(): model} if model else {}
        self._fill_models([])

    def showEvent(self, event):
        super().showEvent(event)
        if self._pending:
            self._pending = False
            if self._repos is not None:
                self._fill_repos(self.repository())
            self._fetch_models(self.repository())

    def _show_program(self):
        path = ggml.program_path(self.program)
        if not path:
            self.program_label.setText(t("Not installed."))
            self.install_button.setVisible(True)
            return
        self.install_button.setVisible(not ggml.installed_program(self.program)
                                       and not ggml.system_program(self.program))
        if ggml.system_program(self.program):
            # Worth saying which one is running: a distribution package is built
            # for this machine and may reach the graphics card, while the
            # released binaries carry processor backends only.
            self.program_label.setText(t("Installed on the system: {path}", path=path))
        else:
            self.program_label.setText(
                t("Downloaded, version {version}.",
                  version=ggml.installed_version(self.program) or "?"))

    # ---- the lists -------------------------------------------------------

    def _sections(self, items, best):
        """[(heading, [Item])]: the model families, the recommendation on top.

        The list arrives sorted by size and nothing else, which for whisper
        interleaves the models: `large-v3-turbo-q5_0` lands between the two
        `medium` quantisations, half a screen away from the turbo model it is
        a copy of. Grouping puts the choice of model above the choice of
        quantisation, and the row this machine should take goes on top, where
        somebody who does not want to make either choice can stop reading.
        """
        if not items:
            return []
        groups = (ggml.whisper_groups(items) if self.program is ggml.WHISPER
                  else [("", items)])
        # A publisher with one file on offer is not a choice, and a row of its
        # own above the only row there is would be the same model twice.
        top = [i for i in items if i.name == best] if len(items) > 1 else []
        if not top:
            return groups
        if len(groups) == 1 and not groups[0][0]:
            groups = [(t("Everything this publisher offers"), groups[0][1])]
        return [(t("Recommended for this machine"), top)] + groups

    def _suggested(self):
        """The name to prefer when it is on offer, or "" for whatever fits.

        This line's whisper builds are processor builds (PORTS.md): a Vulkan
        runtime on the machine is not a card they can reach, so the
        recommendation never swings on one.
        """
        if self.program is not ggml.WHISPER:
            return ""
        return ggml.suggested_whisper(graphics="")

    def _add_heading(self, text):
        """A row that names the group under it and cannot be chosen."""
        self.model.addItem(text)
        row = self.model.count() - 1
        font = self.model.font()
        font.setBold(True)
        self.model.setItemData(row, font, Qt.ItemDataRole.FontRole)
        entry = self.model.model().item(row)
        if entry is not None:
            entry.setEnabled(False)

    def _here(self, name):
        """Whether the model is on this disk: among the downloaded ones by
        its name, or - a path set in the configuration by hand - where the
        path says, which is where the servers read it."""
        if not name:
            return False
        if os.path.isabs(name):
            return ggml.have_model(pathlib.Path(name))
        return ggml.have_model(self._model_path(name))

    def _add_model(self, name, item, best):
        """One row: the file, what it weighs, and whether it is worth taking."""
        here = self._here(name)
        if here:
            marks = [t("downloaded")]
        elif item is None:
            # Chosen but neither here nor on offer: the file was deleted from
            # underneath, or the settings came from another machine.
            marks = [t("not downloaded")]
        else:
            marks = [ggml.human_size(item.size)]
        # `q5_1`, `Q4_K_M`, `MXFP4`, `BF16`: four spellings of the same thing
        # in one list, and the number is the whole of what any of them says. A
        # whisper file with no mark at all is the full 16-bit model, which is
        # the one convention here that a name does not carry.
        bits = ggml.bit_depth(name) or (16 if self.program is ggml.WHISPER
                                        else 0)
        if bits:
            marks.append(t("{bits}-bit", bits=bits))
        if ggml.ENGLISH_ONLY in name:
            marks.append(t("English only"))
        # The verdicts last, after everything the row is: what to do about the
        # row rather than what it holds. The size mark is a rule of thumb, not
        # a measurement - a model that fits the number can still crowd a
        # desktop doing something else with its memory.
        if item is not None and not here and not ggml.fits(item.size):
            marks.append(t("too big for this machine"))
        if name == best:
            marks.append(t("recommended"))
        self.model.addItem(f"{name}  ({', '.join(marks)})", name)
        self.model.setItemData(self.model.count() - 1, item,
                               Qt.ItemDataRole.UserRole + 1)

    def _first_model(self):
        """The first row that is a model rather than a heading."""
        for row in range(self.model.count()):
            if self.model.itemData(row):
                return row
        return -1

    def _fill_models(self, items):
        """One row per model, grouped, saying what it weighs and where it is."""
        # The recommendation repeats its row inside the group it belongs to,
        # and a refill after a download or a delete feeds the rows back in:
        # without this, every refill doubles the duplicates.
        seen, unique = set(), []
        for entry in items:
            name = self._model_path(entry.name).name
            if name not in seen:
                seen.add(name)
                unique.append(entry)
        items = unique
        # The selection is only worth carrying over within the publisher it was
        # made in. Carried across one, a model this repository does not publish
        # would be added back as "not downloaded" and selected again, and
        # changing the publisher would leave the model box looking untouched.
        same = self._repos is None or self.repository() == self._chosen_in
        wanted = (self._wanted or (self.selected() if same else "")
                  or self._chosen_for.get(self.repository(), ""))
        best = ggml.recommended(items, self._suggested()) if items else ""
        self.model.blockSignals(True)
        self.model.clear()
        listed = set()
        for heading, group in self._sections(items, best):
            if heading:
                self._add_heading(heading)
            for item in group:
                name = self._model_path(item.name).name
                self._add_model(name, item, best)
                listed.add(name)
        # A model that was downloaded and then dropped from the list upstream is
        # still on this disk and still works, so it stays on offer. So does one
        # that is chosen but not here: Save reads this box, and a row missing
        # here would quietly empty the setting rather than showing that the
        # model needs downloading again.
        on_disk = [name for name in self._on_disk() if name not in listed]
        if wanted and os.path.isabs(wanted) and wanted not in listed \
                and self._here(wanted):
            # A path set in the configuration by hand, on offer as it is:
            # Save reads this box.
            on_disk.append(wanted)
        extras = [(t("Already on this machine"), on_disk)]
        if wanted and wanted not in listed and not self._here(wanted):
            extras.append((t("Chosen, but not downloaded"), [wanted]))
        for heading, names in extras:
            if names and listed:
                self._add_heading(heading)
            for name in names:
                self._add_model(name, None, best)
        index = self.model.findData(wanted)
        if index < 0:
            index = self._first_model()
        if index >= 0:
            self.model.setCurrentIndex(index)
        self.model.blockSignals(False)
        self._fit_popup(self.model)
        if self.selected():
            self._chosen_in = self.repository()
        self._wanted = ""
        self._model_changed()

    def _remember_choice(self):
        if self.selected():
            self._chosen_for[self.repository()] = self.selected()

    def _fill_repos(self, current):
        def work():
            try:
                found = ggml.llm_repos()
            except TimeoutError:
                found = []
                error = t("Request timed out.")
            except Exception:
                found = []
                error = t("Unexpected error. Please try again.")
            else:
                error = ""
            try:
                self._listed.emit([("repos", found)], error)
            except RuntimeError:
                pass   # the box was deleted under a slow list; nothing to tell

        threading.Thread(target=work, daemon=True).start()

    def _repo_changed(self):
        if not self._downloading:
            self._fetch_models(self.repository())

    def _fetch_models(self, repo=""):
        self._model_fetch_number += 1
        number = self._model_fetch_number
        self.status.setText(t("Fetching the model list…"))

        def work():
            try:
                found = self._models(repo) if self._repos is not None else self._models()
            except ggml.LocalError as exc:
                message = str(exc)
            except TimeoutError:
                message = t("Request timed out.")
            except Exception:
                message = t("Unexpected error. Please try again.")
            else:
                message = ""
            try:
                # Said for the publisher it was asked for: the one on screen
                # may be another by the time it lands.
                self._quants.emit([("models", [] if message else found, repo,
                                    number)],
                                  message)
            except RuntimeError:
                pass   # the box was deleted under a slow list

        threading.Thread(target=work, daemon=True).start()

    def _on_listed(self, payload, error):
        kind, found, *asked = payload[0]
        if kind == "models" and len(asked) > 1 \
                and asked[1] != self._model_fetch_number:
            return
        if kind == "repos" and error:
            self.status.setText(error)
            return
        if kind == "models" and self._repos is not None and asked \
                and asked[0] != self.repository():
            # A list for a publisher no longer chosen: filling the box with
            # it put one publisher's files under another's name, the chosen
            # model showing as missing and its Download doing nothing.
            return
        if error:
            # What the publisher before offered is not this one's: the box
            # keeps what is on this disk and the choice made, the way
            # upstream empties it, and then says why the list could not be
            # had - after the buttons, which write their own line. The row
            # the refill lands on is picked from the disk, no choice made in
            # this publisher: what the box remembers is put back as it was.
            repo = self.repository()
            chosen_in, remembered = self._chosen_in, self._chosen_for.get(repo)
            self._fill_models([])
            self._chosen_in = chosen_in
            if remembered is None:
                self._chosen_for.pop(repo, None)
            else:
                self._chosen_for[repo] = remembered
            self.status.setText(error)
            return
        if kind == "repos":
            current = self.repo.currentText()
            self.repo.blockSignals(True)
            self.repo.clear()
            self.repo.addItems(found)
            self.repo.setCurrentText(current)
            self.repo.blockSignals(False)
            self._fit_popup(self.repo)
            return
        self._fill_models(found)

    def _on_disk(self):
        return (ggml.installed_whisper_models(self._models_dir)
                if self.program is ggml.WHISPER
                else ggml.installed_llm_models(self._models_dir))

    # ---- fetching --------------------------------------------------------

    def _install_program(self):
        self.install_button.setEnabled(False)
        self.program_label.setText(t("Downloading…"))

        def work():
            try:
                ggml.install_program(self.program, on_progress=self._report)
                self._installed.emit("", "")
            except ggml.LocalError as exc:
                self._installed.emit("", str(exc))
            except TimeoutError:
                self._installed.emit("", t("Request timed out."))
            except Exception:
                self._installed.emit("", t("Unexpected error. Please try again."))

        threading.Thread(target=work, daemon=True).start()

    def _on_installed(self, _, error):
        self.install_button.setEnabled(True)
        self._show_program()
        if error:
            self.program_label.setText(error)
        self.changed.emit()

    def _current_item(self):
        return self.model.currentData(Qt.ItemDataRole.UserRole + 1)

    def cancel_download(self):
        """Ask a running download to give up. Nothing, when none is."""
        if self._downloading:
            self._stop = True

    def _download(self):
        if self._downloading:
            self._stop = True
            return
        item = self._current_item()
        if item is None:
            return
        # Capture the destination before the worker starts: a later window or
        # settings change must not redirect an already requested download.
        target = self._model_path(item.name)
        self._downloading, self._stop = True, False
        self._refresh_buttons()
        self.changed.emit()

        def work():
            try:
                landed = ggml.download(item, target,
                                       on_progress=self._report,
                                       should_stop=lambda: self._stop)
                self._finished.emit(item.name if landed else "", "")
            except ggml.LocalError as exc:
                self._finished.emit("", str(exc))
            except TimeoutError:
                self._finished.emit("", t("Request timed out."))
            except Exception:
                self._finished.emit("", t("Unexpected error. Please try again."))

        threading.Thread(target=work, daemon=True).start()

    def _report(self, done, total):
        self._progress.emit(done, total)

    def _on_progress(self, done, total):
        share = f" ({done * 100 // total}%)" if total else ""
        text = t("Downloading: {done} of {total}{share}",
                 done=ggml.human_size(done), total=ggml.human_size(total or done),
                 share=share)
        if self._downloading:
            self.status.setText(text)
        else:
            self.program_label.setText(text)

    def _on_finished(self, name, error):
        self._downloading = False
        terminal = error or (t("Download stopped.") if not name else "")
        self._fill_models_from_current()
        if terminal:
            self.status.setText(terminal)
        self.changed.emit()

    def _fill_models_from_current(self):
        """Redraw the rows without asking anybody anything again."""
        items = [self.model.itemData(i, Qt.ItemDataRole.UserRole + 1)
                 for i in range(self.model.count())]
        self._wanted = self.selected()
        self._fill_models([i for i in items if i is not None])

    def _delete(self):
        name = self.selected()
        if not name or not ggml.have_model(self._model_path(name)):
            return
        if QMessageBox.question(self, t("Delete model"),
                                t("Delete {name} from this machine?", name=name)) \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            ggml.delete_model(self._model_path(name))
        except ggml.LocalError as exc:
            self.status.setText(str(exc))
        self._fill_models_from_current()
        self.changed.emit()

    def _model_changed(self):
        self._remember_choice()
        self._refresh_buttons()
        self.changed.emit()

    def _refresh_buttons(self):
        name = self.selected()
        here = self._here(name)
        # A file set by hand elsewhere is the user's, not this box's to delete.
        ours = here and not os.path.isabs(name)
        self.delete_button.setEnabled(ours and not self._downloading)
        self.download_button.setText(t("Stop") if self._downloading else t("Download"))
        self.download_button.setEnabled(self._downloading or (bool(name) and not here))
        if self._downloading:
            return
        if not name:
            self.status.setText(t("Nothing downloaded yet."))
        elif here:
            self.status.setText(t("Ready: {name}.", name=name))
        else:
            self.status.setText(t("{name} has not been downloaded yet.", name=name))
