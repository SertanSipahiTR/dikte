"""Speech to text and cleanup on this machine: whisper.cpp and llama.cpp.

Two programs, one treatment. Fetch a release from GitHub, unpack it under the
data directory, fetch a model from Hugging Face, then keep one server alive on a
port of its own. Both of them speak the shape api.py already sends to the hosted
providers, so what the rest of Dikte sees is a base URL and nothing else:
whisper-server is started on `--inference-path /v1/audio/transcriptions`, the
exact path api.py builds, and llama-server answers /v1/chat/completions the way
OpenRouter does.

A server rather than a one-shot run, because the model is the slow part. Loading
a large whisper model takes a second or two while transcribing a few seconds of
speech takes a fraction of one, and an LLM is worse: a server pays that once and
a run per dictation pays it every time.

Nothing downloaded is trusted for having arrived. Every file is checked against
the sha256 its index published, and the bytes go to a `.part` that is only
renamed once the whole thing is there, so an interrupted download can never be
mistaken for a working one.

This module imports hub and the string table, and nothing else of Dikte's: it
knows how to fetch a file and how to run a process, and nothing about dictation.
Its errors leave as LocalError and api.py turns them into the ApiError the
interface already knows how to show.
"""

import atexit
import collections
import contextlib
import ctypes.util
import hashlib
import http.client
import json
import os
import pathlib
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

import hub
import paths
import spawn
from i18n import t

HOST = "127.0.0.1"
# The path api.py asks for, so its URL and the server's line up.
INFERENCE_PATH = "/v1/audio/transcriptions"

DATA_DIR = paths.DATA_DIR
BIN_DIR = DATA_DIR / "bin"
MODELS_DIR = DATA_DIR / "models"

# Loading a large model onto a GPU is the slow part of a start, and on a cold
# page cache a large LLM read from a spinning disk is slower still.
STARTUP_TIMEOUT = 180.0
# How often the watcher looks at a model it has been asked to unload when idle.
# Short next to any window worth setting, so the memory goes back within
# seconds of the window closing rather than a minute after it.
IDLE_CHECK_SECONDS = 5.0
DOWNLOAD_CHUNK = 1 << 20

# `health` is the path that answers only once the model is in memory. whisper
# does not have one and does not need one: it binds its port after the model is
# loaded, so the port opening is the signal.
Program = collections.namedtuple("Program", "name repo binary health")

WHISPER = Program("whisper", "ggml-org/whisper.cpp", "whisper-server", "")
LLAMA = Program("llama", "ggml-org/llama.cpp", "llama-server", "/health")

# Where the models are listed. Neither list is written into Dikte: a catalogue
# in the source means a release of Dikte for every model somebody else
# publishes.
WHISPER_MODELS_REPO = "ggerganov/whisper.cpp"
LLM_AUTHOR = "ggml-org"

# What the whisper repository holds besides models: Core ML encoders for Apple
# hardware and the odd loose file.
WHISPER_PREFIX = "ggml-"
WHISPER_SUFFIX = ".bin"
# The English-only builds of the whisper models: a mark on the row, and the
# family a file belongs to is named without it.
ENGLISH_ONLY = ".en"

# How many bits a weight is stored in, read off the file name. Every one of
# these lists spells it differently, `q5_1` and `Q4_K_M` and `MXFP4` and
# `BF16`, and the only part of that anybody choosing between two rows needs is
# the number. Longest mark first, so `bf16` is not read as `f16`.
BIT_DEPTHS = (("mxfp4", 4), ("bf16", 16), ("fp16", 16), ("f16", 16),
              ("q2", 2), ("q3", 3), ("q4", 4), ("q5", 5), ("q6", 6), ("q8", 8))
# The full-precision weights, which no list needs to offer twice over.
SIXTEEN_BIT = ("bf16", "f16", "fp16")

# What a GGUF repository holds besides the model: mmproj is the vision half of a
# multimodal model, mtp a draft head for speculative decoding. Neither is a model
# a server can be started on, and offering them is offering a failure.
GGUF_SKIP = ("mmproj", "mtp-")
# Big enough for a 12B at Q4 and far past anything cleanup wants; the point is
# to keep a 400 GB frontier model out of a list somebody might click.
GGUF_MAX_BYTES = 16 << 30

GB = 1 << 30

# Suggestions, not a catalogue: the list itself is fetched, and these are only
# the rows that float to the top of it. Small instruction-following models,
# because cleanup is punctuation and filler words rather than anything that
# wants thinking about.
SUGGESTED_LLM = (
    "ggml-org/gemma-3-4b-it-GGUF",
    "ggml-org/gemma-4-E2B-it-GGUF",
    "ggml-org/gemma-4-E4B-it-GGUF",
    "ggml-org/SmolLM3-3B-GGUF",
)
# What each of them weighs at the quantisation worth taking, for saying which
# of them a small machine is shown first.
SUGGESTED_LLM_SIZE = {
    "ggml-org/gemma-3-4b-it-GGUF": 5 * GB // 2,
    "ggml-org/gemma-4-E2B-it-GGUF": 3 * GB,
    "ggml-org/gemma-4-E4B-it-GGUF": 5 * GB,
    "ggml-org/SmolLM3-3B-GGUF": 2 * GB,
}
# Turbo at q5_0 is smaller than `small` and better than it, which makes the
# usual "start small" advice point at the same file as "start good".
SUGGESTED_WHISPER = "ggml-large-v3-turbo-q5_0.bin"
# memory to hold it, because that is where the trade stops costing anything a
# person waiting for a dictation would notice. Reached only with a graphics
# build in play, which on this line's processor builds is never.
ACCURATE_WHISPER = "ggml-large-v3-q5_0.bin"
# What to point at instead on a machine the turbo model would crowd. Same
# quantisation ladder, one rung down in size and in accuracy.
SMALL_MACHINE_WHISPER = "ggml-small-q5_1.bin"
# Under this much system memory, a 600 MB model plus the rest of a desktop is
# already tight, so the suggestion drops to the smaller one.
SMALL_MACHINE = 4 * GB
# What a model may take of this machine's memory before it is called too big:
# half of it, less a gigabyte for the context and the runtime around the
# weights. A rule of thumb rather than a measurement, and deliberately a
# cautious one, because the failure it is guarding against is a machine that
# swaps itself to a standstill rather than a model that refuses to load.
MEMORY_SHARE = 0.5
MEMORY_OVERHEAD = GB
# What is left to offer on a machine too small for the sum above to leave
# anything. Enough for the smallest whisper models and for a sub-billion
# cleanup model, which is what such a machine can run.
MEMORY_FLOOR = GB // 2
# What total_memory() read the one time it asked. None until it has.
_MEMORY = None


class LocalError(Exception):
    pass


