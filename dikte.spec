# PyInstaller spec. Built through build_windows.py, which draws the icon first.
#
# A folder rather than one file: onefile unpacks itself into a temporary
# directory on every start, and this is a tray application that is started once
# and left running. The folder also means the interpreter and Qt are read from
# disk the way any other installed program's are.
#
# Windowed, with no console. That is what made the console windows every
# subprocess used to open worth finding: from a terminal they are invisible,
# because children inherit the console that is already there.
#
# And the same program once more with a console, as dikte-cli.exe: what the
# `dikte` command runs, since it is the one that can print to the terminal it
# was typed in. The two names differ by more than case on purpose; Windows
# would otherwise keep one file for both, and build_windows.py reads the
# header of each to see that it did not.

import pathlib

from PyInstaller.utils.hooks import collect_all

HERE = pathlib.Path(SPECPATH)

# soundcard reaches WASAPI through cffi and is imported inside a function, so
# nothing static points at it; numpy is imported the same way, where the blocks
# it converts are. Both are needed only to record a meeting, and both would
# otherwise be left out of the build and fail there. collect_all also hands
# back the package's own PyInstaller hooks and their tests, as data and as
# hidden imports alike - and through those the whole build toolchain comes
# along: pytest, PyInstaller itself, macholib, pefile, setuptools. None of it
# is anything a shipped program runs, so the __pyinstaller entries are dropped
# from both lists.
#
# comtypes (Teams meeting detection) is imported inside functions too, and
# its UI Automation wrapper is a module it writes the first time it is asked,
# which a frozen program has nowhere to do. build_windows.py generates it
# before this runs; the second name is the wrapper of the type library itself
# (UIAutomationClient only re-exports it), as comtypes wrote it on the build
# machine.
hidden = ["soundcard", "numpy", "cffi", "_cffi_backend", "comtypes",
          "comtypes.client", "comtypes.gen.UIAutomationClient",
          "comtypes.gen._944DE083_8FB8_45CF_BCB7_C477ACB2F897_0_1_0"]
datas, binaries = [], []
# The SVG icons the theme stylesheet names: beside the modules in a
# checkout, in the bundle root of a frozen build (where theme.icons_dir()
# looks for them).
datas += [(str(HERE / "icons" / "*.svg"), "icons")]
for package in ("soundcard",):
    extra_datas, extra_binaries, extra_hidden = collect_all(package)
    datas += [entry for entry in extra_datas
              if "__pyinstaller" not in entry[0].replace("\\", "/")]
    binaries += extra_binaries
    hidden += [name for name in extra_hidden
               if "__pyinstaller" not in name]

analysis = Analysis(
    [str(HERE / "dikte.py")],
    pathex=[str(HERE)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    excludes=[
        # The tests, and what only they use. PyQt6 brings these along
        # otherwise and they are tens of megabytes of nothing.
        "tests", "pytest", "tkinter",
        # Build machinery that rides along with the packages above: nothing
        # of it runs in the application.
        "setuptools",
        "PyQt6.QtWebEngineCore", "PyQt6.QtWebEngineWidgets",
        "PyQt6.Qt3DCore", "PyQt6.QtCharts", "PyQt6.QtDataVisualization",
        "PyQt6.QtQuick", "PyQt6.QtQml", "PyQt6.QtMultimedia",
        "PyQt6.QtBluetooth", "PyQt6.QtPositioning", "PyQt6.QtSql",
        "PyQt6.QtTest", "PyQt6.QtDesigner",
    ],
    noarchive=False,
)

pyz = PYZ(analysis.pure)

executable = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="Dikte",
    debug=False,
    strip=False,
    upx=False,
    console=False,          # the whole point; see the note at the top
    icon=str(HERE / "build" / "dikte.ico"),
    # Written by build_windows.py from hub.VERSION before this runs, so the
    # number a build answers to is the one in the changelog and the tag.
    version=str(HERE / "build" / "version.txt"),
)

console_executable = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="dikte-cli",
    debug=False,
    strip=False,
    upx=False,
    console=True,
    icon=str(HERE / "build" / "dikte.ico"),
    version=str(HERE / "build" / "version.txt"),
)

COLLECT(
    executable,
    console_executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="Dikte",
)
