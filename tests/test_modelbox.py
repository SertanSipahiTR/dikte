"""The box that lists the local models: the grouping and the marks ported
from upstream's v2 (PORTS.md) - what a heading is and is not, which row
carries the recommendation, and what the row of a model too big for this
machine says about itself."""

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


if __name__ == "__main__":
    unittest.main()