def human_size(count):
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1024 or unit == "GB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024.0
    return f"{count:.1f} GB"


# --- fetching -------------------------------------------------------------


def download(item, target, on_progress=None, should_stop=None, require_hash=True):
    """Fetch one hub.Item to `target`. True when it landed, False when stopped.

    The bytes go to a `.part` that is renamed only after both the length and the
    hash agree with what the index said. A truncated file would otherwise sit
    there looking installed and fail much later, inside a server, as a corrupt
    model; a file that is the right length but the wrong content is worse, and
    this is a program as often as it is a model.

    A file whose index published no hash is refused rather than taken on trust.
    Everything fetched here is either run or parsed by something written in C++,
    and GitHub did not always publish a digest: a release old enough to predate
    that would otherwise install unchecked, which is the one case where this
    would matter most and say least.
    """
    target = pathlib.Path(target)
    if require_hash and not item.sha256:
        raise LocalError(t("{name} is published without a checksum, so there is "
                           "no way to tell what arrived. Nothing was installed.",
                           name=item.name))
    part = target.with_name(target.name + ".part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LocalError(t("Could not create {path}: {error}",
                           path=target.parent, error=exc)) from exc

    request = urllib.request.Request(item.url, headers={"User-Agent": hub.USER_AGENT})
    digest = hashlib.sha256()
    done = 0
    # Every way out of here but one throws the part file away, so it is said
    # once at the end rather than at each of them. The one that was missing is
    # the caller's own progress reporter: the settings window hands its signal
    # in, closing that window deletes the object underneath it, and the next
    # report raises something that is not a download failure at all. Gigabytes
    # stayed on the disk for it.
    landed = False
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            total = int(response.headers.get("Content-Length") or item.size or 0)
            stopped = False
            overlong = False
            with open(part, "wb") as out:
                while True:
                    if should_stop is not None and should_stop():
                        stopped = True
                        break
                    block = response.read(DOWNLOAD_CHUNK)
                    if not block:
                        break
                    out.write(block)
                    digest.update(block)
                    done += len(block)
                    # More than was announced: a body that does not end is the
                    # one way this loop could run until the disk is full.
                    if total and done > total:
                        overlong = True
                        break
                    if on_progress is not None:
                        on_progress(done, total)
            if stopped:
                return False
            if overlong:
                raise LocalError(t("{name} is longer than it said it "
                                   "would be.", name=item.name))
        # A proxy notice or an error page that came back as 200 would otherwise
        # be renamed into place and only fail when something tries to read it.
        if total and done != total:
            raise LocalError(t("The download stopped early ({done} of {total}).",
                               done=human_size(done), total=human_size(total)))
        if item.sha256 and digest.hexdigest() != item.sha256:
            raise LocalError(t("{name} does not match its published checksum. "
                               "Nothing was installed.", name=item.name))
        part.replace(target)
        landed = True
        return True
    except urllib.error.HTTPError as exc:
        exc.close()   # it holds the response body open until it is collected
        raise LocalError(t("Could not download {name}: HTTP {code}",
                           name=item.name, code=exc.code)) from exc
    except urllib.error.URLError as exc:
        raise LocalError(t("Could not download {name}: {error}",
                           name=item.name, error=exc.reason)) from exc
    except OSError as exc:
        # A connection cut mid-body arrives here too, and gigabytes in is
        # exactly where that happens.
        raise LocalError(t("Could not write {name}: {error}",
                           name=item.name, error=exc)) from exc
    finally:
        # After the block that writes it has closed it, always: Windows
        # refuses to unlink a file that is still open.
        if not landed:
            part.unlink(missing_ok=True)


# --- the programs ---------------------------------------------------------


def _arch():
    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        return "arm64"
    return "x64"


def _has_vulkan_linux():
    return bool(ctypes.util.find_library("vulkan"))


def _has_vulkan_windows():
    """The loader is called vulkan-1.dll here, which is not a name the Linux
    spelling would ever find."""
    return bool(ctypes.util.find_library("vulkan-1"))


def _has_vulkan():
    """Whether a Vulkan loader is installed, which decides which build to fetch.

    llama.cpp publishes no CUDA build for Linux, so Vulkan is what a graphics
    card gets here. The build without it is smaller and runs on the CPU, and
    fetching the Vulkan one for a machine that cannot load it would only make
    the download bigger.
    """
    return (_has_vulkan_windows() if sys.platform == "win32"
            else _has_vulkan_linux())


def _wanted_assets_linux(program):
    arch = _arch()
    if program is LLAMA and _has_vulkan():
        return (f"bin-ubuntu-vulkan-{arch}.tar.gz", f"bin-ubuntu-{arch}.tar.gz")
    return (f"bin-ubuntu-{arch}.tar.gz",)


def _wanted_assets_windows(program):
    """The two projects name their Windows zips differently.

    llama.cpp puts the backend in the name and needs a tail to match on, while
    whisper.cpp publishes whisper-bin-x64.zip with blas and cublas builds
    beside it that end in the same three words, so whisper is matched on whole
    names rather than on a tail any of the three would answer to.

    whisper.cpp has no Vulkan build for Windows. It does publish CUDA ones -
    whisper-cublas-12.4.0-bin-x64.zip and an 11.8 beside it - so a graphics
    card is on offer; they are simply not taken. Each is several hundred
    megabytes, works only on one make of card, and wants a matching CUDA
    runtime on the machine, none of which can be settled from an asset name.
    What is taken is the OpenBLAS build, which transcribes about half again
    as fast on the same processor and asks nothing of the machine for it,
    with the plain one behind it.

    x64 whatever this machine is, for whisper: whisper.cpp publishes no
    arm64 build for Windows, and asking for one found nothing and said the
    release had no build for this machine. A Snapdragon runs the x64 one
    emulated, slow but the only local option there is. llama.cpp does
    publish an arm64 CPU build, and no Vulkan one, so the loader on such a
    machine is not asked about.
    """
    arch = _arch()
    if program is LLAMA:
        if _has_vulkan() and arch == "x64":
            return ("bin-win-vulkan-x64.zip", "bin-win-cpu-x64.zip")
        return (f"bin-win-cpu-{arch}.zip",)
    return ("whisper-blas-bin-x64.zip", "whisper-bin-x64.zip")


def _wanted_assets(program):
    """Asset name endings to accept, best first."""
    return (_wanted_assets_windows(program) if sys.platform == "win32"
            else _wanted_assets_linux(program))


def _install_record(program):
    return BIN_DIR / program.name / "installed.json"


def installed_program(program):
    """The binary Dikte downloaded, or "" when there is none that still runs."""
    try:
        record = json.loads(_install_record(program).read_text(encoding="utf-8"))
        path = record.get("binary") or ""
    except (OSError, ValueError):
        return ""
    return path if os.path.isfile(path) and os.access(path, os.X_OK) else ""


