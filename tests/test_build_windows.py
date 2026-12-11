"""The Windows build: what dikte.spec, build_windows.py and dikte.iss promise.

Building takes minutes and a machine with PyInstaller and Inno Setup on it,
so what is checked here is the shape of the three files and the pieces of
the build script that can run on their own: the two executables it asks
for, the pinned ffmpeg it carries, the header field it reads to see that
the two really are two.
"""

import ast
import hashlib
import inspect
import io
import json
import pathlib
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

import build_windows
from tests.support import windows_only

SOURCE_DIR = pathlib.Path(__file__).resolve().parent.parent


def exe_calls(spec_text):
    """{name: console} for every EXE(...) the spec builds."""
    found = {}
    for node in ast.walk(ast.parse(spec_text)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "EXE"):
            keywords = {k.arg: k.value for k in node.keywords}
            found[ast.literal_eval(keywords["name"])] = \
                ast.literal_eval(keywords["console"])
    return found


def pe_bytes(subsystem):
    """The two fields the check reads, where a PE file keeps them: e_lfanew
    at 0x3C naming where the header starts, and the subsystem at 0x5C into
    it. Without the MZ and PE signatures on purpose: endpoint protection on
    a managed machine refuses to let a file carrying both be written,
    whatever it is called. The real signatures are read off python.exe and
    pythonw.exe below, where there is a Windows to read them on."""
    header_at = 0x80
    image = bytearray(header_at + 0x5C + 2)
    struct.pack_into("<I", image, 0x3C, header_at)
    struct.pack_into("<H", image, header_at + 0x5C, subsystem)
    return bytes(image)


