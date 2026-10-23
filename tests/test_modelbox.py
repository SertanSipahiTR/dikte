"""The box that lists the local models: the grouping and the marks ported
from upstream's v2 (PORTS.md) - what a heading is and is not, which row
carries the recommendation, and what the row of a model too big for this
machine says about itself."""

import threading
import time
import unittest

from PyQt6.QtWidgets import QApplication

import ggml
import hub
import modelbox
from i18n import t
from tests.support import DikteTest

_app = QApplication.instance() or QApplication([])

MB = 1024 * 1024


def item(name, size):
    return hub.Item(name, "", size, "")


def pump(seconds=0.5):
    """Let the lists fetched on threads land, through the event queue."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _app.processEvents()
        time.sleep(0.01)


class TheGroupedList(DikteTest):

    def whisper_box(self, items):
        box = modelbox.LocalModelBox(
            ggml.WHISPER, t("Speech to text"), lambda: items,
            ggml.whisper_model_path)
        box.load("")
        return box

    def test_the_recommendation_sits_on_top_as_a_row_of_its_own(self):
        """Somebody who does not want to choose between models or
        quantisations can stop reading at the first row."""
        items = [item("ggml-tiny.bin", 80 * MB),
                 item("ggml-large-v3-turbo-q5_0.bin", 600 * MB),
                 item("ggml-medium-q5_0.bin", 500 * MB)]
        self.patch_attr(ggml, "total_memory", lambda: 32 * ggml.GB)
        box = self.whisper_box(items)
        box._fill_models(items)
        self.assertEqual(box.model.itemText(0),
                         t("Recommended for this machine"))
        self.assertIn(t("recommended"), box.model.itemText(1))
        self.assertEqual(box.model.itemData(1), "ggml-large-v3-turbo-q5_0.bin")

    def test_a_heading_names_the_group_and_cannot_be_chosen(self):
        items = [item("ggml-medium-q5_0.bin", 500 * MB),
                 item("ggml-medium-q5_1.bin", 520 * MB)]
        self.patch_attr(ggml, "total_memory", lambda: 32 * ggml.GB)
        box = self.whisper_box(items)
        box._fill_models(items)
        # The recommendation for the machine first, then the family its own
        # row: a heading is bold, holds no data, and cannot be chosen.
        self.assertEqual(box.model.itemText(0),
                         t("Recommended for this machine"))
        self.assertEqual(box.model.itemData(1), "ggml-medium-q5_0.bin")
        self.assertEqual(box.model.itemText(2), "medium")
        self.assertFalse(box.model.model().item(2).isEnabled())
        self.assertIsNone(box.model.itemData(2))
        # And what Save reads is a model, never the heading above it.
        self.assertTrue(box.selected())

    def test_a_model_too_big_for_this_machine_says_so(self):
        """The mark is advice about the row, not a lock on it: a model that
        does not fit the number still fits once something else closes."""
        items = [item("ggml-large-v3-q5_0.bin", 1100 * MB),
                 item("ggml-small-q5_1.bin", 200 * MB)]
        # A 3 GB machine: half less a gigabyte leaves half a gigabyte.
        self.patch_attr(ggml, "total_memory", lambda: 3 * ggml.GB)
        box = self.whisper_box(items)
        box._fill_models(items)
        big = box.model.findData("ggml-large-v3-q5_0.bin")
        self.assertGreaterEqual(big, 0)
        self.assertIn(t("too big for this machine"), box.model.itemText(big))
        small = box.model.findData("ggml-small-q5_1.bin")
        self.assertNotIn(t("too big for this machine"),
                         box.model.itemText(small))

    def test_the_marks_a_row_carries(self):
        """What it weighs, what a weight holds, the verdicts last - the row
        reads the same whichever publisher spelled the quantisation."""
        self.patch_attr(ggml, "total_memory", lambda: 32 * ggml.GB)
        box = self.whisper_box([item("ggml-small.en-q5_1.bin", 200 * MB)])
        box._fill_models([item("ggml-small.en-q5_1.bin", 200 * MB)])
        text = box.model.itemText(box.model.findData("ggml-small.en-q5_1.bin"))
        self.assertIn(t("{bits}-bit", bits=5), text)
        self.assertIn(t("English only"), text)
        # A whisper file with no mark at all is the full 16-bit model.
        box._fill_models([item("ggml-medium.bin", 800 * MB)])
        self.assertIn(t("{bits}-bit", bits=16),
                      box.model.itemText(box.model.findData("ggml-medium.bin")))

    def test_the_selection_stays_within_its_publisher(self):
        """Carried across a publisher change, a model that repository does
        not publish would come back as "not downloaded" and stay selected:
        the box would look untouched by the change."""
        items_a = [item("model-of-A-q4.gguf", 400 * MB)]
        items_b = [item("model-of-B-q4.gguf", 300 * MB)]
        box = modelbox.LocalModelBox(
            ggml.LLAMA, t("Cleanup model"), lambda repo: items_a,
            ggml.llm_model_path, repos=lambda: ["a/repo", "b/repo"])
        box.load("model-of-A-q4.gguf", "a/repo")
        box._fill_models(items_a)
        self.assertEqual(box.selected(), "model-of-A-q4.gguf")
        # The publisher changes; the list that arrives is the other one's.
        box.repo.blockSignals(True)
        box.repo.setCurrentText("b/repo")
        box.repo.blockSignals(False)
        box._fill_models(items_b)
        self.assertLess(box.model.findData("model-of-A-q4.gguf"), 0,
                        "the other publisher's list carries the old choice")
        self.assertTrue(box.selected())

    def test_a_refill_does_not_grow_the_list(self):
        """The recommendation repeats its row inside its group, and the
        refill after a download or a delete feeds the rows back in: without
        a dedupe every refill doubled the duplicates, and the list grew
        without bound inside one window session (found in review)."""
        items = [item("ggml-tiny.bin", 80 * MB),
                 item("ggml-large-v3-turbo-q5_0.bin", 600 * MB),
                 item("ggml-medium-q5_0.bin", 500 * MB)]
        self.patch_attr(ggml, "total_memory", lambda: 32 * ggml.GB)
        box = self.whisper_box(items)
        box._fill_models(items)
        rows = box.model.count()
        box._fill_models_from_current()
        box._fill_models_from_current()
        self.assertEqual(box.model.count(), rows)


class ThePublisherLists(DikteTest):
    """What a publisher's list does to the box when it lands."""

    def llm_box(self, quants, repos):
        self.patch_attr(ggml, "llm_repos", lambda: list(repos))
        box = modelbox.LocalModelBox(
            ggml.LLAMA, t("Cleanup model"), quants, ggml.llm_model_path,
            repos=lambda: list(repos))
        self.addCleanup(box.hide)
        return box

    def test_a_late_list_for_a_publisher_left_behind_is_not_shown(self):
        """Publisher A asked for, B chosen before A answered: A's files
        appeared under B, the saved B model showed as chosen but missing,
        and its Download did nothing. A list answers for the publisher it
        was asked for, and one no longer chosen is dropped."""
        release_a = threading.Event()
        lists = {"a/repo": [item("A-q4.gguf", 400 * MB)],
                 "b/repo": [item("B-q4.gguf", 300 * MB)]}

        def quants(repo):
            if repo == "a/repo":
                release_a.wait(5)
            return lists[repo]

        box = self.llm_box(quants, list(lists))
        box.load("", "a/repo")
        box.show()                          # the list for a/repo goes out, held
        box.repo.setCurrentText("b/repo")   # another publisher is chosen
        pump()
        release_a.set()                     # and a/repo answers late
        pump()
        self.assertEqual(box.repository(), "b/repo")
        names = [box.model.itemData(row) for row in range(box.model.count())]
        self.assertNotIn("A-q4.gguf", names)
        self.assertEqual(box.selected(), "B-q4.gguf")

    def test_coming_back_to_a_publisher_brings_back_its_choice(self):
        """Browsing to another publisher and back replaced a downloaded,
        saved model with the recommended one that was not downloaded -
        and a Save then broke the cleanup that had worked."""
        lists = {"a/repo": [item("A-q4.gguf", 400 * MB), item("A-q8.gguf", 800 * MB)],
                 "b/repo": [item("B-q4.gguf", 300 * MB)]}
        self.patch_attr(ggml, "total_memory", lambda: 32 * ggml.GB)
        box = self.llm_box(lambda repo: lists[repo], list(lists))
        box.load("A-q8.gguf", "a/repo")
        box._fill_models(lists["a/repo"])
        self.assertEqual(box.selected(), "A-q8.gguf")
        for repo in ("b/repo", "a/repo"):
            box.repo.blockSignals(True)
            box.repo.setCurrentText(repo)
            box.repo.blockSignals(False)
            box._fill_models(lists[repo])
        self.assertEqual(box.selected(), "A-q8.gguf")

    def test_a_failed_list_does_not_leave_the_last_publishers_rows(self):
        """A 404 for a publisher typed wrong left the previous publisher's
        files on offer under the new name, and a Save wrote the two
        together."""
        lists = {"a/repo": [item("A-q4.gguf", 400 * MB), item("A-q8.gguf", 800 * MB)]}
        box = self.llm_box(lambda repo: lists[repo], ["a/repo", "b/typo"])
        box.load("A-q8.gguf", "a/repo")
        box._fill_models(lists["a/repo"])
        box.repo.blockSignals(True)
        box.repo.setCurrentText("b/typo")
        box.repo.blockSignals(False)
        box._on_listed([("models", [], "b/typo")], "HTTP 404")
        names = [box.model.itemData(row) for row in range(box.model.count())]
        self.assertNotIn("A-q4.gguf", names)
        self.assertIn("404", box.status.text())

    def test_a_failed_list_does_not_choose_for_its_publisher(self):
        """The refill after a failed list picks a row from what is on this
        disk: no choice made in that publisher. When its list comes after
        all, its own recommendation is what is chosen."""
        lists = {"a/repo": [item("A-q4.gguf", 400 * MB), item("A-q8.gguf", 800 * MB)],
                 "b/repo": [item("B-q4.gguf", 300 * MB)]}
        self.patch_attr(ggml, "total_memory", lambda: 32 * ggml.GB)
        on_disk = ggml.llm_model_path("A-q8.gguf")
        on_disk.parent.mkdir(parents=True, exist_ok=True)
        on_disk.write_bytes(b"x" * 64)
        box = self.llm_box(lambda repo: lists[repo], list(lists))
        box.load("A-q8.gguf", "a/repo")
        box._fill_models(lists["a/repo"])
        box.repo.blockSignals(True)
        box.repo.setCurrentText("b/repo")
        box.repo.blockSignals(False)
        box._on_listed([("models", [], "b/repo")], "HTTP 503")
        box._on_listed([("models", lists["b/repo"], "b/repo")], "")
        self.assertEqual(box.selected(), "B-q4.gguf")

    def test_a_model_set_by_hand_reads_as_ready(self):
        """A path of one's own in the configuration is ready where the
        path says, as the servers read it: not "not downloaded", with a
        Download that does nothing."""
        own = self.path("shared", "gemma-own.gguf")
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_bytes(b"x" * 64)
        box = self.llm_box(lambda repo: [], ["a/repo"])
        box.load(str(own), "a/repo")
        self.assertEqual(box.selected(), str(own))
        self.assertFalse(box.download_button.isEnabled())
        self.assertFalse(box.delete_button.isEnabled())
        self.assertIn(t("Ready: {name}.", name=str(own)), box.status.text())

    def test_a_list_that_could_not_be_fetched_says_why(self):
        """The reason a list failed was written and overwritten in the same
        breath by the line about the model: nobody saw the 404."""
        def quants(repo):
            raise ggml.LocalError("Hugging Face answered HTTP 404.")

        box = self.llm_box(quants, ["a/repo"])
        box.load("", "a/repo")
        box.show()
        pump()
        self.assertIn("404", box.status.text())

    def test_download_error_and_cancel_stay_visible_after_rows_refresh(self):
        box = self.llm_box(lambda repo: [item("A-q4.gguf", 400 * MB)],
                           ["a/repo"])
        box.load("A-q4.gguf", "a/repo")
        box._fill_models([item("A-q4.gguf", 400 * MB)])
        box._downloading = True
        box._on_finished("", "HTTP 503 while downloading")
        self.assertIn("503", box.status.text())
        self.assertTrue(box.download_button.isEnabled())
        box._downloading = True
        box._on_finished("", "")
        self.assertEqual(box.status.text(), t("Download stopped."))
        self.assertTrue(box.download_button.isEnabled())

    def test_older_list_for_the_same_publisher_cannot_replace_newer_one(self):
        first_started = threading.Event()
        release_first = threading.Event()
        calls = 0

        def quants(_repo):
            nonlocal calls
            calls += 1
            if calls == 1:
                first_started.set()
                release_first.wait(2)
                return [item("old-q4.gguf", 400 * MB)]
            return [item("new-q4.gguf", 300 * MB)]

        box = self.llm_box(quants, ["a/repo"])
        box.load("", "a/repo")
        box._fetch_models("a/repo")
        self.assertTrue(first_started.wait(1))
        box._fetch_models("a/repo")
        pump()
        self.assertGreaterEqual(box.model.findData("new-q4.gguf"), 0)
        release_first.set()
        pump()
        self.assertLess(box.model.findData("old-q4.gguf"), 0)


if __name__ == "__main__":
    unittest.main()
