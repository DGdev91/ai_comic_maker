"""Build the ready-to-run app for the current OS: AppImage (Linux), portable zip (Windows), dmg (macOS).

PyInstaller cannot cross-compile: each OS builds its own (.github/workflows/release.yml does all three).
Run it with a Python 3.12+ that has the app and the build tools installed:

    pip install . pyinstaller pillow
    python packaging/build.py

The result goes to dist/.
"""
import os
import platform
import shutil
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST, BUILD = ROOT / "dist", ROOT / "build"
NAME, TITLE = "ai_comicmaker", "AI Comic Maker"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
ARCH = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
SYSTEM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
BASE = f"{NAME}-{VERSION}-{SYSTEM}-{ARCH}"


def icon(size: int) -> Path:
    """The logo as PNG (PyInstaller turns it into .ico / .icns with Pillow)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 (Qt needs it)
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    qp = QPainter(img)
    QSvgRenderer(str(ROOT / NAME / "logo.svg")).render(qp)
    qp.end()
    out = BUILD / f"logo-{size}.png"
    img.save(str(out))
    return out


def pyinstaller() -> Path:
    """One folder with the executable (not one file: faster start, fewer false antivirus alarms on Windows)."""
    launcher = BUILD / "launch.py"
    launcher.write_text(f"from {NAME}.__main__ import main\nmain()\n")
    name = TITLE if SYSTEM == "macos" else NAME  # the .app name is what Mac users see
    subprocess.run([sys.executable, "-m", "PyInstaller", str(launcher), "--name", name, "--windowed", "--noconfirm",
                    "--clean", *([] if SYSTEM == "linux" else ["--icon", str(icon(1024))]), "--collect-data", NAME,
                    "--osx-bundle-identifier", "io.github.ai_comicmaker",
                    "--distpath", str(BUILD / "pyinstaller"), "--workpath", str(BUILD / "work"),
                    "--specpath", str(BUILD)], check=True)
    return BUILD / "pyinstaller" / (f"{TITLE}.app" if SYSTEM == "macos" else NAME)


# Libraries the AppImage takes from the system when the system has them, and from the bundle otherwise.
# Qt plugins installed on the system (e.g. a desktop style such as Breeze, when there is one) are built against
# the system's copies and can crash with the older ones PyInstaller bundles from the build machine.
PREFER_SYSTEM = ["libstdc++.so.6", "libgcc_s.so.1", "liblzma.so.5"]

# Each preferred library sits in its own folder outside the bundle, and is put on the library path only when the
# system index (ldconfig) has no 64-bit copy of it. No ldconfig: all the bundled copies are used.
APPRUN = """#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
INDEX="$( (ldconfig -p || /sbin/ldconfig -p) 2>/dev/null)"
for dir in "$HERE"/usr/lib/fallback/*/; do
    name="$(basename "$dir")"
    if ! printf '%s\\n' "$INDEX" | grep -q "[[:space:]]$name (libc6,"; then
        LD_LIBRARY_PATH="${dir%/}${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    fi
done
[ -n "$LD_LIBRARY_PATH" ] && export LD_LIBRARY_PATH  # never an empty one: it would mean the current folder
exec "$HERE/usr/lib/{name}/{name}" "$@"
"""


def appimage(app: Path) -> Path:
    appdir = BUILD / "AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    shutil.copytree(app, appdir / "usr/lib" / NAME, symlinks=True)
    for lib in PREFER_SYSTEM:
        bundled = appdir / "usr/lib" / NAME / "_internal" / lib
        if bundled.exists():
            (appdir / "usr/lib/fallback" / lib).mkdir(parents=True)
            bundled.rename(appdir / "usr/lib/fallback" / lib / lib)
    run = appdir / "AppRun"
    run.write_text(APPRUN.replace("{name}", NAME))
    run.chmod(0o755)
    (appdir / f"{NAME}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={TITLE}\nComment=Create comics with AI\n"
                                            f"Exec={NAME}\nIcon={NAME}\nCategories=Graphics;\nTerminal=false\n")
    shutil.copy(icon(256), appdir / f"{NAME}.png")
    shutil.copy(appdir / f"{NAME}.png", appdir / ".DirIcon")
    tool = BUILD / f"appimagetool-{ARCH}.AppImage"
    if not tool.exists():
        urllib.request.urlretrieve(
            f"https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-{ARCH}.AppImage", tool)
        tool.chmod(0o755)
    out = DIST / f"{BASE}.AppImage"
    # extract-and-run: works where FUSE is missing, as on CI machines
    # -n: no AppStream metadata (only app catalogs use it)
    subprocess.run([str(tool), "-n", str(appdir), str(out)], check=True,
                   env={**os.environ, "ARCH": ARCH, "APPIMAGE_EXTRACT_AND_RUN": "1"})
    return out


def zip_folder(app: Path) -> Path:
    return Path(shutil.make_archive(str(DIST / BASE), "zip", app.parent, app.name))


def dmg(app: Path) -> Path:
    stage = BUILD / "dmg"
    shutil.rmtree(stage, ignore_errors=True)
    shutil.copytree(app, stage / app.name, symlinks=True)
    (stage / "Applications").symlink_to("/Applications")  # drag the app onto it to install
    out = DIST / f"{BASE}.dmg"
    subprocess.run(["hdiutil", "create", "-volname", TITLE, "-srcfolder", str(stage), "-ov", "-format", "UDZO", str(out)],
                   check=True)
    return out


if __name__ == "__main__":
    BUILD.mkdir(exist_ok=True)
    DIST.mkdir(exist_ok=True)
    app = pyinstaller()
    print("Built:", {"linux": appimage, "windows": zip_folder, "macos": dmg}[SYSTEM](app))
