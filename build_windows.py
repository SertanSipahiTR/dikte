"""Build Dikte into a Windows application, and put it on the Start Menu.

    python build_windows.py            # build into dist/Dikte
    python build_windows.py --shortcut # and add a Start Menu entry
    python build_windows.py --clean    # throw the last build away first

The icon is drawn by trayicon.py at build time rather than kept in the
repository, so there is one drawing rather than a picture that has to be
redrawn whenever it changes.

ffmpeg is not bundled. It is a program on a PATH rather than a package, and
what is built here looks for it exactly the way a run from a checkout does.
"""

import argparse
import os
import pathlib
import shutil
import subprocess
import sys

import spawn

HERE = pathlib.Path(__file__).resolve().parent
ICON = HERE / "build" / "dikte.ico"
DIST = HERE / "dist" / "Dikte"
EXE = DIST / "Dikte.exe"
# Every size Windows asks an icon for: the taskbar, the Start Menu, the
# large view in Explorer and the tray.
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def draw_icon(path):
    """Save the application icon, drawn by the module the tray icon uses."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(HERE))

    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QIcon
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


def run_pyinstaller(clean):
    command = [sys.executable, "-m", "PyInstaller", str(HERE / "dikte.spec"),
               "--noconfirm", "--distpath", str(HERE / "dist"),
               "--workpath", str(HERE / "build" / "work")]
    if clean:
        command.append("--clean")
    # Passed here as everywhere else. It stops a new console being made; the
    # one this is run from is still inherited, so the output still arrives.
    subprocess.run(command, cwd=HERE, check=True,
                   creationflags=spawn.NO_WINDOW)


def interpreter_shortcut():
    """What to run Dikte with when there is no built application.

    A frozen build is one unsigned executable with a loader in front of it,
    which is the shape endpoint protection on a managed machine distrusts on
    sight - on the machine this was written on, two of them, and the loader
    was removed from the build directory before it could be copied anywhere.
    Running the checkout is the same application without that shape.

    pythonw rather than python, so no console window opens behind it.
    """
    windowed = pathlib.Path(sys.executable).with_name("pythonw.exe")
    if not windowed.exists():
        windowed = pathlib.Path(sys.executable)
    return windowed, f'"{HERE / "dikte.py"}"'


def make_shortcut(target, arguments="", working=None, icon=None):
    """A Start Menu entry. Returns where it was put."""
    menu = (pathlib.Path(os.environ["APPDATA"])
            / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    menu.mkdir(parents=True, exist_ok=True)
    link = menu / "Dikte.lnk"
    script = (
        "$s = (New-Object -ComObject WScript.Shell)"
        f".CreateShortcut('{link}');"
        f"$s.TargetPath = '{target}';"
        f"$s.Arguments = '{arguments}';"
        f"$s.WorkingDirectory = '{working or target.parent}';"
        f"$s.IconLocation = '{icon or target}';"
        "$s.Description = 'Dikte: press the shortcut, talk, and it types';"
        "$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                    "-Command", script], check=True,
                   creationflags=spawn.NO_WINDOW)
    return link


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shortcut", action="store_true",
                        help="add a Start Menu entry for the result")
    parser.add_argument("--clean", action="store_true",
                        help="throw the last build away first")
    parser.add_argument("--no-build", action="store_true",
                        help="only make the icon and the Start Menu entry, "
                             "pointing at this checkout rather than a build")
    opts = parser.parse_args()

    if sys.platform != "win32":
        raise SystemExit("this builds the Windows application; run it there")

    print("drawing the icon…")
    draw_icon(ICON)

    if opts.no_build:
        target, arguments = interpreter_shortcut()
        print("Start Menu entry:",
              make_shortcut(target, arguments, working=HERE, icon=ICON))
        print(f"  runs: {target} {arguments}")
        return

    print("building…")
    run_pyinstaller(opts.clean)
    if not EXE.exists():
        raise SystemExit(
            f"the build finished but {EXE} is not there.\n"
            "PyInstaller puts an unsigned loader in front of the application, "
            "and endpoint protection on a managed machine removes that shape "
            "on sight. Either have it excluded, build somewhere without it, "
            "or run the checkout instead:\n"
            f"  {sys.executable} build_windows.py --no-build --shortcut"
        )
    size = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"built {EXE}  ({size / (1 << 20):.0f} MB in {DIST})")

    if opts.shortcut:
        print("Start Menu entry:", make_shortcut(EXE))

    if not shutil.which("ffmpeg"):
        print("\nffmpeg is not on your PATH. Dictation will not start without "
              "it:\n  winget install Gyan.FFmpeg")


if __name__ == "__main__":
    main()
