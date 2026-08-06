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
import sys
import unittest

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
        self.assertTrue(branch in text or "pull_request" in text,
                        f"nothing runs for {branch}")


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
        imported = {name.lower() for name in imported_packages()}
        for package in sorted(declared_packages()):
            with self.subTest(package=package):
                self.assertIn(package, imported)


if __name__ == "__main__":
    unittest.main()
