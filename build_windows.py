"""Build Dikte into a Windows application, and wrap it in a setup program.

    python build_windows.py                     # dist\\Dikte, with an ffmpeg in bin\\
    python build_windows.py --setup             # and dist\\Dikte-<version>-x64-setup.exe
    python build_windows.py --shortcut          # and a Start Menu entry for the build
    python build_windows.py --clean             # throw the last build away first
    python build_windows.py --no-build --shortcut   # a Start Menu entry for an existing EXE

Two executables in one directory: Dikte.exe, windowed, which a shortcut
starts, and dikte-cli.exe, with a console, which the `dikte` command runs
since it is the one that can print to the terminal it was typed in. Windows
matches a filename without regard to its case, so the two names differ by
more than that on purpose, and the build reads the header of each to see
that the two really are two.

The icon is drawn by trayicon.py at build time rather than kept in the
repository, so there is one drawing rather than a picture that has to be
redrawn whenever it changes.

ffmpeg is carried. Recording goes through its DirectShow input and Windows
ships nothing like it, so a download without one was an application that
could not record until the person who downloaded it installed one. A pinned
release of Gyan's FFmpeg essentials build (linked by ffmpeg.org),
checked against the checksum written here, is unpacked into bin\\ beside the
executables, which spawn.add_bundled_tools puts in front of PATH at startup.

The setup program is Inno Setup's, from dikte.iss, and installs for the
account alone: `winget install JRSoftware.InnoSetup` puts ISCC where this
looks for it.
"""

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

import hub
import spawn

HERE = pathlib.Path(__file__).resolve().parent
BUILD = HERE / "build"
ICON = BUILD / "dikte.ico"
DIST = HERE / "dist" / "Dikte"
EXE = DIST / "Dikte.exe"
CLI = DIST / "dikte-cli.exe"
SHORTCUT_NAME = "Dikte (sertansipahitr).lnk"
SHORTCUT_DESCRIPTION = "Dikte (sertansipahitr): press the shortcut, talk, and it types"

# A tag and a checksum rather than whatever is newest: this binary goes out
# inside something people run, so what it is has to be decided here and not
# by whoever pushes to that repository next.
FFMPEG_TAG = "9.0.2"
FFMPEG_ASSET = f"ffmpeg-{FFMPEG_TAG}-essentials_build.zip"
FFMPEG_URL = f"https://www.gyan.dev/ffmpeg/builds/packages/{FFMPEG_ASSET}"
# Published beside this versioned archive as FFMPEG_ASSET + ".sha256".
FFMPEG_SHA256 = "60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba"
# The same archive kept in this fork's releases, tried when gyan.dev is down;
# FFMPEG_SHA256 decides either way.
FFMPEG_MIRROR = ("https://github.com/SertanSipahiTR/dikte/releases/download/"
                 f"ffmpeg-{FFMPEG_TAG}/{FFMPEG_ASSET}")
FFMPEG_URLS = (FFMPEG_URL, FFMPEG_MIRROR)

# Every size Windows asks an icon for: the taskbar, the Start Menu, the
# large view in Explorer and the tray.
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)

# The field the loader reads to decide whether to give a program a console,
# and what each of the two executables has to say in it.
WINDOWED, CONSOLE = 2, 3
EXECUTABLES = (("Dikte.exe", WINDOWED), ("dikte-cli.exe", CONSOLE))


