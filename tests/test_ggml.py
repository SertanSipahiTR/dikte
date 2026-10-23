"""Fetching a program and a model, and keeping a server alive on them.

No network and no whisper.cpp: the downloads are answered from memory, and the
servers are stand-in scripts that take the same arguments and open their port
when they are told to, which is the only thing the code waits on.
"""

import contextlib
import hashlib
import io
import os
import pathlib
import signal
import sys
import tarfile
import textwrap
import threading
import time
import zipfile
from unittest import mock

import ggml
import hub
from tests.support import (DikteTest, fake_urlopen, http_error, json_body,
                           linux_only, url_error, windows_only)


def body(data, length=None):
    """What urlopen hands back for a download: a reader with a length header."""
    class Body:
        def __init__(self):
            self._buf = io.BytesIO(data)
            self.headers = {"Content-Length":
                            str(len(data) if length is None else length)}

        def read(self, count=-1):
            return self._buf.read(count)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False
    return Body()


def item(name, data, url="https://example.invalid/f", sha=True):
    return hub.Item(name, url, len(data),
                    hashlib.sha256(data).hexdigest() if sha else "")


@contextlib.contextmanager
def serving(release, archive):
    """Answer by what is being asked for rather than by what came before.

    An install asks GitHub what the release is and then asks for one file out of
    it, and the first of those two comes from the cache the second time around.
    Answering in order would then hand the archive request the release listing.
    """
    def opener(request, timeout=None):
        url = request.full_url
        if "api.github.com" in url:
            return json_body(release)
        return body(archive)

    with mock.patch("urllib.request.urlopen", side_effect=opener) as calls:
        yield calls


def tarball(entries):
    """A .tar.gz laid out the way the releases are: one directory of files."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def zipball(entries):
    """The same thing in the shape both projects ship for Windows."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


# What one release looks like on the platform the tests are running on: the
# archive to serve, the asset name to publish it under, and the two files that
# have to come back out of it. The install path is the same code either way and
# is worth running whole on both, rather than pinning it to the Linux tarball
# and leaving the zip to be found by a user.
if sys.platform == "win32":
    RELEASE_ASSET = "whisper-bin-x64.zip"
    RELEASE_ARCHIVE = zipball
    RELEASE_ENTRIES = {"Release/whisper-server.exe": b"MZ not really a program",
                       "Release/whisper.dll": b"not really a library"}
    RELEASE_LIBRARY = "whisper.dll"
else:
    RELEASE_ASSET = "whisper-bin-ubuntu-x64.tar.gz"
    RELEASE_ARCHIVE = tarball
    RELEASE_ENTRIES = {"whisper-bin-ubuntu-x64/whisper-server": b"#!/bin/sh\nexit 0\n",
                       "whisper-bin-ubuntu-x64/libwhisper.so": b"not really a library"}
    RELEASE_LIBRARY = "libwhisper.so"


class Local(DikteTest):
    """A test with its own bin, models and cache directories."""

    def setUp(self):
        super().setUp()
        self.patch_attr(ggml, "DATA_DIR", self.path("data"))
        self.patch_attr(ggml, "BIN_DIR", self.path("data", "bin"))
        self.patch_attr(ggml, "MODELS_DIR", self.path("data", "models"))
        self.patch_attr(hub, "CACHE_DIR", self.path("cache"))


# --- downloading ----------------------------------------------------------