class TwoExecutables(unittest.TestCase):
    """Dikte.exe, windowed, is what a shortcut starts; dikte-cli.exe, with a
    console, is what the `dikte` command runs, since it is the one that can
    print to the terminal it was typed in. One windowed executable used to
    be the whole build, and `dikte status` typed at a terminal printed
    nothing."""

    def test_the_spec_builds_a_windowed_and_a_console_executable(self):
        spec = (SOURCE_DIR / "dikte.spec").read_text(encoding="utf-8")
        self.assertEqual(exe_calls(spec), {"Dikte": False, "dikte-cli": True})

    def test_the_two_names_differ_by_more_than_case(self):
        """Windows matches a filename without regard to its case: two names a
        case apart are one file, and whichever was written second is what
        both names find."""
        names = list(exe_calls((SOURCE_DIR / "dikte.spec").read_text(encoding="utf-8")))
        self.assertEqual(len({name.lower() for name in names}), len(names))

    def test_the_subsystem_is_read_from_the_header(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-pe-"))
        self.addCleanup(shutil.rmtree, root, True)
        for subsystem in (2, 3):
            path = root / f"{subsystem}.bin"
            path.write_bytes(pe_bytes(subsystem))
            self.assertEqual(build_windows.pe_subsystem(path), subsystem)

    @windows_only
    def test_python_and_pythonw_are_the_two_kinds(self):
        """The field the loader reads to decide whether to give the program
        a console: 3 for python.exe, 2 for the pythonw.exe beside it."""
        console = pathlib.Path(sys.executable)
        windowed = console.with_name("pythonw.exe")
        self.assertEqual(build_windows.pe_subsystem(console), 3)
        self.assertEqual(build_windows.pe_subsystem(windowed), 2)

    def test_a_build_whose_two_collided_is_refused(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-dist-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "Dikte.bin").write_bytes(pe_bytes(3))
        (root / "dikte-cli.bin").write_bytes(pe_bytes(3))
        with mock.patch.object(build_windows, "EXECUTABLES",
                               (("Dikte.bin", 2), ("dikte-cli.bin", 3))):
            with self.assertRaises(SystemExit) as caught:
                build_windows.check_executables(root)
            self.assertIn("Dikte.bin", str(caught.exception))
            (root / "Dikte.bin").write_bytes(pe_bytes(2))
            build_windows.check_executables(root)   # the real thing passes

    @unittest.skipUnless(build_windows.EXE.exists(), "no build on this machine")
    def test_the_build_on_this_machine_passes_the_check(self):
        build_windows.check_executables(build_windows.DIST)


class RuntimeSmokeTest(unittest.TestCase):
    """A build is useful only when Windows can load and start it."""

    def test_the_console_executable_is_started_and_asked_for_help(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-smoke-"))
        self.addCleanup(shutil.rmtree, root, True)
        cli = root / "dikte-cli.exe"
        cli.touch()
        completed = mock.Mock(returncode=0, stdout="usage: dikte", stderr="")
        with mock.patch.object(build_windows.subprocess, "run",
                               return_value=completed) as run:
            build_windows.check_runtime(root)
        self.assertEqual(run.call_args_list[0].args[0], [str(cli), "--help"])
        self.assertEqual(run.call_args_list[1].args[0],
                         [str(root / "Dikte.exe"), "--gui-smoke"])
        self.assertEqual(run.call_args_list[0].kwargs["cwd"], root)
        self.assertTrue(run.call_args_list[0].kwargs["capture_output"])

    def test_a_build_that_cannot_start_is_refused_with_its_error(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-smoke-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "dikte-cli.exe").touch()
        completed = mock.Mock(returncode=1, stdout="", stderr="QtCore failed")
        with mock.patch.object(build_windows.subprocess, "run",
                               return_value=completed):
            with self.assertRaises(SystemExit) as caught:
                build_windows.check_runtime(root)
        self.assertIn("QtCore failed", str(caught.exception))


class HermeticBuildEnvironment(unittest.TestCase):
    """Unrelated DLLs on the caller's PATH must not enter the package."""

    def test_pyinstaller_gets_only_windows_and_python_paths(self):
        hostile = str(pathlib.Path("C:/tools/poppler"))
        with mock.patch.dict(build_windows.os.environ,
                             {"PATH": hostile, "SystemRoot": "C:/Windows"}), \
                mock.patch.object(build_windows.subprocess, "run") as run:
            build_windows.run_pyinstaller(clean=False)
        environment = run.call_args.kwargs["env"]
        self.assertNotIn(hostile.lower(), environment["PATH"].lower())
        self.assertIn("system32", environment["PATH"].lower())
        self.assertIn(str(pathlib.Path(build_windows.sys.executable).parent).lower(),
                      environment["PATH"].lower())


class BundledFfmpeg(unittest.TestCase):
    """Recording on Windows goes through ffmpeg, and Windows ships nothing
    like it: a download that carried none was an application that could not
    record until the person who downloaded it installed one."""

    def test_the_build_is_pinned_and_checked(self):
        """A tag and a checksum rather than whatever is newest: this binary
        goes out inside something people run, so what it is has to be
        decided here and not by whoever pushes to that repository next."""
        self.assertRegex(build_windows.FFMPEG_SHA256, r"^[0-9a-f]{64}$")
        self.assertIn(build_windows.FFMPEG_TAG, build_windows.FFMPEG_URL)
        self.assertNotIn("latest", build_windows.FFMPEG_URL)
        self.assertTrue(build_windows.FFMPEG_URL.startswith("https://"))

    def test_the_archive_is_verified_before_it_is_unpacked(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-ffmpeg-"))
        self.addCleanup(shutil.rmtree, root, True)
        archive = root / "ffmpeg.zip"
        with zipfile.ZipFile(archive, "w") as packed:
            packed.writestr("ffmpeg-9.0.2-essentials_build/bin/ffmpeg.exe",
                            b"MZ not really ffmpeg")
        with self.assertRaises(SystemExit):
            build_windows.verify_sha256(archive, "0" * 64)
        build_windows.verify_sha256(
            archive, hashlib.sha256(archive.read_bytes()).hexdigest())
        placed = build_windows.unpack_ffmpeg(archive, root / "dist")
        self.assertEqual(placed, root / "dist" / "bin" / "ffmpeg.exe")
        self.assertEqual(placed.read_bytes(), b"MZ not really ffmpeg")

    def test_archive_without_exactly_one_ffmpeg_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            archive = root / "bad.zip"
            with zipfile.ZipFile(archive, "w") as packed:
                packed.writestr("other/bin/ffprobe.exe", b"other")
            with self.assertRaisesRegex(SystemExit, "one bin/ffmpeg.exe"):
                build_windows.unpack_ffmpeg(archive, root / "dist")

    def test_failed_download_does_not_leave_a_reusable_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            with mock.patch.object(build_windows.urllib.request, "urlopen",
                                   side_effect=lambda *a, **k: io.BytesIO(b"truncated")):
                with self.assertRaises(SystemExit):
                    build_windows.fetch_ffmpeg(root)
            self.assertFalse((root / build_windows.FFMPEG_ASSET).exists())
            self.assertFalse((root / (build_windows.FFMPEG_ASSET + ".part")).exists())

    def test_the_mirror_is_pinned_too(self):
        """The fallback is the same archive kept in this fork's releases, and
        the same checksum decides whether it is used."""
        self.assertEqual(build_windows.FFMPEG_URLS[0], build_windows.FFMPEG_URL)
        mirror = build_windows.FFMPEG_URLS[1]
        self.assertTrue(mirror.startswith("https://github.com/"))
        self.assertIn(build_windows.FFMPEG_TAG, mirror)
        self.assertTrue(mirror.endswith("/" + build_windows.FFMPEG_ASSET))

    def _serve(self, answers):
        """urlopen answering each URL from answers: bytes, or an exception."""
        asked = []

        def urlopen(request, timeout=None):
            asked.append(request.full_url)
            answer = answers[request.full_url]
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(answer)
        return asked, mock.patch.object(build_windows.urllib.request, "urlopen",
                                        side_effect=urlopen)

    def test_a_site_that_is_down_falls_back_to_the_mirror(self):
        """gyan.dev answering 503 for a day failed every package build."""
        primary, mirror = build_windows.FFMPEG_URLS
        good = b"the pinned archive"
        down = build_windows.urllib.error.HTTPError(primary, 503, "Service Unavailable",
                                                    None, None)
        asked, serving = self._serve({primary: down, mirror: good})
        with tempfile.TemporaryDirectory() as directory, serving, \
                mock.patch.object(build_windows, "FFMPEG_SHA256",
                                  hashlib.sha256(good).hexdigest()):
            archive = build_windows.fetch_ffmpeg(directory)
            self.assertEqual(archive.read_bytes(), good)
        self.assertEqual(asked, [primary, mirror])

    def test_a_wrong_archive_from_the_site_is_not_used(self):
        primary, mirror = build_windows.FFMPEG_URLS
        good = b"the pinned archive"
        asked, serving = self._serve({primary: b"something else", mirror: good})
        with tempfile.TemporaryDirectory() as directory, serving, \
                mock.patch.object(build_windows, "FFMPEG_SHA256",
                                  hashlib.sha256(good).hexdigest()):
            self.assertEqual(build_windows.fetch_ffmpeg(directory).read_bytes(), good)

    def test_when_every_source_fails_the_build_stops_and_names_them(self):
        primary, mirror = build_windows.FFMPEG_URLS
        asked, serving = self._serve({
            primary: build_windows.urllib.error.URLError("no route"),
            mirror: b"truncated"})
        with tempfile.TemporaryDirectory() as directory, serving:
            with self.assertRaises(SystemExit) as stopped:
                build_windows.fetch_ffmpeg(directory)
            self.assertIn(primary, str(stopped.exception))
            self.assertIn(mirror, str(stopped.exception))
            self.assertEqual(list(pathlib.Path(directory).iterdir()), [])


class TheVersionResource(unittest.TestCase):
    """Both executables carry a version resource: Explorer's Details tab,
    Task Manager and anything inventorying the machine read a build without
    one as an unattributed binary."""

    def test_the_spec_hands_both_executables_the_same_file(self):
        spec = (SOURCE_DIR / "dikte.spec").read_text(encoding="utf-8")
        self.assertEqual(spec.count("version=str("), 2)
        self.assertIn("version.txt", spec)

    def test_the_file_names_the_version(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-ver-"))
        self.addCleanup(shutil.rmtree, root, True)
        written = build_windows.write_version_file(root / "version.txt", "1.4.0")
        text = written.read_text(encoding="utf-8")
        self.assertIn("filevers=(1, 4, 0, 0)", text)
        self.assertIn("StringStruct('FileVersion', '1.4.0')", text)
        self.assertIn("StringStruct('ProductVersion', '1.4.0')", text)
        self.assertIn("StringStruct('ProductName', 'Dikte')", text)

    def test_the_license_travels_with_the_build(self):
        """The whole is a GPL combined work - PyQt6 and the carried ffmpeg
        are GPL builds too - and the installed program says so in a file
        beside the executables."""
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-lic-"))
        self.addCleanup(shutil.rmtree, root, True)
        placed = build_windows.copy_license(root)
        self.assertEqual(placed, root / "LICENSE")
        self.assertTrue(placed.exists())
        self.assertIn("GNU", placed.read_text(encoding="utf-8")[:400])

    def test_the_theme_icons_travel_with_the_build(self):
        """The theme stylesheet names the icons by path; a build without
        them paints checkboxes and combos without their marks."""
        spec = (SOURCE_DIR / "dikte.spec").read_text(encoding="utf-8")
        self.assertIn('icons" / "*.svg"', spec)
        icons = list((SOURCE_DIR / "icons").glob("*.svg"))
        self.assertTrue(icons, "no icons beside the modules")


class ReproducibleBuildInputs(unittest.TestCase):
    def test_pyinstaller_is_pinned_separately_from_runtime_packages(self):
        build = (SOURCE_DIR / "requirements-build.txt").read_text(encoding="utf-8")
        runtime = (SOURCE_DIR / "requirements.txt").read_text(encoding="utf-8")
        self.assertRegex(build, r"(?m)^pyinstaller==[0-9.]+$")
        self.assertNotIn("pyinstaller", runtime.lower())

    def test_windows_package_uses_a_complete_hashed_lock(self):
        lock = (SOURCE_DIR / "requirements-windows-build.lock").read_text(encoding="utf-8")
        packages = {}
        for line in lock.splitlines():
            if not line or line.startswith(("#", "--")):
                continue
            self.assertRegex(line, r"^[A-Za-z0-9-]+==[^ ]+ --hash=sha256:[0-9a-f]{64}$")
            name = line.split("==", 1)[0].lower()
            self.assertNotIn(name, packages)
            packages[name] = line
        self.assertEqual(set(packages), {
            "altgraph", "cffi", "numpy", "packaging", "pefile", "pycparser",
            "comtypes", "pyinstaller-hooks-contrib", "pyinstaller", "pyqt6-qt6",
            "pyqt6-sip", "pyqt6", "pywin32-ctypes", "setuptools", "soundcard",
        })
        workflow = (SOURCE_DIR / ".github/workflows/windows-package.yml").read_text(encoding="utf-8")
        self.assertIn("--require-hashes -r requirements-windows-build.lock", workflow)

    def test_the_manifest_names_version_commit_and_file_hashes(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-manifest-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "Dikte.exe").write_bytes(b"gui")
        with mock.patch.object(build_windows, "source_revision",
                               return_value=("abc123", False)):
            path = build_windows.write_manifest(root, "1.5.0")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.5.0")
        self.assertEqual(manifest["source_commit"], "abc123")
        self.assertFalse(manifest["source_dirty"])
        self.assertRegex(manifest["files"]["Dikte.exe"], r"^[0-9a-f]{64}$")

    def test_only_the_code_decides_whether_the_source_was_dirty(self):
        """The repository holds the reviews and plans beside src/ as well,
        and an unsaved report is no change to what the binary was built from."""
        with mock.patch.dict(build_windows.os.environ, {"GITHUB_SHA": "abc123"}), \
                mock.patch.object(build_windows.subprocess, "run") as run:
            run.return_value.stdout = ""
            build_windows.source_revision()
        status = run.call_args.args[0]
        self.assertEqual(status[:3], ["git", "status", "--porcelain"])
        self.assertEqual(status[-2:], ["--", "."])


class TheUiAutomationWrapper(unittest.TestCase):
    """comtypes writes a Python wrapper for UIAutomationCore the first time
    it is asked for one. A frozen program has nowhere to write it, so the
    build makes it first and carries it."""

    def test_the_spec_bundles_the_uia_wrapper(self):
        spec = (SOURCE_DIR / "dikte.spec").read_text(encoding="utf-8")
        self.assertIn("comtypes.gen.UIAutomationClient", spec)
        self.assertIn("comtypes.gen._944DE083_8FB8_45CF_BCB7_C477ACB2F897_0_1_0", spec)

    def test_the_build_generates_the_wrapper_first(self):
        main = inspect.getsource(build_windows.main)
        self.assertIn("generate_uia_wrapper()", main)
        self.assertLess(main.index("generate_uia_wrapper()"),
                        main.index("run_pyinstaller("))
        self.assertIn('GetModule("UIAutomationCore.dll")',
                      inspect.getsource(build_windows.generate_uia_wrapper))


class ShortcutQuoting(unittest.TestCase):
    def test_an_apostrophe_in_a_path_cannot_end_the_powershell_string(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte's-shortcut-"))
        self.addCleanup(shutil.rmtree, root, True)
        appdata = root / "AppData"
        target = root / "Dikte's build" / "Dikte.exe"
        with mock.patch.dict(build_windows.os.environ, {"APPDATA": str(appdata)}), \
                mock.patch.object(build_windows.subprocess, "run") as run:
            build_windows.make_shortcut(target)
        script = run.call_args.args[0][-1]
        self.assertIn("Dikte''s build", script)
        self.assertNotIn("Dikte's build", script.replace("Dikte''s build", ""))

    def test_shortcut_uses_fork_name_and_preserves_foreign_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            appdata = pathlib.Path(directory)
            link = (appdata / "Microsoft/Windows/Start Menu/Programs"
                    / build_windows.SHORTCUT_NAME)
            link.parent.mkdir(parents=True)
            link.write_bytes(b"foreign shortcut")
            foreign = mock.Mock(stdout="Another application")
            with mock.patch.dict(build_windows.os.environ, {"APPDATA": str(appdata)}), \
                    mock.patch.object(build_windows.subprocess, "run",
                                      return_value=foreign) as run:
                with self.assertRaisesRegex(SystemExit, "another application"):
                    build_windows.make_shortcut(appdata / "Dikte.exe")
            self.assertEqual(run.call_count, 1)
            self.assertEqual(link.read_bytes(), b"foreign shortcut")

    def test_owned_shortcut_can_be_updated(self):
        with tempfile.TemporaryDirectory() as directory:
            appdata = pathlib.Path(directory)
            link = (appdata / "Microsoft/Windows/Start Menu/Programs"
                    / build_windows.SHORTCUT_NAME)
            link.parent.mkdir(parents=True)
            link.touch()
            owned = mock.Mock(stdout=build_windows.SHORTCUT_DESCRIPTION)
            with mock.patch.dict(build_windows.os.environ, {"APPDATA": str(appdata)}), \
                    mock.patch.object(build_windows.subprocess, "run",
                                      return_value=owned) as run:
                build_windows.make_shortcut(appdata / "Dikte.exe")
            self.assertEqual(run.call_count, 2)
            self.assertIn(build_windows.SHORTCUT_DESCRIPTION,
                          run.call_args.args[0][-1])


class TheSetupProgram(unittest.TestCase):
    """What the Inno Setup script promises, read rather than compiled."""

    def setUp(self):
        self.script = (SOURCE_DIR / "dikte.iss").read_text(encoding="utf-8")

    def test_it_installs_for_the_account_alone(self):
        """No administrator prompt: for something a person is trying out
        that is the difference between a download and a phone call to
        whoever owns the laptop, and nothing writes outside the account."""
        self.assertIn("PrivilegesRequired=lowest", self.script)
        self.assertIn("{localappdata}\\Programs\\Dikte", self.script)

    def test_it_names_both_executables_and_the_command(self):
        self.assertIn("Dikte.exe", self.script)
        self.assertIn("dikte-cli.exe", self.script)
        self.assertIn("ShimPath('dikte')", self.script)

    def test_an_update_over_a_running_dikte_closes_it_first(self):
        self.assertIn("CloseApplications=yes", self.script)
        self.assertIn("RestartApplications=yes", self.script)

    def test_a_dikte_that_will_not_close_stops_the_setup_before_any_file_goes(self):
        """Restart Manager could not close a running Dikte, and a silent
        update went on to empty _internal under it and then gave up: neither
        version was left to start. Dikte is asked through its own quit and
        waited for; one still running stops the setup before a file goes."""
        prepare = self.script.split("function PrepareToInstall(", 1)[1]
        prepare = prepare.split("\nend;", 1)[0]
        self.assertIn("'quit'", prepare)
        self.assertIn("CheckForMutexes(DikteMutex())", prepare)
        self.assertIn("Result := '", prepare)

    def test_setup_waits_on_the_mutex_dikte_holds(self):
        """ipc.claim_single_instance: Local\\dikte-<the account name>."""
        self.assertIn("'Local\\dikte-' + AccountName()", self.script)

    def test_a_silent_update_starts_the_dikte_it_closed_again(self):
        launch = self.script.split("[Run]", 1)[1].split("[Code]", 1)[0]
        self.assertIn("Check: ReopenAfterSilentUpdate", launch)

    def test_an_update_replaces_the_old_layout_whole(self):
        """A file an older version named under _internal that this one no
        longer does would sit beside the new ones for the life of the
        install, after every update, with nothing to run it or remove it."""
        self.assertIn('Type: filesandordirs; Name: "{app}\\_internal"',
                      self.script)

    def test_starting_at_sign_in_is_a_task_the_person_can_untick(self):
        self.assertRegex(self.script, r'Name: "autostart"')
        self.assertIn("CurrentVersion\\Run", self.script)

    def test_only_login_launch_is_marked_as_autostart(self):
        self.assertIn("+ '\" --autostart';", self.script)
        launch = self.script.split("[Run]", 1)[1].split("[Code]", 1)[0]
        self.assertNotIn("--autostart", launch)
        shortcut = self.script.split("procedure WriteOwnedShortcut();", 1)[1]
        shortcut = shortcut.split("function ShimDir()", 1)[0]
        self.assertNotIn("--autostart", shortcut)

    def test_autostart_upgrade_accepts_only_this_installations_old_command(self):
        self.assertIn("function OwnsRunCommand(Existing: String): Boolean;", self.script)
        self.assertIn("(Existing = '\"' + ExpandConstant('{app}\\Dikte.exe') + '\"')",
                      self.script)
        self.assertEqual(self.script.count("OwnsRunCommand(Existing) then"), 3)

    def test_it_has_one_identity_an_update_recognises(self):
        self.assertRegex(self.script, r"(?m)^AppId=\S+")

    def test_the_fork_does_not_replace_the_upstream_installation(self):
        self.assertIn("AppId=io.github.sertansipahitr.dikte", self.script)
        self.assertIn("AppPublisher=Sertan Sipahi", self.script)
        self.assertNotIn("AppSupportURL=https://github.com/yusufipk/dikte", self.script)

    def test_autostart_and_cli_launcher_preserve_foreign_owners(self):
        self.assertIn("ForkRunName = 'Dikte-sertansipahitr'", self.script)
        self.assertIn("WriteOwnedShim('dikte-sertansipahitr')", self.script)
        self.assertIn("if not FileExists(Path) or OwnsShim(Path)", self.script)
        self.assertIn("(Existing = RunCommand())", self.script)
        self.assertNotIn("ValueName: \"Dikte\"", self.script)
        self.assertNotIn('Name: "{userstartup}\\Dikte.lnk"', self.script)
        self.assertIn(build_windows.SHORTCUT_DESCRIPTION, self.script)
        self.assertIn("WriteOwnedShortcut();", self.script)
        self.assertIn("FileOrDirExists(ShortcutPath()) and not OwnsShortcut(False)",
                      self.script)
        self.assertIn("if OwnsShortcut(True) then", self.script)
        self.assertIn("CreateShellLink(ShortcutPath()", self.script)
        self.assertNotIn("[Icons]", self.script)


if __name__ == "__main__":
    unittest.main()