def installed_version(program):
    try:
        record = json.loads(_install_record(program).read_text(encoding="utf-8"))
        return record.get("tag") or ""
    except (OSError, ValueError):
        return ""


def program_path(program, custom=""):
    """Which copy of the program to run, or "" when there is none.

    A system one wins over a downloaded one. The distribution package is built
    against whatever the machine has, which on this platform means it may reach
    the graphics card, while the release binaries carry CPU backends only.
    """
    custom = (custom or "").strip()
    if custom:
        return custom if os.path.isfile(custom) and os.access(custom, os.X_OK) else ""
    return shutil.which(program.binary) or installed_program(program)


def system_program(program):
    """Whether the program came from the system rather than from Dikte."""
    return bool(shutil.which(program.binary))


def _command_line_linux(pid):
    try:
        blob = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return blob.replace(b"\0", b" ").decode("utf-8", "replace")


def _command_args_linux(pid):
    """The exact argv of a process, or an empty list when it cannot be read."""
    try:
        blob = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    parts = blob.split(b"\0")
    if parts and parts[-1] == b"":
        parts.pop()
    return [os.fsdecode(part) for part in parts]


def _command_line_windows(pid):
    """Windows keeps a command line inside the process rather than in a file,
    and WMI is the supported way to ask another one for its own.

    Starting PowerShell is not cheap, and nothing pays for it on a normal run:
    the only caller looks first for a pid file, which exists only when a Dikte
    was killed without getting to clean up after itself.
    """
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}')"
             ".CommandLine"],
            capture_output=True, text=True, timeout=20,
            creationflags=spawn.NO_WINDOW,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip()


ERROR_INVALID_PARAMETER = 87   # what OpenProcess says about a pid that is gone


def _image_path_windows(pid):
    """The program a pid is running.

    A path, "" when the question cannot be answered, and None when there is no
    such process. None is the useful one: it is what a pid file left behind by
    a killed Dikte usually points at, and it settles the matter without asking
    PowerShell for a command line, which was measured here at three to five
    seconds on the thread that has not drawn the tray icon yet.
    """
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,
                                  False, int(pid))
    if not handle:
        # Refused is not the same as absent: a process this account may not
        # open is still a process, and is answered for with "cannot say".
        gone = ctypes.get_last_error() == ERROR_INVALID_PARAMETER
        return None if gone else ""
    try:
        size = wintypes.DWORD(32768)
        name = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, name,
                                                   ctypes.byref(size)):
            return ""
        return name.value
    finally:
        kernel32.CloseHandle(handle)


def _image_path(pid):
    """Where a process's program lives; None when there is no such process."""
    if sys.platform != "win32":
        # /proc/<pid>/cmdline is already cheap, so there is nothing to save.
        return ""
    try:
        return _image_path_windows(pid)
    except (OSError, ValueError):
        return ""


def _command_line(pid):
    """How a running process was started, or "" when it cannot be read.

    Empty is the answer that keeps a pid alone, which is the safe way to be
    wrong: a pid handed out again belongs to somebody else's process.
    """
    return (_command_line_windows(pid) if sys.platform == "win32"
            else _command_line_linux(pid))


def _binary_names(name):
    """What the program is called in the archive, best first.

    A Windows release carries whisper-server.exe, and rglob matches a name
    rather than a stem, so the bare name would find nothing there.
    """
    return (f"{name}.exe", name) if sys.platform == "win32" else (name,)


def _find_binary(root, name):
    for candidate in _binary_names(name):
        for path in sorted(pathlib.Path(root).rglob(candidate)):
            if path.is_file():
                return path
    return None


def _extract_tar(archive, into):
    with tarfile.open(archive, "r:gz") as tar:
        try:
            tar.extractall(into, filter="data")
        except TypeError:      # Python without the extraction filters
            # Refused rather than unpacked without them: the archive is
            # verified against the hash its publisher named, but an
            # unfiltered tar can still write outside `into` and set what it
            # likes on what it writes, and a download that cannot be
            # unpacked safely is a download that does not happen.
            raise LocalError(t("This Python is too old to unpack {file} "
                               "safely.", file=archive))


def _extract_zip(archive, into):
    """What both projects ship for Windows.

    ZipFile writes a member's name through its own sanitiser, which drops a
    drive letter, a leading separator and every "..", so a member cannot land
    outside `into` the way a tar entry could.
    """
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(into)


def _extract(archive, into):
    """Unpack a release archive, refusing anything that reaches outside `into`.

    The archives lay their libraries next to their binaries and are linked with
    an $ORIGIN runpath, so a whole directory is what has to survive the trip and
    the binary cannot be lifted out of it.

    Which unpacker to use follows the file rather than the platform: what was
    downloaded is what has to be opened.
    """
    unpack = (_extract_zip if str(archive).endswith(".zip") else _extract_tar)
    try:
        unpack(archive, into)
    except (tarfile.TarError, zipfile.BadZipFile, OSError) as exc:
        raise LocalError(t("Could not unpack {name}: {error}",
                           name=os.path.basename(str(archive)), error=exc)) from exc


def install_program(program, tag="", on_progress=None, should_stop=None,
                    refresh=False):
    """Fetch and unpack a release. The path to the binary, or "" when stopped.

    `tag` is empty for whatever the project released last, which is the point:
    a version pinned in Dikte's source would mean a release of Dikte every time
    whisper.cpp has one.
    """
    try:
        tag, assets = hub.release(program.repo, tag or "latest", refresh=refresh)
    except hub.HubError as exc:
        raise LocalError(str(exc)) from exc

    item = None
    for ending in _wanted_assets(program):
        item = next((a for a in assets if a.name.endswith(ending)), None)
        if item:
            break
    if item is None:
        raise LocalError(t("{repo} {tag} has no build for this machine.",
                           repo=program.repo, tag=tag))

    into = BIN_DIR / program.name / tag
    # Unpacked beside the working copy, which stays what it is until the new
    # one is whole and has its binary: the version's directory used to be
    # emptied before the download began, so installing the same release
    # again - the button says Update, the network drops or the checksum does
    # not match - took the working program with it and left nothing to run.
    staging = into.with_name(tag + ".part")
    shutil.rmtree(staging, ignore_errors=True)
    archive = BIN_DIR / program.name / item.name
    try:
        if not download(item, archive, on_progress, should_stop):
            return ""
        _extract(archive, staging)
        found = _find_binary(staging, program.binary)
        if found is None:
            raise LocalError(t("{name} was not in the download.",
                               name=program.binary))
        binary = into / found.relative_to(staging)
        # The copy being replaced may be running; a file in use cannot be
        # replaced on Windows, and a server left running would be the old one.
        for server in SERVERS:
            if server.program is program:
                server.stop()
        # Aside rather than deleted: a file held open in the working copy
        # (the antivirus reading a fresh binary, a server that would not
        # die) left it half gone and the new copy thrown away with it,
        # nothing left to run. A rename either happens whole or not at all,
        # and not at all leaves the working copy standing.
        old = into.with_name(tag + ".old")
        shutil.rmtree(old, ignore_errors=True)
        if into.exists():
            os.replace(into, old)
        try:
            os.replace(staging, into)
        except OSError:
            # The new one could not take its place - a file in it held open,
            # the folder refused. The working copy goes back to where the
            # record says it is, rather than leaving the engine nowhere to
            # be found until somebody reinstalls it by hand.
            if old.exists() and not into.exists():
                try:
                    os.replace(old, into)
                except OSError:
                    pass
            raise
        shutil.rmtree(old, ignore_errors=True)
        binary.chmod(binary.stat().st_mode | 0o111)
        _install_record(program).write_text(
            json.dumps({"tag": tag, "binary": str(binary)}), encoding="utf-8")
    except OSError as exc:
        raise LocalError(t("Could not install {name}: {error}",
                           name=program.name, error=exc)) from exc
    finally:
        try:
            archive.unlink(missing_ok=True)
        except OSError:
            pass
        shutil.rmtree(staging, ignore_errors=True)
    _drop_old_versions(program, keep=tag)
    return str(binary)


