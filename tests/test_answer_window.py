"""The window a question about selected text answers in.

What it must never do is paste on its own, or be talked into it by an Enter
meant for another window; what it must always do is give the text back, by
Copy, when Apply could not.
"""

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

import paste
from answer_window import AnswerWindow
from tests.support import DikteTest

_app = QApplication.instance() or QApplication([])


class AnswerWindows(DikteTest):
    def window(self, *args, **kwargs):
        window = AnswerWindow(*args, **kwargs)
        self.addCleanup(window.deleteLater)
        return window

    def test_an_edit_offers_apply_and_can_be_touched_up(self):
        window = self.window("make it polite", "Hello", selected="merhaba",
                             can_apply=True, apply_fn=lambda text: None)
        self.assertTrue(window.can_apply)
        self.assertFalse(window.answer.isReadOnly())

    def test_a_result_for_a_window_already_gone_reaches_nothing(self):
        """Apply and Copy finish on threads of their own, and the window may
        have been closed and deleted by then: the result has nobody to go
        to, and must not end in an error either."""
        self.patch_attr(paste, "copy", lambda text: None)

        def refuse(_text):
            raise paste.PasteError("refused")

        for apply_fn in (refuse, lambda text: None):
            window = AnswerWindow("x", "y", can_apply=True, apply_fn=apply_fn)
            sip.delete(window)
            for run in ("_apply_in_background", "_copy_in_background"):
                with self.subTest(run=run, fails=apply_fn is refuse):
                    getattr(window, run)("y")

    def test_an_answer_offers_no_apply_and_is_read_only(self):
        window = self.window("what is this", "A greeting.", selected="merhaba")
        self.assertFalse(window.can_apply)
        self.assertTrue(window.answer.isReadOnly())

    def test_no_button_is_pressed_by_an_enter_meant_for_another_window(self):
        window = self.window("x", "y", can_apply=True, apply_fn=lambda text: None)
        for button in (window.apply_button, window.copy_button, window.cancel_button):
            self.assertFalse(button.isDefault())
            self.assertFalse(button.autoDefault())
        self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertTrue(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

    def test_apply_sends_the_text_as_edited(self):
        got = []
        window = self.window("x", "Hello", selected="merhaba", can_apply=True,
                             apply_fn=got.append)
        window.answer.setPlainText("Hello there")
        window.apply()
        window._thread.join(2)
        self.assertEqual(got, ["Hello there"])
        self.assertFalse(window.isVisible())

    def test_a_refused_apply_brings_the_window_back_with_the_reason(self):
        def refuse(text):
            raise paste.PasteError(
                "Nothing was pasted. Use Copy instead.\nThe selection changed")

        window = self.window("x", "Hello", selected="merhaba", can_apply=True,
                             apply_fn=refuse)
        window.apply()
        window._thread.join(2)
        QApplication.processEvents()
        self.assertTrue(window.problem.isVisibleTo(window))
        self.assertIn("selection changed", window.problem.text())
        self.assertTrue(window.isVisible())

    def test_apply_does_nothing_where_there_is_nothing_to_apply(self):
        got = []
        window = self.window("x", "A greeting.", selected="merhaba",
                             apply_fn=got.append)
        window.apply()
        self.assertIsNone(window._thread)
        self.assertEqual(got, [])

    def test_cancel_touches_nothing(self):
        got = []
        window = self.window("x", "Hello", selected="m", can_apply=True,
                             apply_fn=got.append)
        window.reject()
        self.assertEqual(got, [])

    def test_copy_puts_the_text_on_the_clipboard_and_says_so(self):
        copied = []
        self.patch_attr(paste, "copy", copied.append)
        window = self.window("x", "Hello", selected="merhaba")
        window.copy()
        window._copy_thread.join(2)
        QApplication.processEvents()
        self.assertEqual(copied, ["Hello"])
        self.assertEqual(window.copy_button.text(), "Copied")

    def test_a_copy_that_fails_says_so_on_the_button(self):
        def refuse(text):
            raise paste.PasteError("could not open the clipboard")

        self.patch_attr(paste, "copy", refuse)
        window = self.window("x", "Hello")
        window.copy()
        window._copy_thread.join(2)
        QApplication.processEvents()
        self.assertEqual(window.copy_button.text(), "Copy failed")

    def test_markup_in_a_selection_is_shown_as_typed(self):
        window = self.window("<b>x</b>", "y", selected="<i>m</i>")
        self.assertEqual(window.instruction.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(window.selection.textFormat(), Qt.TextFormat.PlainText)
        self.assertIn("&lt;i&gt;", window.selection.toolTip())

    def test_the_selection_line_says_how_long_it_was(self):
        window = self.window("x", "y", selected="merhaba dünya")
        self.assertIn("13", window.selection.text())

    def test_with_nothing_selected_the_note_says_why(self):
        window = self.window("x", "y", note="Nothing selected")
        self.assertEqual(window.selection.text(), "Nothing selected")
        self.assertTrue(window.selection.isVisibleTo(window))
        bare = self.window("x", "y")
        self.assertFalse(bare.selection.isVisibleTo(bare))