def draw_icon(path):
    """Save the application icon, drawn by the module the tray icon uses."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(HERE))
    from PyQt6.QtCore import QSize
    from PyQt6.QtWidgets import QApplication
    import trayicon

    app = QApplication.instance() or QApplication([])   # noqa: F841
    path.parent.mkdir(parents=True, exist_ok=True)
    # The application's own icon, not the tray's glyph: this one goes on the
    # Start Menu and the taskbar beside other applications, so it brings its
    # own background. An icon file holds several sizes and Windows picks the
    # one it wants rather than resampling a large picture into mush.
    combined = trayicon.application()
    if not combined.pixmap(QSize(256, 256)).save(str(path), "ICO"):
        raise SystemExit(f"could not write {path}")
    return path


def generate_uia_wrapper():
    """Have comtypes write its UI Automation wrapper now, so that dikte.spec
    can carry it: a frozen program has no comtypes.gen to write one into."""
    try:
        import comtypes.client
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient  # noqa: F401
    except Exception as error:
        raise SystemExit(f"could not generate the UI Automation wrapper: {error!r}\n"
                         "comtypes is in requirements-windows-build.lock")


def run_pyinstaller(clean):
    command = [sys.executable, "-m", "PyInstaller", str(HERE / "dikte.spec"),
               "--noconfirm", "--distpath", str(HERE / "dist"),
               "--workpath", str(BUILD / "work")]
    if clean:
        command.append("--clean")
    # PyInstaller searches PATH while resolving imported DLLs.  A caller may
    # have another application's ICU, OpenSSL, or Qt runtime there; collecting
    # one of those can make a build that succeeds but cannot start.  The
    # packages' own hooks add their private DLL directories themselves.
    environment = os.environ.copy()
    windows = pathlib.Path(environment.get("SystemRoot", r"C:\Windows"))
    environment["PATH"] = os.pathsep.join(dict.fromkeys(map(str, (
        windows / "System32",
        windows,
        pathlib.Path(sys.executable).parent,
        pathlib.Path(sys.base_prefix),
    ))))
    # Passed here as everywhere else. It stops a new console being made; the
    # one this is run from is still inherited, so the output still arrives.
    subprocess.run(command, cwd=HERE, check=True,
                   creationflags=spawn.NO_WINDOW, env=environment)


def pe_subsystem(path):
    """The subsystem an executable's header claims: 2 windowed, 3 console."""
    image = pathlib.Path(path).read_bytes()
    header = struct.unpack_from("<I", image, 0x3C)[0]
    return struct.unpack_from("<H", image, header + 0x5C)[0]


def check_executables(dist):
    """That the two executables are really two.

    Windows matches a filename without regard to its case, so two names a
    case apart are one file, and whichever was written second is what both
    names find. It cost a windowed build once, silently, and only shows up
    on a filesystem like this one.
    """
    dist = pathlib.Path(dist)
    for name, wanted in EXECUTABLES:
        path = dist / name
        if not path.exists():
            raise SystemExit(f"{name} is not in {dist}")
        found = pe_subsystem(path)
        if found != wanted:
            raise SystemExit(f"{name} is subsystem {found}, expected {wanted}: "
                             "the two executables collided into one file")