def _drop_old_versions(program, keep):
    """Leave one unpacked release behind, not one per update."""
    root = BIN_DIR / program.name
    try:
        for path in root.iterdir():
            if path.is_dir() and path.name != keep:
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


# --- the models -----------------------------------------------------------


def whisper_models(refresh=False):
    """[hub.Item] for every whisper model on offer, smallest first."""
    try:
        files = hub.files(WHISPER_MODELS_REPO, refresh=refresh)
    except hub.HubError as exc:
        raise LocalError(str(exc)) from exc
    models = [f for f in files
              if f.name.startswith(WHISPER_PREFIX) and f.name.endswith(WHISPER_SUFFIX)
              and f.size > 0]
    return sorted(models, key=lambda f: f.size)


# --- what this machine can hold --------------------------------------------
#
# Ported from upstream's v2 (PORTS.md): the memory a model may take is read
# off the machine once, and everything that says whether a row is worth
# offering - the "too big" mark, the recommendation, the small-machine
# suggestion - asks the same three questions of it.

def total_memory():
    """Bytes of memory on this machine, or 0 when it cannot be read.

    Zero is a real answer and not a failure: every caller treats an unknown
    machine as one big enough for whatever it is looking at, because a wrong
    "too big" is worse advice than none.

    Read once and kept. The memory in a machine does not change while Dikte
    runs, and a list of thirty rows asks this question seventy times.
    """
    global _MEMORY
    if _MEMORY is None:
        _MEMORY = max(_read_memory(), 0)
    return _MEMORY


def _read_memory():
    """What the system says, which on a bad day is a negative number.

    sysconf answers -1 for a limit it holds to be indeterminate, and CPython
    hands that straight back rather than raising, so the product below can
    come out negative. The caller floors it at zero, which is the answer for
    a machine nothing could be read from.
    """
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, ValueError, OSError):
        pass
    if sys.platform != "win32":
        return 0

    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    try:
        status = Status()
        status.dwLength = ctypes.sizeof(Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullTotalPhys)
    except (AttributeError, OSError, ValueError):
        pass
    return 0


def memory_budget(memory=None):
    """What a model may weigh on this machine, or 0 when that is unknown.

    Floored rather than allowed to reach zero: on a 2 GB machine the share
    less the overhead is nothing at all, and a budget of nothing is the same
    number this returns for a machine it could not read, which would turn the
    tightest machine there is into the one where everything is offered.
    """
    memory = total_memory() if memory is None else memory
    if not memory:
        return 0
    return max(int(memory * MEMORY_SHARE) - MEMORY_OVERHEAD, MEMORY_FLOOR)


def fits(size, memory=None):
    """Whether a model of this size is worth offering on this machine.

    A rule of thumb, not a measurement: nothing here knows what else the
    machine is holding, and a model that fits the number can still crowd a
    desktop that is doing something else with its memory.
    """
    budget = memory_budget(memory)
    return not budget or size <= budget


def suggested_whisper(memory=None, graphics=""):
    """The whisper model to point at here, by name.

    Three machines. One with no room, which gets the model that leaves some.
    One with a graphics build in play and memory to spare, which gets the
    accurate model. Everything in between gets turbo, which is the answer
    almost every time somebody asks.

    This line's builds are processor builds, so `graphics` stays "" from the
    only caller: a Vulkan runtime installed on the machine is not a card the
    program can reach through them, and a recommendation is not the place to
    discover that.
    """
    memory = total_memory() if memory is None else memory
    if memory and memory < SMALL_MACHINE:
        return SMALL_MACHINE_WHISPER
    if graphics and memory >= 15 * GB:
        return ACCURATE_WHISPER
    return SUGGESTED_WHISPER


def suggested_llm(memory=None):
    """The suggested cleanup repositories, the ones that fit here first.

    The order they are written in is the order they are worth having. What
    this changes is only which of them a machine that cannot hold the best one
    is shown first, and nothing is dropped: a model that does not fit today
    fits once something else is closed.
    """
    return sorted(SUGGESTED_LLM,
                  key=lambda repo: not fits(SUGGESTED_LLM_SIZE.get(repo, 0),
                                            memory))


def recommended(items, want="", memory=None):
    """The one row out of `items` worth pointing at here, or "".

    `want` is taken when it is on offer and fits. Without it, which is the
    cleanup list, the smallest file that does is taken: q4 is where these
    lists start, and every rung above it is roughly twice the memory and twice
    the wait for a difference neither dictation nor cleanup can see. The
    16-bit weights are left out for the same reason, twice over.
    """
    fitting = [i for i in items if fits(i.size, memory)]
    if want and any(i.name == want for i in fitting):
        return want
    usable = [i for i in fitting
              if not any(mark in i.name.lower() for mark in SIXTEEN_BIT)]
    return min(usable, key=lambda i: i.size).name if usable else ""


def bit_depth(name):
    """The bits per weight the file name says, or 0 when it says nothing."""
    lowered = name.lower()
    for mark, bits in BIT_DEPTHS:
        if mark in lowered:
            return bits
    return 0


