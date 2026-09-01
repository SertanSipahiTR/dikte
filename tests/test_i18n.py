"""Translation lookup, and the table itself.

The table test is the one that matters for a pull request: a Turkish string
whose placeholder was renamed raises KeyError at the moment the message is
shown, which is exactly when nobody is watching a terminal.
"""

import ast
import pathlib
import string
import unittest
from unittest import mock

import i18n
from tests.support import DikteTest, linux_only, windows_only


def placeholders(text):
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def t_call_arguments():
    """(file, line, first-argument node) for every t() call in the modules.

    An ast walk rather than a grep: a string the source writes across two
    lines is already one string to the parser, and a t( inside a comment or a
    docstring is not a call. Only src/*.py is read -- the tests hand t()
    strings of their own that the program never says, and nothing under
    build/ runs.
    """
    root = pathlib.Path(__file__).resolve().parent.parent
    found = []
    for path in sorted(root.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "t"):
                found.append((path.name, node.lineno,
                              node.args[0] if node.args else None))
    return found


class Resolve(unittest.TestCase):
    def test_an_explicit_language_wins(self):
        with mock.patch.dict("os.environ", {"LANG": "tr_TR.UTF-8"}):
            self.assertEqual(i18n.resolve("en"), "en")
            self.assertEqual(i18n.resolve("tr"), "tr")

    def test_auto_reads_the_locale(self):
        with mock.patch.dict("os.environ", {"LANG": "tr_TR.UTF-8"}, clear=True):
            self.assertEqual(i18n.resolve("auto"), "tr")
        with mock.patch.dict("os.environ", {"LANG": "en_GB.UTF-8"}, clear=True):
            self.assertEqual(i18n.resolve("auto"), "en")

    def test_lc_all_outranks_lang(self):
        with mock.patch.dict("os.environ",
                             {"LC_ALL": "tr_TR.UTF-8", "LANG": "en_GB.UTF-8"},
                             clear=True):
            self.assertEqual(i18n.resolve("auto"), "tr")

    @linux_only
    def test_no_locale_at_all_falls_back_to_english(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(i18n.resolve("auto"), "en")

    @windows_only
    def test_the_system_language_answers_where_the_variables_are_silent(self):
        """Windows sets none of those variables, so an empty environment is
        not the same statement there that it is on Linux: reading it as "no
        locale" is how a machine running in Turkish comes up in English."""
        for reported, wanted in (("tr-TR", "tr"), ("en-GB", "en"), ("", "en")):
            with self.subTest(locale=reported), \
                    mock.patch.dict("os.environ", {}, clear=True), \
                    mock.patch.object(i18n, "_system_language",
                                      return_value=reported):
                self.assertEqual(i18n.resolve("auto"), wanted)

    @windows_only
    def test_the_variables_still_win_when_somebody_sets_them(self):
        with mock.patch.dict("os.environ", {"LANG": "en_GB.UTF-8"}, clear=True), \
                mock.patch.object(i18n, "_system_language", return_value="tr-TR"):
            self.assertEqual(i18n.resolve("auto"), "en")

    @windows_only
    def test_this_machine_can_actually_be_asked(self):
        """Against the real system rather than a stand-in: a reader that
        always returned nothing would satisfy every test above."""
        self.assertRegex(i18n._system_language(), r"^[a-z]{2}(-[A-Za-z]+)*$")

    def test_an_unknown_code_is_not_taken_at_its_word(self):
        # Nothing anywhere to read, rather than nothing in the environment:
        # on Windows those are two different statements.
        with mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch.object(i18n, "_system_language", return_value=""):
            self.assertEqual(i18n.resolve("de"), "en")


class Translate(DikteTest):
    def test_english_returns_the_source_string(self):
        self.assertEqual(i18n.t("Quit"), "Quit")

    def test_turkish_looks_the_string_up(self):
        i18n.set_language("tr")
        self.assertEqual(i18n.t("Quit"), "Çık")

    def test_an_untranslated_string_falls_through(self):
        i18n.set_language("tr")
        self.assertEqual(i18n.t("Nobody translated this"), "Nobody translated this")

    def test_placeholders_are_filled_in_both_languages(self):
        self.assertEqual(i18n.t("Unknown key: {key}", key="f13"), "Unknown key: f13")
        i18n.set_language("tr")
        self.assertIn("f13", i18n.t("Unknown key: {key}", key="f13"))

    def test_a_string_with_no_arguments_is_not_formatted(self):
        # Braces in the text itself must survive when nothing is passed in.
        self.assertEqual(i18n.t("{not a placeholder}"), "{not a placeholder}")

    def test_a_placeholder_may_be_called_anything(self):
        """Including the names of t()'s own parameters, which is why they are
        positional-only: worker.py says {text}, and that has to work."""
        self.assertEqual(i18n.t("Discarded: {text}", text="hello"), "Discarded: hello")
        self.assertEqual(i18n.name("Claude", case="dative"), "Claude")


class Names(DikteTest):
    def test_english_leaves_the_name_alone(self):
        self.assertEqual(i18n.name("Claude", "dative"), "Claude")

    def test_turkish_inflects_by_the_vowels_of_the_name(self):
        i18n.set_language("tr")
        self.assertEqual(i18n.name("Claude", "dative"), "Claude'a")
        self.assertEqual(i18n.name("Codex", "dative"), "Codex'e")
        self.assertEqual(i18n.name("OpenRouter", "accusative"), "OpenRouter'ı")

    def test_no_case_asked_for(self):
        i18n.set_language("tr")
        self.assertEqual(i18n.name("Claude"), "Claude")

    def test_an_unlisted_name_or_case_comes_back_unchanged(self):
        i18n.set_language("tr")
        self.assertEqual(i18n.name("Ollama", "dative"), "Ollama")
        self.assertEqual(i18n.name("Claude", "ablative"), "Claude")


class Table(unittest.TestCase):
    """The Turkish table against the English strings it stands in for."""

    def test_every_translation_keeps_the_placeholders_of_its_source(self):
        for source, translated in i18n.TR.items():
            with self.subTest(source=source[:50]):
                self.assertEqual(
                    placeholders(source), placeholders(translated),
                    "the Turkish string does not take the same arguments",
                )

    def test_nothing_is_translated_to_an_empty_string(self):
        for source, translated in i18n.TR.items():
            with self.subTest(source=source[:50]):
                self.assertTrue(translated.strip())

    def test_every_translation_is_formattable(self):
        """Whatever the table holds, .format() must not blow up on it."""
        for source, translated in i18n.TR.items():
            names = placeholders(translated)
            if not names:
                continue
            with self.subTest(source=source[:50]):
                translated.format(**{key: "x" for key in names})


class Completeness(unittest.TestCase):
    """The program's own words against the table.

    A missing string fails no other test: English falls through at the
    moment of showing it, which is how a window can stay half English for
    months with nothing going red. This is the test that goes red.
    """

    def test_every_string_handed_to_t_as_a_literal_is_in_the_table(self):
        """Only literals can be held against a table of strings. t(label)
        hands in a name chosen from a fixed list at runtime, and a walk
        cannot follow it; those lists are few, and were checked by hand.
        Proper nouns are not translated, but they are listed all the same:
        a row whose Turkish is the English ("OpenRouter") is the table
        saying it looked and decided, rather than never having heard of
        the string.
        """
        self.maxDiff = None
        missing = [f"{file}:{line}: {arg.value!r}"
                   for file, line, arg in t_call_arguments()
                   if isinstance(arg, ast.Constant)
                   and isinstance(arg.value, str)
                   and arg.value not in i18n.TR]
        self.assertEqual([], missing,
                         "strings the program says with nothing behind them "
                         "in the Turkish table")

    def test_the_string_is_never_stuck_together_at_the_call_site(self):
        """A message assembled with an f-string, a + or a .format() inside
        the call itself never appears in the table as written, so it can
        only ever come out English. t() takes the finished source string,
        placeholders and all; an argument that is not that, and not a label
        looked up from a list, is a defect even before anyone translates.
        """
        looked_up = (ast.Name, ast.Subscript, ast.Attribute)
        assembled = [f"{file}:{line}"
                     for file, line, arg in t_call_arguments()
                     if arg is None or not (
                         isinstance(arg, ast.Constant)
                         or isinstance(arg, looked_up))]
        self.assertEqual([], assembled, "t() called with a built string")


if __name__ == "__main__":
    unittest.main()