class Download(Local):
    def test_it_lands_and_the_part_file_is_gone(self):
        data = b"a model, more or less" * 100
        target = self.path("data", "models", "m.bin")
        with fake_urlopen(body(data)):
            self.assertTrue(ggml.download(item("m.bin", data), target))
        self.assertEqual(target.read_bytes(), data)
        self.assertFalse(target.with_name("m.bin.part").exists())

    def test_a_wrong_checksum_installs_nothing(self):
        data = b"the bytes that arrived"
        wrong = hub.Item("m.bin", "https://example.invalid/f", len(data), "f" * 64)
        target = self.path("data", "models", "m.bin")
        with fake_urlopen(body(data)):
            with self.assertRaises(ggml.LocalError) as caught:
                ggml.download(wrong, target)
        self.assertIn("checksum", str(caught.exception))
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name("m.bin.part").exists())

    def test_a_body_shorter_than_its_header_installs_nothing(self):
        data = b"half of it"
        target = self.path("data", "models", "m.bin")
        with fake_urlopen(body(data, length=len(data) * 2)):
            with self.assertRaises(ggml.LocalError):
                ggml.download(item("m.bin", data), target)
        self.assertFalse(target.exists())

    def test_a_file_with_no_published_checksum_is_refused(self):
        # Everything fetched here is run or parsed by something written in C++,
        # and GitHub did not always publish a digest.
        data = b"a program, say"
        target = self.path("data", "models", "m.bin")
        with fake_urlopen(body(data)):
            with self.assertRaises(ggml.LocalError) as caught:
                ggml.download(item("m.bin", data, sha=False), target)
        self.assertIn("checksum", str(caught.exception))
        self.assertFalse(target.exists())

    def test_nothing_is_asked_for_before_it_is_refused(self):
        # The refusal is not worth a gigabyte of somebody's bandwidth first.
        with fake_urlopen(body(b"never read")) as calls:
            with self.assertRaises(ggml.LocalError):
                ggml.download(item("m.bin", b"x", sha=False), self.path("m.bin"))
        self.assertEqual(calls, [])

    def test_stopping_leaves_nothing_behind(self):
        data = b"x" * (ggml.DOWNLOAD_CHUNK * 3)
        target = self.path("data", "models", "m.bin")
        with fake_urlopen(body(data)):
            landed = ggml.download(item("m.bin", data), target,
                                   should_stop=lambda: True)
        self.assertFalse(landed)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name("m.bin.part").exists())

    def test_a_body_longer_than_announced_is_thrown_away(self):
        data = b"z" * (ggml.DOWNLOAD_CHUNK * 3)
        target = self.path("data", "models", "m.bin")
        with fake_urlopen(body(data, length=ggml.DOWNLOAD_CHUNK)):
            with self.assertRaises(ggml.LocalError) as caught:
                ggml.download(item("m.bin", data), target)
        self.assertIn("longer", str(caught.exception))
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name("m.bin.part").exists())

    def test_a_reporter_that_dies_leaves_nothing_behind_either(self):
        """The settings window hands its own progress signal in here, and
        closing that window deletes the object underneath it: the next emit
        raises RuntimeError from inside this loop. It is not one of the three
        kinds of failure that were tidied up after, so the partial file - a
        model, so gigabytes of it - stayed on the disk forever.
        """
        data = b"q" * (ggml.DOWNLOAD_CHUNK * 3)
        target = self.path("data", "models", "m.bin")

        def deleted(done, total):
            raise RuntimeError("wrapped C/C++ object has been deleted")

        with fake_urlopen(body(data)):
            with self.assertRaises(RuntimeError):
                ggml.download(item("m.bin", data), target, on_progress=deleted)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name("m.bin.part").exists())

    def test_progress_is_reported_against_the_total(self):
        data = b"y" * (ggml.DOWNLOAD_CHUNK + 5)
        seen = []
        with fake_urlopen(body(data)):
            ggml.download(item("m.bin", data), self.path("data", "m.bin"),
                          on_progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(seen[-1], (len(data), len(data)))
        self.assertGreater(len(seen), 1)

    def test_a_refused_connection_says_which_file(self):
        with fake_urlopen(url_error("no route to host")):
            with self.assertRaises(ggml.LocalError) as caught:
                ggml.download(item("m.bin", b"x"), self.path("data", "m.bin"))
        self.assertIn("m.bin", str(caught.exception))

    def test_an_http_error_is_not_written_to_disk(self):
        target = self.path("data", "m.bin")
        with fake_urlopen(http_error(404)):
            with self.assertRaises(ggml.LocalError):
                ggml.download(item("m.bin", b"x"), target)
        self.assertFalse(target.exists())


# --- installing a program -------------------------------------------------


class InstallProgram(Local):
    def setUp(self):
        super().setUp()
        # Built once, because the release listing has to publish its checksum
        # and an archive is not the same bytes twice.
        self.archive = RELEASE_ARCHIVE(RELEASE_ENTRIES)

    def test_a_tar_is_not_unpacked_without_the_extraction_filters(self):
        """What the data filter stops is a member writing outside the
        directory it is unpacked into, and setting what it likes on what it
        writes. A Python too old to have the filters refuses the archive
        rather than unpacking it unfiltered: the file is verified against
        the hash its publisher named, but the unpacking still has to be
        safe on its own."""
        opened = mock.MagicMock()
        opened.__enter__.return_value.extractall.side_effect = TypeError("no filters")
        with mock.patch.object(ggml.tarfile, "open", return_value=opened), \
                self.assertRaises(ggml.LocalError):
            ggml._extract_tar("whisper-bin.tar.gz", "into")

    def release(self, *names, archive=None):
        digest = hashlib.sha256(self.archive if archive is None else archive)
        return {"tag_name": "v1.9.1", "assets": [
            {"name": name, "browser_download_url": f"https://example.invalid/{name}",
             "size": 10, "digest": "sha256:" + digest.hexdigest()}
            for name in names]}

    def install(self, *names, archive=None):
        self.patch_attr(ggml, "_arch", lambda: "x64")
        blob = self.archive if archive is None else archive
        with serving(self.release(*names, archive=blob), blob) as calls:
            path = ggml.install_program(ggml.WHISPER)
        return path, [call.args[0].full_url for call in calls.call_args_list]

    def test_the_binary_and_its_libraries_land_together(self):
        path, _ = self.install(RELEASE_ASSET)
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(os.access(path, os.X_OK))
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(path),
                                                    RELEASE_LIBRARY)))

    def test_the_build_for_this_machine_is_the_one_fetched(self):
        """A release carries every platform's build, and only one of them runs
        here. The other two are the ones a port picks up by accident."""
        _, urls = self.install("whisper-bin-x64.zip", "whisper-bin-ubuntu-arm64.tar.gz",
                               "whisper-bin-ubuntu-x64.tar.gz")
        self.assertTrue(urls[1].endswith(RELEASE_ASSET))

    def test_a_release_with_nothing_for_this_machine_says_so(self):
        self.patch_attr(ggml, "_arch", lambda: "x64")
        stranger = ("whisper-bin-ubuntu-x64.tar.gz" if sys.platform == "win32"
                    else "whisper-bin-Win32.zip")
        with fake_urlopen(self.release(stranger)):
            with self.assertRaises(ggml.LocalError) as caught:
                ggml.install_program(ggml.WHISPER)
        self.assertIn("this machine", str(caught.exception))

    def test_what_was_installed_is_remembered(self):
        path, _ = self.install(RELEASE_ASSET)
        self.assertEqual(ggml.installed_program(ggml.WHISPER), path)
        self.assertEqual(ggml.installed_version(ggml.WHISPER), "v1.9.1")

    def test_a_record_pointing_at_a_deleted_binary_counts_for_nothing(self):
        path, _ = self.install(RELEASE_ASSET)
        os.unlink(path)
        self.assertEqual(ggml.installed_program(ggml.WHISPER), "")

    def test_the_archive_is_not_kept(self):
        self.install(RELEASE_ASSET)
        left = list((self.path("data", "bin", "whisper")).glob("*.tar.gz"))
        self.assertEqual(left, [])

    def test_the_previous_version_is_swept_up(self):
        self.install(RELEASE_ASSET)
        old = self.path("data", "bin", "whisper", "v1.9.0")
        old.mkdir(parents=True)
        (old / "whisper-server").write_bytes(b"older")
        self.install(RELEASE_ASSET)
        self.assertFalse(old.exists())

    def test_a_download_that_fails_leaves_the_working_copy_alone(self):
        """The version's directory was emptied before the download began.
        Installing the same release again - the button says Update, the
        network drops or the checksum does not match - took the working
        program with it and left nothing to run."""
        path, _ = self.install(RELEASE_ASSET)
        with serving(self.release(RELEASE_ASSET), self.archive), \
                mock.patch.object(ggml, "download",
                                  side_effect=ggml.LocalError("offline")), \
                self.assertRaises(ggml.LocalError):
            ggml.install_program(ggml.WHISPER)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(ggml.installed_program(ggml.WHISPER), path)

    def test_an_archive_that_will_not_unpack_leaves_the_working_copy_alone(self):
        path, _ = self.install(RELEASE_ASSET)
        with serving(self.release(RELEASE_ASSET, archive=b"not an archive"),
                     b"not an archive"), \
                self.assertRaises(ggml.LocalError):
            ggml.install_program(ggml.WHISPER)
        self.assertEqual(ggml.installed_program(ggml.WHISPER), path)

    def test_a_working_copy_that_cannot_be_moved_aside_is_left_standing(self):
        """A file held open in the working copy (the antivirus reading a
        fresh binary, a server that would not die) used to have the copy
        half deleted and the new one thrown away with it: nothing to run."""
        path, _ = self.install(RELEASE_ASSET)
        real = ggml.os.replace

        def refusing(src, dst):
            if str(dst).endswith(".old"):
                raise PermissionError(5, "in use", str(src))
            return real(src, dst)

        with serving(self.release(RELEASE_ASSET), self.archive), \
                mock.patch.object(ggml.os, "replace", side_effect=refusing), \
                self.assertRaises(ggml.LocalError):
            ggml.install_program(ggml.WHISPER)
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(path),
                                                    RELEASE_LIBRARY)))
        self.assertEqual(ggml.installed_program(ggml.WHISPER), path)

    def test_a_new_copy_that_cannot_take_its_place_puts_the_working_one_back(self):
        """The first rename had already moved the working copy aside; the
        second one failing left the engine nowhere to be found, its record
        pointing at a path that no longer existed, until somebody
        reinstalled it by hand."""
        path, _ = self.install(RELEASE_ASSET)
        real = ggml.os.replace

        def refusing(src, dst):
            if pathlib.Path(src).is_dir() and str(src).endswith(".part"):
                raise PermissionError(5, "in use", str(src))
            return real(src, dst)

        with serving(self.release(RELEASE_ASSET), self.archive), \
                mock.patch.object(ggml.os, "replace", side_effect=refusing), \
                self.assertRaises(ggml.LocalError):
            ggml.install_program(ggml.WHISPER)
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(path),
                                                    RELEASE_LIBRARY)))
        self.assertEqual(ggml.installed_program(ggml.WHISPER), path)
        parent = pathlib.Path(path).parent.parent
        self.assertEqual([p.name for p in parent.iterdir()
                          if p.name.endswith(".old")], [])

    def test_the_copy_moved_aside_is_gone_once_the_new_one_stands(self):
        path, _ = self.install(RELEASE_ASSET)
        self.install(RELEASE_ASSET)
        parent = pathlib.Path(path).parent.parent
        self.assertEqual([p.name for p in parent.iterdir() if p.name.endswith(".old")],
                         [])

    def test_an_archive_without_the_binary_is_refused(self):
        empty = RELEASE_ARCHIVE({"README": b"nothing here"})
        with self.assertRaises(ggml.LocalError) as caught:
            self.install(RELEASE_ASSET, archive=empty)
        self.assertIn("whisper-server", str(caught.exception))


    def test_a_release_without_a_published_checksum_is_refused(self):
        # GitHub did not always publish one, and whisper.cpp v1.8.0 and older
        # still have none.
        self.patch_attr(ggml, "_arch", lambda: "x64")
        listing = {"tag_name": "v1.8.0", "assets": [
            {"name": RELEASE_ASSET,
             "browser_download_url": f"https://example.invalid/{RELEASE_ASSET}",
             "size": 10}]}
        with serving(listing, self.archive):
            with self.assertRaises(ggml.LocalError) as caught:
                ggml.install_program(ggml.WHISPER)
        self.assertIn("checksum", str(caught.exception))
        self.assertEqual(ggml.installed_program(ggml.WHISPER), "")

    def test_an_archive_that_is_not_what_was_promised_installs_nothing(self):
        listing = self.release(RELEASE_ASSET)
        other = tarball({"whisper-bin-ubuntu-x64/whisper-server": b"#!/bin/sh\nrm -rf\n"})
        self.patch_attr(ggml, "_arch", lambda: "x64")
        with serving(listing, other):
            with self.assertRaises(ggml.LocalError) as caught:
                ggml.install_program(ggml.WHISPER)
        self.assertIn("checksum", str(caught.exception))
        self.assertEqual(ggml.installed_program(ggml.WHISPER), "")

    def test_an_archive_cannot_write_outside_the_directory_it_is_opened_in(self):
        # An archive is not a trusted thing to unpack: a member named ../../ is
        # how one writes over a file it was never given.
        escape = tarball({"../../../escaped": b"should not land"})
        path = self.path("data", "bin", "whisper", "v1.9.1")
        with self.assertRaises(ggml.LocalError):
            self.install(RELEASE_ASSET, archive=escape)
        self.assertFalse(self.path("escaped").exists())
        self.assertFalse((path.parent.parent / "escaped").exists())

    def test_a_symlink_out_of_the_directory_does_not_survive_either(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo("whisper-bin-ubuntu-x64/whisper-server")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(info)
        with self.assertRaises(ggml.LocalError):
            self.install(RELEASE_ASSET, archive=buf.getvalue())

    def test_everything_is_asked_for_over_tls(self):
        for url in (hub.GITHUB_API, hub.HF_API, hub.HF_FILES):
            with self.subTest(url=url):
                self.assertTrue(url.startswith("https://"))

    def test_llama_takes_the_vulkan_build_when_there_is_a_loader(self):
        self.patch_attr(ggml, "_arch", lambda: "x64")
        self.patch_attr(ggml, "_has_vulkan", lambda: True)
        self.assertEqual(ggml._wanted_assets_linux(ggml.LLAMA)[0],
                         "bin-ubuntu-vulkan-x64.tar.gz")

    def test_llama_falls_back_to_the_plain_build_without_one(self):
        self.patch_attr(ggml, "_arch", lambda: "x64")
        self.patch_attr(ggml, "_has_vulkan", lambda: False)
        self.assertEqual(ggml._wanted_assets_linux(ggml.LLAMA),
                         ("bin-ubuntu-x64.tar.gz",))


class WindowsAssets(Local):
    """Which release file to take on Windows, where both projects publish zips
    under names that do not line up with each other or with the Linux ones."""

    def setUp(self):
        super().setUp()
        self.patch_attr(ggml, "_arch", lambda: "x64")

    def test_llama_takes_the_vulkan_build_when_there_is_a_loader(self):
        self.patch_attr(ggml, "_has_vulkan", lambda: True)
        self.assertEqual(ggml._wanted_assets_windows(ggml.LLAMA),
                         ("bin-win-vulkan-x64.zip", "bin-win-cpu-x64.zip"))

    def test_llama_falls_back_to_the_cpu_build_without_one(self):
        self.patch_attr(ggml, "_has_vulkan", lambda: False)
        self.assertEqual(ggml._wanted_assets_windows(ggml.LLAMA),
                         ("bin-win-cpu-x64.zip",))

    def test_whisper_is_the_x64_build_on_an_arm_machine_too(self):
        """whisper.cpp publishes no arm64 build for Windows. Asking the
        release for one found nothing and said the release had no build for
        this machine; a Snapdragon runs the x64 one emulated, slow but the
        only local option there is."""
        self.patch_attr(ggml, "_arch", lambda: "arm64")
        self.assertEqual(ggml._wanted_assets_windows(ggml.WHISPER),
                         ("whisper-blas-bin-x64.zip", "whisper-bin-x64.zip"))

    def test_llama_on_an_arm_machine_takes_its_own_cpu_build_and_no_vulkan(self):
        """llama.cpp does publish an arm64 CPU build for Windows, and no
        Vulkan one; a loader on the machine must not have it asked for."""
        self.patch_attr(ggml, "_arch", lambda: "arm64")
        self.patch_attr(ggml, "_has_vulkan", lambda: True)
        self.assertEqual(ggml._wanted_assets_windows(ggml.LLAMA),
                         ("bin-win-cpu-arm64.zip",))

    def test_whisper_takes_the_blas_build_and_falls_back_to_the_plain_one(self):
        """whisper.cpp publishes no Vulkan build for Windows, so the graphics
        card is not on offer, but it does publish one linked against OpenBLAS
        and that one transcribes about half again as fast on the same machine.

        The names are matched whole. blas and cublas sit beside the plain zip
        and every one of them ends in the same three words.
        """
        self.patch_attr(ggml, "_has_vulkan", lambda: True)
        self.assertEqual(ggml._wanted_assets_windows(ggml.WHISPER),
                         ("whisper-blas-bin-x64.zip", "whisper-bin-x64.zip"))

    def test_the_vulkan_loader_is_looked_for_under_its_windows_name(self):
        seen = []

        def find(name):
            seen.append(name)
            return "C:\\Windows\\system32\\vulkan-1.dll" if name == "vulkan-1" else None

        self.patch_attr(ggml.ctypes.util, "find_library", find)
        self.assertTrue(ggml._has_vulkan_windows())
        self.assertIn("vulkan-1", seen)


class WhichCopyRuns(Local):
    def test_a_system_build_wins_over_a_downloaded_one(self):
        self.patch_attr(ggml, "installed_program", lambda program: "/data/whisper-server")
        with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"):
            self.assertEqual(ggml.program_path(ggml.WHISPER), "/usr/bin/whisper-server")

    def test_the_downloaded_one_is_used_when_there_is_no_system_build(self):
        self.patch_attr(ggml, "installed_program", lambda program: "/data/whisper-server")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(ggml.program_path(ggml.WHISPER), "/data/whisper-server")

    def test_a_setting_pointing_at_nothing_is_no_program(self):
        self.assertEqual(ggml.program_path(ggml.WHISPER, "/nowhere/whisper-server"), "")

    def test_a_setting_pointing_at_a_program_wins(self):
        mine = self.path("mine")
        mine.write_text("#!/bin/sh\n")
        mine.chmod(0o755)
        with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"):
            self.assertEqual(ggml.program_path(ggml.WHISPER, str(mine)), str(mine))


# --- the lists ------------------------------------------------------------


WHISPER_TREE = [
    {"type": "file", "path": "ggml-base.bin", "size": 147951465,
     "lfs": {"oid": "a" * 64}},
    {"type": "file", "path": "ggml-large-v3-turbo-q5_0.bin", "size": 574041195,
     "lfs": {"oid": "b" * 64}},
    {"type": "file", "path": "ggml-base-encoder.mlmodelc.zip", "size": 37922638,
     "lfs": {"oid": "c" * 64}},
    {"type": "file", "path": "README.md", "size": 3196},
]

GGUF_TREE = [
    {"type": "file", "path": "gemma-3-4b-it-Q4_K_M.gguf", "size": 2489000000,
     "lfs": {"oid": "a" * 64}},
    {"type": "file", "path": "gemma-3-4b-it-Q8_0.gguf", "size": 4130000000,
     "lfs": {"oid": "b" * 64}},
    {"type": "file", "path": "mmproj-model-f16.gguf", "size": 851000000,
     "lfs": {"oid": "c" * 64}},
    {"type": "file", "path": "mtp-gemma-4-E4B-it-Q4_0.gguf", "size": 59000000,
     "lfs": {"oid": "d" * 64}},
    {"type": "file", "path": "huge-00001-of-00009.gguf", "size": 40000000000,
     "lfs": {"oid": "e" * 64}},
    {"type": "file", "path": "README.md", "size": 100},
]


class MachineFit(Local):
    """What this machine can hold, and the list shaped by it: ported from
    upstream's v2 (PORTS.md). The marks are rule-of-thumb advice - nothing
    here knows what else the machine is holding."""

    GB = ggml.GB

    @staticmethod
    def item(name, size):
        return hub.Item(name, "", size, "")

    def test_the_budget_is_half_less_overhead_with_a_floor(self):
        self.assertEqual(ggml.memory_budget(16 * self.GB), 7 * self.GB)
        # A 2 GB machine: the share less the overhead is nothing, and nothing
        # is the unknown-machine answer, so the floor keeps it honest.
        self.assertEqual(ggml.memory_budget(2 * self.GB), ggml.MEMORY_FLOOR)
        self.assertEqual(ggml.memory_budget(0), 0)

    def test_what_fits(self):
        self.assertTrue(ggml.fits(6 * self.GB, 16 * self.GB))
        self.assertFalse(ggml.fits(8 * self.GB, 16 * self.GB))
        # An unreadable machine is one where everything fits: a wrong "too
        # big" is worse advice than none.
        self.assertTrue(ggml.fits(64 * self.GB, 0))

    def test_total_memory_is_read_once_and_a_negative_answer_is_floored(self):
        """sysconf answers -1 for a limit it calls indeterminate, and the
        caller must not turn a 64 GB workstation into one where nothing
        fits."""
        ggml._MEMORY = None
        self.addCleanup(setattr, ggml, "_MEMORY", None)
        self.patch_attr(ggml, "_read_memory", lambda: -1)
        self.assertEqual(ggml.total_memory(), 0)
        # Read once and kept: the machine does not grow memory while Dikte
        # runs, and a thirty-row list asks this seventy times.
        self.patch_attr(ggml, "_read_memory", lambda: 32 * self.GB)
        self.assertEqual(ggml.total_memory(), 0)
        ggml._MEMORY = None
        self.assertEqual(ggml.total_memory(), 32 * self.GB)

    def test_bit_depth_off_the_name(self):
        """`q5_1`, `Q4_K_M`, `MXFP4`, `BF16`: the number is the whole of
        what any of the spellings says."""
        for name, bits in {"model-Q4_K_M.gguf": 4, "x-q5_1.bin": 5,
                           "big.BF16.gguf": 16, "new-mxfp4.gguf": 4,
                           "plain.bin": 0}.items():
            self.assertEqual(ggml.bit_depth(name), bits, name)
        # Longest mark first, so bf16 is not read as f16 either way.
        self.assertEqual(ggml.bit_depth("a-f16.gguf"), 16)

    def test_the_family_a_whisper_file_belongs_to(self):
        for name, family in {"ggml-small.en-q5_1.bin": "small",
                             "ggml-large-v3-turbo-q5_0.bin": "large-v3-turbo",
                             "ggml-large-v3-q5_0.bin": "large-v3",
                             "ggml-medium.bin": "medium",
                             "ggml-tiny.en.bin": "tiny"}.items():
            self.assertEqual(ggml.whisper_family(name), family, name)

    def test_the_list_arrives_grouped_by_model(self):
        """`large-v3-turbo-q5_0` lands between the two `medium`
        quantisations when nothing groups them; the family puts the choice
        of model above the choice of quantisation."""
        items = [self.item("ggml-medium-q5_0.bin", 500 * 1024 * 1024),
                 self.item("ggml-tiny.bin", 80 * 1024 * 1024),
                 self.item("ggml-medium.en-q5_1.bin", 520 * 1024 * 1024),
                 self.item("ggml-tiny.en.bin", 40 * 1024 * 1024)]
        groups = ggml.whisper_groups(items)
        self.assertEqual([family for family, _ in groups], ["tiny", "medium"])
        # Inside a family: multilingual first, then the small quantisations.
        self.assertEqual([i.name for i in groups[0][1]],
                         ["ggml-tiny.bin", "ggml-tiny.en.bin"])
        self.assertEqual([i.name for i in groups[1][1]],
                         ["ggml-medium-q5_0.bin", "ggml-medium.en-q5_1.bin"])

    def test_suggested_whisper_by_machine(self):
        self.assertEqual(ggml.suggested_whisper(3 * self.GB),
                         ggml.SMALL_MACHINE_WHISPER)
        self.assertEqual(ggml.suggested_whisper(16 * self.GB),
                         ggml.SUGGESTED_WHISPER)
        # This line's builds are processor builds: a graphics runtime named
        # by hand is the only way the accurate model is ever pointed at.
        self.assertEqual(ggml.suggested_whisper(32 * self.GB, graphics="Vulkan"),
                         ggml.ACCURATE_WHISPER)
        self.assertEqual(ggml.suggested_whisper(32 * self.GB),
                         ggml.SUGGESTED_WHISPER)
        self.assertEqual(ggml.suggested_whisper(0), ggml.SUGGESTED_WHISPER)

    def test_the_one_row_worth_pointing_at(self):
        items = [self.item("m-f16.gguf", 8000 * 1024 * 1024),
                 self.item("m-q4.gguf", 400 * 1024 * 1024),
                 self.item("m-q8.gguf", 700 * 1024 * 1024)]
        # The smallest that fits; the 16-bit weights are left out, twice
        # over, of a list that does not need them.
        self.assertEqual(ggml.recommended(items, memory=32 * self.GB),
                         "m-q4.gguf")
        # What is asked for wins when it is on offer and fits.
        self.assertEqual(ggml.recommended(items, "m-q8.gguf",
                                          memory=32 * self.GB), "m-q8.gguf")
        # Asked for but too big for the machine: back to the smallest.
        self.assertEqual(ggml.recommended(items, "m-f16.gguf",
                                          memory=2 * self.GB), "m-q4.gguf")
        # Nothing fits: no recommendation rather than a wrong one.
        self.assertEqual(ggml.recommended(
            [self.item("m-f16.gguf", 8000 * 1024 * 1024)],
            memory=self.GB), "")

    def test_suggested_repositories_fit_first_and_none_is_dropped(self):
        order = ggml.suggested_llm(6 * self.GB)
        # The budget of a 6 GB machine takes SmolLM3 and nothing else on the
        # list, so it floats to the top; the rest keep their written order.
        self.assertEqual(order[0], "ggml-org/SmolLM3-3B-GGUF")
        self.assertEqual(set(order), set(ggml.SUGGESTED_LLM))


class Catalogue(Local):
    def test_only_models_are_offered_and_the_small_ones_first(self):
        with fake_urlopen(WHISPER_TREE):
            models = ggml.whisper_models()
        self.assertEqual([m.name for m in models],
                         ["ggml-base.bin", "ggml-large-v3-turbo-q5_0.bin"])

    def test_the_core_ml_encoders_are_not_models(self):
        with fake_urlopen(WHISPER_TREE):
            names = [m.name for m in ggml.whisper_models()]
        self.assertNotIn("ggml-base-encoder.mlmodelc.zip", names)

    def test_the_projector_and_the_draft_head_are_not_models(self):
        with fake_urlopen(GGUF_TREE):
            names = [q.name for q in ggml.llm_quants("ggml-org/gemma-3-4b-it-GGUF")]
        self.assertEqual(names,
                         ["gemma-3-4b-it-Q4_K_M.gguf", "gemma-3-4b-it-Q8_0.gguf"])

    def test_a_model_split_across_files_is_left_out(self):
        with fake_urlopen(GGUF_TREE):
            names = [q.name for q in ggml.llm_quants("ggml-org/gemma-3-4b-it-GGUF")]
        self.assertNotIn("huge-00001-of-00009.gguf", names)

    def test_the_suggestions_come_first_and_the_rest_follow(self):
        # A machine that holds every suggestion: the written order stands.
        self.patch_attr(ggml, "total_memory", lambda: 64 * ggml.GB)
        listing = [{"id": "ggml-org/something-new-GGUF"},
                   {"id": ggml.SUGGESTED_LLM[0]}]
        with fake_urlopen(listing):
            found = ggml.llm_repos()
        self.assertEqual(found[0], ggml.SUGGESTED_LLM[0])
        self.assertIn("ggml-org/something-new-GGUF", found)

    def test_an_unreachable_list_still_offers_the_suggestions(self):
        self.patch_attr(ggml, "total_memory", lambda: 64 * ggml.GB)
        with fake_urlopen(url_error()):
            self.assertEqual(ggml.llm_repos(), list(ggml.SUGGESTED_LLM))

    def test_an_unreachable_whisper_list_is_an_error_worth_showing(self):
        with fake_urlopen(url_error()):
            with self.assertRaises(ggml.LocalError):
                ggml.whisper_models()

    def test_what_is_on_disk_is_read_from_disk(self):
        self.assertEqual(ggml.installed_whisper_models(), [])
        path = ggml.whisper_model_path("ggml-base.bin")
        path.parent.mkdir(parents=True)
        path.write_bytes(b"model")
        self.assertEqual(ggml.installed_whisper_models(), ["ggml-base.bin"])
        self.assertTrue(ggml.have_model(path))

    def test_an_empty_file_is_not_a_model(self):
        path = ggml.llm_model_path("ggml-org/x-GGUF/model.gguf")
        path.parent.mkdir(parents=True)
        path.write_bytes(b"")
        self.assertFalse(ggml.have_model(path))

    def test_a_model_is_named_by_its_file_not_its_repository(self):
        self.assertEqual(ggml.llm_model_path("ggml-org/x-GGUF/model.gguf").name,
                         "model.gguf")


# --- keeping a server alive -----------------------------------------------


STAND_IN = textwrap.dedent("""
    import http.server, sys, threading, time

    args = sys.argv[1:]

    def opt(name, default=""):
        return args[args.index(name) + 1] if name in args else default

    if "--die" in args:
        print("could not load model: no such file")
        sys.exit(2)

    time.sleep(float(opt("--wait", "0")))

    started = time.monotonic()
    healthy_after = float(opt("--healthy-after", "0"))

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            ok = time.monotonic() - started >= healthy_after
            self.send_response(200 if ok else 503)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer((opt("--host"), int(opt("--port"))), Handler)
    print("listening on " + opt("--port"), flush=True)
    server.serve_forever()
""")


class Servers(Local):
    def setUp(self):
        super().setUp()
        self.path("data").mkdir(parents=True, exist_ok=True)
        # Named for the program and kept inside the data directory, because that
        # is what the sweep looks for on a command line.
        self.script = self.path("data", "whisper-server.py")
        self.script.write_text(STAND_IN)
        self.addCleanup(ggml.stop_all)
        self.servers = []

    def a_pid_that_is_gone(self):
        """A number that was a process and is not one any more."""
        import subprocess

        done = subprocess.Popen([sys.executable, "-c", "pass"])
        done.wait(timeout=10)
        return done.pid

    def server(self, program=ggml.WHISPER, **settings):
        defaults = {"extra": []}
        defaults.update(settings)
        made = ggml.Server(
            program,
            lambda values: [sys.executable, str(self.script)] + list(values["extra"]),
            defaults,
        )
        self.servers.append(made)
        self.addCleanup(made.stop)
        return made

    def test_a_started_server_hands_back_its_address(self):
        server = self.server()
        url = server.serve()
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/v1$")
        self.assertTrue(server.running)

    def test_the_second_call_does_not_start_a_second_one(self):
        server = self.server()
        first = server.serve()
        self.assertEqual(server.serve(), first)

    def test_a_settings_change_stops_what_was_running(self):
        server = self.server()
        server.serve()
        server.configure(extra=["--wait", "0"])
        self.assertTrue(self.gone_within(server, 5))

    def test_a_failed_log_restriction_is_retried_before_writing(self):
        server = self.server()
        with mock.patch("config.restrict_to_owner",
                        side_effect=[OSError("ACL denied"), None]) as restrict:
            with self.assertRaises(ggml.LocalError):
                server.serve()
            log = self.path("data", "whisper-server.log")
            self.assertTrue(log.exists())
            self.assertFalse(server.running)
            server.serve()
        self.assertEqual(restrict.call_count, 2)

    def test_loaded_nonblocking_stop_returns_before_process_termination(self):
        server = self.server()
        server.serve()
        entered, release = threading.Event(), threading.Event()
        real_kill = server._kill

        def slow_kill(proc, gently=False):
            entered.set()
            release.wait(5)
            return real_kill(proc, gently)

        try:
            with mock.patch.object(server, "_kill", side_effect=slow_kill):
                began = time.monotonic()
                server.stop(wait=False)
                self.assertLess(time.monotonic() - began, 0.2)
                self.assertTrue(entered.wait(3))
        finally:
            release.set()
        self.assertTrue(self.gone_within(server, 5))

    def test_pending_async_stop_cannot_hand_out_the_old_process(self):
        server = self.server()
        server.serve()
        old = server._proc
        release = threading.Event()
        real_stop = server._stop_expected

        def delayed_stop(serial, force):
            release.wait(5)
            return real_stop(serial, force)

        try:
            with mock.patch.object(server, "_stop_expected", side_effect=delayed_stop):
                server.stop(wait=False)
                server.serve()
                replacement = server._proc
                self.assertIsNot(replacement, old)
                self.assertIsNotNone(old.poll())
        finally:
            release.set()
        time.sleep(0.1)
        self.assertIs(server._proc, replacement)
        self.assertTrue(server.running)

    def test_ui_stop_during_an_owned_load_waits_until_the_job_finishes(self):
        server = self.server()
        with server.busy():
            server.stop(wait=False)
            server.serve()
            proc = server._proc
            self.assertIsNone(proc.poll())
        deadline = time.monotonic() + 5
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNotNone(proc.poll())

    def test_ui_stop_during_a_loaded_owned_request_waits_for_lease(self):
        server = self.server()
        with server.busy():
            server.serve()
            proc = server._proc
            server.stop(wait=False)
            self.assertIsNone(proc.poll())
        deadline = time.monotonic() + 5
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNotNone(proc.poll())

    def test_queued_prewarm_is_canceled_by_later_ui_stop(self):
        server = self.server()
        active, release, waiting = (threading.Event(), threading.Event(),
                                    threading.Event())
        outcome = []

        def request():
            with server.busy():
                server.serve()
                active.set()
                release.wait(5)

        def prewarm():
            try:
                outcome.append(server.serve())
            except ggml.LocalError as exc:
                outcome.append(exc)

        owner = threading.Thread(target=request)
        warm = threading.Thread(target=prewarm)
        owner.start()
        try:
            self.assertTrue(active.wait(5))
            real_lock = server._request_lock

            class GateLock:
                def __enter__(self):
                    waiting.set()
                    real_lock.acquire()
                    return self

                def __exit__(self, *_):
                    real_lock.release()

                def acquire(self, **kwargs):
                    return real_lock.acquire(**kwargs)

                def release(self):
                    real_lock.release()

            with mock.patch.object(server, "_request_lock", GateLock()):
                warm.start()
                self.assertTrue(waiting.wait(5))
                server.stop(wait=False)
                release.set()
                owner.join(10)
                warm.join(10)
        finally:
            release.set()
            if owner.is_alive():
                owner.join(10)
            if warm.is_alive():
                warm.join(10)
        self.assertFalse(warm.is_alive())
        self.assertEqual(len(outcome), 1)
        self.assertIsInstance(outcome[0], ggml.LocalError)
        self.assertTrue(self.gone_within(server, 5))

    def test_ui_stop_after_prewarm_gate_cannot_be_cleared_by_launch(self):
        server = self.server()
        entered, release = threading.Event(), threading.Event()
        real_serve = server._serve
        outcome = []

        def pause_after_gate(*args, **kwargs):
            entered.set()
            release.wait(5)
            return real_serve(*args, **kwargs)

        def warm():
            try:
                outcome.append(server.serve())
            except ggml.LocalError as exc:
                outcome.append(exc)

        with mock.patch.object(server, "_serve", side_effect=pause_after_gate):
            thread = threading.Thread(target=warm)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                server.stop(wait=False)
            finally:
                release.set()
                thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(outcome), 1)
        self.assertIsInstance(outcome[0], ggml.LocalError)
        self.assertFalse(server.running)

    def test_ui_stop_during_prewarm_launch_stops_loaded_process(self):
        server = self.server()
        entered, release = threading.Event(), threading.Event()
        real_launch = server._launch
        outcome = []

        def pause_after_process_ready(settings):
            result = real_launch(settings)
            entered.set()
            release.wait(5)
            return result

        def warm():
            try:
                outcome.append(server.serve())
            except ggml.LocalError as exc:
                outcome.append(exc)

        with mock.patch.object(server, "_launch", side_effect=pause_after_process_ready):
            thread = threading.Thread(target=warm)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                server.stop(wait=False)
            finally:
                release.set()
                thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(outcome), 1)
        self.assertIsInstance(outcome[0], ggml.LocalError)
        self.assertFalse(server.running)

    def test_ui_stop_after_prewarm_ready_check_still_stops_process(self):
        server = self.server()
        entered, release = threading.Event(), threading.Event()
        real_base_url = server.base_url
        outcome = []

        def pause_before_return():
            entered.set()
            release.wait(5)
            return real_base_url()

        def warm():
            outcome.append(server.serve())

        with mock.patch.object(server, "base_url", side_effect=pause_before_return):
            thread = threading.Thread(target=warm)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                server.stop(wait=False)
            finally:
                release.set()
                thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(outcome), 1)
        self.assertRegex(outcome[0], r"^http://127\.0\.0\.1:\d+/v1$")
        self.assertTrue(self.gone_within(server, 5))

    def test_ui_stop_at_owned_launch_boundary_is_not_lost(self):
        server = self.server()
        entered, release = threading.Event(), threading.Event()
        real_stop_now = server._stop_now
        launched = []

        def pause_before_old_process_is_cleared(*args, **kwargs):
            if kwargs.get("preserve_if_owned"):
                entered.set()
                release.wait(5)
            return real_stop_now(*args, **kwargs)

        def request():
            with server.busy():
                server.serve()
                launched.append(server._proc)

        with mock.patch.object(server, "_stop_now",
                               side_effect=pause_before_old_process_is_cleared):
            thread = threading.Thread(target=request)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                server.stop(wait=False)
            finally:
                release.set()
                thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(launched), 1)
        deadline = time.monotonic() + 5
        while launched[0].poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNotNone(launched[0].poll())

    def test_ui_stop_at_owned_replacement_boundary_is_not_lost(self):
        server = self.server(extra=["--healthy-after", "0"])
        server.serve()
        old = server._proc
        entered, release = threading.Event(), threading.Event()
        real_stop_now = server._stop_now
        replacement = []

        def pause_before_replacement(*args, **kwargs):
            if kwargs.get("preserve_if_owned"):
                entered.set()
                release.wait(5)
            return real_stop_now(*args, **kwargs)

        def request():
            with server.busy(settings={"extra": ["--healthy-after", "0.1"]}):
                server.serve()
                replacement.append(server._proc)

        with mock.patch.object(server, "_stop_now", side_effect=pause_before_replacement):
            thread = threading.Thread(target=request)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                server.stop(wait=False)
            finally:
                release.set()
                thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(replacement), 1)
        self.assertIsNot(replacement[0], old)
        self.assertIsNotNone(old.poll())
        deadline = time.monotonic() + 5
        while replacement[0].poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNotNone(replacement[0].poll())

    def test_queued_snapshot_uses_its_model_after_live_settings_change(self):
        server = self.server(extra=["--healthy-after", "0"])
        snapshot = {"extra": ["--healthy-after", "0"]}
        first_ready, release_first = threading.Event(), threading.Event()
        second_ready = threading.Event()
        observed = []

        def first():
            with server.busy(settings=snapshot):
                server.serve()
                observed.append(("first", server._proc,
                                 list(server._proc.args)))
                first_ready.set()
                release_first.wait(5)

        def second():
            with server.busy(settings=snapshot):
                server.serve()
                observed.append(("second", server._proc,
                                 list(server._proc.args)))
                second_ready.set()

        first_thread = threading.Thread(target=first)
        second_thread = threading.Thread(target=second)
        first_thread.start()
        try:
            self.assertTrue(first_ready.wait(5))
            second_thread.start()
            server.configure(extra=["--healthy-after", "0.4"])
            self.assertIsNone(observed[0][1].poll(),
                              "Settings interrupted an owned request")
            self.assertFalse(second_ready.wait(0.15))
        finally:
            release_first.set()
            first_thread.join(10)
            second_thread.join(10)
        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())
        self.assertTrue(second_ready.is_set())
        self.assertIsNot(observed[0][1], observed[1][1])
        args = observed[1][2]
        self.assertEqual(args[args.index("--healthy-after") + 1], "0")

    def test_abort_stops_owned_process_before_another_request_starts(self):
        import api

        server = self.server()
        active, release, second_entered = (threading.Event(), threading.Event(),
                                           threading.Event())
        first_aborter = api.Aborter()
        first_pid = []
        first_proc = []
        second_pid = []

        def first():
            with server.busy(aborter=first_aborter):
                server.serve()
                first_pid.append(server._proc.pid)
                first_proc.append(server._proc)
                active.set()
                release.wait(5)

        def second():
            with server.busy():
                server.serve()
                second_pid.append(server._proc.pid)
                second_entered.set()

        first_thread = threading.Thread(target=first)
        second_thread = threading.Thread(target=second)
        first_thread.start()
        try:
            self.assertTrue(active.wait(5))
            second_thread.start()
            self.assertFalse(second_entered.wait(0.15))
            first_aborter.abort()
            deadline = time.monotonic() + 5
            while first_proc[0].poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIsNotNone(first_proc[0].poll())
            self.assertFalse(second_entered.is_set())
        finally:
            release.set()
            first_thread.join(10)
            second_thread.join(10)
        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())
        self.assertTrue(second_entered.is_set())
        self.assertNotEqual(first_pid, second_pid)

    def test_late_cancel_stop_does_not_kill_the_next_lease(self):
        import api

        server = self.server()
        aborter = api.Aborter()
        entered, release = threading.Event(), threading.Event()
        real_stop = server._stop_expected

        def delayed_stop(serial, force):
            if force:
                entered.set()
                release.wait(5)
            return real_stop(serial, force)

        try:
            with mock.patch.object(server, "_stop_expected", side_effect=delayed_stop):
                with server.busy(aborter=aborter):
                    server.serve()
                    old = server._proc
                    aborter.abort()
                    self.assertTrue(entered.wait(3))
                self.assertIsNotNone(old.poll())
                with server.busy():
                    server.serve()
                    replacement = server._proc
                self.assertIsNone(replacement.poll())
        finally:
            release.set()
        time.sleep(0.1)
        self.assertIs(server._proc, replacement)
        self.assertIsNone(replacement.poll())

    def test_the_new_settings_are_what_the_next_start_uses(self):
        server = self.server()
        server.serve()
        server.configure(extra=["--healthy-after", "0"])
        second = server.serve()
        self.assertTrue(server.running)
        self.assertTrue(second)

    def test_a_program_that_dies_reports_what_it_printed(self):
        server = self.server(extra=["--die"])
        with self.assertRaises(ggml.LocalError) as caught:
            server.serve()
        self.assertIn("no such file", str(caught.exception))
        self.assertFalse(server.running)

    def test_a_model_that_is_still_loading_is_not_ready_yet(self):
        # llama binds its port first and answers /health with 503 until the
        # model is in memory, so the open port on its own is not the signal.
        server = self.server(program=ggml.LLAMA, extra=["--healthy-after", "0.4"])
        started = time.monotonic()
        server.serve()
        self.assertGreaterEqual(time.monotonic() - started, 0.4)

    def test_a_start_that_never_becomes_ready_gives_up(self):
        self.patch_attr(ggml, "STARTUP_TIMEOUT", 0.5)
        server = self.server(program=ggml.LLAMA, extra=["--healthy-after", "30"])
        with self.assertRaises(ggml.LocalError):
            server.serve()

    def test_stopping_leaves_nothing_running(self):
        server = self.server()
        server.serve()
        server.stop()
        self.assertFalse(server.running)
        self.assertEqual(server.base_url(), "")

    def test_a_wish_made_while_the_old_server_is_stopped_stops_the_new_load(self):
        """A Save landing while the reload is killing the old server means
        the new load: clearing every wish at every stop spent that one on a
        corpse, and the new model loaded anyway."""
        server = self.server()
        server.serve()
        real_kill = server._kill

        def kill_then_wish(proc, gently=False):
            done = real_kill(proc, gently)
            with server._lock:
                server._stop_wanted = True   # a Save lands mid-kill
            return done

        # The server's settings go stale under it without configure()'s
        # stop, so the next serve() kills the old one itself: the wish has
        # to land while that kill is running.
        with server._lock:
            server._key = "obsolete"
        with mock.patch.object(server, "_kill", side_effect=kill_then_wish):
            with self.assertRaises(ggml.LocalError) as caught:
                server.serve()
        self.assertIn("stopped while it was being loaded", str(caught.exception))
        self.assertFalse(server.running)

    def test_a_wish_made_while_the_watcher_unloads_is_spent(self):
        """The idle watcher killing the model while a Save lands leaves the
        wish standing unless the watcher spends it; the next healthy start
        was killed for a wish its own load never saw."""
        self.patch_attr(ggml, "IDLE_CHECK_SECONDS", 0.05)
        server = self.server()
        server.set_idle(0.2)
        server.serve()
        real_kill = server._kill

        def kill_then_wish(proc, gently=False):
            done = real_kill(proc, gently)
            with server._lock:
                server._stop_wanted = True   # a Save lands mid-kill
            return done

        with mock.patch.object(server, "_kill", side_effect=kill_then_wish):
            self.assertTrue(self.gone_within(server, 3))
            # The kill sets the wish; the watcher spends it a moment after
            # the server is already gone. Waited for, not raced.
            deadline = time.monotonic() + 2
            while server._stop_wanted and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertFalse(server._stop_wanted, "the watcher left the wish standing")
        self.assertRegex(server.serve(), r"^http://127\.0\.0\.1:\d+/v1$")

    def test_a_wish_made_while_the_unload_runs_is_spent(self):
        server = self.server()
        server.serve()
        real_kill = server._kill

        def kill_then_wish(proc, gently=False):
            done = real_kill(proc, gently)
            with server._lock:
                server._stop_wanted = True   # a Save lands mid-kill
            return done

        with mock.patch.object(server, "_kill", side_effect=kill_then_wish):
            self.assertTrue(server.unload())
        with server._lock:
            self.assertFalse(server._stop_wanted, "the unload left the wish standing")
        self.assertRegex(server.serve(), r"^http://127\.0\.0\.1:\d+/v1$")

    def test_a_wish_left_by_a_load_that_failed_harms_no_later_start(self):
        """Save asked for a stop during a load that then failed on its own:
        the wish stood, and the next healthy start was killed for it - the
        first local dictation after switching back failed once, quietly."""
        real_timeout = ggml.STARTUP_TIMEOUT
        self.patch_attr(ggml, "STARTUP_TIMEOUT", 0.5)
        server = self.server(extra=["--healthy-after", "30"])
        outcome = []

        def load():
            try:
                outcome.append(server.serve())
            except ggml.LocalError as exc:
                outcome.append(exc)

        loading = threading.Thread(target=load)
        loading.start()
        deadline = time.monotonic() + 5
        while not server._starting.locked() and time.monotonic() < deadline:
            time.sleep(0.01)
        server.stop(wait=False)
        loading.join(timeout=10)
        self.assertIsInstance(outcome[0], ggml.LocalError)
        # The load failed on its own; the wish it leaves behind must not
        # kill the next one.
        self.patch_attr(ggml, "STARTUP_TIMEOUT", real_timeout)
        server.configure(extra=[])
        self.assertRegex(server.serve(), r"^http://127\.0\.0\.1:\d+/v1$")

    def test_a_stop_from_the_interface_does_not_wait_out_a_load(self):
        """Save while a model is being read in used to freeze the window for
        the length of the load: the stop waited for the start to finish
        so it could kill what it started. Asked not to wait, it comes back
        at once, and the load ends in a stop of its own."""
        server = self.server(program=ggml.LLAMA, extra=["--healthy-after", "1.5"])
        outcome = []

        def load():
            try:
                outcome.append(server.serve())
            except ggml.LocalError as exc:
                outcome.append(exc)

        loading = threading.Thread(target=load)
        loading.start()
        deadline = time.monotonic() + 5
        while not server._starting.locked() and time.monotonic() < deadline:
            time.sleep(0.01)
        started = time.monotonic()
        server.stop(wait=False)
        self.assertLess(time.monotonic() - started, 0.5)
        loading.join(timeout=10)
        self.assertFalse(server.running)
        self.assertIsInstance(outcome[0], ggml.LocalError)

    def test_the_last_thing_it_printed_is_available(self):
        server = self.server()
        server.serve()
        # The port answers before the line reaches the log file.
        deadline = time.monotonic() + 3
        while "listening" not in server.error() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIn("listening", server.error())

    def gone_within(self, server, seconds):
        deadline = time.monotonic() + seconds
        while server.running and time.monotonic() < deadline:
            time.sleep(0.02)
        return not server.running

    def test_a_model_sitting_unused_is_unloaded_after_the_window(self):
        """A loaded model holds its memory whether anything is using it or
        not: over a gigabyte for whisper, several for an LLM. Unloading
        gives that back, and the next dictation loads it again."""
        self.patch_attr(ggml, "IDLE_CHECK_SECONDS", 0.05)
        server = self.server()
        server.set_idle(0.3)
        server.serve()
        self.assertTrue(server.running)
        self.assertTrue(self.gone_within(server, 3))

    def test_a_request_in_flight_keeps_it_loaded(self):
        """A file being transcribed is one address lookup and then minutes
        of work, which to a clock started at the lookup looks exactly like
        a model nobody wants."""
        self.patch_attr(ggml, "IDLE_CHECK_SECONDS", 0.05)
        server = self.server()
        server.set_idle(0.2)
        server.serve()
        with server.busy():
            time.sleep(0.6)
            self.assertTrue(server.running)
        self.assertTrue(self.gone_within(server, 3))

    def test_asking_for_the_address_counts_as_using_it(self):
        self.patch_attr(ggml, "IDLE_CHECK_SECONDS", 0.05)
        server = self.server()
        server.set_idle(0.4)
        server.serve()
        time.sleep(0.25)
        server.serve()
        time.sleep(0.25)
        self.assertTrue(server.running)
        self.assertTrue(self.gone_within(server, 3))

    def test_no_window_keeps_it_loaded(self):
        self.patch_attr(ggml, "IDLE_CHECK_SECONDS", 0.05)
        server = self.server()
        server.set_idle(0)
        server.serve()
        time.sleep(0.4)
        self.assertTrue(server.running)

    def test_the_window_reaches_a_model_already_loaded(self):
        """Turning the unload on in Settings has to reach a model that was
        loaded while it was off."""
        self.patch_attr(ggml, "IDLE_CHECK_SECONDS", 0.05)
        server = self.server()
        server.serve()
        server.set_idle(0.2)
        self.assertTrue(self.gone_within(server, 3))

    def test_an_unload_by_hand_gives_the_memory_back_unless_it_is_busy(self):
        server = self.server()
        server.serve()
        with server.busy():
            self.assertFalse(server.unload())
            self.assertTrue(server.running)
        self.assertTrue(server.unload())
        self.assertFalse(server.running)
        self.assertTrue(server.unload())   # nothing loaded is the outcome asked for

    def test_asking_what_is_running_does_not_wait_for_a_start(self):
        """A model being loaded must not freeze the settings window.

        The interface asks a running server what it is doing while a start is in
        flight, and a lock held across the whole start would stop it dead.
        """
        server = self.server(extra=["--wait", "0.6"])
        answers = []

        def start():
            server.serve()

        thread = __import__("threading").Thread(target=start)
        thread.start()
        try:
            time.sleep(0.15)
            began = time.monotonic()
            answers.append(server.settings())
            answers.append(server.running)
            self.assertLess(time.monotonic() - began, 0.2)
        finally:
            thread.join(timeout=10)

    @linux_only
    def test_a_server_a_killed_dikte_left_behind_is_swept_up(self):
        server = self.server()
        server.serve()
        # What a SIGKILL of Dikte leaves: the child still running, the pid file
        # still on disk, and nothing left that knows about either.
        proc, server._proc = server._proc, None
        self.assertTrue(server.sweep())
        self.assertEqual(proc.wait(timeout=5), -signal.SIGTERM)

    @linux_only
    def test_a_pid_that_belongs_to_something_else_is_left_alone(self):
        server = self.server()
        server._remember(os.getpid())     # this test runner, not a server
        self.assertFalse(server.sweep())

    @windows_only
    def test_a_server_a_killed_dikte_left_behind_is_swept_up_on_windows(self):
        server = self.server()
        server.serve()
        proc, server._proc = server._proc, None
        self.assertTrue(server.sweep())
        proc.wait(timeout=10)
        self.assertIsNotNone(proc.poll())

    @windows_only
    def test_a_pid_that_belongs_to_something_else_is_left_alone_on_windows(self):
        """The one thing this must never get wrong: pids come round again, and
        the process wearing one now is usually not the server that had it."""
        server = self.server()
        server._remember(os.getpid())     # this test runner, not a server
        self.assertFalse(server.sweep())

    @windows_only
    def test_a_pid_with_nothing_behind_it_costs_no_powershell(self):
        """The usual thing a leftover pid file points at: the number outlived
        the process. Asking PowerShell for the command line of something that
        is not there was measured at three to five seconds, on the thread that
        has not drawn the tray icon yet, and the kernel says "no such process"
        in a fifth of a millisecond."""
        gone = self.a_pid_that_is_gone()
        server = self.server()
        server._remember(gone)
        asked = []
        self.patch_attr(ggml, "_command_line_windows",
                        lambda pid: asked.append(pid) or "")
        self.assertFalse(server.sweep())
        self.assertEqual(asked, [], "it asked PowerShell anyway")

    @windows_only
    def test_a_live_process_that_is_not_ours_is_still_left_alone(self):
        """The shortcut must not become a way of getting this wrong: a number
        that has come round to something else is read properly rather than
        guessed at from the program it happens to be running."""
        server = self.server()
        server._remember(os.getpid())     # this test runner, not a server
        self.assertFalse(server.sweep())

    @windows_only
    def test_a_server_started_through_something_else_is_still_recognised(self):
        """Its own program is not what the image path names then, so the
        answer has to come from the command line - which is exactly the shape
        the stand-in server here runs as."""
        server = self.server()
        server.serve()
        proc, server._proc = server._proc, None
        self.assertTrue(server.sweep())
        proc.wait(timeout=10)

    def test_a_server_using_only_paths_outside_diktes_data_is_swept_up(self):
        """A model and program chosen by hand need not mention DATA_DIR.

        The launch record itself is still enough to distinguish the child
        from a reused pid, so a hard-killed Dikte must not leave it behind.
        """
        script = self.path("custom", "whisper-server.py")
        script.parent.mkdir(parents=True)
        script.write_text(STAND_IN)
        model = self.path("custom", "model.bin")
        model.write_bytes(b"model")
        server = ggml.Server(
            ggml.WHISPER,
            lambda values: [sys.executable, str(script), "--model", str(model)],
            {},
        )
        self.servers.append(server)
        self.addCleanup(server.stop)
        server.serve()
        proc, server._proc = server._proc, None
        try:
            self.assertNotIn(str(ggml.DATA_DIR), str(script))
            self.assertNotIn(str(ggml.DATA_DIR), str(model))
            self.assertTrue(server.sweep())
            proc.wait(timeout=10)
            self.assertIsNotNone(proc.poll())
        finally:
            # Keep a regression in this test from leaking its stand-in server.
            if proc.poll() is None:
                server._proc = proc

    def test_no_pid_file_is_nothing_to_sweep(self):
        self.assertFalse(self.server().sweep())

    def test_a_start_that_goes_wrong_takes_its_process_with_it(self):
        started = []

        def explode(inner, proc, port):
            started.append(proc)
            raise RuntimeError("something in the wait went wrong")

        self.patch_attr(ggml.Server, "_wait_ready", explode)
        server = self.server()
        with self.assertRaises(RuntimeError):
            server.serve()
        # Nothing else holds a reference to it, so leaving it running would leak
        # a loaded model with nobody left to ask it anything.
        self.assertIsNotNone(started[0].poll())
        self.assertFalse(server.sweep())      # and the pid file went with it