def whisper_family(name):
    """The model a whisper file belongs to: ggml-small.en-q5_1.bin is `small`.

    The list arrives sorted by size and nothing else, which interleaves the
    families: `large-v3-turbo-q5_0` lands between the two `medium`
    quantisations, half a screen from the turbo model it is a copy of. Grouping
    is what puts the choice between models above the choice of quantisation,
    which is the order somebody actually makes them in.
    """
    stem = name
    if stem.startswith(WHISPER_PREFIX):
        stem = stem[len(WHISPER_PREFIX):]
    if stem.endswith(WHISPER_SUFFIX):
        stem = stem[:-len(WHISPER_SUFFIX)]
    head, _, last = stem.rpartition("-")
    # q5_0, q5_1, q8_0. `turbo` is the other thing a last chunk can be, and it
    # is part of the model's name rather than a quantisation of it.
    if head and last.startswith("q") and last[1:].replace("_", "").isdigit():
        stem = head
    return stem[:-len(ENGLISH_ONLY)] if stem.endswith(ENGLISH_ONLY) else stem


def whisper_groups(items):
    """[(family, [Item])] for a whisper list: one group per model.

    Groups by how big the model gets rather than by a ladder written down
    here, so a family published next year sorts itself. Inside one, the
    multilingual files come before the English-only ones and the small
    quantisations before the large.
    """
    groups = {}
    for item in items:
        groups.setdefault(whisper_family(item.name), []).append(item)
    ordered = sorted(groups.items(),
                     key=lambda pair: (max(i.size for i in pair[1]), pair[0]))
    return [(family, sorted(files,
                            key=lambda i: (ENGLISH_ONLY in i.name, i.size)))
            for family, files in ordered]


def llm_repos(refresh=False):
    """Repository ids for the GGUF models on offer, suggestions first."""
    try:
        found = [r.id for r in hub.repos(author=LLM_AUTHOR, refresh=refresh)]
    except hub.HubError:
        # A menu rather than a catalogue: with nothing to show, the suggestions
        # are still worth showing, and whatever is wrong with the network will
        # say so where it matters, when a download is asked for.
        found = []
    # The suggestions in the order this machine is shown them, the ones that
    # fit first: the list fetched as the box opens used to put them back in
    # the order they are written in.
    order = suggested_llm()
    if not found:
        return list(order)
    first = [r for r in order if r in found]
    return first + [r for r in found if r not in first]


def llm_quants(repo, refresh=False):
    """[hub.Item] for the model files in one GGUF repository, smallest first."""
    try:
        files = hub.files(repo, refresh=refresh)
    except hub.HubError as exc:
        raise LocalError(str(exc)) from exc
    out = []
    for item in files:
        name = item.name.rsplit("/", 1)[-1]
        if not name.endswith(".gguf") or name.startswith(GGUF_SKIP):
            continue
        # A model split across files needs all of them and a different command
        # line; anything cleanup wants fits in one.
        if "-of-000" in name or not 0 < item.size <= GGUF_MAX_BYTES:
            continue
        out.append(item)
    return sorted(out, key=lambda f: f.size)


def _file_name(name):
    """A model's name as the file it is kept under here: its last part,
    whichever slash divides it. The name is its publisher's to choose, and
    the list can be one a user typed in; a folder or a ".." in it would put
    the download, and a later delete, somewhere else. A name that is
    nothing but a climb names no file; a drive in it ("D:x.gguf") is cut
    off with the folders."""
    last = re.split(r"[\\/:]", str(name))[-1]
    return "" if last in (".", "..") else last


def models_dir(value=""):
    """Resolve one job's model folder without changing process-wide paths.

    A new absolute directory is allowed: the first download creates it. A
    configured file or relative path is rejected before anything is written.
    """
    if value is None:
        value = ""
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError(t("The model folder must be an absolute path."))
    value = os.fspath(value).strip()
    if "\x00" in value:
        raise ValueError(t("The model folder must be an absolute path."))
    chosen = pathlib.Path(value).expanduser() if value else MODELS_DIR
    if not chosen.is_absolute():
        raise ValueError(t("The model folder must be an absolute path."))
    chosen = pathlib.Path(os.path.normpath(chosen))
    try:
        if chosen.exists() and not chosen.is_dir():
            raise ValueError(t("The model folder points to a file."))
    except OSError as exc:
        raise ValueError(t("Could not read the model folder: {error}",
                           error=exc)) from exc
    return chosen


def whisper_model_path(name, directory=""):
    return models_dir(directory) / "whisper" / _file_name(name)


def llm_model_path(name, directory=""):
    return models_dir(directory) / "llm" / _file_name(name)


def _set_by_hand(value, path_of):
    """The model a setting names. A path of one's own, typed into the
    configuration, is that path - the setting is the user's to write,
    where a list's name is its publisher's; a name is a file among the
    downloaded ones."""
    value = str(value or "")
    return pathlib.Path(value) if value and os.path.isabs(value) else path_of(value)


def configured_whisper_model(value, directory=""):
    return _set_by_hand(value, lambda name: whisper_model_path(name, directory))


def configured_llm_model(value, directory=""):
    return _set_by_hand(value, lambda name: llm_model_path(name, directory))


def have_model(path):
    path = pathlib.Path(path)
    return path.is_file() and path.stat().st_size > 0


def installed_whisper_models(directory=""):
    return sorted(p.name for p in (models_dir(directory) / "whisper").glob("*.bin"))


def installed_llm_models(directory=""):
    return sorted(p.name for p in (models_dir(directory) / "llm").glob("*.gguf"))


def delete_model(path):
    try:
        pathlib.Path(path).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise LocalError(t("Could not delete the model: {error}", error=exc)) from exc


# --- one server -----------------------------------------------------------