def check_runtime(dist):
    """Start both entry points so missing DLLs and Qt plugins cannot ship."""
    dist = pathlib.Path(dist)
    cli = dist / "dikte-cli.exe"
    try:
        completed = subprocess.run(
            [str(cli), "--help"], cwd=dist, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=30,
            creationflags=spawn.NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SystemExit(f"{cli.name} could not start: {error}") from error
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip()
        raise SystemExit(
            f"{cli.name} started with exit code {completed.returncode}"
            + (f":\n{detail}" if detail else "")
        )
    gui = dist / "Dikte.exe"
    with tempfile.TemporaryDirectory(prefix="dikte-build-smoke-") as state:
        environment = os.environ.copy()
        environment.update({"APPDATA": state, "LOCALAPPDATA": state,
                            "QT_QPA_PLATFORM": "offscreen"})
        try:
            completed = subprocess.run(
                [str(gui), "--gui-smoke"], cwd=dist, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=30,
                creationflags=spawn.NO_WINDOW, env=environment,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SystemExit(f"{gui.name} could not start: {error}") from error
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip()
        raise SystemExit(
            f"{gui.name} GUI smoke test exited with {completed.returncode}"
            + (f":\n{detail}" if detail else "")
        )


def verify_sha256(path, expected):
    with open(path, "rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != expected.lower():
        raise SystemExit(f"{pathlib.Path(path).name}: expected sha256 {expected}, "
                         f"got {digest}")


def fetch_ffmpeg(build_dir):
    """The pinned archive, downloaded unless it is already here, and checked
    either way. Its path. Each of FFMPEG_URLS is tried in turn; a source that
    fails or hands over a different archive is passed over."""
    archive = pathlib.Path(build_dir) / FFMPEG_ASSET
    if not archive.exists():
        archive.parent.mkdir(parents=True, exist_ok=True)
        partial = archive.with_name(archive.name + ".part")
        failures = []
        for url in FFMPEG_URLS:
            print(f"fetching {url}")
            request = urllib.request.Request(url,
                                             headers={"User-Agent": hub.USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=120) as response, \
                        open(partial, "wb") as out:
                    shutil.copyfileobj(response, out)
                verify_sha256(partial, FFMPEG_SHA256)
                partial.replace(archive)
                break
            except (OSError, SystemExit) as error:
                failures.append(f"{url}: {error}")
            finally:
                partial.unlink(missing_ok=True)
        else:
            raise SystemExit("could not fetch ffmpeg:\n  " + "\n  ".join(failures))
    verify_sha256(archive, FFMPEG_SHA256)
    return archive


def unpack_ffmpeg(archive, dist):
    """ffmpeg.exe into bin\\ beside the executables. Its path."""
    target = pathlib.Path(dist) / "bin" / "ffmpeg.exe"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive) as packed:
            members = [name for name in packed.namelist()
                       if name.endswith("/bin/ffmpeg.exe")]
            if len(members) != 1:
                raise SystemExit("FFmpeg archive must contain one bin/ffmpeg.exe")
            with packed.open(members[0]) as binary, open(target, "wb") as out:
                shutil.copyfileobj(binary, out)
    except (OSError, zipfile.BadZipFile) as error:
        target.unlink(missing_ok=True)
        raise SystemExit(f"could not unpack FFmpeg archive: {error}") from error
    return target


def write_version_file(path, version):
    """The version resource both executables carry, written where the spec
    reads it. Explorer's Details tab, Task Manager and anything
    inventorying the machine read a build without one as an unattributed
    binary."""
    quartet = ", ".join((version.split(".") + ["0"])[:4])
    text = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({quartet}),
    prodvers=({quartet}),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', 'Sertan Sipahi'),
        StringStruct('FileDescription', 'Dikte: press the shortcut, talk, and it types'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', 'Dikte'),
        StringStruct('LegalCopyright', 'Sertan Sipahi and Yusuf Ipek, GNU General Public License 3'),
        StringStruct('OriginalFilename', 'Dikte.exe'),
        StringStruct('ProductName', 'Dikte'),
        StringStruct('ProductVersion', '{version}'),
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def copy_license(dist):
    """The license beside the executables: the whole is a GPL combined
    work - PyQt6 and the carried ffmpeg are GPL builds too - and the
    installed program says so in a file of its own."""
    target = pathlib.Path(dist) / "LICENSE"
    shutil.copy2(HERE / "LICENSE", target)
    return target


def source_revision():
    """The exact source state a binary came from."""
    commit = os.environ.get("GITHUB_SHA", "").strip()
    try:
        if not commit:
            commit = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=HERE, check=True,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", creationflags=spawn.NO_WINDOW,
            ).stdout.strip()
        dirty = bool(subprocess.run(
            # Only this directory: the repository keeps the reviews and plans
            # beside the code, and those are not what the binary is built from.
            ["git", "status", "--porcelain", "--", "."], cwd=HERE, check=True,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", creationflags=spawn.NO_WINDOW,
        ).stdout.strip())
    except (OSError, subprocess.CalledProcessError):
        return commit or "unknown", None
    return commit or "unknown", dirty


def write_manifest(dist, version):
    """Write auditable source provenance and SHA-256 for shipped files."""
    dist = pathlib.Path(dist)
    commit, dirty = source_revision()
    files = {}
    for path in sorted(p for p in dist.rglob("*") if p.is_file()
                       and p.name != "build-manifest.json"):
        with open(path, "rb") as source:
            files[path.relative_to(dist).as_posix()] = hashlib.file_digest(
                source, "sha256").hexdigest()
    manifest = {"version": version, "source_commit": commit,
                "source_dirty": dirty, "files": files}
    target = dist / "build-manifest.json"
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return target


def find_iscc():
    """Inno Setup's compiler, wherever winget or its own installer put it."""
    found = shutil.which("iscc")
    if found:
        return found
    candidate = (pathlib.Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
                 / "Inno Setup 6" / "ISCC.exe")
    return str(candidate) if candidate.exists() else ""


def make_setup(dist, icon, version):
    """The setup program, or None when there is no Inno Setup to make it."""
    iscc = find_iscc()
    if not iscc:
        print("\nno Inno Setup found, so no setup program was made. Install it with:\n"
              "  winget install JRSoftware.InnoSetup")
        return None
    subprocess.run([iscc, f"/DVersion={version}", f"/DSource={dist}",
                    f"/DIcon={icon}", str(HERE / "dikte.iss")],
                   cwd=HERE, check=True, creationflags=spawn.NO_WINDOW)
    return HERE / "dist" / f"Dikte-{version}-x64-setup.exe"


def shortcut_executable():
    """Prefer the installed application so a shortcut has one stable target.

    An unpacked build is useful before installation, but a source checkout is
    never a fallback: it can differ from the installed release after every
    edit and depends on the development environment remaining in place.
    """
    local = os.environ.get("LOCALAPPDATA")
    if local:
        installed = pathlib.Path(local) / "Programs" / "Dikte-sertansipahitr" / "Dikte.exe"
        if installed.is_file():
            return installed
    if EXE.is_file():
        return EXE
    raise SystemExit("No packaged Dikte.exe was found. Build or install Dikte first.")


def make_executable_shortcut():
    """Verify the selected package before replacing its Start Menu shortcut."""
    target = shortcut_executable()
    check_executables(target.parent)
    check_runtime(target.parent)
    return make_shortcut(target)


def make_shortcut(target, arguments="", working=None, icon=None):
    """A Start Menu entry. Returns where it was put."""
    menu = (pathlib.Path(os.environ["APPDATA"])
            / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    menu.mkdir(parents=True, exist_ok=True)
    link = menu / SHORTCUT_NAME
    quote = lambda value: str(value).replace("'", "''")
    if link.is_symlink():
        raise SystemExit(f"Start Menu shortcut is a link owned elsewhere: {link}")
    if link.exists():
        # Read the marker before Save(): even a fork-specific filename can be
        # taken by somebody else's shortcut, and CreateShortcut would replace
        # it without asking. The Description is set only by this helper.
        inspect = (
            "$s = (New-Object -ComObject WScript.Shell)"
            f".CreateShortcut('{quote(link)}');"
            "[Console]::Out.Write($s.Description)"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", inspect],
            check=True, capture_output=True, text=True,
            creationflags=spawn.NO_WINDOW,
        )
        if result.stdout != SHORTCUT_DESCRIPTION:
            raise SystemExit(f"Start Menu shortcut belongs to another application: {link}")
    script = (
        "$s = (New-Object -ComObject WScript.Shell)"
        f".CreateShortcut('{quote(link)}');"
        f"$s.TargetPath = '{quote(target)}';"
        f"$s.Arguments = '{quote(arguments)}';"
        f"$s.WorkingDirectory = '{quote(working or target.parent)}';"
        f"$s.IconLocation = '{quote(icon or target)}';"
        f"$s.Description = '{SHORTCUT_DESCRIPTION}';"
        "$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                    "-Command", script], check=True,
                   creationflags=spawn.NO_WINDOW)
    return link


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", action="store_true",
                        help="wrap the build in a setup program (needs Inno Setup)")
    parser.add_argument("--shortcut", action="store_true",
                        help="add a Start Menu entry for the result")
    parser.add_argument("--clean", action="store_true",
                        help="throw the last build away first")
    parser.add_argument("--no-ffmpeg", action="store_true",
                        help="carry no ffmpeg; the build then wants one on the PATH")
    parser.add_argument("--no-build", action="store_true",
                        help="make a Start Menu entry for the installed EXE "
                             "or an existing build, without rebuilding")
    opts = parser.parse_args()

    if sys.platform != "win32":
        raise SystemExit("this builds the Windows application; run it there")

    if opts.no_build:
        if opts.setup:
            parser.error("--no-build cannot be combined with --setup")
        print("Start Menu entry:", make_executable_shortcut())
        return

    print("drawing the icon…")
    draw_icon(ICON)
    write_version_file(BUILD / "version.txt", hub.VERSION)

    print("generating the UI Automation wrapper…")
    generate_uia_wrapper()

    print("building…")
    run_pyinstaller(opts.clean)
    if not EXE.exists():
        raise SystemExit(
            f"the build finished but {EXE} is not there.\n"
            "PyInstaller puts an unsigned loader in front of the application, "
            "and endpoint protection on a managed machine removes that shape "
            "on sight. Check the endpoint protection report or build on a "
            "machine whose policy permits this executable. No source shortcut "
            "has been created."
        )
    check_executables(DIST)
    check_runtime(DIST)
    copy_license(DIST)

    if opts.no_ffmpeg:
        if not shutil.which("ffmpeg"):
            print("\nffmpeg is not on your PATH and this build carries none. "
                  "Dictation will not start without it:\n  winget install Gyan.FFmpeg")
    else:
        print("fetching ffmpeg…")
        unpack_ffmpeg(fetch_ffmpeg(BUILD), DIST)

    manifest = write_manifest(DIST, hub.VERSION)
    print("manifest:", manifest)

    size = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"built {EXE} and {CLI.name}  ({size / (1 << 20):.0f} MB in {DIST})")

    if opts.shortcut:
        print("Start Menu entry:", make_executable_shortcut())

    if opts.setup:
        print("wrapping it in a setup program…")
        setup = make_setup(DIST, ICON, hub.VERSION)
        if setup is not None:
            print(f"setup: {setup}  ({setup.stat().st_size / (1 << 20):.0f} MB)")


if __name__ == "__main__":
    main()