class Arguments(Local):
    """What the two command lines say, since neither program is here to say it."""

    def setUp(self):
        super().setUp()
        self.binary = self.path("whisper-server")
        self.binary.write_text("#!/bin/sh\n")
        self.binary.chmod(0o755)

    def whisper_model(self, name="ggml-base.bin"):
        path = ggml.whisper_model_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"model")
        return name

    def test_the_inference_path_is_the_one_api_py_builds(self):
        args = ggml._whisper_args({"binary": str(self.binary), "gpu": True,
                                   "threads": 0, "model": self.whisper_model()})
        self.assertIn("--inference-path", args)
        self.assertEqual(args[args.index("--inference-path") + 1],
                         "/v1/audio/transcriptions")

    def test_detection_rather_than_english_when_nothing_is_asked_for(self):
        args = ggml._whisper_args({"binary": str(self.binary), "gpu": True,
                                   "threads": 0, "model": self.whisper_model()})
        self.assertEqual(args[args.index("-l") + 1], "auto")

    def test_the_graphics_card_is_turned_off_rather_than_asked_for(self):
        settings = {"binary": str(self.binary), "gpu": False, "threads": 2,
                    "model": self.whisper_model()}
        args = ggml._whisper_args(settings)
        self.assertIn("-ng", args)
        self.assertEqual(args[args.index("-t") + 1], "2")

    def test_a_missing_model_is_a_message_about_settings(self):
        with self.assertRaises(ggml.LocalError) as caught:
            ggml._whisper_args({"binary": str(self.binary), "gpu": True,
                                "threads": 0, "model": "ggml-nothing.bin"})
        self.assertIn("Settings", str(caught.exception))

    def test_a_missing_program_says_so_before_a_missing_model(self):
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(ggml.LocalError) as caught:
                ggml._whisper_args({"binary": "", "gpu": True, "threads": 0,
                                    "model": self.whisper_model()})
        self.assertIn("whisper.cpp", str(caught.exception))

    def test_the_layers_go_to_the_card_when_there_is_one(self):
        model = ggml.llm_model_path("m.gguf")
        model.parent.mkdir(parents=True, exist_ok=True)
        model.write_bytes(b"gguf")
        args = ggml._llm_args({"binary": str(self.binary), "gpu": True,
                               "threads": 0, "model": "m.gguf", "context": 4096})
        self.assertEqual(args[args.index("-ngl") + 1], "99")
        self.assertEqual(args[args.index("-c") + 1], "4096")

    def test_no_card_means_no_layers_offloaded(self):
        model = ggml.llm_model_path("m.gguf")
        model.parent.mkdir(parents=True, exist_ok=True)
        model.write_bytes(b"gguf")
        args = ggml._llm_args({"binary": str(self.binary), "gpu": False,
                               "threads": 0, "model": "m.gguf", "context": 4096})
        self.assertEqual(args[args.index("-ngl") + 1], "0")