def _free_port():
    """A port nothing is listening on, handed straight to the server.

    Between closing this socket and the server binding it, something else could
    take it; that is why a start retries rather than trusting the number.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def _listening(port):
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            return True
    except OSError:
        return False


def _healthy(port, path):
    """Whether the model is in memory, for a server that says so.

    Spoken over http.client rather than urllib because this never leaves the
    machine: it is the same question as _listening, one layer up.
    """
    connection = http.client.HTTPConnection(HOST, port, timeout=2)
    try:
        connection.request("GET", path)
        # 503 for as long as the model is still being read in.
        return connection.getresponse().status == 200
    except (http.client.HTTPException, OSError):
        return False
    finally:
        connection.close()


def _tail(path, lines=3):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            found = [line.strip() for line in fh if line.strip()]
    except OSError:
        return ""
    return " | ".join(found[-lines:])


class Server:
    """One process, started when something needs it and stopped when nothing does.

    `build` turns the settings into a command line; everything else about
    running a server is the same for both programs.
    """

    def __init__(self, program, build, defaults):
        self.program = program
        self._build = build
        self._settings = dict(defaults)
        # Two locks on purpose. `_lock` is held for the length of a dictionary
        # lookup, so the interface can ask what is running while a model is
        # being loaded; `_starting` is held across the start itself, which can
        # take a minute and which two threads must not both do.
        self._lock = threading.Lock()
        self._starting = threading.Lock()
        # A canceled HTTP request may leave the local backend computing. One
        # request at a time lets its owner stop that process before the next
        # local request is admitted and starts a fresh one.
        self._request_lock = threading.Lock()
        self._request_owner = None
        self._request_settings = None
        self._stop_pending = 0
        self._stop_serial = 0
        # A stop asked for while a load held _starting: taken by the load
        # itself once the model is in, rather than waited out by a caller
        # on the interface thread.
        self._stop_wanted = False
        self._proc = None
        self._port = 0
        self._log = ""
        self._key = None
        # The idle unload. `_idle` is the window in seconds, zero meaning the
        # model stays loaded until something else stops it; `_used` is when
        # the address was last handed out or a request last finished; `_busy`
        # counts the requests still in flight. The count is there because a
        # file being transcribed is one address lookup and then minutes of
        # work, which to a clock started at the lookup looks exactly like a
        # model nobody wants.
        self._idle = 0.0
        self._used = 0.0
        self._busy = 0

    # ---- settings --------------------------------------------------------

    def configure(self, **changes):
        """Apply settings. A server started on the old ones is stopped."""
        with self._lock:
            for key, value in changes.items():
                if value is not None and key in self._settings:
                    self._settings[key] = value
            stale = self._proc is not None and self._key != self._settings_key()
        if stale:
            self.stop(wait=False)

    def settings(self):
        with self._lock:
            return dict(self._settings)

    def set_idle(self, seconds):
        """How long a loaded model may sit unused before the memory goes back.

        Deliberately not one of the settings above: those describe the
        server that is running, and changing one has to restart it. This
        describes how long to keep it, which the server it is applied to
        never needs to know. Zero keeps the model until something else
        stops it.
        """
        with self._lock:
            self._idle = max(0.0, float(seconds))

    @property
    def idle(self):
        with self._lock:
            return self._idle

    def _settings_key(self, settings=None):
        """What a running server would have to be restarted for."""
        return json.dumps(self._settings if settings is None else settings,
                          sort_keys=True, default=str)

    # ---- process ---------------------------------------------------------

    @property
    def running(self):
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def base_url(self):
        with self._lock:
            return f"http://{HOST}:{self._port}/v1" if self._port else ""

    def error(self):
        """The last thing the server printed, for a failure after it started."""
        with self._lock:
            log = self._log
        return _tail(log) if log else ""

    def serve(self):
        """The base URL of a server that is up and running the current settings."""
        if self._request_owner != threading.get_ident():
            with self._lock:
                stop_serial = self._stop_serial
            with self._request_lock:
                with self._lock:
                    if self._stop_serial != stop_serial:
                        raise LocalError(t("The model was stopped while it was waiting to load."))
                return self._serve(expected_stop_serial=stop_serial)
        return self._serve()

    def _serve(self, expected_stop_serial=None):
        with self._lock:
            settings = (dict(self._request_settings)
                        if self._request_owner == threading.get_ident()
                        and self._request_settings is not None
                        else dict(self._settings))
        key = self._settings_key(settings)
        ready = self._current_url(key)
        if ready:
            return ready
        with self._starting:
            # Somebody may have started it while this thread waited its turn.
            ready = self._current_url(key)
            if ready:
                return ready
            # _stop_now rather than stop(): this thread already holds
            # _starting, and the public stop() waits for it. No wish is
            # spent here: one made while this kills is for the load that
            # follows, not for the corpse.
            self._stop_now(preserve_if_owned=True,
                           expected_stop_serial=expected_stop_serial)
            try:
                proc, port, log = self._launch(settings)
            except BaseException:
                # The load a wish was made for is over - it failed on its
                # own - and nothing took its place: the wish is spent.
                self._wishes_spent()
                raise
            with self._lock:
                self._proc, self._port, self._log, self._key = proc, port, log, key
                # Only the clock. The count is not this launch's to reset: a
                # caller that took a hold and then asked for the address,
                # which is what the local cleanup does, would have it wiped
                # here and spend the whole request unprotected.
                self._used = time.monotonic()
                wanted_dead, self._stop_wanted = self._stop_wanted, False
            if wanted_dead:
                # Asked for while the model was being read in, by a caller
                # that could not wait: what it asked for, now that there is
                # a process to stop. A wish that landed while this kills is
                # for the thing being killed: spent.
                self._stop_now()
                self._wishes_spent()
                raise LocalError(t("The model was stopped while it was being loaded."))
            threading.Thread(target=self._watch, args=(proc,), daemon=True).start()
            return self.base_url()

    def _current_url(self, key=None):
        """The address of a server running the current settings, or "".

        Asking counts as using it: everything that asks is about to send a
        request, and the idle watcher reads the same clock, so the stamp is
        set here rather than where the answer comes back.
        """
        with self._lock:
            up = self._proc is not None and self._proc.poll() is None
            owner = self._request_owner == threading.get_ident()
            if not (up and self._key == (key or self._settings_key())
                    and (not self._stop_pending or owner)):
                return ""
            self._used = time.monotonic()
            return f"http://{HOST}:{self._port}/v1"

    @contextlib.contextmanager
    def busy(self, aborter=None, settings=None):
        """Hold the model for the length of one request.

        A dictation is over a second after the address was handed out, but
        a file is minutes of it, and an hour of meeting is longer still.
        Without the count the watcher would unload the model out from under
        the request that started it.
        """
        # A waiting job can itself be canceled without ever reaching a model.
        while not self._request_lock.acquire(timeout=0.05):
            if aborter is not None:
                aborter.check()
        try:
            # A stop requested while the previous lease ran must finish before
            # this job can reuse its process. The async stopper may be queued
            # behind us; whichever gets the lock first spends the request.
            while not self._starting.acquire(timeout=0.05):
                if aborter is not None:
                    aborter.check()
            try:
                with self._lock:
                    pending = bool(self._stop_pending)
                if pending:
                    self._stop_now()
                    self._wishes_spent()
            finally:
                self._starting.release()
            if aborter is not None:
                aborter.check()
            with self._lock:
                self._request_owner = threading.get_ident()
                self._request_settings = dict(settings) if settings is not None else None
                self._busy += 1
            try:
                if aborter is None:
                    yield
                else:
                    # Aborter's socket callback releases the blocked client;
                    # this callback stops the process still computing its
                    # answer. stop(False) never waits on the UI thread.
                    with aborter.holding(lambda: self.stop(wait=False, force=True)):
                        yield
            finally:
                with self._lock:
                    stale = (self._proc is not None
                             and self._key != self._settings_key())
                if (aborter is not None and aborter.aborted) or stale:
                    # Keep the lease until the canceled or reconfigured
                    # process is gone. A queued job then starts its own model.
                    self.stop(wait=True)
                with self._lock:
                    self._busy -= 1
                    self._used = time.monotonic()
                    self._request_owner = None
                    self._request_settings = None
        finally:
            self._request_lock.release()

    def _idle_now(self, proc):
        """Whether `proc` is still ours and has sat unused long enough."""
        with self._lock:
            if self._proc is not proc or not self._idle or self._busy:
                return False
            return time.monotonic() - self._used >= self._idle

    def _watch(self, proc):
        """Give the memory back when nothing has asked anything for a while.

        One thread per launch, holding the process it was started for, so
        that a server stopped and started again is watched by the new thread
        alone and this one leaves on the first pass that finds its own
        process gone. Started whatever the window is, zero included: turning
        the unload on in Settings has to reach a model already loaded, and a
        thread that wakes every few seconds to read one number is cheaper
        than the machinery for starting one later.
        """
        while True:
            time.sleep(IDLE_CHECK_SECONDS)
            with self._lock:
                if self._proc is not proc:
                    return           # stopped, or replaced by a later launch
            if not self._idle_now(proc):
                continue
            with self._starting:
                # Asked once more under the lock a start has to take: an
                # address handed out while this thread waited its turn
                # stamped the clock, and the request behind it must not
                # arrive at a server killed here.
                if self._idle_now(proc):
                    self._stop_now()
                    self._wishes_spent()
                    return

    def unload(self):
        """Stop the server unless it is in the middle of something.

        The same rule the idle watcher goes by, taken by hand from the menu,
        and it says no for the same reason: the memory is worth having back,
        but not at the price of the dictation waiting on it. A model still
        being read in counts as in the middle of something too, and that is
        why the lock is asked for rather than waited on: this runs on the
        interface's own thread, and a start holds _starting for as long as
        the load takes. True when nothing is loaded any more, either way.
        """
        if not self._starting.acquire(blocking=False):
            return False
        try:
            with self._lock:
                if self._proc is None:
                    return True
                if self._busy:
                    return False
            self._stop_now()
            self._wishes_spent()
            return True
        finally:
            self._starting.release()

    def _launch(self, settings):
        args = self._build(settings)        # raises LocalError when unusable
        last = ""
        for _ in range(3):
            port = _free_port()
            log = DATA_DIR / f"{self.program.name}-server.log"
            try:
                # Imported here to avoid the module-level config → ggml cycle.
                # Server output may contain model prompts or failure details,
                # so it gets the same owner-only treatment as history.
                import config as cfg
                cfg.make_private_dir(log.parent)
                if not log.exists():
                    log.touch()
                # An earlier attempt may have created the file and then
                # failed to set its permissions. Check it before every write.
                cfg.restrict_to_owner(log)
                sink = open(log, "wb")
            except OSError as exc:
                raise LocalError(t("Could not start {name}: {error}",
                                   name=self.program.name, error=exc)) from exc
            command = args + ["--host", HOST, "--port", str(port)]
            try:
                with sink:
                    proc = subprocess.Popen(
                        command,
                        stdout=sink, stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        creationflags=spawn.NO_WINDOW,
                    )
            except OSError as exc:
                raise LocalError(t("Could not start {name}: {error}",
                                   name=self.program.name, error=exc)) from exc

            # Written before it is ready rather than after, so that a kill
            # during the model load leaves something for the sweep to find.
            self._remember(proc.pid, command)
            try:
                ready = self._wait_ready(proc, port)
            except BaseException:
                # Whatever went wrong while waiting, the process is ours and
                # nothing else is left holding a reference to it. Leaving it
                # running would leak a loaded model with nobody to ask it
                # anything, which is the whole failure this class is careful
                # about elsewhere.
                self._kill(proc)
                self._forget()
                raise
            if ready:
                return proc, port, str(log)
            last = _tail(log)
            self._forget()
            # A port taken between the probe and the bind is the one failure
            # worth another go; anything else will fail the same way again.
            if "address" not in last.lower() and "bind" not in last.lower():
                break
        raise LocalError(t("{name} did not start: {error}",
                           name=self.program.binary, error=last or t("no output")))

    def _wait_ready(self, proc, port):
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return False
            if _listening(port):
                # whisper binds after the model is loaded, so the open port is
                # the answer. llama binds first and answers /health with 503
                # until it is ready.
                if not self.program.health or _healthy(port, self.program.health):
                    return True
            time.sleep(0.1)
        self._kill(proc)
        return False

    @staticmethod
    def _kill(proc, gently=False):
        """Stop a process of ours, and wait for it rather than assume."""
        if proc is None or proc.poll() is not None:
            return
        if gently:
            proc.terminate()
            try:
                proc.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                pass
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def stop(self, wait=True, force=False):
        """Stop the server, and a launch in flight with it.

        Taking _starting means a stop cannot slide past a launch: serve()
        finishes registering its child first, and the child is then killed
        here rather than surviving unowned. `wait=False` is for the
        interface thread, which cannot stand still for the length of a
        model load: a launch in flight is told to end itself once the
        model is in, and the caller has its window back at once.
        """
        if wait:
            with self._starting:
                self._stop_now()
                self._wishes_spent()
            return
        # Cancellation of the sole active request must reach its process now.
        # Settings and preload stops wait for that request's lease instead.
        with self._lock:
            self._stop_serial += 1
            serial = self._stop_serial
            # A preload has no request lease owner and can cancel its launch.
            # Settings changes during an owned job wait for that job instead.
            if self._starting.locked() and (force or self._request_owner is None):
                self._stop_wanted = True
            self._stop_pending = serial
        threading.Thread(target=self._stop_expected, args=(serial, force),
                         daemon=True).start()

    def _stop_expected(self, serial, force):
        """Finish an async stop without killing a newer request's process."""
        lease = contextlib.nullcontext() if force else self._request_lock
        with lease:
            with self._starting:
                with self._lock:
                    pending = self._stop_pending == serial
                if pending:
                    self._stop_now()
                    self._wishes_spent()

    def _wishes_spent(self):
        """Every stop asked for so far has been answered by an actual stop.

        Called by whoever held _starting through a kill: a wish made while
        they were killing was for the thing being killed. The one kill it
        is not called for is serve()'s stop of the server it is about to
        replace, where a wish made during the kill is for the load that
        follows it.
        """
        with self._lock:
            self._stop_wanted = False

    def _stop_now(self, preserve_if_owned=False, expected_stop_serial=None):
        """stop() for a thread that already holds _starting."""
        with self._lock:
            if (expected_stop_serial is not None
                    and self._stop_serial != expected_stop_serial):
                raise LocalError(t("The model was stopped while it was waiting to load."))
            preserve_pending = (preserve_if_owned and self._stop_pending
                                and self._request_owner == threading.get_ident())
            proc, self._proc = self._proc, None
            self._port, self._log, self._key = 0, "", None
            if not preserve_pending:
                self._stop_pending = 0
        self._kill(proc, gently=True)
        if proc is not None:
            self._forget()

    # ---- servers a killed Dikte left behind -------------------------------

    def _pid_file(self):
        return DATA_DIR / f"{self.program.name}-server.pid"

    def _remember(self, pid, command=None):
        try:
            path = self._pid_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            # Old releases wrote only the integer. Keep accepting that below,
            # while new launches remember the exact argv: a custom binary and
            # custom model can both live outside DATA_DIR and still be proved
            # to be this child rather than a process that reused its pid.
            record = (json.dumps({"pid": int(pid),
                                  "command": [os.fspath(arg) for arg in command]})
                      if command else str(pid))
            path.write_text(record, encoding="utf-8")
        except (OSError, TypeError, ValueError):
            pass      # the sweep is a safety net, not something to fail a run over

    def _forget(self):
        try:
            self._pid_file().unlink()
        except OSError:
            pass

    def _is_ours(self, pid, command=None):
        """Whether that pid is still the server this Dikte started.

        Asked because pids are handed out again: by the time anyone looks, the
        number could belong to something else entirely, and killing it would be
        a good deal worse than the leak being cleaned up. The program name alone
        could be somebody else's copy; the name together with Dikte's own data
        directory on the command line could not.
        """
        image = _image_path(pid)
        if image is None:
            # Nothing is running under that number, which is what a pid file a
            # killed Dikte left behind usually points at. Settled, and without
            # the seconds the command line costs.
            return False
        if command:
            # The launch record is stronger than a directory heuristic and
            # covers paths chosen by hand. Match the whole command, including
            # its one-use port, so a reused pid running another copy of the
            # same server is left alone.
            if sys.platform == "win32":
                actual = _command_line(pid)
                expected = subprocess.list2cmdline(command)
                return (bool(actual)
                        and os.path.normcase(actual.strip())
                        == os.path.normcase(expected.strip()))
            return _command_args_linux(pid) == command
        if image and self.program.binary in image and str(DATA_DIR) in image:
            # A server this installed runs from a program inside its own data
            # directory, so where it is running from already carries both of
            # the facts being checked for.
            return True
        # Anything else still has to be read properly. A copy found on the
        # PATH runs from outside that directory, and a server started through
        # an interpreter is not named by its program at all; in both the
        # command line is where the model, and so the directory, appears.
        line = _command_line(pid)
        return bool(line) and self.program.binary in line and str(DATA_DIR) in line

    def sweep(self):
        """Kill a server a previous Dikte left behind. True when one was found.

        stop() and atexit cover every exit that gets to run code. A SIGKILL does
        not, and neither does a session torn down from under it, and the server
        would then sit there holding the model with nothing left alive to ask it
        anything.
        """
        try:
            raw = self._pid_file().read_text(encoding="utf-8").strip()
            record = json.loads(raw)
            if isinstance(record, dict):
                pid = record.get("pid")
                if not isinstance(pid, int) or isinstance(pid, bool):
                    return False
                command = record.get("command")
                if not (isinstance(command, list)
                        and command
                        and all(isinstance(arg, str) for arg in command)):
                    return False
            else:
                if not isinstance(record, int) or isinstance(record, bool):
                    return False
                pid, command = record, None
            if pid <= 0:
                return False
        except (OSError, ValueError, TypeError):
            return False
        self._forget()
        if not self._is_ours(pid, command):
            return False
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return False
        return True


