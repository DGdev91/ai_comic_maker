import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QPushButton

from .settings import Settings


def system_styles() -> str | None:
    """Packaged app on Linux: the bundled Qt only has the Fusion style. The desktop's own style (Breeze...) is
    offered from the system's Qt plugins, but only if a test run in a child process loads it fine: a style built
    for another Qt version can crash. Returns a folder for QApplication.addLibraryPath, or None."""
    if not getattr(sys, "frozen", False) or sys.platform != "linux":
        return None
    arch = platform.machine()
    styles = next((d for d in ("/usr/lib/qt6/plugins/styles", "/usr/lib64/qt6/plugins/styles",
                               f"/usr/lib/{arch}-linux-gnu/qt6/plugins/styles") if os.path.isdir(d)), None)
    if not styles:
        return None
    root = Path(tempfile.gettempdir()) / f"ai_comicmaker-{os.getuid()}-qtstyles"  # holds only styles/, no other plugins
    try:
        root.mkdir(exist_ok=True)
        link = root / "styles"
        if not link.is_symlink() or os.readlink(link) != styles:
            link.unlink(missing_ok=True)
            link.symlink_to(styles)
        # ponytail: tested at every start (~0.5 s); cache the result per system Qt version if it gets noticeable
        # RESET_ENVIRONMENT: the child starts as a new instance, with the same bundled libraries as this process
        # (otherwise it inherits our cleaned library path, loads the system ones and passes when we would crash)
        ok = subprocess.run([sys.executable, "--probe-style", str(root)], capture_output=True, timeout=15,
                            env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None
    return str(root) if ok else None


def probe_style(path: str):
    """Child process of system_styles: load the system style and draw a widget with it."""
    QApplication.addLibraryPath(path)
    app = QApplication(sys.argv[:1])
    QPushButton("test").grab()
    sys.exit(0 if app.style().name().lower() != "fusion" else 1)


def main():
    if sys.argv[1:2] == ["--probe-style"]:
        return probe_style(sys.argv[2])
    if getattr(sys, "frozen", False) and "LD_LIBRARY_PATH" in os.environ:
        # packaged app (PyInstaller): the engines we launch must use the system libraries, not the bundled ones.
        # Only children see this: the running process has read its library path already.
        orig = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH")
        if orig is not None:
            os.environ["LD_LIBRARY_PATH"] = orig
    settings = Settings.load()
    from .ui import MainWindow, apply_language
    styles = system_styles()
    if styles:
        QApplication.addLibraryPath(styles)
    app = QApplication(sys.argv)
    apply_language(settings.language)  # before any widget is built
    app.setApplicationName("AI Comic Maker")
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("logo.svg"))))
    win = MainWindow(settings)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