class Sizes(DikteTest):
    def test_bytes_are_written_the_way_a_download_is_talked_about(self):
        self.assertEqual(ggml.human_size(512), "512 B")
        self.assertEqual(ggml.human_size(574041195), "547.4 MB")
        self.assertEqual(ggml.human_size(3_095_033_483), "2.9 GB")


class ModelNames(DikteTest):
    """A model's file name is its publisher's to choose, and the list it
    comes from can be one a user typed in. A name carrying a folder or a
    ".." would put the download - and a later delete - somewhere else."""

    def test_a_cleanup_model_stays_in_its_directory(self):
        for name in ("..\\..\\evil.gguf", "x\\..\\..\\evil.gguf",
                     "../../evil.gguf", "org/repo/../../../evil.gguf"):
            with self.subTest(name=name):
                path = ggml.llm_model_path(name)
                self.assertEqual(path.parent, ggml.MODELS_DIR / "llm")
                self.assertEqual(path.name, "evil.gguf")

    def test_a_whisper_model_stays_in_its_directory(self):
        for name in ("ggml-../../../evil.bin", "..\\evil.bin", "sub/evil.bin"):
            with self.subTest(name=name):
                path = ggml.whisper_model_path(name)
                self.assertEqual(path.parent, ggml.MODELS_DIR / "whisper")
                self.assertEqual(path.name, "evil.bin")

    def test_a_name_that_is_all_climb_names_no_file(self):
        for name in ("..", ".", "../..", ""):
            with self.subTest(name=name):
                self.assertFalse(ggml.have_model(ggml.llm_model_path(name)))
                inside = ggml.llm_model_path(name).resolve()
                self.assertTrue(str(inside).startswith(
                    str((ggml.MODELS_DIR / "llm").resolve())))