# --- the two of them ------------------------------------------------------


def _whisper_args(settings):
    binary = program_path(WHISPER, settings["binary"])
    if not binary:
        raise LocalError(t("whisper.cpp is not installed. Settings → API and "
                           "models → Download."))
    try:
        model = configured_whisper_model(settings["model"], settings.get("models_dir", ""))
    except ValueError as exc:
        raise LocalError(str(exc)) from exc
    if not settings["model"] or not have_model(model):
        raise LocalError(t("No whisper model has been downloaded yet. "
                           "Settings → API and models → Download."))
    args = [
        binary, "-m", str(model),
        "--inference-path", INFERENCE_PATH,
        # Whatever language the request does not name. api.py leaves the field
        # out when the language is "auto", and the server's own default is
        # English rather than detection.
        "-l", "auto",
        # Stock phrases invented for near-silence come from non-speech tokens,
        # and verbose_json otherwise pays for a language probability sweep
        # nothing here reads.
        "-sns", "-nlp",
    ]
    if int(settings["threads"]) > 0:
        args += ["-t", str(int(settings["threads"]))]
    if not settings["gpu"]:
        args.append("-ng")
    return args


def _llm_args(settings):
    binary = program_path(LLAMA, settings["binary"])
    if not binary:
        raise LocalError(t("llama.cpp is not installed. Settings → API and "
                           "models → Download."))
    try:
        model = configured_llm_model(settings["model"], settings.get("models_dir", ""))
    except ValueError as exc:
        raise LocalError(str(exc)) from exc
    if not settings["model"] or not have_model(model):
        raise LocalError(t("No local cleanup model has been downloaded yet. "
                           "Settings → API and models → Download."))
    args = [binary, "-m", str(model), "-c", str(int(settings["context"]))]
    # All of them, or as many as fit: llama.cpp stops offloading when the card
    # is full rather than failing, and a build with no GPU backend ignores it.
    args += ["-ngl", "99" if settings["gpu"] else "0"]
    if int(settings["threads"]) > 0:
        args += ["-t", str(int(settings["threads"]))]
    return args


whisper = Server(WHISPER, _whisper_args, {
    "model": "",
    "models_dir": "",
    "threads": 0,
    "gpu": True,
    "binary": "",
})

llm = Server(LLAMA, _llm_args, {
    "model": "",
    "models_dir": "",
    "threads": 0,
    "gpu": True,
    "binary": "",
    # A dictation and its prompt are short. This is sized for the longest
    # cleanup block rather than for a conversation, and it is what the model
    # costs in memory beyond its own weights.
    "context": 8192,
})

SERVERS = (whisper, llm)


def sweep():
    """Clean up after a Dikte that was killed outright. True when one was found."""
    return any([server.sweep() for server in SERVERS])


def stop_all():
    for server in SERVERS:
        server.stop()


# Dikte stops the servers itself on quit and on restart; this catches the paths
# that skip that, such as an unhandled exception on the way out.
atexit.register(stop_all)
