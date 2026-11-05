"""What the application needs installed, and whether it says so.

The list is the sort this project has been bitten by five times: written by
hand, next to something that grows without it. Upstream could carry the claim
"standard library and PyQt6" in its CI because it was true; the Windows half
of a meeting is recorded through soundcard and converted through numpy, and
neither was ever declared anywhere. So the list is checked against the imports
rather than trusted.
"""

import ast
import pathlib
import re
import sys
import unittest

import api
import hub

SOURCE_DIR = pathlib.Path(__file__).resolve().parent.parent
REQUIREMENTS = SOURCE_DIR / "requirements.txt"


def _own_modules():
    """The project's own files, which are imports but not dependencies."""
    return {path.stem for path in SOURCE_DIR.glob("*.py")} | {"tests"}


def _top_level_imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0]


def imported_packages():
    """Every third-party top-level module the application imports."""
    known = sys.stdlib_module_names | _own_modules()
    found = set()
    for path in SOURCE_DIR.glob("*.py"):
        found |= {name for name in _top_level_imports(path) if name not in known}
    return found


def declared_packages():
    """The names in requirements.txt, without versions or markers."""
    names = set()
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        name = line.split(";")[0]
        for separator in ("==", ">=", "<=", "~=", ">", "<", "["):
            name = name.split(separator)[0]
        names.add(name.strip().lower())
    return names


# Pinned in requirements.txt without being imported under their own names:
# PyQt6-Qt6 is the Qt runtime PyQt6 wraps and PyQt6-sip the bridge it rides
# on. A release build has to know which Qt it gets, so the two are pinned,
# and the imports-versus-declarations test knows to let them through.
RUNTIME_PINS = {"pyqt6-qt6", "pyqt6-sip"}


class ContinuousIntegration(unittest.TestCase):
    """Which machines the suite is actually run on.

    Half of it skips itself on the other platform, so one runner covers one
    half. Everything Windows-specific had only ever run on the machine it was
    written on, and most of what a review then found were bugs a second runner
    would have caught first.
    """

    WORKFLOW = SOURCE_DIR / ".github" / "workflows" / "tests.yml"

    def workflow(self):
        if not self.WORKFLOW.exists():
            self.skipTest("no workflow in this checkout")
        return self.WORKFLOW.read_text(encoding="utf-8")

    def test_both_platforms_are_run_on(self):
        text = self.workflow()
        for runner in ("ubuntu-latest", "windows-latest"):
            with self.subTest(runner=runner):
                self.assertIn(runner, text)

    def test_the_branch_this_is_on_is_covered(self):
        """It ran on pushes to master only, so the port's own branch - the one
        every Windows change lands on - was never built at all."""
        import subprocess

        try:
            branch = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=SOURCE_DIR, capture_output=True, text=True, timeout=10,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            self.skipTest("not a git checkout")
        if not branch or branch == "HEAD":
            self.skipTest("no branch to speak of")
        text = self.workflow()
        triggers = text.split("\njobs:", 1)[0]
        push = re.search(r"(?m)^  push:(.*?)(?=^  [a-z_]+:|\Z)",
                         triggers, re.DOTALL)
        self.assertIsNotNone(push, "tests need a push trigger")
        self.assertNotIn("branches:", push.group(1),
                         "tests must run on new development branches too")

    def test_package_candidate_is_reachable_before_default_branch_merge(self):
        text = (SOURCE_DIR / ".github/workflows/windows-package.yml").read_text(
            encoding="utf-8")
        triggers = text.split("\njobs:", 1)[0]
        self.assertIn("workflow_dispatch:", triggers)
        self.assertIn("  push:", triggers)
        self.assertRegex(triggers, r"branches: \[main\b")
        self.assertIn("codex/**", triggers)
        self.assertIn("python build_windows.py --clean --setup", text)


class Requirements(unittest.TestCase):

    def test_there_is_a_list_at_all(self):
        """Nothing in the repository said what to install, which is the first
        thing anybody building it has to know."""
        self.assertTrue(REQUIREMENTS.exists(), f"no {REQUIREMENTS.name}")

    def test_the_scan_finds_something_to_check(self):
        """A scan that quietly matched nothing would agree with any list."""
        self.assertIn("PyQt6", imported_packages())

    def test_everything_imported_is_declared(self):
        declared = declared_packages()
        for package in sorted(imported_packages()):
            with self.subTest(package=package):
                self.assertIn(package.lower(), declared)

    def test_nothing_is_declared_that_is_not_used(self):
        """A name that no longer appears anywhere is one more thing for
        somebody to install and wonder about."""
        imported = {name.lower() for name in imported_packages()} | RUNTIME_PINS
        for package in sorted(declared_packages()):
            with self.subTest(package=package):
                self.assertIn(package, imported)


class TheBuildLock(unittest.TestCase):

    def test_the_lock_pins_comtypes_with_a_hash(self):
        lock = (SOURCE_DIR / "requirements-windows-build.lock").read_text(encoding="utf-8")
        self.assertRegex(lock, r"(?m)^comtypes==1\.4\.17 --hash=sha256:[0-9a-f]{64}$")


class Version(unittest.TestCase):
    """Which dikte this is, said where a packager knows to look.

    The User-Agent string used to be the only trace of a version anywhere: no
    flag to print it, no changelog to read, no tag to build from. A package
    could not answer "which dikte is this?" without reading the source.
    """

    CHANGELOG = SOURCE_DIR / "CHANGELOG.md"

    def test_the_number_is_three_numbers(self):
        """Semantic versioning, pinned cheaply: major, minor, patch."""
        self.assertRegex(hub.VERSION, r"^\d+\.\d+\.\d+$")

    def test_this_release_is_1_9_1(self):
        self.assertEqual(hub.VERSION, "1.9.1")

    def test_the_user_agents_name_the_version(self):
        """Two user agents written down twice would drift apart on a bump."""
        for user_agent in (hub.USER_AGENT, api.USER_AGENT):
            with self.subTest(user_agent=user_agent):
                self.assertIn(f"dikte/{hub.VERSION}", user_agent)

    def test_there_is_a_changelog_that_names_this_version(self):
        self.assertTrue(self.CHANGELOG.exists(), "no CHANGELOG.md beside the code")
        self.assertIn(f"[{hub.VERSION}]",
                      self.CHANGELOG.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