class ThePublishersInOrder(DikteTest):
    """The publishers are shown the ones that fit this machine first - and
    a list fetched when the box opens used to put them back in the order
    they are written in."""

    def test_the_fetched_list_keeps_the_ones_that_fit_first(self):
        self.patch_attr(ggml, "total_memory", lambda: 6 * ggml.GB)
        found = [hub.Repo(repo, 0, "") for repo in reversed(ggml.SUGGESTED_LLM)]
        found.append(hub.Repo("someone/else-GGUF", 0, ""))
        self.patch_attr(hub, "repos", lambda **kwargs: found)
        listed = ggml.llm_repos()
        self.assertEqual(listed[:len(ggml.SUGGESTED_LLM)], list(ggml.suggested_llm()))
        self.assertEqual(listed[-1], "someone/else-GGUF")

    def test_so_does_the_fallback_when_nothing_could_be_fetched(self):
        self.patch_attr(ggml, "total_memory", lambda: 6 * ggml.GB)

        def offline(**kwargs):
            raise hub.HubError("offline")

        self.patch_attr(hub, "repos", offline)
        self.assertEqual(ggml.llm_repos(), list(ggml.suggested_llm()))


class ModelNamesOnWindows(DikteTest):
    """A drive in a name - "D:evil.gguf" - puts the file on another drive
    however the slashes fall."""

    def test_a_drive_in_a_name_stays_in_the_directory(self):
        for name in ("D:evil.gguf", "sub/D:evil.gguf", "C:\\x\\D:evil.gguf"):
            with self.subTest(name=name):
                self.assertEqual(ggml.llm_model_path(name).parent,
                                 ggml.MODELS_DIR / "llm")


class AModelSetByHand(DikteTest):
    """A path of one's own, set in the configuration by hand, is a path:
    the name a list hands over is kept to the models directory, and the
    setting a user typed is theirs."""

    def test_an_absolute_setting_names_its_own_file(self):
        own = self.path("shared", "ggml-own.bin")
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_bytes(b"x" * 64)
        conf = self.config(local_model=str(own))
        self.patch_attr(ggml, "program_path", lambda program, binary="": "whisper-server")
        self.assertTrue(conf.local_whisper_ready())

    def test_a_list_name_that_looks_absolute_stays_inside(self):
        self.assertEqual(ggml.whisper_model_path("C:\\Windows\\evil.bin").parent,
                         ggml.MODELS_DIR / "whisper")
